"""`python -m impress_a.md` — run one MD label measurement as its own process.

**WHY THIS EXISTS, AND IT RESTORES A DESIGN RATHER THAN INVENTING ONE** (asteer rows 192, 195,
199; episode `2026-12-11-md-label-route`). `exec/dispatch.make_node` is *"ONE generic factory
for every node in every graph"* and splits a node in two: the **adapter** is a function task on
the `local` route, and *"every command the adapter starts through `run_cmd` is a separate
executable task on the `compute` route, placed by `placement`. So the backend schedules the
binaries, with their GPU and thread share, **rather than a Python callable that hides them**."*

`rfd3`, `boltz`, `ligandmpnn`, `packmin` and `fastrelax` all follow that. **`md_label` was the
only tool that did not**: it called `protocol.measure` in-process, so OpenMM stepped on the
engine's own adapter thread and `tleap`/`antechamber` ran as bare, unbounded `subprocess.run`.
Four consequences, all measured or read rather than supposed:

* **It got no device.** Submitting no executable task means no Dragon ``Policy`` and no
  ``gpu_affinity``; nothing sets ``CUDA_VISIBLE_DEVICES`` in the driver; and every OpenMM
  platform in this package is built with **no ``properties`` dict**. So every replicate took the
  driver's default device. Measured on job ``25179321``: GPU 0 busy **94.7 %** and **96.0 %**
  inside the two label windows against **11.6 %** outside them, with GPU 2 at **0.0 %** and its
  5 MiB idle baseline through a label-only window (``probes/label_window_device.py``).
* **It had no bound.** Neither bare ``subprocess.run`` passed ``timeout=``, so a hung ``sqm``
  held an adapter thread forever with nothing to stop it.
* **It was not accounted.** ``launcher.records`` was empty for every one of the 78 labels on
  disk, so the label's own command, exit code and queue time existed nowhere.
* **It took the driver with it.** An OpenMM or ``sqm`` crash was in-process.

**This module is a CLI and nothing else.** ``protocol.measure`` is untouched: it was already a
pure function over file-backed paths (``LegPaths``, ``Replicate``) returning a ``Measured`` whose
fields are plain types. The result crosses the process boundary as **the artifact the tool
already wrote** — ``md_label.json``, via ``Measured.save`` and ``Measured.load`` — so there is no
second serialisation format to keep in step, and the provenance that landed on 2026-12-10
(``stage_seconds``, ``timestep_fs``, ``frames_per_ns``) rides along by construction.

**Exit codes are the contract**, because the adapter reads them through ``run_cmd``:

===== ==========================================================================
``0`` the measurement finished and ``md_label.json`` is in ``--out-dir``
``2`` the arguments are unusable (a missing ``--params-dir``, say)
``3`` the protocol refused — ``ProtocolFailed``, a real QC failure of the tool
``4`` anything else, with the traceback on stderr so the adapter can report it
===== ==========================================================================

A refusal prints the reason on **stderr**; ``run_cmd`` keeps both streams and the adapter
attaches them to the failure, which is how a label that dies in `tleap` names `tleap`.
"""

from __future__ import annotations

import argparse
import sys
import traceback

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_REFUSED = 3
EXIT_CRASHED = 4


def build_parser() -> argparse.ArgumentParser:
    """The CLI surface, which is exactly `protocol.measure`'s keyword arguments.

    **Defaults are `0`/`""`/`None` rather than the production values on purpose.** Every real
    default lives in the `md` package (`ensemble.DEFAULT_REPLICATES`, `ensemble.FRAMES_PER_NS`,
    `freeenergy.DEFAULT_MMGBSA_STRIDE`, `system.DEFAULT_HMR`) and `measure` resolves `or
    <module default>`. Re-spelling one here would be a second default in a third place, which
    `md_label`'s spec and its mirror test already exist to prevent.
    """
    p = argparse.ArgumentParser(
        prog="python -m impress_a.md",
        description="Run one MD label measurement and write md_label.json.")
    p.add_argument("--design-dir", required=True)
    p.add_argument("--params-dir", required=True,
                   help="K1's committed GAFF2 artifact. `measure` refuses without it.")
    p.add_argument("--out-dir", required=True,
                   help="where md_label.json and both legs are written")
    p.add_argument("--complex-path", default="",
                   help="the chosen boltz model; empty means resolve from --design-dir")
    p.add_argument("--apo-ns", type=float, default=1.0)
    p.add_argument("--holo-ns", type=float, default=1.0)
    p.add_argument("--md-replicates", type=int, default=0, help="0 = the module default")
    p.add_argument("--seed", type=int, default=0)
    p.add_argument("--platform", default="", help="empty = `pick_platform` decides")
    p.add_argument("--mmgbsa", dest="mmgbsa", action="store_true", default=True)
    p.add_argument("--no-mmgbsa", dest="mmgbsa", action="store_false")
    p.add_argument("--mmgbsa-stride", type=int, default=0, help="0 = the module default")
    p.add_argument("--amberhome", default="")
    p.add_argument("--padding-nm", type=float, default=0.0)
    p.add_argument("--heat-ps", type=float, default=0.0)
    p.add_argument("--npt-ps", type=float, default=0.0)
    p.add_argument("--frames-per-ns", type=int, default=0, help="0 = the module default")
    # Three-valued, and that is the point: `None` means "the campaign said nothing", which
    # `measure` turns into `system.DEFAULT_HMR`. `--no-hmr` is not the same as silence.
    p.add_argument("--hmr", dest="hmr", action="store_true", default=None)
    p.add_argument("--no-hmr", dest="hmr", action="store_false")
    return p


