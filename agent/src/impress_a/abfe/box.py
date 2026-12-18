"""Whether a box can host an ATM displacement, and what one would cost.

**THIS MODULE EXISTS BECAUSE A MEASUREMENT SAID SO** (asteer row 205, episode
`2026-12-14-abfe-first-leg`). `abfe_label`'s refusal has always said it needs *"an equilibrated
holo frame from `md_label`"*, and it does -- but the frame is **necessary and not sufficient**,
which nothing recorded until 2026-12-14. Measured on a real holo leg of job ``25266523``
(label ``5540ee48``):

====================== ==========================
box                    **6.19 x 6.04 x 5.60 nm**
solute extent          **4.26 x 4.22 x 3.37 nm**
ligand centroid        2.90-3.16 nm from each face
solvent padding        about **0.97 nm a side**
====================== ==========================

That is `md_label`'s own ``SOLVENT_PADDING_NM = 1.0`` showing up in the measurement, and it is
right for plain MD. **ATM is a different question.** The method transfers the ligand from the
pocket into bulk solvent **inside the same periodic box**, so that box has to carry the solute,
the displacement, and enough solvent past the displaced ligand that it does not meet the
solute's own periodic image. At a displacement of 2.0-2.5 nm that wants roughly 6.5-8.5 nm of
edge where 6.19 nm exists -- **a clear shortfall, not a marginal one**.

**So the arithmetic is written here, once, and it refuses.** The alternative is discovering it
inside a leg that declares **18 GPU-h per ligand** (`abfe_label/spec.yaml`), which is the most
expensive place to learn it.

**The rule, and it is a baseline rather than a frozen number** (the project's first
determination -- *"nothing in these numbers is frozen"*). Along the displacement axis:

    edge >= solute_extent + displacement + 2 * cutoff

*Why it is defensible now.* ``solute_extent`` is the room the solute itself needs;
``displacement`` is how far the ligand travels out of the pocket; and ``2 * cutoff`` is the
solvent that must separate the displaced ligand from the periodic image of the solute on the
far side -- one cutoff is the distance at which the force field stops seeing a neighbour, so
less than that is an interaction the method does not intend. The cutoff is **read from the leg
that was built**, never assumed: ``LegPaths.nonbonded`` carries it *"because it is a property of
the parameters in this prmtop and not of whatever the module constants happen to say later"*
(`md/system.py`).

*What would move it.* A measured overlap profile from a real ATM leg. If the displaced ligand
is clean at less separation, the ``2 *`` is what should shrink; that is the sampling episode's
to measure, not this one's to guess.

Rearranged, the same rule gives the two things callers actually want: the padding to re-solvate
at (``padding_for_nm``), and the largest displacement an existing box could host
(``displacement_for_nm``). **It is one rule in one place**, so a box check and a box rebuild
cannot disagree.
"""
from __future__ import annotations

import os
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Sequence

__all__ = [
    "AbfeBoxTooSmall",
    "BoxReport",
    "DEFAULT_DISPLACEMENT_NM",
    "check_box",
    "displacement_for_nm",
    "measure_box",
    "padding_for_nm",
    "required_edge_nm",
]

#: The displacement this protocol asks for by default, in nm. **A baseline, not a constant of
#: nature**: 2.0-2.5 nm is the range ATM practice uses to put a small ligand in bulk, and 2.2 sits
#: in it. It is a *parameter* everywhere below -- nothing here is written assuming this value --
#: and what would move it is a measured overlap profile, which the sampling episode produces.
DEFAULT_DISPLACEMENT_NM = 2.2

#: Residue names that are solvent rather than solute, for the extent measurement. Deliberately
#: the same set `md/system.py` strips when it splits a complex, plus the Amber ion spellings a
#: prmtop uses (`Na+`, `Cl-`), which a PDB does not.
SOLVENT_RESNAMES = frozenset({
    "HOH", "WAT", "DOD", "SOL", "NA", "CL", "K", "MG",
    "Na+", "Cl-", "K+", "Mg+", "Mg2+",
})


