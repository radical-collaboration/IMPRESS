"""The two physics-label adapters. **Both now run** -- `md_label` since K6, `abfe_label` since S4.

`toolkits/asteer_labels/` declares both tools completely — ports, parameters, metrics, QC gates,
cost models — and `ToolSpec.entry` points here.

**K6 (2026-11-24) gave `md_label` a body.** `impress_a.md` is the protocol: tleap builds an apo
and a holo leg, OpenMM equilibrates and runs a seeded replicate ensemble, the three labels and
the convergence telemetry come out of the frames with a σ from the replicate spread, and MM/GBSA
takes free-energy samples from the same frames. `MDLabelAgent.run` composes those four steps
through `impress_a.md.protocol.measure` and reports what it measured. **It needs tleap**, which
is not pip-installable — `delta_env_setup.sh` reports where it resolved from, and the agent
refuses by name when it is absent rather than part-way through a build.

**`abfe_label` RUNS as of S4, and the history of its refusal is worth keeping because each step
of it was measured.** It used to say it needed *"an ATM/alchemical engine, a GPU, and an
equilibrated holo frame from `md_label`"*; that was restated on 2026-12-14 when two thirds of it
had stopped being true (asteer rows 132, 205; episode `2026-12-14-abfe-first-leg`), leaving only
the sampling and the estimator -- which is what S4 built. Measured against the live VE and the
runs on disk:

* **the engine is here** -- OpenMM **8.6.1**, whose `ATMForce` is native (since 8.1), so nothing
  had to be installed and nothing external is wrapped;
* **the holo frame is here, 114 times over** -- every leg carries `system.prmtop`,
  `system.inpcrd`, `equilibrated.pdb` and `equilibrated.xml`;
* **but that frame's box is too small for ATM**, which nothing had recorded: 6.19 nm of edge
  against a solute extent of 4.26 nm, where moving a ligand into bulk solvent inside the same
  periodic box wants 6.5-8.5 nm. So the frame is **necessary and not sufficient**, and
  `impress_a.abfe` re-solvates rather than inherits.

So `ABFELabelAgent.run` resolves its inputs, sizes the box, builds the ATM system, **samples
every lambda window as an executable task and estimates over them with MBAR** -- the two things
the 2026-12-14 refusal named. The shapes it was never allowed to take are still both worse, and
the second is now enforced by code rather than by a refusal:

* **Not declaring the tool until the body exists** would leave the chain's types, metric names
  and gates unsettled through three more episodes — the thing EI.21 was written to stop. A
  `ToolSpec` is checkable without its adapter: the registry loads it, gate 1 types the chain, gate
  2 demands its QC gates, gate 5 reads its cost model. All of that is worth having now.
* **Returning plausible numbers** would be the most expensive silent failure available here. A
  label's output *supersedes a prediction* and is never recomputed, so an invented `dg_abfe` does
  not merely report a wrong number once — it writes itself into the design tree as the measured
  truth, trains Model C against itself, and leaves no `__superseded` trail saying where the real
  measurement should have been. `toolkits/mock/` is where a stand-in belongs, under
  `toolkit: mock`, where gate 6 refuses it from a campaign declaring `tool_delivery: real`.
  **What enforces this now the tool runs**: `abfe.estimate` OMITS `dg_abfe` when there is none
  rather than defaulting it, and `_abfe_payload` passes the omission through, so a leg that
  measured nothing fails `metrics_reported` instead of reporting a 0 kcal/mol binder.

**The refusal happens at parameterize time, which is the only layer that can catch the root
input.** `md_label` is a root — the complex arrives as the `design_dir` *parameter* — and nothing
upstream checks that it arrived: `compose/validate.py:79`–`:81` is a literal `pass` for an
unsatisfied required input on a node with no dependencies, with the comment "roots may be
satisfied from campaign inputs". So a campaign that forgets `design_dir` composes cleanly, runs,
and measures whatever the default empty string points at. Checking it here is item 36's root-input
decision, and it is checked *before* the missing-implementation refusal so the error a caller gets
names the thing they can fix.

**Where this came from (episode H7/H8 of the re-homing, 2026-11-21).** It was
`asteer.impress.labels`, in the integration repo, and the two `entry:` strings in
`toolkits/asteer_labels/` named it there. Nothing in `asteer` imports it and nothing here did
either; it was only ever hosted across the seam. Unlike `asteer_design_agents.py` it needs no
`asteer` import at all -- these two adapters are stdlib plus `TaskAgent` -- so the move leaves
impress-a's dependency surface exactly as it was.

**impress-a has no other label tool**, which is why this is a module of its own rather than a
merge: there was no existing analogue to merge into, and `md_label`/`abfe_label` are the first
of their kind here.
"""
from __future__ import annotations

