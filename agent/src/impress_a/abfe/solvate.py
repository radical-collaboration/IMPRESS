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


#: How much worse the rebuilt complex's closest ligand-receptor contact may be than the source
#: leg's, in angstrom, before the rebuild is refused.
#:
#: **THIS GUARD EXISTS BECAUSE ITS ABSENCE COST A GPU HOUR** (row 220, found 2026-12-17). The
#: rebuild handed `tleap` a protein taken from the leg's equilibrated complex and a ligand
#: taken from K1's committed parameter file -- **two different coordinate frames**. `combine
#: {PROT LIG}` places each where it is given, so job `25418364` built, equilibrated, sampled
#: and estimated a box whose ligand sat **27.2 A from the protein at tleap's output and 30.2 A
#: after NPT**, against **1.7 A in the source leg**. Nothing downstream noticed: the box
#: measured fine, the windows sampled fine, and the free energy that came out was the transfer
#: of an unbound ligand from one patch of bulk water to another.
#:
#: The tolerance is small on purpose. `tleap` re-adds hydrogens, so the contact moves a little;
#: it does not move angstroms. A rule stated against the SOURCE leg rather than an absolute
#: threshold is what makes this self-calibrating -- what is being checked is that the rebuild
#: PRESERVED the pose, not that the pose was good.
CONTACT_DRIFT_TOLERANCE_A = 1.0

_SOLVENT_RESNAMES = frozenset({
    "HOH", "WAT", "TIP", "TIP3", "TIP4", "SOL", "NA", "NA+", "CL", "CL-", "K", "K+",
    "MG", "ZN", "SOD", "CLA", "POT",
})


def _mol2_atom_block(path):
    """A committed mol2 as text: its atom names, its ATOM lines and everything else.

    The same text parse `md/transcode.py` uses and for the same reason: these files carry GAFF
    atom types where the format expects SYBYL ones, so RDKit returns `None` on them. The types
    are what `tleap` needs, so the file is right and the reader has to suit it.
    """
    names, atom_lines, tail = [], [], []
    section = ""
    with open(path) as handle:
        for line in handle:
            if line.startswith("@<TRIPOS>"):
                section = line.strip()
                if section != "@<TRIPOS>ATOM":
                    tail.append(line)
                continue
            if section == "@<TRIPOS>ATOM":
                parts = line.split()
                if len(parts) >= 9:
                    names.append(parts[1])
                    atom_lines.append(line)
                    continue
            tail.append(line)
    return names, atom_lines, tail


def pose_ligand_mol2(complex_pdb: str, template_mol2: str, resname: str,
                     out_path: str) -> str:
    """The committed mol2, with the complex's OWN ligand coordinates. Returns `out_path`.

    **This is the fix for row 220.** `build_leg` combines a protein taken from `complex_pdb`
    with a ligand taken from a mol2, and `tleap` places each at the coordinates it is given --
    so the two files must be in ONE frame. K1's committed `ligand.mol2` is a parameterisation
    template sitting near the origin; the pose lives in the complex. `md_label` has always
    passed a posed mol2 here (`transcode/posed_ligand.mol2`); the ATM rebuild passed the
    template, and that is the whole of the defect.

    Matched **by atom name**, not by order, and refusing when the two disagree. Only the
    coordinate columns change: the atom ids, names, types and charges are the committed values
    byte for byte, because `ligand.frcmod` and every energy downstream were written against
    them.
    """
    from ..md.transcode import _write_mol2  # noqa: PLC0415

    names, atom_lines, tail = _mol2_atom_block(template_mol2)
    wanted = {resname, resname[:3], resname.upper(), resname.upper()[:3]}
    found = {}
    order = []
    with open(complex_pdb) as handle:
        for line in handle:
            if line[:6] not in ("ATOM  ", "HETATM"):
                continue
            if line[17:20].strip().upper() not in {w.upper()[:3] for w in wanted}:
                continue
            name = line[12:16].strip()
            found[name] = (float(line[30:38]), float(line[38:46]), float(line[46:54]))
            order.append(name)

    if not found:
        raise AbfeSolvateFailed(
            f"no residue named {resname!r} in {os.path.basename(complex_pdb)}, so the ligand "
            "has no pose to take. The rebuild would otherwise hand tleap the committed "
            "parameter file's own coordinates, which is row 220"
        )
    missing = [n for n in names if n not in found]
    if missing or len(found) != len(names):
        raise AbfeSolvateFailed(
            f"the {resname!r} in {os.path.basename(complex_pdb)} and "
            f"{os.path.basename(template_mol2)} do not name the same atoms: "
            f"{len(found)} against {len(names)}"
            + (f", missing {missing[:6]}" if missing else "")
            + ". Matching by position instead would silently scramble the pose, so this "
            "refuses rather than guessing"
        )

    _write_mol2(out_path, atom_lines, tail, [found[n] for n in names], resname)
    return out_path


