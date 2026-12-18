"""The site restraint and the standard state it defines -- row 219 (b) and (c).

**These are one thing.** `V_site` is the volume the restraint confines the ligand to, so the
flat-bottom tolerance and the standard-state correction must read the same constant. The test
that matters most here reads the tolerance back **off the built force**, not off the module,
so a correction computed from a different number cannot pass.
"""

from __future__ import annotations

import math

import pytest

from impress_a.abfe import restraints as rst

openmm = pytest.importorskip("openmm", reason="the restraints build OpenMM forces")
unit = pytest.importorskip("openmm.unit", reason="the restraints build OpenMM forces")


class _Element:
    def __init__(self, symbol):
        self.symbol = symbol


class _Residue:
    def __init__(self, name):
        self.name = name


class _Atom:
    def __init__(self, index, name, resname, symbol):
        self.index = index
        self.name = name
        self.residue = _Residue(resname)
        self.element = _Element(symbol)


class _Topology:
    """The three attributes `add_restraints` reads, and nothing else."""

    def __init__(self, atoms):
        self._atoms = atoms

    def atoms(self):
        return iter(self._atoms)


def _two_group_system(pocket_name="C"):
    """One ligand particle and two pocket particles, close enough to be a pocket."""
    system = openmm.System()
    for _ in range(3):
        system.addParticle(12.0)
    topology = _Topology([
        _Atom(0, "C1", "LIG", "C"),
        _Atom(1, pocket_name, "ALA", "C"),
        _Atom(2, pocket_name, "ALA", "C"),
    ])
    # Pocket centroid at x = 0.4 nm, ligand at the origin: inside POCKET_CUTOFF_NM.
    positions = [[0.0, 0.0, 0.0], [0.4, 0.1, 0.0], [0.4, -0.1, 0.0]]
    return system, topology, positions


def test_the_standard_state_correction_reproduces_the_papers_published_value():
    """R-1: checked against ATM's paper, not against this package.

    The ABFE paper publishes `dG_site = 0.87 kcal/mol` for a 4.5 angstrom site radius. That is
    an external number: it was not used to derive anything here, and the formula
    `-kT ln(C* V_site)` plus a sphere volume has to land on it.
    """
    assert rst.standard_state_correction_kcal(298.15, 4.5) == pytest.approx(0.87, abs=0.005)

    # And the standard volume is DERIVED, not written down -- 1 litre is 1e27 cubic angstrom
    # and a 1 M solution holds Avogadro's number of molecules in it.
    assert rst.standard_volume_a3() == pytest.approx(1660.5391, abs=1e-3)
    assert rst.site_volume_a3(4.5) == pytest.approx((4.0 / 3.0) * math.pi * 4.5 ** 3)

    # Positive, and the reason is physical: the restraint confines the ligand to V_site in the
    # UNBOUND leg too, where a real one would roam the whole standard-state volume.
    assert rst.standard_state_correction_kcal(300.0) > 0.0
    assert rst.site_volume_a3() < rst.standard_volume_a3()


def test_the_tolerance_and_the_correction_read_the_same_constant():
    """R-2: the one coupling this episode exists to hold.

    A restraint whose tolerance drifted from the volume used in the correction would report a
    binding free energy for a site it never confined the ligand to, and **nothing downstream
    could detect it** -- the number would simply be wrong by a constant. So the tolerance is
    read back off the built force and the volume is computed from *that*.
    """
    system, topology, positions = _two_group_system()
    report = rst.add_restraints(system, topology, positions, [0])

    centroid = [f for f in system.getForces()
                if isinstance(f, openmm.CustomCentroidBondForce)]
    assert len(centroid) == 1
    _, params = centroid[0].getBondParameters(0)
    kf_kj_nm2, tol_nm = params
    tol_a_from_force = tol_nm * 10.0

    assert tol_a_from_force == pytest.approx(rst.CM_TOL_A)
    assert report.tol_a == pytest.approx(tol_a_from_force)
    assert rst.site_volume_a3() == pytest.approx(
        (4.0 / 3.0) * math.pi * tol_a_from_force ** 3), (
        "the correction's V_site and the force's flat bottom have come apart")
    # kcal/mol/A^2 -> kJ/mol/nm^2 is x 4.184 x 100.
    assert kf_kj_nm2 == pytest.approx(rst.CM_KF_KCAL_PER_MOL_A2 * 4.184 * 100.0)