import os
from typing import Any

from .agent import TaskAgent, TaskRequest

__all__ = [
    "ABFELabelAgent",
    "LabelAdapterNotImplemented",
    "MDLabelAgent",
    "MissingRootInput",
]


class MissingRootInput(ValueError):
    """A root tool was given no path to the thing it is supposed to measure."""


class LabelAdapterNotImplemented(NotImplementedError):
    """The spec is complete and the protocol body is not. Named, not generic.

    A bare `NotImplementedError` from inside a task body reads like a bug. This says which
    episode owns the work and what the tool would need, so the message is a pointer rather
    than a dead end.
    """


def _require_design_dir(spec_id: str, params: dict[str, Any]) -> str:
    """The root-input check no gate performs. Raises rather than measuring nothing."""
    design_dir = str(params.get("design_dir") or "").strip()
    if not design_dir:
        raise MissingRootInput(
            f"{spec_id}: no `design_dir`. This tool is a root, so the complex arrives as a path "
            "parameter and NOTHING UPSTREAM CHECKS IT -- compose/validate.py:79-:81 is a literal "
            "`pass` for an unsatisfied root input ('roots may be satisfied from campaign "
            "inputs'). A campaign that omits it composes cleanly and would measure whatever the "
            "empty default points at, at several GPU-hours a design. Set it in the campaign's "
            "`params`, or have the dispatcher carry it per launch."
        )
    return design_dir


def _require_structure(spec_id: str, req: Any, params: dict[str, Any]) -> str:
    """`abfe_label`'s root-input check, which decision L1 made necessary.

    The spec declares `structure: {type: Complex}` and that port is real: it is what types
    `[md_label, abfe_label]` when the two are composed as one graph (item 36's gate-1
    argument). **But L1 split them into two campaigns**, so at runtime this tool is a root in
    its own graph — and `compose/validate.py:79`-`:81` waves an unsatisfied required input
    through for a node with no dependencies. Measured on 2026-11-19: `mock_abfe_label` alone
    passes gate 1 *and every other gate* with `structure` unwired.

    So it accepts either route and refuses when it has neither: the wired port when composed,
    `structure_path` when it is a campaign of its own. Eighteen declared GPU-hours is too much
    to spend on a default empty string.
    """
    wired = dict(getattr(req, "inputs", None) or {}).get("structure")
    path = str(params.get("structure_path") or "").strip()
    if wired or path:
        return str(wired or path)
    raise MissingRootInput(
        f"{spec_id}: no structure. The `structure` port is unwired and `structure_path` is "
        "empty, and NOTHING UPSTREAM CHECKS EITHER -- compose/validate.py:79-:81 waves an "
        "unsatisfied required input through for a node with no dependencies, so a campaign "
        "that forgets it composes cleanly and would measure whatever an empty path points at, "
        "at 18 declared GPU-hours a ligand. Wire it from md_label when the two are one graph, "
        "or set `structure_path` when this runs as its own campaign (decision L1)."
    )


def _require_md_params(spec_id: str, params: dict[str, Any]) -> str:
    """K1's parameter artifact, passed explicitly. **Never defaulted.**

    `ligand_params_path` beside it is a *Rosetta* `.params` — atom types and charges for
    Rosetta's scoring function, from which nothing transfers to an MD force field. This is the
    directory holding `ligand_parameters.json`, `ligand.mol2` and `ligand.frcmod`, and it is
    what says the ligand is GAFF2/AM1-BCC rather than CGenFF. A default here would let a run
    inherit a force field by accident, and a force field is part of what a measured number
    means — which is the whole content of K1's determination.
    """
    path = str(params.get("md_params_dir") or "").strip()
    if not path:
        raise MissingRootInput(
            f"{spec_id}: no md_params_dir. The MD protocol needs K1's parameter artifact — the "
            "directory with ligand_parameters.json, ligand.mol2 and ligand.frcmod — and it is "
            "not defaulted, because that artifact is what records the force field and a force "
            "field is part of what a measured number means. The committed one for ALR is "
            "IMPRESS/agent/campaigns/data/alr/md. `ligand_params_path` is NOT it: that is a "
            "Rosetta .params file and nothing transfers from it"
        )
    if not os.path.isdir(path):
        raise MissingRootInput(f"{spec_id}: md_params_dir {path} is not a directory")
    return path