class AbfeBoxTooSmall(RuntimeError):
    """A box cannot host the displacement asked of it, with both numbers in the message.

    Named rather than generic, and raised rather than warned, for the reason the whole module
    exists: the cheap place to find this out is here, and the expensive place is 18 GPU-h into
    a leg whose ligand has been quietly interacting with a periodic image.
    """


@dataclass
class BoxReport:
    """What a built leg's box and solute actually measure.

    Pure measurement: it answers *what is there*, and says nothing about what ATM needs. The
    deciding is `check_box`'s, so a report can be recorded for a box that is fine and a box
    that is not.
    """

    #: The periodic box diagonal, nm.
    box_nm: List[float] = field(default_factory=list)
    #: Solute (everything that is not solvent or ion) bounding-box extent, nm.
    solute_extent_nm: List[float] = field(default_factory=list)
    #: The ligand's centroid in box coordinates, nm.
    ligand_centroid_nm: List[float] = field(default_factory=list)
    #: Per axis, the smaller of (centroid, edge - centroid): how much room is on the near side.
    clearance_nm: List[float] = field(default_factory=list)
    n_solute_atoms: int = 0
    n_ligand_atoms: int = 0
    #: The file this was measured from, so a report in a provenance block is traceable.
    source: str = ""

    @property
    def max_solute_extent_nm(self) -> float:
        """The axis the rule is applied on: the solute's longest span.

        The displacement direction is chosen later and is not known here, so the check uses
        the worst axis rather than a hopeful one. Picking the roomiest axis would make the
        check pass by choosing where to look.
        """
        return max(self.solute_extent_nm) if self.solute_extent_nm else 0.0

    @property
    def min_box_nm(self) -> float:
        """The shortest box edge -- again the worst case, for the same reason."""
        return min(self.box_nm) if self.box_nm else 0.0

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


def required_edge_nm(solute_extent_nm: float, displacement_nm: float, cutoff_nm: float) -> float:
    """The box edge the module docstring's rule demands. One line, so it is quotable."""
    return float(solute_extent_nm) + float(displacement_nm) + 2.0 * float(cutoff_nm)


def padding_for_nm(displacement_nm: float, cutoff_nm: float) -> float:
    """The solvent padding to re-solvate at, for `md/system.py`'s ``build_leg(padding_nm=...)``.

    `build_leg` pads **each side**, so this is half of what the rule adds to the edge:
    ``(required_edge - solute_extent) / 2``, which reduces to ``displacement / 2 + cutoff`` and
    therefore does not need the extent at all. Measured against `md_label`'s own 1.0 nm: a
    2.2 nm displacement at a 1.0 nm cutoff asks for **2.1 nm**.
    """
    return float(displacement_nm) / 2.0 + float(cutoff_nm)


def displacement_for_nm(box_edge_nm: float, solute_extent_nm: float, cutoff_nm: float) -> float:
    """The largest displacement an existing box could host. The rule, inverted.

    Returns 0.0 rather than a negative number when the box has no room at all: "none" is the
    honest answer, and a negative displacement is not a quantity anything downstream can use.
    """
    room = float(box_edge_nm) - float(solute_extent_nm) - 2.0 * float(cutoff_nm)
    return room if room > 0.0 else 0.0


def check_box(report: BoxReport, *, displacement_nm: float, cutoff_nm: float) -> None:
    """Refuse a box that cannot host the displacement, naming both numbers.

    Raises `AbfeBoxTooSmall`. The message carries what was measured, what was needed, and the
    largest displacement that *would* have fitted, because the caller's next question is always
    "by how much" -- and because the fix (re-solvate at `padding_for_nm`) is only obvious once
    the gap is a number.
    """
    extent = report.max_solute_extent_nm
    edge = report.min_box_nm
    needed = required_edge_nm(extent, displacement_nm, cutoff_nm)
    if edge >= needed:
        return
    affordable = displacement_for_nm(edge, extent, cutoff_nm)
    raise AbfeBoxTooSmall(
        f"this box cannot host an ATM displacement of {displacement_nm:.2f} nm: the shortest "
        f"edge is {edge:.2f} nm and the rule wants {needed:.2f} nm "
        f"(solute extent {extent:.2f} + displacement {displacement_nm:.2f} + 2 x cutoff "
        f"{cutoff_nm:.2f}). The largest displacement this box could host is "
        f"{affordable:.2f} nm. ATM moves the ligand into bulk solvent INSIDE this periodic "
        f"box, so a short edge does not merely crowd it -- the displaced ligand meets the "
        f"solute's own periodic image and the free energy is measured against the wrong "
        f"thing. md_label builds at SOLVENT_PADDING_NM = 1.0, which is right for plain MD and "
        f"not for this; re-solvate at padding "
        f"{padding_for_nm(displacement_nm, cutoff_nm):.2f} nm (abfe.solvate). Source: "
        f"{report.source or 'unknown'}."
    )


