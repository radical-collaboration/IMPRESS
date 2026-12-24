"""RFD3 (RFdiffusion3) task agent - backbone generation inside the `foundry` container.

Adapted from `IMPRESS/examples/small_molecule_binding/scripts/rfd3.sh`'s real, working
invocation (cross-checked directly against the installed `rfd3` CLI's source,
`rfd3.cli:design` - a Typer app with `allow_extra_args=True, ignore_unknown_options=True`
that forwards every arg as a Hydra config override into `hydra.compose(...)`). There are
NO `--flag` options: `rfd3 design out_dir=... inputs=... key=value ...`, never
`--config`/`--out`. Guided vs. unguided diffusion is selected entirely by which
`inputs=` JSON file is pointed at (a `DesignInputSpecification`: input PDB, contig,
ligand, select_exposed/select_buried, ...) - RFD3 has no scaffold/guidance CLI override.

All heavy/optional imports (gemmi, Biopython) happen inside `run()`, never at module
scope - `Registry.load()` and `Validator.dry_run()` must work with none of them installed.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

from ._subprocess import run_cmd, workdir_for
from .agent import TaskAgent, TaskRequest

log = logging.getLogger(__name__)


def _container_env() -> dict[str, str]:
    """The environment the `foundry` container should see - ours, minus the three
    variables that would make it import this campaign's Python instead of its own.

    apptainer bind-mounts `$HOME` by default and passes the whole environment through,
    so without this the container inherits `PYTHONPATH` (this repo, via the editable
    install), `PYTHONUSERBASE`, and `~/.local/lib/python3.x/site-packages` - a second,
    incompatible torch/numpy stack layered over the image's own. The original IMPRESS
    pipeline unsets exactly these three and sets `PYTHONNOUSERSITE` before exec
    (`scripts/rfd3.sh:19-22`); this is that, as a dict.

    Note `PYTHONNOUSERSITE` is *set*, not unset: it is read for presence, so any value
    - including "0" - disables user site-packages.
    """
    env = {k: v for k, v in os.environ.items()
           if k not in ("PYTHONPATH", "PYTHONUSERBASE", "PYTHONDONTWRITEBYTECODE")}
    env["PYTHONNOUSERSITE"] = "1"
    return env


#: Candidate key names for each metric rfd3's sidecar may carry, best guess first.
#:
#: **These names are UNVERIFIED and that is why nothing gates on them.** No sidecar from a real
#: `out_dir` has been read - the file's existence selected the candidate and its contents were
#: never opened - so the names below are inferred from rfd3's own naming elsewhere, not
#: observed. Backlog A3 is the standing lesson: RFD3 was invoked with `--config`/`--out`,
#: flags its real Hydra CLI does not have, and "checked against the documentation" is not
#: "executed".
#:
#: So this reads what it recognises, reports it, and **omits what it does not find** - which
#: is the required behaviour for an unreadable metric anyway (a fabricated 0.0 turns "the tool
#: broke" into "the design is weak"). An unrecognised sidecar is logged WITH ITS KEYS, so one
#: real run resolves this from the log rather than from another guess.
#:
#: Declaring the metrics without gating them is deliberate and has a precedent in this file's
#: own spec: an acceptance `metric_in_range` requires an integrity `metrics_reported` partner,
#: so a gate on a key name that turns out to be wrong would fail every real run as an
#: INTEGRITY failure - a wrong guess would not merely be useless, it would refuse the chain
#: and demote the pattern. The gates land when the names are confirmed.
#: The sidecar key each declared metric is read from. **Observed, not inferred** since job
#: 23670171 - the first real `*_model_*.json` this project has read. Two of the four original
#: guesses were right and two were wrong, which is about the hit rate a guess deserves:
#:
#:   helix_fraction  metrics.helix_fraction            guessed right
#:   sheet_fraction  metrics.sheet_fraction            guessed right
#:   ca_deviation    max_ca_deviation            guessed WRONG - it is a max, not a mean, and
#:                                               the name says so
#:   ligand_clashes  n_clashing.ligand_clashes   guessed the name right and the SPELLING
#:                                               wrong - see below
#:
#: **The dot is part of the key, not a path.** `metrics` holds a flat dict whose key is the
#: literal string `"n_clashing.ligand_clashes"`; there is no `n_clashing` object to descend
#: into, and `raw["metrics"]["n_clashing"]` is absent. This was misread once in the other
#: direction - a diagnostic that printed nested keys joined by dots renders both shapes
#: identically, so it could not answer the question it was being asked. Job 23670891 settled
#: it by listing `metrics`' own keys.
#:
#: The real names are listed first so the observed spelling wins; the guesses stay behind them
#: because another rfd3 build may differ and a candidate that is never present costs nothing.
#: `max_ca_deviation` being a maximum matters for anything that later gates on it: it is the
#: worst atom in the design, not the typical one.
SIDECAR_KEYS: dict[str, tuple[str, ...]] = {
    "ca_deviation": ("max_ca_deviation", "ca_deviation", "ca_rmsd", "rmsd_ca",
                     "backbone_rmsd"),
    "ligand_clashes": ("n_clashing.ligand_clashes", "ligand_clashes", "num_ligand_clashes",
                       "clashes", "n_clashes"),
    "helix_fraction": ("helix_fraction", "frac_helix", "ss_helix"),
    "sheet_fraction": ("sheet_fraction", "frac_sheet", "ss_sheet"),
}


def _sidecar_metrics(cif: Path) -> dict[str, float]:
    """Numbers rfd3 wrote about this design, from the `*_model_*.json` beside it.

    Flat keys and one level of nesting are both searched. The shape has now been SEEN - jobs
    23670171 and 23670891 both wrote a top-level `metrics` object holding flat keys, some of
    whose names contain a dot - so the nesting that matters is exactly one level deep and the
    dotted names are looked up whole. The top-level branch stays for a file that does not
    group at all.
    """
    import json as _json

    meta = cif.with_name(cif.name[: -len(".cif.gz")] + ".json")
    try:
        raw = _json.loads(meta.read_text())
    except (OSError, ValueError) as unreadable:
        log.warning("rfd3_design: sidecar %s unreadable (%s); reporting no sidecar metrics",
                    meta.name, unreadable)
        return {}
    if not isinstance(raw, dict):
        return {}

    # ONE level, which is what the real file needs. A second level was added here briefly on
    # the belief that `n_clashing` was a nested object; it is not - the key is the literal
    # string `"n_clashing.ligand_clashes"` and the dot is part of the name (see SIDECAR_KEYS).
    # Taken out again rather than left in as insurance, because an unexercised branch written
    # against a shape nobody has seen is the same guesswork that put the wrong key names in
    # this file to begin with.
    flat: dict[str, Any] = dict(raw)
    for value in raw.values():
        if isinstance(value, dict):
            flat.update(value)

    found: dict[str, float] = {}
    for name, candidates in SIDECAR_KEYS.items():
        for key in candidates:
            if isinstance(flat.get(key), (int, float)) and not isinstance(flat[key], bool):
                found[name] = float(flat[key])
                break
    unknown = sorted(set(flat) - {k for keys in SIDECAR_KEYS.values() for k in keys})
    log.info("rfd3_design: sidecar %s gave %s; keys not recognised: %s",
             meta.name, sorted(found), unknown)
    return found


#: `DesignInputSpecification` keys rfd3 HONOURS, as confirmed from a real run and from this
#: project's own committed input. Enumerated here and not only in `toolkits/rfd3/SKILL.md`,
#: because a reader is not the layer that needs telling: the wrapper is.
#: **`select_partially_buried` and `extra` are in the list and are not in the same state as the
#: rest** (backlog 123, 125). The other keys here are confirmed honoured from a run; these two
#: are confirmed only to be IN `DesignInputSpecification`'s field set, which `extra="forbid"`
#: makes a necessary condition and not a sufficient one. They are listed because this tuple is
#: what the refusal below prints as "Supported keys", and omitting a key the steered renderer now
#: emits would make that message point a reader at the wrong thing. Whether the third burial
#: selection survives `build()` is backlog 125 and needs the container.
SUPPORTED_SPEC_KEYS = ("input", "contig", "unindex", "length", "ligand",
                       "select_fixed_atoms", "select_buried", "select_partially_buried",
                       "select_exposed", "partial_t", "inference_sampler", "extra")

#: Keys rfd3 ACCEPTS AND DISCARDS, mapped to why that is worse than rejecting them. A key here
#: is refused by the wrapper, which is the only layer that can: rfd3 is a fixed binary inside
#: `foundry.sif` and the toolkit `entry` is a wrapper around it.
DISCARDED_SPEC_KEYS = {
    "select_hotspots":
        "measured on job 24155612 inside the Foundry container: a LIGAND "
        "`select_hotspots` resolves the residue code and annotates every requested atom "
        "`is_atom_level_hotspot` on `atom_array_input`, and then "
        "`DesignInputSpecification.build()` drops the annotation entirely -- it is not among "
        "the built array's categories -- so `constants.py` supplies the zero default and "
        "`feats.is_atom_level_hotspot` reaches the network as ALL ZEROS. With "
        "`infer_ori_strategy: 'hotspots'` the run asserts at build time; with any other "
        "strategy it RUNS TO COMPLETION, writes its outputs and exits 0, conditioned on no "
        "hotspots at all, and nothing in the run says so. Use `select_buried`/`select_exposed` "
        "for atom-level conditioning: they are honoured, and "
        "`campaigns/data/alr/ALR_binder_design.json` uses them",
}


def refuse_discarded_spec_keys(spec: Any, spec_path: str) -> None:
    """Refuse a staged input carrying a key rfd3 accepts and then throws away.

    **Refuse, not warn, and that is the one judgement in this change.** A warning on a key the
    model silently ignores produces exactly the run that was measured: a design conditioned on
    nothing, reported as a success, indistinguishable downstream from a conditioned one. Any
    campaign comparing a steered arm against an unsteered one is then comparing two unsteered
    arms and cannot tell.

    **Only the LIGAND form is refused.** Only atom-level hotspots are dropped by `build()`; a
    protein `select_hotspots`, keyed by a chain rather than by the ligand residue code, reaches
    the model and must keep working. The discriminator is the spec's own `ligand` field -- the
    committed input declares `ligand: "A:R"` and keys `select_buried`/`select_exposed` by that
    same literal -- so this compares against what the entry declares rather than guessing at
    the shape of a residue code. (`A:R` is ALR's real value, deliberately not the bare `ALR`,
    so a heuristic on the string would have been wrong twice over.)
    """
    for name, entry in (spec.items() if isinstance(spec, dict) else ()):
        if not isinstance(entry, dict):
            continue
        ligand = entry.get("ligand")
        ligands = {ligand} if isinstance(ligand, str) else set(ligand or ())
        for key, why in DISCARDED_SPEC_KEYS.items():
            selection = entry.get(key)
            if not isinstance(selection, dict):
                continue
            if hit := sorted(set(selection) & ligands):
                raise RuntimeError(
                    f"rfd3_design: {spec_path} entry {name!r} sets {key!r} on the ligand "
                    f"{', '.join(repr(h) for h in hit)}, which rfd3 accepts and discards. "
                    f"{why}. Supported keys: {', '.join(SUPPORTED_SPEC_KEYS)}")


def _inputs_with_absolute_paths(spec_path: str, work: Path,
                                source_dir: Path | None = None) -> str:
    """The design spec's `input` structures may be relative to the spec file itself.

    rfd3 runs with the job directory as its CWD, so a relative `input` would not resolve
    there. Rather than make the checked-in spec carry one machine's absolute path, write a
    resolved copy into the task's workdir (already bound) and hand rfd3 that. A spec with
    no relative `input` is passed through untouched.

    It is also where the staged spec is checked for keys rfd3 discards, because this is the
    only place the file is parsed -- reading it a second time to keep this function's name
    tidy would be the worse trade.

    **`source_dir` is what a relative `input` is relative TO, and it is not always the spec's
    own folder.** `rfd3_design` hands over the committed campaign file, whose `input` is
    relative to `campaigns/data/alr/`, so the default -- the spec's parent -- is right.
    `rfd3_anchored_design` hands over a spec RENDERED into the task workdir from that same
    campaign file, and there the spec's parent is a scratch directory holding no structures at
    all: resolving against it would silently build an absolute path to a file that does not
    exist, and rfd3 would report the missing input rather than the moved base. The caller that
    moved the spec is the one that knows where it came from.
    """
    import json

    src = Path(spec_path)
    try:
        spec = json.loads(src.read_text())
    except (OSError, ValueError):
        return spec_path        # let rfd3's own prevalidation report it
    refuse_discarded_spec_keys(spec, spec_path)
    base = Path(source_dir).resolve() if source_dir else src.resolve().parent
    changed = False
    for entry in spec.values() if isinstance(spec, dict) else ():
        inp = entry.get("input") if isinstance(entry, dict) else None
        if isinstance(inp, str) and inp and not Path(inp).is_absolute():
            entry["input"] = str(base / inp)
            changed = True
    if not changed:
        return spec_path
    out = work / src.name
    out.write_text(json.dumps(spec, indent=4))
    return str(out)


def _binds(*host_paths: Any) -> list[str]:
    """`--bind` arguments for the host trees the container must see, de-duplicated.

    apptainer binds $HOME, /tmp and the CWD by default, and nothing else. Two separate
    trees have to reach the container and they are no longer siblings: `out_dir=` is under
    $WORK_DIR (NVMe), while `inputs=` points into the repo, which deliberately stayed on
    /work/hdd. The reference pipeline binds only $WORK_DIR because it moved its checkout
    there too (IMPRESS 3c7c67d, which fixed exactly this after its own SCRATCH->WORK_DIR
    migration: the container saw nothing and every input JSON raised FileNotFoundError).
    Binding one of ours would reproduce that bug for the other, so bind every tree given,
    skipping one already inside another.
    """
    binds: list[str] = []
    seen: set[str] = set()
    for host_path in host_paths:
        if not host_path:
            continue
        resolved = str(Path(host_path).resolve())
        if resolved in seen or any(
                resolved == s or resolved.startswith(s + "/") for s in seen):
            continue
        seen.add(resolved)
        binds += ["--bind", f"{resolved}:{resolved}"]
    return binds


def rfd3_command(params: dict[str, Any], *, image: Any, inputs: Any, out_dir: Any,
                 binds: list[str] | None = None) -> list[str]:
    """THE command `rfd3_design` runs. Pure: every path is an argument, nothing is read.

        apptainer exec --nv [--bind H:H ...] <image> rfd3 design key=value ...

    `apptainer` comes from PATH and `image` from `$FOUNDRY_SIF_PATH`; neither is in the
    spec. `rfd3 design` takes Hydra overrides, never `--flags` (see the module docstring).
    `inputs` is the staged copy of `params["input_spec_path"]` with its paths made absolute,
    which is how that parameter reaches the command.

    Deliberately NOT adding the reference's `--writable-tmpfs`: that gives the container a
    throwaway writable root, and the same pipeline records rfd3 exiting 0 having written
    its output into that overlay, leaving an empty out_dir - a silent failure. Add it only
    if a real run shows the container needs it.
    """
    overrides = [
        f"out_dir={out_dir}",
        f"inputs={inputs}",
        "skip_existing=False",
        # False, not the CLI's default True: upstream measured trajectories at
        # 11.85 MB of each 11.92 MB output dir - 99.4% - and flipped it (IMPRESS
        # 0800ad8), taking a campaign from ~30 GB to ~3.8 GB. Safe for us because
        # nothing here reads them: the candidates are discovered by globbing
        # `*.cif.gz`, and trajectory files ship no sidecar `.json` (see G2).
        "dump_trajectories=False",
        "prevalidate_inputs=True",
        f"diffusion_batch_size={params['num_designs']}",
        f"inference_sampler.num_timesteps={params['diffusion_steps']}",
    ]
    if params.get("seed") is not None:
        overrides.append(f"seed={params['seed']}")
    return ["apptainer", "exec", "--nv", *(binds or []), str(image),
            "rfd3", "design", *overrides]


async def rfd3_invoke(req: TaskRequest, params: dict[str, Any], *, spec_path: str,
                      image: str, walltime_s: float, workdir_tag: str = "rfd3",
                      source_dir: Path | None = None) -> dict[str, Any]:
    """THE rfd3 invocation, and the only one. Two tools call it; neither has a second copy.

    `rfd3_design` and `rfd3_anchored_design` differ in exactly one thing -- which input spec
    they hand the container -- and EI.31 is the standing lesson about why that has to stay
    literally true: the steered arm was once refused by a floor the control arm did not have,
    and an arm comparison is readable only when one thing differs. Two functions that agree
    today are not one thing.

    **`spec_path` is an argument and not `params["input_spec_path"]`**, which is the whole
    difference between the callers. `rfd3_design` passes the campaign's template; the anchored
    tool passes the spec `render_input_spec` rendered into this task's workdir, with Model A's
    anchor written into it. `params` still carries `input_spec_path` and is still what
    `rfd3_command` reads `num_designs`, `diffusion_steps` and `seed` from.

    `walltime_s` is an argument because it was this tail's only dependency on `self` -- the two
    specs declare different budgets -- and `workdir_tag` so that two tools in one chain do not
    write into each other's directory.

    **Both of the post-run outcomes are preserved exactly**, because a gate is written against
    each: an out_dir with structures and no sidecar **raises** (picking one would be a guess at
    which is a design), and an out_dir with nothing in it returns the quiet `count: 0` that the
    `output_present` gate exists to catch (`tests/empty_out_dir.bad.json`). The discovery rule
    itself lives in `candidate_models` / `backbone_metrics` ~~in `asteer_design_agents`~~
    **above, in this module, since 2026-12-22**: they were a copy of the eleven lines that
    used to be inline here, they went to the ASD adapter when it became the first caller, and
    C3 brought them back when that adapter left the package. One definition, on the side that
    owns the rule.
    """
    # The tree that has to reach the container is the one the STRUCTURES are in, which for a
    # rendered spec is not the spec's own folder. Getting this wrong is IMPRESS 3c7c67d's bug
    # exactly: the container sees nothing and every input JSON raises FileNotFoundError.
    source = Path(source_dir).resolve() if source_dir else Path(spec_path).resolve().parent

    work = workdir_for(req, workdir_tag)
    inputs = _inputs_with_absolute_paths(spec_path, work, source)
    cmd = rfd3_command(
        params, image=image, inputs=inputs, out_dir=work,
        binds=_binds(os.environ.get("WORK_DIR"), source, work))
    await run_cmd(cmd, env=_container_env(), timeout_s=float(walltime_s))

    try:
        picked = backbone_metrics(work)
    except NoCandidateModels:
        if any(work.glob("*.cif.gz")):
            raise           # structures with no sidecar: refused, never guessed at
        return {"result": None, "count": 0, "outputs": {}, "metrics": {"ss_fraction": 0.0}}

    return {
        "result": "backbone",
        "count": int(picked["metrics"]["num_models"]),
        "outputs": {"backbone": picked["backbone"]},
        "metrics": dict(picked["metrics"]),
        "work": work,
    }


class RFD3DesignAgent(TaskAgent):
    """De novo backbone generation. More `diffusion_steps` trades wall-clock for quality."""

    async def run(self, req: TaskRequest, params: dict[str, Any]) -> dict[str, Any]:
        foundry = os.environ.get("FOUNDRY_SIF_PATH")
        if not foundry:
            raise RuntimeError(
                "FOUNDRY_SIF_PATH is not set - see scripts/delta_env_setup.sh / "
                "the original IMPRESS pull_foundry.sh")
        if not params["input_spec_path"]:
            raise RuntimeError(
                "rfd3_design: input_spec_path is empty - set it to a real "
                "DesignInputSpecification JSON (see campaigns/data/alr/ALR_binder_design.json)")

        out = await rfd3_invoke(
            req, params, spec_path=params["input_spec_path"], image=foundry,
            walltime_s=float(self.spec.resources.walltime_s))
        out.pop("work", None)
        return out


# ---------------------------------------------------------------------------
# what the pass produced: RFD3's own backbone quality
#
# **These three came BACK here on 2026-12-22 (C3, asteer row 234), and the move is what showed
# they had been in the wrong place.** The docstring of `rfd3_invoke` below has said all along
# that they "were a copy of the eleven lines that used to be inline here" -- deduplicated into
# the ASD adapter when it was written, because that adapter was the first caller. `rfd3_invoke`
# then became the second caller and imported them back across, function-locally, with the
# comment `module-scope would be circular`. That circularity was the signal.
#
# When the ASD adapter left this package, the import went with it and this module would have
# raised on its own `rfd3_invoke`. The question the move forced -- which repo owns the rule for
# naming a design in an rfd3 output directory -- answers itself: it is rfd3's. There is still
# ONE definition; it is on the other side now, and `asteer.app.tools.design` imports it from
# `impress_a.tools.api` like any other out-of-tree caller.
# ---------------------------------------------------------------------------


class NoCandidateModels(RuntimeError):
    """A directory with structures in it and no design we can name."""


def candidate_models(work: Path) -> list[Path]:
    """The `.cif.gz` files in `work` that carry a sidecar `*_model_*.json`, sorted.

    **The discovery rule `rfd3_design` itself uses, and the reason it cannot be loosened is a
    measurement.** RFD3 writes its *trajectories* as `.cif.gz` too
    (`*_denoised_model_*`, `*_noisy_model_*`), and `denoised` sorts BEFORE a design's own name —
    so `sorted(work.glob("*.cif.gz"))[0]` picked a multi-frame trajectory and handed it
    downstream as the backbone. Upstream measured that on job 22536706: a 5.7 MB `backbone_0.pdb`
    built from a 1.7 MB trajectory sitting beside the real 19 KB design, with `ss_fraction`
    computed on the stack. The sidecar is the discriminator: rfd3 writes one for every design and
    none for a trajectory.

    **This used to be a copy, and the import now runs the other way.** Until E3 the same eleven
    lines sat inline in `RFD3DesignAgent.run`, and this function cited them by line number — a
    citation that had gone stale by about sixty lines, which is the argument against the form.
    `rfd3_agents.rfd3_invoke` now calls `backbone_metrics`, so there is one definition and two
    callers; `_sidecar_metrics` is still imported *from* `rfd3_agents`, function-locally in
    `backbone_metrics`, because that direction would otherwise be a module-scope cycle.

    A directory holding `.cif.gz` and no sidecar at all is **refused**, not guessed at — picking
    one would be a guess at which of them is a design.
    """
    models = []
    for meta in sorted(work.glob("*_model_*.json")):
        cif = meta.with_name(meta.name[: -len(".json")] + ".cif.gz")
        if cif.exists():
            models.append(cif)
    if models:
        return models
    stray = sorted(work.glob("*.cif.gz"))
    if stray:
        raise NoCandidateModels(
            f"{len(stray)} .cif.gz in {work} and none carries a sidecar *_model_*.json "
            f"(first: {stray[0].name}). rfd3 writes that JSON for every design and none for a "
            "trajectory, so this is not an out_dir a candidate can be picked from -- check "
            "dump_prediction_metadata_json."
        )
    raise NoCandidateModels(f"no structures at all in {work}")


def backbone_metrics(work: Path, *, out_pdb: str = "backbone_0.pdb") -> dict[str, Any]:
    """The chosen design and the six quality metrics `rfd3_design` reports, from one out_dir.

    **This is the half of item 43 that reuses rather than guesses.** Item 43's own plan said
    *"which metrics are actually readable from a steered run is a measurement, not a guess"* —
    and upstream has already paid for that measurement twice over:

    * `secondary_structure_fraction` computes `ss_fraction` **from the written PDB**, not from
      anything rfd3 reports, so a steered pass computes it the same way with no new science.
    * `SIDECAR_KEYS` (`rfd3_agents.py:71`–`:94`) is an **observed** alias table, settled by jobs
      23670171 and 23670891. Two of its four original guesses were wrong: `ca_deviation` is
      `max_ca_deviation` — a *maximum*, the worst atom in the design rather than the typical one,
      which matters to anything that later gates on it — and `ligand_clashes` is the literal
      dotted key `n_clashing.ligand_clashes`, with no `n_clashing` object to descend into.
      Re-deriving either from the names would have been the third wrong guess.

    Every heavy import is inside this function (CON-4): Biopython for the Ramachandran pass and
    `gemmi` for the conversion, neither of which `Registry.load()` may require.

    **`num_models` is the count of sidecar-carrying models**, which for a steered pass is the
    final population — the same quantity the twin reports as `len(run.particles)`.
    """
    from ._pdbtools import (  # noqa: PLC0415
        cif_gz_to_pdb,
        secondary_structure_fraction,
    )

    models = candidate_models(work)
    best = work / out_pdb
    cif_gz_to_pdb(models[0], best)
    metrics: dict[str, float] = {
        "ss_fraction": float(secondary_structure_fraction(best)),
        "num_models": float(len(models)),
    }
    metrics.update(_sidecar_metrics(models[0]))
    return {"backbone": best, "metrics": metrics}

