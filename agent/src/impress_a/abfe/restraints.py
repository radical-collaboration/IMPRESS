"""The ligand's site restraint, and the standard state that restraint defines.

**THESE ARE ONE THING, NOT TWO** (row 219, parts (b) and (c)). ATM reports

    dG_b(standard) = dG*_b + dG_site,    dG_site = -kT * ln(C_standard * V_site)

and `V_site` **is** the volume the restraint confines the ligand to. A restraint without the
correction gives a number that depends on an arbitrary tolerance; a correction without the
restraint describes a confinement that never happened. So the tolerance lives here once, and
both the force and the volume read it -- which `test_abfe_restraints.py` pins by reading the
tolerance back off the built force rather than off this module.

**WHY A 22 A DISPLACEMENT DOES NOT VIOLATE A 5 A TOLERANCE.** It looks as though it must, and
the answer is the one the whole ATM arrangement rests on: **the coordinates never move.**
`ATMForce` evaluates `u0 = U(x)` and `u1 = U(x + d)` over one shared coordinate array, and the
displacement lives inside the energy function. A force left in the **System** -- rather than
moved inside the `ATMForce` -- is evaluated once, on the real `x`, where the ligand is sitting
in its pocket in every alchemical state. AToM-OpenMM does exactly this:
`AtomUtils.addVsiteRestraintForceCMCM` ends `self.system.addForce(force)`.

Two consequences, both of which the tests assert:

1. **The restraint cancels exactly from every free-energy difference.** It adds the same
   energy to every state. It changes no ΔG, and that is not a defect -- its entire job is to
   restrict the sampled configuration space, which is to say to *define* `V_site`.
2. **It must not end up inside the `ATMForce`.** `atm.build` moves every other System force in
   there, so this one is added afterwards. A restraint that was moved in would be displaced
   with the ligand and violated by 17 A, which is the failure this paragraph began with.

**The expression is AToM's**, verbatim from `addVsiteRestraintForceCMCM`:
``(kfcm/2)*step(d12-tolcm)*(d12-tolcm)^2`` over a `CustomCentroidBondForce(2, ...)`. Note the
``k/2`` prefactor and the one-sided flat bottom.

**Two deliberate deviations from AToM, because its example is a host-guest system.** Its
`POS_RESTRAINED_ATOMS` is `0-39` -- the whole host -- and its receptor centroid is the whole
host's. For a protein, a whole-receptor centroid can sit tens of angstrom from the pocket,
making a 5 A tolerance either meaningless or permanently violated; and restraining every heavy
atom at 25 kcal/mol/A^2 would suppress the pocket dynamics the label exists to measure. So the
centroid group is the **pocket** and the positional restraints are on **Ca only**. Both are
baselines in this project's sense: defensible now, movable by a measurement.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Sequence

from .estimate import KB_KJ_PER_MOL_K, KCAL_PER_KJ

__all__ = [
    "CM_KF_KCAL_PER_MOL_A2", "CM_TOL_A", "POCKET_CUTOFF_NM", "POSRE_KF_KCAL_PER_MOL_A2",
    "POSRE_TOL_A", "RestraintReport", "add_restraints", "site_volume_a3",
    "standard_state_correction_kcal", "standard_volume_a3",
]

#: AToM's own restraint constants, in the kcal/mol-and-angstrom units its control files state
#: them in (`examples/ABFE/temoa-g1/temoa-g1_asyncre.cntl`: `CM_KF = 25.00`, `CM_TOL = 5.00`,
#: `POSRE_FORCE_CONSTANT = 25.0`, `POSRE_TOLERANCE = 0.5`). Row 218 is what writing ATM's
#: numerals into the wrong unit costs, so the unit is in every name here.
CM_KF_KCAL_PER_MOL_A2 = 25.0
#: **THE SITE.** This is the flat-bottom tolerance AND the radius of `V_site`, and it must stay
#: one number: see this module's docstring.
CM_TOL_A = 5.0
POSRE_KF_KCAL_PER_MOL_A2 = 25.0
POSRE_TOL_A = 0.5

#: Protein heavy atoms within this of any ligand atom define the pocket whose centroid the
#: ligand is restrained to. **A baseline**: 0.8 nm is a conventional first-shell pocket, and
#: what would move it is a measurement of how far the ligand centroid sits from the resulting
#: pocket centroid -- which `add_restraints` reports so the question is answerable.
POCKET_CUTOFF_NM = 0.8

#: Avogadro's number, for the standard-state volume below. Exact by the SI definition of the
#: mole since 2019, so this is a definition and not a measurement.
AVOGADRO_PER_MOL = 6.02214076e23

_ANGSTROM_PER_NM = 10.0

#: Residue names treated as solvent. **One list, used by both restraint functions**: the pocket
#: definition and the preparation pins must agree on what counts as solute, or a water would be
#: pinned by one and ignored by the other.
_SOLVENT_RESNAMES = frozenset(
    {"HOH", "WAT", "TIP", "TIP3", "NA", "CL", "K", "MG", "ZN", "SOD", "CLA"})

#: The global parameter that switches the preparation pins on. **Zero by default**, so a system
#: from `atm.build` carries the force inert and nothing is restrained unless preparation asks.
PREP_RESTRAINT_PARAMETER = "prep_posre_k"


def standard_volume_a3() -> float:
    """The volume per molecule at the 1 M standard state, cubic angstrom.

    Derived rather than written down: one litre is `1e27` cubic angstrom, and a 1 molar
    solution holds `AVOGADRO_PER_MOL` molecules in it. That gives **1660.5391 A^3**, which is
    the number the literature quotes -- but deriving it means the constant cannot drift from
    its own definition, and a reader can check it without looking anything up.
    """
    return 1.0e27 / AVOGADRO_PER_MOL


def site_volume_a3(tol_a: float = CM_TOL_A) -> float:
    """The volume the flat-bottom restraint confines the ligand centroid to, cubic angstrom.

    The restraint is zero inside `tol_a` and quadratic outside, so the accessible volume is the
    sphere of that radius. **The default is `CM_TOL_A`, the same constant the force carries**,
    and that identity is the point of this module.
    """
    return (4.0 / 3.0) * math.pi * float(tol_a) ** 3


def standard_state_correction_kcal(temperature_k: float, tol_a: float = CM_TOL_A) -> float:
    """``dG_site = -kT ln(C_standard * V_site)``, kcal/mol, to be ADDED to the transfer energy.

    **The sign, reasoned rather than recalled.** The restraint confines the ligand to `V_site`
    in the unbound leg too, where a real unbound ligand would roam the whole standard-state
    volume. That makes the computed unbound state less entropically favourable than the real
    one, so the raw transfer energy is **more negative than the truth** and the correction is
    positive whenever `V_site < V_standard` -- which it is, by a factor of about three here.

    **Checked against the paper, not against itself**: at ATM's own 4.5 A site radius and
    298.15 K this returns **+0.87 kcal/mol**, the value the ABFE paper publishes. At this
    package's 5.0 A and 300 K it is about +0.69.
    """
    ratio = site_volume_a3(tol_a) / standard_volume_a3()
    kt_kcal = KB_KJ_PER_MOL_K * float(temperature_k) * KCAL_PER_KJ
    return -kt_kcal * math.log(ratio)


class RestraintReport:
    """What was restrained, as numbers a later reader can check the choice against.

    Not a dataclass only because it is built in one place and read in two; the fields are the
    contract.
    """

    __slots__ = ("n_pocket_atoms", "n_positional_atoms", "ligand_to_pocket_a",
                 "tol_a", "kf_kcal_per_mol_a2", "posre_tol_a", "posre_kf_kcal_per_mol_a2")

    def __init__(self, **kwargs: Any) -> None:
        for name in self.__slots__:
            setattr(self, name, kwargs.get(name))

    def as_dict(self) -> Dict[str, Any]:
        return {name: getattr(self, name) for name in self.__slots__}


def _centroid(positions_nm: Sequence[Sequence[float]], indices: Sequence[int]) -> List[float]:
    if not indices:
        return [0.0, 0.0, 0.0]
    return [sum(positions_nm[i][axis] for i in indices) / len(indices) for axis in range(3)]


def add_restraints(
    system: Any,
    topology: Any,
    positions_nm: Sequence[Sequence[float]],
    ligand_indices: Sequence[int],
    *,
    tol_a: float = CM_TOL_A,
    kf_kcal_per_mol_a2: float = CM_KF_KCAL_PER_MOL_A2,
    posre_tol_a: float = POSRE_TOL_A,
    posre_kf_kcal_per_mol_a2: float = POSRE_KF_KCAL_PER_MOL_A2,
    pocket_cutoff_nm: float = POCKET_CUTOFF_NM,
) -> RestraintReport:
    """Add the site restraint and the receptor positional restraints, in place.

    **CALL THIS AFTER `atm.build` HAS MOVED ITS FORCES INTO THE `ATMForce`.** Everything else
    belongs inside that force; these two must not be, or they would be displaced along with
    the ligand. `atm.build` does call it in the right order, and a test asserts the result.

    Returns what was restrained, including **how far the ligand centroid sits from the pocket
    centroid** -- the number that says whether the pocket definition is any good, since a value
    near `tol_a` would mean the restraint is pulling from the first step rather than only when
    the ligand tries to leave.
    """
    import openmm  # noqa: PLC0415
    from openmm import unit  # noqa: PLC0415

    ligand = set(int(i) for i in ligand_indices)
    if not ligand:
        raise ValueError("a site restraint needs the ligand's particles and was given none")

    # The pocket: protein heavy atoms near the ligand. Water, ions and the ligand itself are
    # excluded -- a pocket centroid that included the solvent would follow the solvent.
    solvent = _SOLVENT_RESNAMES
    atoms = list(topology.atoms())
    cutoff2 = float(pocket_cutoff_nm) ** 2
    lig_positions = [positions_nm[i] for i in sorted(ligand)]

    pocket: List[int] = []
    calphas: List[int] = []
    for atom in atoms:
        index = atom.index
        if index in ligand or atom.residue.name.upper() in solvent:
            continue
        if getattr(atom.element, "symbol", "H") == "H":
            continue
        if atom.name == "CA":
            calphas.append(index)
        here = positions_nm[index]
        for other in lig_positions:
            d2 = sum((here[a] - other[a]) ** 2 for a in range(3))
            if d2 <= cutoff2:
                pocket.append(index)
                break

    if not pocket:
        raise ValueError(
            f"no receptor heavy atom lies within {pocket_cutoff_nm} nm of the ligand, so there "
            "is no pocket to restrain to. Either the ligand is not bound in this structure or "
            "the topology's residue naming is not what this function assumes"
        )

    # AToM's own expression, verbatim from `AtomUtils.addVsiteRestraintForceCMCM`. The `k/2`
    # prefactor and the one-sided `step` are theirs; `d12 >= 0` makes `step(d-tol)*(d-tol)^2`
    # the same thing as `max(0, d-tol)^2`.
    force = openmm.CustomCentroidBondForce(
        2, "(kfcm/2)*step(d12-tolcm)*(d12-tolcm)^2; "
           "d12=sqrt((x1-x2)^2+(y1-y2)^2+(z1-z2)^2)")
    force.addPerBondParameter("kfcm")
    force.addPerBondParameter("tolcm")
    force.addGroup(sorted(ligand))
    force.addGroup(sorted(pocket))
    # kcal/mol/A^2 -> kJ/mol/nm^2 is x 4.184 x 100; A -> nm is / 10.
    force.addBond([0, 1], [float(kf_kcal_per_mol_a2) * 4.184 * 100.0,
                           float(tol_a) / _ANGSTROM_PER_NM])
    system.addForce(force)

    # The receptor's lab frame. ATM's displacement is a LAB-FRAME vector, so a receptor free to
    # rotate would point it somewhere other than out of the pocket -- which is what these are
    # for, and why Ca alone is enough.
    posre = openmm.CustomExternalForce(
        "(fc/2)*step(dist-tol)*(dist-tol)^2; "
        "dist=periodicdistance(x,y,z,x0,y0,z0)")
    for name in ("fc", "tol", "x0", "y0", "z0"):
        posre.addPerParticleParameter(name)
    for index in calphas:
        x, y, z = positions_nm[index]
        posre.addParticle(index, [float(posre_kf_kcal_per_mol_a2) * 4.184 * 100.0,
                                  float(posre_tol_a) / _ANGSTROM_PER_NM,
                                  float(x), float(y), float(z)])
    if posre.getNumParticles():
        system.addForce(posre)

    lig_c = _centroid(positions_nm, sorted(ligand))
    pocket_c = _centroid(positions_nm, pocket)
    separation_a = math.dist(lig_c, pocket_c) * _ANGSTROM_PER_NM

    return RestraintReport(
        n_pocket_atoms=len(pocket),
        n_positional_atoms=posre.getNumParticles(),
        ligand_to_pocket_a=round(separation_a, 4),
        tol_a=float(tol_a),
        kf_kcal_per_mol_a2=float(kf_kcal_per_mol_a2),
        posre_tol_a=float(posre_tol_a),
        posre_kf_kcal_per_mol_a2=float(posre_kf_kcal_per_mol_a2),
    )


def add_prep_restraints(system: Any, topology: Any, positions_nm: Sequence[Sequence[float]],
                        *, kf_kcal_per_mol_a2: float = POSRE_KF_KCAL_PER_MOL_A2,
                        tol_a: float = POSRE_TOL_A) -> int:
    """Pin EVERY non-solvent heavy atom, so that during preparation only the solvent moves.

    Returns the number of atoms pinned.

    **This is the mechanism AToM's preparation relies on and ours did not have.** The displaced
    ligand starts on top of a water molecule, and the job of preparation is to get that water
    out of the way. If the ligand and receptor are free while it happens, they relax toward the
    water instead -- the clash is relieved by the solute moving, which is the one thing that
    must not change, because `u0` is supposed to stay the bound state. Pinning both and letting
    the solvent reorganise is what makes the relaxation go the right way.

    AToM does this through `POS_RESTRAINED_ATOMS`, which `abfe_structprep.massage_keywords`
    overrides to *every atom in a residue that is not solvent*, for minimisation, thermalization
    AND annealing -- then restores the original value before the lambda=1/2 equilibration.

    **The force constant is a GLOBAL PARAMETER, zero by default.** So `atm.build` can add this
    force unconditionally and the system it returns is unrestrained until preparation switches
    it on; a caller who never prepares gets exactly the system they got before. Releasing the
    pins is then one `setParameter` rather than a system rebuild, which matters because the
    whole leg runs in one `Context`.

    The flat-bottom form is the same one `add_restraints` uses for the C-alphas -- see there
    for the provenance note, which applies equally here.
    """
    import openmm  # noqa: PLC0415

    pinned = []
    for atom in topology.atoms():
        if atom.residue.name.upper() in _SOLVENT_RESNAMES:
            continue
        element = getattr(atom, "element", None)
        if element is None or getattr(element, "symbol", "") == "H":
            continue
        pinned.append(atom.index)

    force = openmm.CustomExternalForce(
        f"({PREP_RESTRAINT_PARAMETER}/2)*step(dist-tol)*(dist-tol)^2; "
        "dist=periodicdistance(x,y,z,x0,y0,z0)")
    force.addGlobalParameter(PREP_RESTRAINT_PARAMETER, 0.0)
    for name in ("tol", "x0", "y0", "z0"):
        force.addPerParticleParameter(name)
    tol_nm = float(tol_a) / _ANGSTROM_PER_NM
    for index in pinned:
        x, y, z = positions_nm[index]
        force.addParticle(index, [tol_nm, float(x), float(y), float(z)])
    if force.getNumParticles():
        system.addForce(force)
    return len(pinned)


def prep_restraint_k_kj(kf_kcal_per_mol_a2: float = POSRE_KF_KCAL_PER_MOL_A2) -> float:
    """The preparation pin's force constant in OpenMM's units, kJ/mol/nm^2.

    Named rather than inlined because two places need the same number -- the value preparation
    switches on, and the test that checks preparation switched on the right one.
    """
    return float(kf_kcal_per_mol_a2) * 4.184 * _ANGSTROM_PER_NM ** 2