def _require_tleap(spec_id: str, params: dict[str, Any]) -> str:
    """tleap, by where it resolved from. The one dependency `pip install` cannot supply.

    Checked here rather than inside the build because tleap's own answer to a problem is
    `Fatal Error` followed by exiting 0, and a task that has already spent minutes solvating
    is an expensive place to discover a missing binary.
    """
    import shutil  # noqa: PLC0415

    amberhome = str(params.get("amberhome") or os.environ.get("AMBERHOME", ""))
    if amberhome and os.path.exists(os.path.join(amberhome, "bin", "tleap")):
        return os.path.join(amberhome, "bin", "tleap")
    found = shutil.which("tleap")
    if found:
        return found
    raise LabelAdapterNotImplemented(
        f"{spec_id}: tleap is not on PATH and AMBERHOME does not hold it. The MD protocol "
        "builds both legs with AmberTools and there is deliberately no second path — a system "
        "assembled two ways is a ligand whose parameters exist in two formats. AmberTools is "
        "not installable from PyPI, so it comes from a cluster module, a conda-forge "
        "`ambertools` environment, or a user build; `delta_env_setup.sh` prints which of those "
        "resolved. The twin for a laptop run with no AmberTools is `mock_md_label`"
    )


#: Fixed allowance for everything that is not integration: tleap, parameterisation,
#: minimisation, equilibration, analysis and MM/GBSA.
#:
#: **Sized from job `25179321`'s `stage_seconds`**, the first run to record them: build 7.5 s,
#: equilibrate 34.9 s, analysis 9.8 s, mmgbsa 8.1 s -- about 60 s together. 900 s is a 15x
#: margin, and it is this loose on purpose: `antechamber`/`sqm` normally does not run at all
#: (K1's GAFF2 artifact is committed and `LigandParameters.load` reads it), so the one time
#: this allowance matters is the one time that cache misses and AM1-BCC runs for real.
MD_SETUP_ALLOWANCE_S = 900.0

#: Seconds of bound per nanosecond of total sampling.
#:
#: **Measured: 757.8 s of wall for 6.0 ns** (1 ns apo + 1 ns holo, 3 replicates) on an A100 at
#: the 4 fs HMR timestep, job `25179321` -- **126 s/ns**. 300 is ~2.4x that, and the margin is
#: chosen against a measured worst case rather than a guess: two labels sharing one GPU read
#: **654.5 s against 543-604 s** run serially ([192](BACKLOG.md)), i.e. ~1.2x, so 2.4x covers
#: contention twice over.
#:
#: **This bound exists to catch a HANG, not to enforce a rate.** Before 2026-12-11 the
#: measurement ran in-process with no bound at all, and `tleap`/`antechamber` still have none
#: of their own -- so an `sqm` that never returns used to hold an adapter thread until the
#: allocation ended. See `MDLabelAgent.run`.
#:
#: **On the CPU platform this is deliberately too tight for a production leg**, and that is
#: correct rather than overlooked: the measured CPU rate is ~11 ns/day (~7855 s/ns), so a 1 ns
#: CPU label would need hours and is not something to run unnoticed. The 20 ps CPU smoke
#: (0.12 ns total) gets 936 s against a measured ~150 s. Pass `md_timeout_s` to override.
MD_SECONDS_PER_NS = 300.0