def measure_box(prmtop: str, state_xml: str, *, ligand_resname: str) -> BoxReport:
    """Measure a built leg: box, solute extent, ligand centroid, clearance.

    Reads the **equilibrated state**, not the `inpcrd`, because the box the leg ends with is
    the one ATM would use and a barostat moves it. OpenMM is imported here rather than at module
    scope, as everything else in this package does, so that the arithmetic above stays importable
    where OpenMM is not installed -- the box rule is testable without a simulation engine.
    """
    import openmm  # noqa: PLC0415
    import openmm.app as app  # noqa: PLC0415

    if not ligand_resname:
        raise ValueError(
            "measure_box needs the ligand resname, and it is READ from the K1 artifact rather "
            "than assumed (abfe.inputs.resolve). An empty name would silently measure a "
            "centroid of nothing."
        )
    for path, what in ((prmtop, "prmtop"), (state_xml, "equilibrated state")):
        if not path or not os.path.exists(path):
            raise FileNotFoundError(f"measure_box: no {what} at {path!r}")

    topology = app.AmberPrmtopFile(prmtop).topology
    with open(state_xml) as handle:
        state = openmm.XmlSerializer.deserialize(handle.read())

    positions = state.getPositions(asNumpy=True).value_in_unit(openmm.unit.nanometer)
    vectors = state.getPeriodicBoxVectors().value_in_unit(openmm.unit.nanometer)
    box = [float(vectors[i][i]) for i in range(3)]

    ligand: List[int] = []
    solute: List[int] = []
    for atom in topology.atoms():
        name = atom.residue.name
        if name == ligand_resname or name == ligand_resname[:3]:
            ligand.append(atom.index)
        elif name not in SOLVENT_RESNAMES:
            solute.append(atom.index)
    if not ligand:
        raise ValueError(
            f"measure_box: no residue named {ligand_resname!r} in {os.path.basename(prmtop)}. "
            "The resname comes from the ligand's own .params artifact; if the prmtop disagrees "
            "with it, one of the two is not the leg it is claimed to be."
        )

    # The solute is protein AND ligand: ATM needs room for the whole thing, and the ligand is
    # part of what the periodic image would meet.
    both = solute + ligand
    extent = [
        float(max(positions[i][axis] for i in both) - min(positions[i][axis] for i in both))
        for axis in range(3)
    ]
    centroid = [
        float(sum(positions[i][axis] for i in ligand) / len(ligand)) for axis in range(3)
    ]
    clearance = [float(min(centroid[a], box[a] - centroid[a])) for a in range(3)]

    return BoxReport(
        box_nm=[round(v, 4) for v in box],
        solute_extent_nm=[round(v, 4) for v in extent],
        ligand_centroid_nm=[round(v, 4) for v in centroid],
        clearance_nm=[round(v, 4) for v in clearance],
        n_solute_atoms=len(solute),
        n_ligand_atoms=len(ligand),
        source=state_xml,
    )


def cutoff_from(nonbonded: Sequence | Dict[str, Any] | None, default: float = 1.0) -> float:
    """The cutoff a leg was BUILT under, never a module constant guessed at later.

    `LegPaths.nonbonded` carries it for exactly this reason. `default` is the Amber family's
    1.0 nm (`md/system.py`'s ``CUTOFF_NM``) and applies only when a leg predates the field.
    """
    if isinstance(nonbonded, dict) and nonbonded.get("cutoff_nm"):
        return float(nonbonded["cutoff_nm"])
    return float(default)