def test_the_flat_bottom_is_flat_inside_the_tolerance_and_quadratic_outside():
    """R-5: three distances, against the expression AToM publishes.

    AToM's form is `(kfcm/2)*step(d12-tolcm)*(d12-tolcm)^2`, so the prefactor is k/2 and the
    bottom is one-sided. Getting the prefactor wrong is a factor of two in a restraint that
    never shows up in a free energy -- see the cancellation test -- so it would never be caught
    downstream.
    """
    system, topology, positions = _two_group_system()
    rst.add_restraints(system, topology, positions, [0])
    context = openmm.Context(system, openmm.VerletIntegrator(1.0 * unit.femtosecond),
                             openmm.Platform.getPlatformByName("Reference"))

    def energy_at(separation_nm):
        # Pocket centroid stays at x = 0.4; move the ligand to set the separation.
        context.setPositions([[0.4 - separation_nm, 0.0, 0.0],
                              [0.4, 0.1, 0.0], [0.4, -0.1, 0.0]] * unit.nanometer)
        return (context.getState(getEnergy=True).getPotentialEnergy()
                .value_in_unit(unit.kilojoule_per_mole))

    kf = rst.CM_KF_KCAL_PER_MOL_A2 * 4.184 * 100.0
    tol = rst.CM_TOL_A / 10.0
    assert energy_at(0.3) == pytest.approx(0.0, abs=1e-9), "flat inside the tolerance"
    assert energy_at(tol) == pytest.approx(0.0, abs=1e-6), "and zero AT the tolerance"
    for d in (0.7, 1.0):
        assert energy_at(d) == pytest.approx(0.5 * kf * (d - tol) ** 2, rel=1e-6)
    # The k/2 prefactor, stated as its own assertion so a factor of two fails by name.
    assert energy_at(0.7) == pytest.approx(209.2, rel=1e-4)


def test_the_positional_restraints_are_on_c_alpha_only():
    """A deliberate deviation from AToM, whose example restrains all 40 of its host's atoms.

    Restraining every heavy atom of a protein at 25 kcal/mol/A^2 would suppress the pocket
    dynamics the label exists to measure. The purpose is narrower: ATM's displacement is a
    LAB-FRAME vector, so the receptor must not rotate out from under it.
    """
    system, topology, positions = _two_group_system(pocket_name="CA")
    report = rst.add_restraints(system, topology, positions, [0])
    external = [f for f in system.getForces() if isinstance(f, openmm.CustomExternalForce)]
    assert len(external) == 1
    assert external[0].getNumParticles() == 2 == report.n_positional_atoms

    # With no CA at all there is nothing to anchor, and the force is omitted rather than added
    # empty -- an empty CustomExternalForce would be a silent no-op in the System.
    system2, topology2, positions2 = _two_group_system(pocket_name="C")
    report2 = rst.add_restraints(system2, topology2, positions2, [0])
    assert report2.n_positional_atoms == 0
    assert not [f for f in system2.getForces() if isinstance(f, openmm.CustomExternalForce)]


def test_a_ligand_with_no_pocket_refuses_rather_than_restraining_to_nothing():
    """An empty centroid group is not a weaker restraint, it is an undefined one."""
    system, topology, _ = _two_group_system()
    far = [[0.0, 0.0, 0.0], [9.0, 0.0, 0.0], [9.0, 0.2, 0.0]]
    with pytest.raises(ValueError, match="no receptor heavy atom"):
        rst.add_restraints(system, topology, far, [0])
    with pytest.raises(ValueError, match="ligand"):
        rst.add_restraints(system, topology, far, [])