def _md_timeout_s(params: dict[str, Any], *, apo_ns: float, holo_ns: float) -> float:
    """The command's wall bound: an explicit `md_timeout_s`, else derived from the sampling.

    Derived rather than fixed because the one thing that legitimately moves this tool's wall by
    an order of magnitude is how much sampling it was asked for, and that is a declared
    parameter. A constant would either strangle a 5 ns leg or be useless on a 1 ns one.
    """
    override = float(params.get("md_timeout_s") or 0.0)
    if override > 0:
        return override
    replicates = int(params.get("md_replicates") or 0)
    if replicates <= 0:
        from ..md.ensemble import DEFAULT_REPLICATES  # noqa: PLC0415

        replicates = int(DEFAULT_REPLICATES)
    total_ns = max(0.0, (apo_ns + holo_ns)) * replicates
    return MD_SETUP_ALLOWANCE_S + MD_SECONDS_PER_NS * total_ns


def _refuse(spec_id: str, needs: str, owner: str) -> LabelAdapterNotImplemented:
    return LabelAdapterNotImplemented(
        f"{spec_id}: the ToolSpec is complete but the protocol body is not implemented. "
        f"It needs {needs}. The twin for laptop runs is `mock_{spec_id}` in toolkits/mock "
        f"(toolkit: mock, so tool_delivery: real refuses it). Implementation is {owner}. "
        "This refuses rather than returning numbers because a label's output supersedes a "
        "prediction and is never recomputed."
    )


class MDLabelAgent(TaskAgent):
    """Apo + holo MD → the three quantities Model B predicts, each with a measured σ.

    Produces `preorg_rmsd`, `rotamer_entropy` and `ligand_rmsf`, the convergence telemetry the
    integrity gate reads, `dg_mmgbsa` when `mmgbsa` is on, and two artifacts — a `Trajectory`
    and the equilibrated holo frame as a `Complex`, the second of which is what makes
    `[md_label, abfe_label]` pass gate 1 at all.

    **Three things it refuses by name, before any physics runs.** A missing `design_dir`, which
    nothing upstream checks; a missing `md_params_dir`, because K1's artifact is what records
    that this ligand is GAFF2 and not CGenFF and **a force field is part of what a measured
    number means**; and a missing tleap, which is the one dependency `pip` cannot supply, so it
    is worth a sentence rather than a stack trace from inside a build.

    **A sigma is reported for every metric that has one**, under `sigmas` rather than as a
    metric. `LabelRecord.sigma` is where the replicate spread is consumed, and
    `labels_workflow.POSTERIOR_ONLY` refuses `sigma_*` as a metric name on purpose: a sigma
    describes a distribution, not a molecule.
    """

    async def run(self, req: TaskRequest, params: dict[str, Any]) -> dict[str, Any]:
        """Build the command, let the engine place and bound it, read the artifact back.

        **THE MEASUREMENT RUNS IN A CHILD PROCESS AS OF 2026-12-11** (asteer rows 192, 195,
        199; episode `2026-12-11-md-label-route`). It used to call `protocol.measure`
        in-process, which made `md_label` the **only** tool in this package whose science ran
        on the engine's `local` adapter thread instead of as an executable task on `compute` --
        contrary to `make_node`'s own account of what a node is. What that cost, measured:

        * **no device.** No executable task means no Dragon `Policy` and no `gpu_affinity`;
          nothing sets `CUDA_VISIBLE_DEVICES` in the driver; and every OpenMM platform in
          `impress_a.md` is built with no `properties` dict. So every replicate took the
          driver's default GPU. Job `25179321`: GPU 0 busy 94.7 % / 96.0 % inside the two
          label windows against 11.6 % outside, GPU 2 at 0.0 % through a label-only window.
        * **no bound**, because `tleap` and `antechamber` are bare `subprocess.run` with no
          `timeout=`. They still are, *inside the child* -- but the child is bounded, so a
          hung `sqm` is killed instead of holding an adapter thread to the wall.
        * **no accounting**: `launcher.records` was empty on all 78 labels on disk.
        * **no isolation**: an OpenMM or `sqm` crash took the driver with it.

        `run_cmd` routes through `LAUNCHER` when there is one -- so under a campaign this is an
        engine task on `compute`, and outside one (a unit test, a login-node CPU smoke) it is a
        plain subprocess. Both paths work and neither is a special case.
        """
        import sys  # noqa: PLC0415

        from ._subprocess import run_cmd, workdir_for  # noqa: PLC0415

        design_dir = _require_design_dir(self.spec.id, params)
        params_dir = _require_md_params(self.spec.id, params)
        _require_tleap(self.spec.id, params)
        from ..md import protocol  # noqa: PLC0415

        work = workdir_for(req, "md_label")
        apo_ns = float(params.get("apo_ns", 15.0))
        holo_ns = float(params.get("holo_ns", 15.0))
        cmd = [
            sys.executable, "-m", "impress_a.md",
            "--design-dir", str(design_dir),
            "--params-dir", str(params_dir),
            "--out-dir", str(work),
            # Optional and NOT validated here: `protocol.measure` refuses a path that does not
            # exist, and `_require_design_dir` stays the one place a missing root is named.
            "--complex-path", str(params.get("complex_path") or ""),
            "--apo-ns", repr(apo_ns),
            "--holo-ns", repr(holo_ns),
            # **No `or 1` here.** The one default lives in `md.ensemble.DEFAULT_REPLICATES`
            # and the spec mirrors it; a fallback written a third time is a third default.
            "--md-replicates", str(int(params.get("md_replicates") or 0)),
            # `req.seed` and not a draw: the engine owns the seed, and two replicates are only
            # independent if the per-replica derivation gets a stable base to mix.
            "--seed", str(int(params.get("seed") or getattr(req, "seed", None) or 0)),
            # **`0`, not `1`/`500`.** Both defaults live in the md module --
            # `freeenergy.DEFAULT_MMGBSA_STRIDE` and `ensemble.FRAMES_PER_NS` -- and the spec
            # mirrors them with a test. A literal written here would be a second default,
            # which is the mistake `md_replicates` above already carries a note about.
            "--mmgbsa-stride", str(int(params.get("mmgbsa_stride") or 0)),
            "--frames-per-ns", str(int(params.get("frames_per_ns") or 0)),
            "--amberhome", str(params.get("amberhome") or ""),
        ]
        if not bool(params.get("mmgbsa", True)):
            cmd.append("--no-mmgbsa")
        # Three-valued: silence must not become `--no-hmr`. `None` leaves the flag off
        # entirely, so `md.system.DEFAULT_HMR` stays the one default.
        if params.get("hmr") is not None:
            cmd.append("--hmr" if bool(params.get("hmr")) else "--no-hmr")
        if str(params.get("platform") or ""):
            cmd += ["--platform", str(params["platform"])]

        await run_cmd(cmd, cwd=str(work),
                      timeout_s=_md_timeout_s(params, apo_ns=apo_ns, holo_ns=holo_ns))
        # The child already wrote the artifact; `load` refuses an absent, unreadable or skewed
        # one BY NAME rather than letting a `KeyError` surface three frames away.
        return protocol.as_task_result(protocol.Measured.load(str(work)))


