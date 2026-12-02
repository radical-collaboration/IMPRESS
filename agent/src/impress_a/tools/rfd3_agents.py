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


def _inputs_with_absolute_paths(spec_path: str, work: Path) -> str:
    """The design spec's `input` structures may be relative to the spec file itself.

    rfd3 runs with the job directory as its CWD, so a relative `input` would not resolve
    there. Rather than make the checked-in spec carry one machine's absolute path, write a
    resolved copy into the task's workdir (already bound) and hand rfd3 that. A spec with
    no relative `input` is passed through untouched.

    It is also where the staged spec is checked for keys rfd3 discards, because this is the
    only place the file is parsed -- reading it a second time to keep this function's name
    tidy would be the worse trade.
    """
    import json

    src = Path(spec_path)
    try:
        spec = json.loads(src.read_text())
    except (OSError, ValueError):
        return spec_path        # let rfd3's own prevalidation report it
    refuse_discarded_spec_keys(spec, spec_path)
    base = src.resolve().parent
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

        work = workdir_for(req, "rfd3")
        inputs = _inputs_with_absolute_paths(params["input_spec_path"], work)
        cmd = rfd3_command(
            params, image=foundry, inputs=inputs, out_dir=work,
            binds=_binds(os.environ.get("WORK_DIR"),
                         Path(params["input_spec_path"]).resolve().parent, work))
        await run_cmd(cmd, env=_container_env(),
                      timeout_s=float(self.spec.resources.walltime_s))

        # A candidate is a model that carries a sidecar metadata JSON - NOT whatever a bare
        # `*.cif.gz` glob turns up first. RFD3 writes its trajectories as `.cif.gz` too
        # (`*_denoised_model_*`, `*_noisy_model_*`), and `denoised` sorts BEFORE the design's
        # own name, so `sorted(work.glob("*.cif.gz"))[0]` converted a multi-frame trajectory
        # and handed it downstream as the backbone. Measured on job 22536706: a 5.7 MB
        # backbone_0.pdb built from a 1.7 MB trajectory sitting beside the real 19 KB design,
        # with ss_fraction computed on the stack. `dump_trajectories=False` above happens to
        # hide it by not writing those files, which is exactly why selection must not depend
        # on that flag. Same discovery rule as the reference IMPRESS pipeline; see backlog G2.
        cif_models = []
        for meta in sorted(work.glob("*_model_*.json")):
            cif = meta.with_name(meta.name[:-len(".json")] + ".cif.gz")
            if cif.exists():
                cif_models.append(cif)

        if not cif_models:
            stray = sorted(work.glob("*.cif.gz"))
            if stray:
                # Structures with no metadata beside them. Picking one would be a guess at
                # which of them is a design, and this project's whole thesis is that a
                # confident guess is worse than a loud failure.
                raise RuntimeError(
                    f"rfd3_design: {len(stray)} .cif.gz in {work} but none carries a sidecar "
                    f"*_model_*.json (first: {stray[0].name}). rfd3 writes that JSON for every "
                    "design and none for a trajectory, so this is not an out_dir we can pick a "
                    "candidate from - check dump_prediction_metadata_json.")
            return {"result": None, "count": 0, "outputs": {},
                    "metrics": {"ss_fraction": 0.0}}

        from ._pdbtools import cif_gz_to_pdb, secondary_structure_fraction

        best_pdb = work / "backbone_0.pdb"
        cif_gz_to_pdb(cif_models[0], best_pdb)
        ss_fraction = secondary_structure_fraction(best_pdb)

        metrics = {"ss_fraction": ss_fraction, "num_models": len(cif_models)}
        # The sidecar is what selected this candidate, and until now nothing read what was
        # inside it - backlog G2's remaining half. rfd3 writes its own per-design numbers
        # there, so a campaign that only measures secondary structure is ignoring the one
        # file the tool wrote about its own output.
        metrics.update(_sidecar_metrics(cif_models[0]))
        return {
            "result": "backbone",
            "count": len(cif_models),
            "outputs": {"backbone": best_pdb},
            "metrics": metrics,
        }