def test_the_preparation_pins_cover_every_non_solvent_heavy_atom_and_nothing_else():
    """P-1. The solute is pinned so that during preparation only the SOLVENT moves.

    If the ligand and receptor were free, the clash with the displaced ligand would be relieved
    by the solute moving -- which is the one thing that must not change, because `u0` is
    supposed to stay the bound state.
    """
    app = pytest.importorskip("openmm.app")

    topology = app.Topology()
    chain = topology.addChain()
    carbon = app.Element.getBySymbol("C")
    hydrogen = app.Element.getBySymbol("H")
    oxygen = app.Element.getBySymbol("O")
    protein = topology.addResidue("ALA", chain)
    topology.addAtom("CA", carbon, protein)
    topology.addAtom("HA", hydrogen, protein)          # hydrogen: not pinned
    ligand = topology.addResidue("ALR", chain)
    topology.addAtom("C1", carbon, ligand)
    water = topology.addResidue("HOH", chain)
    topology.addAtom("O", oxygen, water)               # solvent: not pinned
    ion = topology.addResidue("NA", chain)
    topology.addAtom("NA", carbon, ion)                # solvent: not pinned

    system = openmm.System()
    for _ in range(topology.getNumAtoms()):
        system.addParticle(1.0)
    positions = [[0.0, 0.0, 0.0]] * topology.getNumAtoms()

    pinned = rst.add_prep_restraints(system, topology, positions)
    assert pinned == 2, "the protein CA and the ligand carbon, and only those"

    forces = [system.getForce(i) for i in range(system.getNumForces())]
    external = [f for f in forces if isinstance(f, openmm.CustomExternalForce)]
    assert len(external) == 1
    assert external[0].getNumParticles() == 2
    # The LIGAND is pinned too, which is the part that is easy to get wrong: it must not chase
    # the water it is clashing with.
    assert sorted(external[0].getParticleParameters(i)[0] for i in range(2)) == [0, 2]


def test_the_preparation_pins_are_inert_until_switched_on():
    """P-1. `atm.build` adds this force unconditionally, so its default must change nothing.

    A system from `build` has to be exactly as unrestrained as it was before the force existed,
    or every caller that does not prepare silently gets a restrained system.
    """
    app = pytest.importorskip("openmm.app")

    topology = app.Topology()
    chain = topology.addChain()
    residue = topology.addResidue("ALR", chain)
    topology.addAtom("C1", app.Element.getBySymbol("C"), residue)
    system = openmm.System()
    system.addParticle(1.0)
    rst.add_prep_restraints(system, topology, [[0.0, 0.0, 0.0]])

    force = [system.getForce(i) for i in range(system.getNumForces())][0]
    names = {force.getGlobalParameterName(i): force.getGlobalParameterDefaultValue(i)
             for i in range(force.getNumGlobalParameters())}
    assert names == {rst.PREP_RESTRAINT_PARAMETER: 0.0}

    # And a displaced atom costs nothing while the parameter is zero.
    context = openmm.Context(system, openmm.VerletIntegrator(1.0),
                             openmm.Platform.getPlatformByName("Reference"))
    context.setPositions([openmm.Vec3(5.0, 5.0, 5.0)])
    energy = context.getState(getEnergy=True).getPotentialEnergy()
    assert energy.value_in_unit(energy.unit) == pytest.approx(0.0)

    # Switched on, the same displacement costs something.
    context.setParameter(rst.PREP_RESTRAINT_PARAMETER,
                         rst.prep_restraint_k_kj())
    energy = context.getState(getEnergy=True).getPotentialEnergy()
    assert energy.value_in_unit(energy.unit) > 1.0


def test_the_pin_force_constant_is_atoms_own_number_in_openmms_units():
    """25 kcal/mol/A^2 is AToM's `POSRE_FORCE_CONSTANT`; OpenMM wants kJ/mol/nm^2."""
    assert rst.POSRE_KF_KCAL_PER_MOL_A2 == 25.0
    assert rst.prep_restraint_k_kj() == pytest.approx(25.0 * 4.184 * 100.0)