#: Fixed allowance for everything in an ATM leg that is not window sampling: resolving the
#: inputs, measuring and checking the box, building the system, and the MBAR solve at the end.
#:
#: **Sized from the ABFE first leg** (job `25290622`), where the build -- box measurement,
#: ligand location, ATMForce assembly -- was the whole run and completed inside a minute. 600 s
#: is a wide margin on that, and the estimator is seconds on a few thousand samples.
ABFE_SETUP_ALLOWANCE_S = 600.0

#: Seconds of bound per nanosecond of TOTAL sampling, across every window.
#:
#: **The same 300 s/ns `md_label` uses, and for the same measured reason**: 126 s/ns on an A100
#: at the 4 fs HMR timestep (job `25179321`), with the margin covering two jobs sharing a card
#: (~1.2x, row 192). ATM is a larger system than the apo leg and cross-evaluates every sample
#: at every window, so this is if anything tight rather than generous -- which is the direction
#: a bound should err when the alternative is a leg killed mid-estimate.
ABFE_SECONDS_PER_NS = 300.0


def _abfe_timeout_s(params: dict[str, Any]) -> float:
    """The wall bound, DERIVED from what was asked for rather than a constant.

    A fixed timeout is the thing that makes a 64-window production leg look like a hang; the
    point of rows 199/200 is that the bound and the work are the same decision.
    """
    windows = int(params.get("n_lambda_windows") or 22)
    ns_each = float(params.get("ns_per_window") or 2.0)
    return ABFE_SETUP_ALLOWANCE_S + ABFE_SECONDS_PER_NS * max(0.0, windows * ns_each)


