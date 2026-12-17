"""`python -m impress_a.abfe` — run one ATM leg's lambda windows as its own process.

**WHY THIS EXISTS, AND IT FOLLOWS A SHAPE RATHER THAN INVENTING ONE** (asteer rows 199, 200,
203; episode `2026-12-11-md-label-route`). `exec/dispatch.make_node` splits a node in two: the
**adapter** is a function task on the `local` route, and *"every command the adapter starts
through `run_cmd` is a separate executable task on the `compute` route, placed by `placement`.
So the backend schedules the binaries, with their GPU and thread share, rather than a Python
callable that hides them."*

`md_label` was the one tool that did not, and it cost four measured things: **no device** (no
Dragon policy, so every replicate took the driver's default — GPU 0 busy 94.7 % while GPU 2 sat
at its 5 MiB idle baseline), **no wall bound**, **`launcher.records` empty on all 78 labels on
disk**, and **no crash isolation**. An ATM leg is the most expensive thing this project runs:
starting it the way `md_label` started is the one mistake already paid for in full.

**This module is a CLI and nothing else.** `abfe.atm.build`, `abfe.sample.sample` and
`abfe.estimate.estimate` are untouched pure functions over file-backed paths; the result
crosses the process boundary as **the artifact the tool already wrote** (`abfe_samples.json`
and `abfe_label.json`), so there is no second serialisation format to keep in step.

**Exit codes are the contract**, because the adapter reads them through `run_cmd`:

===== ==========================================================================
``0`` the leg finished and ``abfe_label.json`` is in ``--out-dir``
``2`` the arguments are unusable
``3`` the leg refused — a real QC failure of the tool (an unusable box, a window
      that did not run, pymbar absent)
``4`` anything else, with the traceback on stderr
===== ==========================================================================

A refusal prints the reason on **stderr**; `run_cmd` keeps both streams and the adapter
attaches them to the failure, which is how a leg that dies in the box check names the box.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import traceback
from dataclasses import asdict

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_REFUSED = 3
EXIT_CRASHED = 4

#: What the adapter reads back. Holds the metrics the spec declares plus the provenance that
#: says what produced them.
LABEL_FILENAME = "abfe_label.json"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m impress_a.abfe",
        description="Sample one ATM leg's lambda windows and estimate its free energy.")
    parser.add_argument("--structure", required=True,
                        help="the holo leg, or a path inside it; see abfe.inputs.resolve")
    parser.add_argument("--out-dir", required=True)
    parser.add_argument("--md-params-dir", default="")
    parser.add_argument("--ligand-params-path", default="")
    parser.add_argument("--n-lambda-windows", type=int, default=22)
    parser.add_argument("--ns-per-window", type=float, default=2.0)
    parser.add_argument("--temperature-k", type=float, default=300.0)
    parser.add_argument("--timestep-fs", type=float, default=2.0)
    parser.add_argument("--seed", type=int, default=None)
    parser.add_argument("--amberhome", default="",
                        help="tleap's home, for the ATM-sized re-solvation; falls back to "
                             "$AMBERHOME and refuses by name when neither holds it")
    parser.add_argument("--platform", default="",
                        help="OpenMM platform for the equilibration; defaults to CUDA")
    parser.add_argument("--equilibrate-ps", type=float, default=100.0,
                        help="NPT equilibration of the re-solvated box before sampling. The "
                             "barostat stops there (K3): production is NVT")
    parser.add_argument("--no-rebuild", action="store_true",
                        help="sample the leg's own box. Only for a leg already built at an "
                             "ATM padding -- the box check still refuses one that is too small")
    return parser


def _stage(name: str, started: float) -> None:
    """Mark a stage boundary on stderr, flushed, so a killed leg says which stage it died in.

    Job `25412002` was killed by its timeout with a 0-byte log: the files on disk showed the
    equilibration had finished, and nothing showed whether `atm.build` or the sampler held the
    remaining ~43 minutes.
    """
    print(f"[abfe {time.strftime('%H:%M:%S')}] {name} (+{time.time() - started:.1f} s)",
          file=sys.stderr, flush=True)


def _needs_rebuild(resolved, args) -> bool:
    """Whether this leg's own box can host the displacement, asked BEFORE rebuilding.

    Rebuilding unconditionally would spend an equilibration on every leg, including one
    already built at an ATM padding; asking the box is cheap and is the same check `atm.build`
    makes, so the two cannot disagree.
    """
    if args.no_rebuild:
        return False
    from . import box as _box

    cutoff = _box.cutoff_from(getattr(resolved, "nonbonded", None))
    report = _box.measure_box(resolved.prmtop, resolved.equilibrated_xml,
                              ligand_resname=resolved.ligand_resname)
    try:
        _box.check_box(report, displacement_nm=_box.DEFAULT_DISPLACEMENT_NM, cutoff_nm=cutoff)
    except Exception:  # noqa: BLE001 - the refusal type is the box's; here it is a question
        return True
    return False


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        os.makedirs(args.out_dir, exist_ok=True)
    except OSError as exc:
        print(f"--out-dir is not usable: {exc}", file=sys.stderr)
        return EXIT_USAGE

    t0 = time.time()
    try:
        from ..md import system as _system
        from . import atm as _atm
        from . import estimate as _estimate
        from . import inputs as _inputs
        from . import sample as _sample
        from . import solvate as _solvate

        resolved = _inputs.resolve(
            args.structure,
            md_params_dir=args.md_params_dir,
            ligand_params_path=args.ligand_params_path,
        )

        # **THE md_label BOX IS NOT AN ATM BOX, AND THIS IS WHERE THAT IS FIXED.** Measured on
        # job `25411820`: the shortest edge is 5.83 nm where the rule wants 8.30 (solute 4.10
        # + displacement 2.20 + 2 x cutoff 1.00), so the largest displacement that leg could
        # host is 0.00 nm. `md_label` builds at SOLVENT_PADDING_NM = 1.0, which is right for
        # plain MD and wrong for this: ATM moves the ligand into bulk solvent INSIDE the same
        # periodic box, so a short edge does not merely crowd it -- the displaced ligand meets
        # the solute's own periodic image and the free energy is measured against the wrong
        # thing.
        #
        # `abfe.solvate` has existed since the first leg for exactly this, with the package
        # docstring saying `impress_a.abfe` *"re-solvates rather than inherits"*. The first
        # version of this CLI went straight from `resolve` to `build` and never called it,
        # which is why the leg refused -- correctly, and before building anything.
        #
        # **It costs about 2.5x the water**, which `solvate` reports rather than leaving to be
        # inferred from a leg that ran long, and it costs an equilibration: a freshly solvated
        # box has no equilibrated state, and sampling one would measure the relaxation.
        _stage("resolved inputs", t0)
        if _needs_rebuild(resolved, args):
            _stage("rebuilding at ATM padding", t0)
            rebuilt_dir = os.path.join(args.out_dir, "atm_box")
            leg = _solvate.rebuild_for_atm(
                resolved, out_dir=rebuilt_dir, amberhome=args.amberhome)
            leg = _system.equilibrate(
                leg, platform=args.platform or "CUDA",
                npt_ps=args.equilibrate_ps, hmr=False, seed=args.seed or 0)
            resolved = _inputs.rebind(resolved, leg)
            _stage("rebuilt and equilibrated", t0)

        built = _atm.build(resolved, n_lambda_windows=args.n_lambda_windows)
        _stage("ATM system built", t0)
        leg = _sample.sample(
            built, resolved,
            ns_per_window=args.ns_per_window,
            temperature_k=args.temperature_k,
            timestep_fs=args.timestep_fs,
            seed=args.seed,
            out_dir=args.out_dir,
        )
        leg.save(args.out_dir)
        _stage("sampled and saved", t0)
        # THE CORRECTION IS PASSED HERE, NOT DEFAULTED INSIDE THE ESTIMATOR (row 219 (c)).
        # `estimate` is a pure estimator over an energy matrix and has no way to know whether
        # the system it came from was restrained; this CLI built that system, so this is the
        # one place that knows. `atm.build` always adds the restraint, so a leg from this path
        # always gets the correction -- and `standard_state_applied` in provenance says so.
        from . import restraints as _restraints
        result = _estimate.estimate(
            leg.energies(), leg.temperature_k,
            provenance={**(built.provenance or {}), **(leg.provenance or {}),
                        "device": leg.device, "sampling_seconds": leg.seconds},
            standard_state_kcal=_restraints.standard_state_correction_kcal(leg.temperature_k),
        )
    except Exception as exc:  # noqa: BLE001 - sorted into refusal vs crash just below
        # Refusals of the tool are exit 3; anything else is 4, with the traceback. The two are
        # distinguished by TYPE rather than by message, because a message check is a string
        # comparison that drifts the first time a refusal is reworded.
        refusals = _refusal_types()
        if isinstance(exc, refusals):
            print(f"{type(exc).__name__}: {exc}", file=sys.stderr)
            return EXIT_REFUSED
        traceback.print_exc()
        return EXIT_CRASHED

    payload = {
        "result": "abfe_label",
        "metrics": result.as_metrics(),
        "neighbour_overlaps": result.neighbour_overlaps,
        "samples_per_window": result.samples_per_window,
        "provenance": result.provenance,
        "estimate": asdict(result),
    }
    with open(os.path.join(args.out_dir, LABEL_FILENAME), "w") as fh:
        json.dump(payload, fh, indent=2, default=str)
    return EXIT_OK


def _refusal_types() -> tuple:
    """The exceptions that mean *the tool refused*, as opposed to *the tool broke*.

    Collected here so the list is one thing to read. Every one of them is raised deliberately
    by this package with a message naming what was wrong -- a box that cannot host the
    displacement, a window that did not run, an absent estimator.
    """
    from .atm import AtmBuildFailed
    from .box import AbfeBoxTooSmall
    from .estimate import EstimatorRefused, EstimatorUnavailable
    from .inputs import AbfeInputsMissing
    from .sample import SamplingFailed

    return (AbfeBoxTooSmall, AbfeInputsMissing, AtmBuildFailed, SamplingFailed,
            EstimatorRefused, EstimatorUnavailable)


if __name__ == "__main__":
    raise SystemExit(main())
