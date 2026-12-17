"""Rebuild `md_label`'s holo leg in a box ATM can actually use.

**This module is the consequence of a measurement** (asteer row 205): `md_label` solvates at
``SOLVENT_PADDING_NM = 1.0``, which is right for plain MD and leaves about **0.97 nm of water a
side** -- and ATM needs room for the ligand to travel **2.0-2.5 nm into bulk solvent inside the
same periodic box**. The measured leg has a 6.19 nm edge where the rule in `abfe.box` wants
6.5-8.5 nm. So an ABFE leg cannot reuse the box it inherits; it has to build its own.

**It is a thin wrapper on purpose, and that is the finding too.** `md/system.py`'s `build_leg`
already does every step: `_split_complex` strips water and ions (``_SOLVENT_RESNAMES``) and the
ligand, `_tleap_script` re-solvates and neutralises at a **`padding_nm` it already accepts as an
argument**, `_run_tleap` bounds the run, and `_census` counts what came out. Nothing here
re-implements solvation -- the whole change is **which padding is asked for**, and that number
comes from `abfe.box.padding_for_nm`.

**What it feeds in is the equilibrated frame, not the original design complex.** The point of
running `md_label` first is that its output is settled: a protein that has relaxed and a ligand
that has found its pose. `equilibrated.pdb` is a complex PDB and is exactly what `build_leg`
reads, so the equilibration is inherited rather than repeated.

**And it is honest about the cost.** The rule takes a 6.19 nm box to roughly 8.5 nm, which is
about **2.5x the volume** and therefore about 2.5x the water. That is the real price of ATM on
this target, it is reported in the returned `LegPaths`, and it is better known here than
inferred from a leg that ran long.
"""
from __future__ import annotations

import os
from typing import Any

from . import box as _box

__all__ = ["AbfeSolvateFailed", "atm_padding_nm", "rebuild_for_atm"]


class AbfeSolvateFailed(RuntimeError):
    """The ATM-sized leg could not be rebuilt, named rather than generic."""


#: Extra padding beyond the exact rule, in nm, so a rebuilt leg survives its own equilibration.
#:
#: **`box.padding_for_nm` is the EQUALITY case and has no margin, which is correct arithmetic
#: and an unusable build instruction.** `build_leg` pads around the solute, giving an edge of
#: `extent + 2 x padding`, while `check_box` demands `extent + displacement + 2 x cutoff`; the
#: two are equal exactly when `padding = displacement/2 + cutoff`, which is what that function
#: returns. So a rebuild lands precisely ON the bar with nothing to spare, and then NPT
#: equilibration -- which this path runs, because a freshly solvated box has no equilibrated
#: state -- compresses the water and takes it under.
#:
#: **Measured, job `25411945`**: a leg rebuilt at the exact 2.10 nm padding came back with a
#: shortest edge of **9.97 nm against a required 10.40**, short by 0.43 nm, having also grown
#: its measured solute extent from 4.10 to 6.20 nm over the equilibration. 1.0 nm is set above
#: that observed shortfall rather than at it.
#:
#: **It is NOT folded into `box.padding_for_nm`**, deliberately: that function states the rule
#: and is quoted in the refusal message, and a margin baked into it would make the stated rule
#: and the arithmetic disagree. This is a build-time allowance, so it lives with the build.
ATM_PADDING_MARGIN_NM = 1.0


def atm_padding_nm(displacement_nm: float, cutoff_nm: float) -> float:
    """The padding to hand `build_leg`: the rule from `abfe.box`, plus a margin to survive NPT.

    The rule itself lives only in `abfe.box`; see `ATM_PADDING_MARGIN_NM` for why the exact
    value cannot be used as a build instruction.
    """
    return _box.padding_for_nm(displacement_nm, cutoff_nm) + ATM_PADDING_MARGIN_NM


def rebuild_for_atm(
    inputs: Any,
    *,
    out_dir: str,
    displacement_nm: float = _box.DEFAULT_DISPLACEMENT_NM,
    amberhome: str = "",
) -> Any:
    """Re-solvate the equilibrated holo complex at the ATM padding. Returns `LegPaths`.

    Needs ``tleap``, and refuses **by name** when it is absent rather than part-way through a
    build -- the same contract `md_label` keeps, and for the same reason: `tleap` is not
    pip-installable, so its absence is an environment fact worth saying plainly.
    """
    from ..md.system import build_leg  # noqa: PLC0415

    amber = amberhome or os.environ.get("AMBERHOME", "")
    tleap = os.path.join(amber, "bin", "tleap") if amber else ""
    if not tleap or not os.path.exists(tleap):
        raise AbfeSolvateFailed(
            "abfe_label needs `tleap` to build its own ATM-sized box and $AMBERHOME/bin/tleap "
            f"is not there (AMBERHOME={amber or 'unset'}). It is not pip-installable; "
            "`delta_env_setup.sh` reports where it resolved from. Refusing here rather than "
            "part-way through a build."
        )

    cutoff = _box.cutoff_from(getattr(inputs, "nonbonded", None))
    padding = atm_padding_nm(displacement_nm, cutoff)
    os.makedirs(out_dir, exist_ok=True)

    try:
        leg = build_leg(
            leg="holo",
            complex_pdb=inputs.equilibrated_pdb,
            params_dir=inputs.params_dir,
            out_dir=out_dir,
            amberhome=amber,
            padding_nm=padding,
            ligand_resname=inputs.ligand_resname,
            ligand_mol2=inputs.ligand_mol2,
        )
    except Exception as exc:  # noqa: BLE001 -- re-raised by name, with what was asked for
        raise AbfeSolvateFailed(
            f"could not rebuild {inputs.source_leg} at an ATM padding of {padding:.2f} nm "
            f"(displacement {displacement_nm:.2f} nm, cutoff {cutoff:.2f} nm): {exc}"
        ) from exc

    note = (
        f"ATM-sized rebuild: padding {padding:.2f} nm for a displacement of "
        f"{displacement_nm:.2f} nm at a {cutoff:.2f} nm cutoff, against md_label's 1.0 nm. "
        f"Source leg {inputs.source_leg}."
    )
    leg.notes = f"{leg.notes} {note}".strip() if getattr(leg, "notes", "") else note
    return leg
