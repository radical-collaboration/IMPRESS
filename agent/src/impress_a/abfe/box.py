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
    "CLASH_NM",
    "DEFAULT_DISPLACEMENT_NM",
    "HYDRATION_SHELL_NM",
    "check_box",
    "displacement_for_nm",
    "measure_box",
    "padding_for_nm",
    "required_edge_nm",
    "site_hydration",
    "water_contacts",
    "water_oxygen_indices",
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


#: Contact shell for a water-occupancy count, nm. **0.4 nm is the first solvation shell** -- the
#: O-O peak of bulk water sits near 0.28 nm and the first minimum near 0.34, so 0.4 counts the
#: waters actually touching a site rather than the bulk beyond it.
HYDRATION_SHELL_NM = 0.4

#: What counts as a clash for the displacement audit, nm. 2.0 A, which is well inside any
#: real contact: at this separation a Lennard-Jones pair is on the repulsive wall.
CLASH_NM = 0.2


def water_oxygen_indices(topology: Any) -> List[int]:
    """Indices of water OXYGENS, in System order.

    Oxygens only, and not every solvent atom: a count of "waters in the site" that included
    hydrogens would read three times high and would move when a water merely rotated. The
    residue test is `SOLVENT_RESNAMES`, the same set `measure_box` splits on, so the two cannot
    drift apart -- and **ions are excluded by the element test**, not by a second name list.
    """
    out: List[int] = []
    for atom in topology.atoms():
        if atom.residue.name not in SOLVENT_RESNAMES:
            continue
        element = getattr(atom, "element", None)
        symbol = getattr(element, "symbol", "") if element is not None else ""
        if symbol == "O":
            out.append(atom.index)
    return out


def water_contacts(water_xyz_nm: Any, probe_xyz_nm: Any, box_nm: Sequence[float],
                   *, cutoff_nm: float) -> tuple:
    """`(minimum distance, count within cutoff)` from one probe point to a set of waters.

    **Minimum-image, which is not optional here.** The displaced centroid is 2.2 nm from the
    ligand and routinely lands outside the primary cell; measured without the wrap, a water
    across the boundary reads as 6 nm away and the site looks empty. The boxes this protocol
    builds are rectangular, so the per-axis wrap is exact rather than an approximation.

    Returns `(inf, 0)` for an empty water set rather than raising: a system with no solvent is
    a legitimate thing to ask this about in a test, and `inf` is the honest minimum distance.
    """
    import numpy as np  # noqa: PLC0415

    waters = np.asarray(water_xyz_nm, dtype=float).reshape(-1, 3)
    if waters.size == 0:
        return (float("inf"), 0)
    box = np.asarray(box_nm, dtype=float).reshape(3)
    delta = waters - np.asarray(probe_xyz_nm, dtype=float).reshape(3)
    delta -= box * np.round(delta / box)
    squared = (delta ** 2).sum(axis=1)
    return (float(np.sqrt(squared.min())),
            int(np.count_nonzero(squared <= float(cutoff_nm) ** 2)))


def site_hydration(positions_nm: Any, box_nm: Sequence[float], *, ligand_indices: Sequence[int],
                   water_oxygens: Sequence[int], displacement_nm: Sequence[float],
                   shell_nm: float = HYDRATION_SHELL_NM) -> Dict[str, Any]:
    """Waters at the **vacated** site and at the **occupied** site, from one frame.

    The two sites are the ligand centroid `x` and the displaced centroid `x + d`. **Both are
    measured, because they answer different questions and only one of them is loud.** The
    occupied site is the clash that crashes a leg; the vacated site is whether water flowed into
    the space the ligand leaves behind, which nothing in this project has ever measured and
    which biases a ΔG silently if it does not happen.

    Measured from the **centroid**, not from every ligand atom: this runs inside the sampling
    loop once per replica per cycle, and an all-atom version is ~40x the arithmetic for a
    distinction a 0.4 nm shell does not resolve. `probes/abfe_occupancy_probe.py` does the
    all-atom version, once, where the cost does not matter.
    """
    import numpy as np  # noqa: PLC0415

    positions = np.asarray(positions_nm, dtype=float)
    centroid = positions[list(ligand_indices)].mean(axis=0)
    waters = positions[list(water_oxygens)]
    vacated_min, vacated_n = water_contacts(waters, centroid, box_nm, cutoff_nm=shell_nm)
    displaced = centroid + np.asarray(displacement_nm, dtype=float).reshape(3)
    occupied_min, occupied_n = water_contacts(waters, displaced, box_nm, cutoff_nm=shell_nm)
    return {
        "vacated_waters": vacated_n,
        "vacated_min_nm": round(vacated_min, 4),
        "occupied_waters": occupied_n,
        "occupied_min_nm": round(occupied_min, 4),
    }