def min_ligand_receptor_a(prmtop: str, positions_nm, box_nm, resname: str):
    """Closest ligand-to-receptor heavy-atom contact, angstrom, minimum image.

    `None` when the system holds no receptor, which is not a failure -- a ligand-only leg has
    no contact to measure.
    """
    import numpy as np  # noqa: PLC0415
    from openmm import app  # noqa: PLC0415

    atoms = list(app.AmberPrmtopFile(prmtop).topology.atoms())
    want = resname.upper()[:3]
    # HEAVY ATOMS ON BOTH SIDES, and that symmetry is not tidiness. `tleap` re-adds hydrogens
    # when it rebuilds, so a contact measured to a hydrogen moves between the two legs for a
    # reason that has nothing to do with the pose -- measured, it cost 0.96 A of the 1.0 A
    # drift budget on an otherwise perfect rebuild.
    def _heavy(atom):
        return getattr(atom.element, "symbol", "H") != "H"

    lig = [a.index for a in atoms if a.residue.name.upper()[:3] == want and _heavy(a)]
    rec = [a.index for a in atoms
           if a.residue.name.upper() not in _SOLVENT_RESNAMES
           and a.residue.name.upper()[:3] != want
           and _heavy(a)]
    if not lig or not rec:
        return None
    pos = np.asarray(positions_nm, dtype=float)
    delta = pos[lig][:, None, :] - pos[rec][None, :, :]
    if box_nm is not None:
        edges = np.asarray(box_nm, dtype=float)
        delta -= edges * np.round(delta / edges)
    return float(np.sqrt((delta ** 2).sum(-1)).min()) * 10.0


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

    # ROW 220. `build_leg` takes the protein from `complex_pdb` and the ligand from
    # `ligand_mol2`, and tleap's `combine` places each where it is given -- so the two must be
    # in ONE frame. K1's committed mol2 is a parameterisation template near the origin, and
    # passing it here is what put job 25418364's ligand 27 A from its protein.
    posed = pose_ligand_mol2(
        inputs.equilibrated_pdb, inputs.ligand_mol2, inputs.ligand_resname,
        os.path.join(out_dir, "posed_ligand.mol2"))

    try:
        leg = build_leg(
            leg="holo",
            complex_pdb=inputs.equilibrated_pdb,
            params_dir=inputs.params_dir,
            out_dir=out_dir,
            amberhome=amber,
            padding_nm=padding,
            ligand_resname=inputs.ligand_resname,
            ligand_mol2=posed,
        )
    except Exception as exc:  # noqa: BLE001 -- re-raised by name, with what was asked for
        raise AbfeSolvateFailed(
            f"could not rebuild {inputs.source_leg} at an ATM padding of {padding:.2f} nm "
            f"(displacement {displacement_nm:.2f} nm, cutoff {cutoff:.2f} nm): {exc}"
        ) from exc

    # THE POST-CONDITION, AND IT IS THE PART THAT GENERALISES. Posing the ligand fixes the one
    # way the frames came apart that we know about; this catches any other. It is stated
    # against the SOURCE leg rather than an absolute distance, so what it checks is that the
    # rebuild PRESERVED the pose -- not that the pose was good, which is a different question
    # and not this function's.
    _check_pose_survived(inputs, leg)

    note = (
        f"ATM-sized rebuild: padding {padding:.2f} nm for a displacement of "
        f"{displacement_nm:.2f} nm at a {cutoff:.2f} nm cutoff, against md_label's 1.0 nm. "
        f"Source leg {inputs.source_leg}."
    )
    leg.notes = f"{leg.notes} {note}".strip() if getattr(leg, "notes", "") else note
    return leg


def _check_pose_survived(inputs: Any, leg: Any) -> None:
    """Refuse if the rebuild moved the ligand out of its site. See `CONTACT_DRIFT_TOLERANCE_A`.

    Reads both legs' own files, so it measures rather than trusting the build.

    Split from `_contacts` **because of a mutation that did not bite**: with the file reading
    and the comparison in one function, no test could reach the comparison without tleap and a
    solvated box, so deleting this whole check left the suite green. The seam is what lets a
    test assert that the check is wired in at all.
    """
    source_a, rebuilt_a = _contacts(inputs, leg)
    refuse_if_pose_lost(source_a, rebuilt_a, getattr(inputs, "source_leg", ""))


def _contacts(inputs: Any, leg: Any):
    """Both legs' closest ligand-receptor contact, angstrom, read from their own files."""
    from openmm import XmlSerializer, app, unit  # noqa: PLC0415

    resname = inputs.ligand_resname
    with open(inputs.equilibrated_xml) as handle:
        state = XmlSerializer.deserialize(handle.read())
    box = [v[i] for i, v in enumerate(
        state.getPeriodicBoxVectors().value_in_unit(unit.nanometer))]
    source_a = min_ligand_receptor_a(
        inputs.prmtop, state.getPositions().value_in_unit(unit.nanometer), box, resname)

    rebuilt = app.AmberInpcrdFile(leg.inpcrd)
    rebuilt_box = leg.box_nm or None
    rebuilt_a = min_ligand_receptor_a(
        leg.prmtop, rebuilt.positions.value_in_unit(unit.nanometer), rebuilt_box, resname)
    return source_a, rebuilt_a


def refuse_if_pose_lost(source_a, rebuilt_a, source_leg: str = "") -> None:
    """The comparison itself, separated from reading the files so it can be tested directly.

    `None` on either side means there is nothing to compare -- no receptor, or coordinates that
    could not be read -- and that passes, because a guard that refuses when it cannot measure
    would block every ligand-only leg. It is a real gap and is named here rather than hidden.
    """
    if source_a is None or rebuilt_a is None:
        return
    if rebuilt_a > source_a + CONTACT_DRIFT_TOLERANCE_A:
        raise AbfeSolvateFailed(
            f"the rebuilt box has the ligand {rebuilt_a:.2f} A from the receptor against "
            f"{source_a:.2f} A in {source_leg or 'the source leg'} -- the pose did not survive "
            f"the re-solvation, and a leg sampled from it would measure the transfer of an "
            f"UNBOUND ligand between two patches of bulk water. That is row 220, which cost "
            f"job 25418364 its whole hour before this check existed. The usual cause is the "
            f"protein and the ligand reaching tleap in different coordinate frames"
        )