def _abfe_payload(work: str) -> dict[str, Any]:
    """Read the child's `abfe_label.json` back, refusing an absent or skewed one by name.

    The artifact IS the return channel -- the same contract `Measured.load` carries for
    `md_label` -- so there is no second serialisation format to keep in step with this one.
    """
    import json  # noqa: PLC0415

    from ..abfe.__main__ import LABEL_FILENAME  # noqa: PLC0415

    path = os.path.join(work, LABEL_FILENAME)
    if not os.path.exists(path):
        raise LabelAdapterNotImplemented(
            f"abfe_label: the child exited without writing {LABEL_FILENAME} at {path}. Its "
            "stderr is the thing to read and `run_cmd` keeps it; a leg that refused names "
            "what it refused on"
        )
    with open(path) as fh:
        payload = json.load(fh)
    metrics = dict(payload.get("metrics") or {})
    return {
        "result": "abfe_label",
        "count": 1,
        "outputs": {},
        "metrics": metrics,
        # What produced them -- the window count, the device, the platform, the pymbar
        # version -- for the same reason `md_label` records its device and sampling: a corpus
        # outlives the checkout that produced it.
        #
        # No `model_versions`: that key is the SURROGATE attribution backlog 211 carries, and
        # a label supersedes a prediction rather than making one. An empty dict here would
        # claim this tool asked a model and got nothing.
        "provenance": payload.get("provenance") or {},
    }


class ABFELabelAgent(TaskAgent):
    """ATM alchemical transfer → the measured ΔG that supersedes Model C's prediction.

    Would produce `dg_abfe`, `dg_sem`, `n_lambda` and the overlap diagnostics. Note that the
    metric is `dg_abfe` and the *property* the bridge ingests is `dg_corrected`: the property
    name is what supersession matches on, and a mismatch is accepted silently (item 36).
    """

    async def run(self, req: TaskRequest, params: dict[str, Any]) -> dict[str, Any]:
        """Sample the windows as an executable task, then estimate over them.

        **THE REFUSAL IS GONE BECAUSE THE THING IT NAMED EXISTS** (S4). It said this tool
        needed *"sampling across its lambda windows and a free-energy estimator over them"*;
        `impress_a.abfe.sample` and `impress_a.abfe.estimate` are those two things, and the
        CLI that runs them is `python -m impress_a.abfe`.
        """
        # A root under L1, whatever the port says. See `_require_structure`.
        structure = _require_structure(self.spec.id, req, params)

        import sys  # noqa: PLC0415

        from ._subprocess import run_cmd, workdir_for  # noqa: PLC0415

        # **THE WINDOWS GO OUT AS AN EXECUTABLE TASK, NEVER IN PROCESS** (asteer rows 199,
        # 200). `make_node` places every `run_cmd` command on the `compute` route with its GPU
        # and thread share, while a function task owns a `local` pool thread for its whole
        # lifetime -- and that pool is four threads for the entire campaign (row 198). An ATM
        # leg is the most expensive thing this project runs, and starting it the way
        # `md_label` started is the one mistake already paid for in full: no device, no wall
        # bound, `launcher.records` empty on all 78 labels on disk, and no crash isolation.
        work = workdir_for(req, self.spec.id)
        n_windows = int(params.get("n_lambda_windows") or 0)
        ns_per_window = float(params.get("ns_per_window") or 0.0)
        cmd = [
            sys.executable, "-m", "impress_a.abfe",
            "--structure", str(structure),
            "--out-dir", str(work),
            "--md-params-dir", str(params.get("md_params_dir") or ""),
            "--ligand-params-path", str(params.get("ligand_params_path") or ""),
            "--seed", str(int(params.get("seed") or getattr(req, "seed", None) or 0)),
        ]
        # **Passed only when the caller set one.** The spec carries the defaults (22 windows,
        # 2.0 ns) and so does the CLI; writing either here a third time is the second-default
        # mistake `md_replicates` already carries a note about.
        if n_windows:
            cmd += ["--n-lambda-windows", str(n_windows)]
        if ns_per_window:
            cmd += ["--ns-per-window", repr(ns_per_window)]

        await run_cmd(cmd, cwd=str(work),
                      timeout_s=_abfe_timeout_s(params))
        # The child already wrote the artifact; this refuses an absent or skewed one BY NAME
        # rather than letting a `KeyError` surface three frames away.
        return _abfe_payload(str(work))