def closest_water(water_xyz_nm: Any, probe_xyz_nm: Any, box_nm: Sequence[float],
                  *, cutoff_nm: float) -> tuple:
    """`(minimum distance, count within cutoff)` for a SET of probe points at once.

    The all-atom form of `water_contacts`, broadcast rather than looped: ranking six candidate
    displacements over a 44-atom ligand and 45,000 waters is 12 M pairs, which numpy does in
    one pass and a Python loop does in six seconds.

    **The minimum over ligand atoms is the statistic that matters, not the mean or the count.**
    `u1` is dominated by the closest contact because Lennard-Jones repulsion goes as r^-12: on
    the measured arms box the six candidates ranked 0.103-0.767 A on minimum contact while
    their 2 A counts ran the other way, and it is the minimum that sets the energy.
    """
    import numpy as np  # noqa: PLC0415

    waters = np.asarray(water_xyz_nm, dtype=float).reshape(-1, 1, 3)
    probes = np.asarray(probe_xyz_nm, dtype=float).reshape(1, -1, 3)
    if waters.size == 0 or probes.size == 0:
        return (float("inf"), 0)
    box = np.asarray(box_nm, dtype=float).reshape(1, 1, 3)
    delta = waters - probes
    delta -= box * np.round(delta / box)
    squared = (delta ** 2).sum(axis=2)
    return (float(np.sqrt(squared.min())),
            int(np.count_nonzero(squared <= float(cutoff_nm) ** 2)))


def rank_displacement_axes(report: Any, positions_nm: Any, *, ligand_indices: Sequence[int],
                           water_oxygens: Sequence[int], displacement_nm: float,
                           cutoff_nm: float) -> List[Dict[str, Any]]:
    """The six axis-aligned displacements, best first. **Deterministic.**

    "Best" is the largest minimum ligand-to-water contact among the candidates that have ROOM,
    with the roomiest axis as the tie-break -- so when occupancy cannot separate two axes the
    answer is the one the geometry-only rule would have given, and this is a refinement of
    that rule rather than a replacement for it.

    **Room is tested PER AXIS, not with `check_box`.** `check_box` compares the shortest box
    edge with the largest solute extent, so it answers the same for every candidate; a box
    that can host the displacement along y and not along z would have had all six marked
    acceptable.

    **WHY THIS EXISTS, MEASURED (asteer row 228, the arms box of job `25448585`).** Room per
    axis read 7.643 / 7.664 / 7.172 nm -- x and y tied to **0.3 %** -- while the minimum
    contact over the six candidates ran **0.103 A to 0.767 A, a 7.48x spread**. So the
    geometry-only rule was choosing between near-identical numbers while the thing that sets
    `u1` varied by a factor whose twelfth power is 3e10. It picked `+y` on that box, which was
    second best of six **by luck**; had the x/y tie fallen the other way it would have taken
    `+x` at 0.408 A, 1.88x worse, and 1.88^12 is ~1,800 -- the order of the 1,900x actually
    observed between two boxes built from the same recipe.
    """
    import numpy as np  # noqa: PLC0415

    positions = np.asarray(positions_nm, dtype=float)
    ligand_xyz = positions[list(ligand_indices)]
    water_xyz = positions[list(water_oxygens)]
    box_nm = list(report.box_nm)
    extent = list(report.solute_extent_nm)

    out: List[Dict[str, Any]] = []
    for axis in range(3):
        room = displacement_for_nm(box_nm[axis], extent[axis], cutoff_nm)
        for sign in (1.0, -1.0):
            vector = [0.0, 0.0, 0.0]
            vector[axis] = sign * float(displacement_nm)
            nearest, n_clash = closest_water(
                water_xyz, ligand_xyz + np.asarray(vector, dtype=float), box_nm,
                cutoff_nm=CLASH_NM)
            out.append({
                "axis": f"{'+-'[sign < 0]}{'xyz'[axis]}",
                "vector_nm": [round(v, 4) for v in vector],
                "accepted": bool(room >= float(displacement_nm)),
                "room_nm": round(room, 4),
                "min_contact_nm": round(nearest, 4),
                "waters_within_clash": n_clash,
            })
    # Accepted first, then most clearance, then roomiest, then a fixed axis order so two runs
    # on the same box cannot disagree.
    order = [c["axis"] for c in out]
    out.sort(key=lambda c: (not c["accepted"], -c["min_contact_nm"], -c["room_nm"],
                            order.index(c["axis"])))
    return out