def refusals() -> tuple[type[BaseException], ...]:
    """Every way this package declines to produce a number, as opposed to crashing.

    **ALL SIX ARE REFUSALS AND THE FIRST VERSION OF THIS CLI GOT FIVE OF THEM WRONG.** They are
    six independent `RuntimeError` subclasses -- `ProtocolFailed`, `AnalysisFailed`,
    `ProductionFailed`, `SystemBuildFailed`, `ParameterisationFailed` (whose subclass
    `TranscodeFailed` comes along) and `FreeEnergyFailed` -- and **none inherits from another**,
    so catching `ProtocolFailed` alone reported a legitimate QC failure as an infrastructure
    crash. Found by the first end-to-end CPU smoke on 2026-12-11: a 2 ps leg wrote one frame,
    `analysis` correctly refused *"one frame makes all of them zero"*, and the CLI returned
    `EXIT_CRASHED`.

    The distinction is for whoever reads the log, not for `run_cmd` -- which raises on any
    non-zero exit either way. That is exactly why it is worth getting right: it is the only
    signal that separates "the instrument says no" from "the instrument broke", and nothing
    downstream will catch a misclassification.

    Enumerated rather than caught as `RuntimeError`, because a bare `RuntimeError` from a bug
    is a crash and must stay one. `test_every_md_failure_is_classified_as_a_refusal` fails if
    the package grows a seventh.
    """
    from .analysis import AnalysisFailed
    from .ensemble import ProductionFailed
    from .freeenergy import FreeEnergyFailed
    from .params import ParameterisationFailed
    from .protocol import ProtocolFailed
    from .system import SystemBuildFailed

    return (ProtocolFailed, AnalysisFailed, ProductionFailed, SystemBuildFailed,
            ParameterisationFailed, FreeEnergyFailed)


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # Imported here, after the arguments parse: `protocol` pulls in OpenMM and AmberTools
    # through its own function-local imports, and a usage error should not pay for that.
    from .protocol import measure

    declined = refusals()
    try:
        measured = measure(
            design_dir=args.design_dir,
            params_dir=args.params_dir,
            out_dir=args.out_dir,
            complex_path=args.complex_path,
            apo_ns=args.apo_ns,
            holo_ns=args.holo_ns,
            md_replicates=args.md_replicates,
            seed=args.seed,
            platform=args.platform,
            mmgbsa=args.mmgbsa,
            mmgbsa_stride=args.mmgbsa_stride,
            amberhome=args.amberhome,
            padding_nm=args.padding_nm,
            heat_ps=args.heat_ps,
            npt_ps=args.npt_ps,
            frames_per_ns=args.frames_per_ns,
            hmr=args.hmr,
        )
    except declined as exc:
        print(f"md_label refused ({type(exc).__name__}): {exc}", file=sys.stderr)
        return EXIT_REFUSED
    except Exception:  # noqa: BLE001 - the traceback is the useful part for the adapter
        traceback.print_exc()
        return EXIT_CRASHED

    path = measured.save()
    # On stdout, so `run_cmd`'s captured output names the artifact. The adapter does not parse
    # this -- it reads `md_label.json` from the directory it chose -- but a log that says where
    # the result went is what makes a failed read diagnosable.
    print(path)
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
