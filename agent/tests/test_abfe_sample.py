"""Annealing and Hamiltonian replica exchange -- row 219 (d).

**`sample.py` had no test file at all before this one.** That is the shape row 220 had just
cost a GPU hour for: `rebuild_for_atm` was untested because it needed tleap, and two mutations
against it left the whole suite green. The sampling loop needs a GPU and a solvated box for the
same reason, so the parts that can be tested without one are separated out and tested here, and
the loop itself is exercised end to end on a system small enough to run in a second.
"""

from __future__ import annotations

import math
import random

import pytest

from impress_a.abfe import sample as smp

openmm = pytest.importorskip("openmm", reason="the sampling loop needs OpenMM")
unit = pytest.importorskip("openmm.unit", reason="the sampling loop needs OpenMM")


class _Rng:
    """A random source with a scripted sequence, so acceptance is checkable rather than likely."""

    def __init__(self, values):
        self._values = list(values)

    def random(self):
        return self._values.pop(0) if self._values else 1.0


def test_exchange_attempts_alternate_even_and_odd_pairs():
    """A-3: every neighbouring pair must get a turn, and no round may overlap itself.

    Attempting ALL neighbours at once is wrong rather than merely greedy: a state cannot be
    swapped twice in one round, so overlapping pairs would make the outcome depend on the order
    they happened to be visited in. The two disjoint sets alternate instead.
    """
    assert smp.exchange_pairs(0, 6) == [(0, 1), (2, 3), (4, 5)]
    assert smp.exchange_pairs(1, 6) == [(1, 2), (3, 4)]
    assert smp.exchange_pairs(2, 6) == smp.exchange_pairs(0, 6)

    # Disjoint within a round, and the union over two rounds is every neighbouring pair.
    for n in (4, 8, 22):
        for cycle in (0, 1):
            flat = [s for pair in smp.exchange_pairs(cycle, n) for s in pair]
            assert len(flat) == len(set(flat)), "a state was offered twice in one round"
        both = set(smp.exchange_pairs(0, n)) | set(smp.exchange_pairs(1, n))
        assert both == {(i, i + 1) for i in range(n - 1)}, "a pair is never tried"


def test_the_swap_cost_is_symmetric_in_the_two_replicas():
    """A-2: an asymmetric acceptance would bias the ladder and break detailed balance silently.

    Delta is defined as the cost of the swap, so exchanging which replica is called which --
    AND which state is called which, together -- must leave it unchanged.
    """
    row_a = [10.0, 12.0, 15.0, 19.0]
    row_b = [11.0, 11.5, 14.0, 20.0]
    kt = 2.5
    forward = smp.swap_delta(row_a, row_b, 1, 2, kt)
    mirrored = smp.swap_delta(row_b, row_a, 2, 1, kt)
    assert forward == pytest.approx(mirrored)

    # And it is what it says it is, computed by hand in reduced units.
    assert forward == pytest.approx(((11.5 + 15.0) - (12.0 + 14.0)) / 2.5)

    # Two replicas already in the same state cost nothing to "swap".
    assert smp.swap_delta(row_a, row_b, 2, 2, kt) == pytest.approx(0.0)


def test_a_downhill_swap_is_always_taken_and_an_uphill_one_is_taken_with_its_boltzmann_weight():
    """A-2: the Metropolis rule itself, against a scripted random source."""
    kt = 1.0
    # Downhill: state 0 prefers b and state 1 prefers a, so the swap is favourable.
    downhill_a = [5.0, 0.0]
    downhill_b = [0.0, 5.0]
    assert smp.swap_delta(downhill_a, downhill_b, 0, 1, kt) < 0
    moved, tried = smp.attempt_exchanges([0, 1], [downhill_a, downhill_b], kt, _Rng([]), 0)
    assert moved == [1, 0] and tried == [(0, 1, True)]

    # Uphill by exactly 1 kT: taken when the draw is below e^-1, refused when above.
    up_a = [0.0, 0.5]
    up_b = [0.5, 0.0]
    delta = smp.swap_delta(up_a, up_b, 0, 1, kt)
    assert delta == pytest.approx(1.0)
    taken, _ = smp.attempt_exchanges([0, 1], [up_a, up_b], kt, _Rng([math.exp(-1) - 1e-6]), 0)
    refused, _ = smp.attempt_exchanges([0, 1], [up_a, up_b], kt, _Rng([math.exp(-1) + 1e-6]), 0)
    assert taken == [1, 0]
    assert refused == [0, 1], "an uphill swap above its Boltzmann weight must be refused"


def test_the_assignment_stays_a_permutation_however_many_rounds_run():
    """Two replicas in one state, or a state with none, would corrupt every column of u_kn."""
    rng = random.Random(7)
    n = 8
    assignment = list(range(n))
    for cycle in range(200):
        rows = [[rng.gauss(0.0, 5.0) for _ in range(n)] for _ in range(n)]
        assignment, _ = smp.attempt_exchanges(assignment, rows, 2.5, rng, cycle)
        assert sorted(assignment) == list(range(n)), f"not a permutation after cycle {cycle}"


def _tiny_leg(n_states=4):
    """A two-particle ATM system and a schedule, small enough to step in a test."""
    from impress_a.abfe import atm

    system = openmm.System()
    system.addParticle(1.0)
    system.addParticle(1.0)
    bond = openmm.CustomBondForce("50.0*r^2")
    bond.addBond(0, 1, [])
    system.addForce(bond)

    force = openmm.ATMForce(
        0.0, 0.0, atm.ALPHA_PER_KJ / unit.kilojoule_per_mole,
        atm.UH_KJ * unit.kilojoule_per_mole, atm.W0_KJ * unit.kilojoule_per_mole,
        atm.UMAX_KJ * unit.kilojoule_per_mole, atm.UBCORE_KJ * unit.kilojoule_per_mole,
        atm.ACORE, 1.0)
    zero = openmm.Vec3(0.0, 0.0, 0.0) * unit.nanometer
    force.addParticle(zero, zero)
    force.addParticle(openmm.Vec3(0.3, 0.0, 0.0) * unit.nanometer, zero)
    import copy
    force.addForce(copy.deepcopy(bond))
    system.removeForce(0)
    system.addForce(force)

    # The REAL preparation pins, so the end-to-end tests exercise the shipped function rather
    # than a system that happens not to have them -- which is how the first run of this file
    # discovered `sample` crashed on their absence instead of reporting it.
    from impress_a.abfe import restraints as _r
    import openmm.app as _app
    topology = _app.Topology()
    chain = topology.addChain()
    residue = topology.addResidue("LIG", chain)
    carbon = _app.Element.getBySymbol("C")
    for _ in range(2):
        topology.addAtom("C", carbon, residue)
    _r.add_prep_restraints(system, topology, [[0.0, 0.0, 0.0], [0.3, 0.0, 0.0]])

    class _Built:
        pass

    built = _Built()
    built.system = system
    built.schedule = atm.lambda_schedule(n_states)
    built.ligand_indices = [1]
    return built


def _state_xml(tmp_path, built):
    context = openmm.Context(built.system, openmm.VerletIntegrator(1.0 * unit.femtosecond),
                             openmm.Platform.getPlatformByName("Reference"))
    context.setPositions([openmm.Vec3(0, 0, 0), openmm.Vec3(0.2, 0, 0)] * unit.nanometer)
    path = tmp_path / "equilibrated.xml"
    path.write_text(openmm.XmlSerializer.serialize(
        context.getState(getPositions=True, getVelocities=True)))

    class _In:
        equilibrated_xml = str(path)
    return _In()


def test_the_whole_loop_anneals_exchanges_and_can_be_estimated(tmp_path, monkeypatch):
    """A-1, A-5, A-6: the first end-to-end test this module has had.

    Shortened so it runs in a test rather than an hour -- the protocol constants are what is
    being short-circuited, not the code path. Everything else is the shipped loop.
    """
    from impress_a.abfe import estimate as est

    monkeypatch.setattr(smp, "ANNEAL_PS", 0.2)
    monkeypatch.setattr(smp, "EXCHANGE_PS", 0.05)
    # Two particles do not need a GPU, and asking for one costs 55 s of kernel-launch latency
    # per run of this test, measured. `sample` deliberately selects NO platform -- the device
    # is Dragon's to place (asteer rows 199, 203) -- so this is set in the ENVIRONMENT, where
    # OpenMM reads it, rather than by giving the shipped code a platform argument that would
    # let someone pin a device in process.
    monkeypatch.setenv("OPENMM_DEFAULT_PLATFORM", "Reference")

    built = _tiny_leg(4)
    leg = smp.sample(built, _state_xml(tmp_path, built), ns_per_window=0.001,
                     temperature_k=300.0, timestep_fs=1.0, seed=5)

    assert len(leg.windows) == 4
    # A-1: annealing ran, over LEG 1's OWN STATES, and the steps it took are the steps the
    # constant asks for -- not merely that the constant was copied into provenance. Setting
    # `anneal_steps = 0` left this test green until the second assertion was added.
    assert leg.provenance["anneal_ps"] == 0.2
    assert leg.provenance["anneal_seconds"] >= 0.0
    assert leg.provenance["anneal_states"] == 2, "leg 1 of a four-state ladder is two states"
    assert leg.provenance["anneal_steps_per_state"] == int(0.2 * 1000.0 / 1.0) // 2
    assert leg.provenance["sampling"] == "Hamiltonian replica exchange"
    # Asserted so a silently-ignored env var shows up as a failure rather than as a
    # test that merely got slow.
    assert leg.provenance["platform"] == "Reference"

    # A-5: mixing is REPORTED. A ladder that never exchanges looks exactly like one that did
    # -- same artifact, same window count, a free energy that is simply wrong.
    acceptance = leg.provenance["exchange_acceptance"]
    # Non-empty, and every neighbouring pair of a four-state ladder is reported: an empty dict
    # satisfied the subset and the all() vacuously, so both mutations below went unnoticed.
    assert set(acceptance) == {"0-1", "1-2", "2-3"}, "a pair was never offered, or not reported"
    assert all(0.0 <= v <= 1.0 for v in acceptance.values())
    assert 0 <= leg.provenance["replicas_visiting_every_state"] <= 4
    assert leg.provenance["cycles_discarded"] == int(
        leg.provenance["n_cycles"] * smp.EQUILIBRATION_FRACTION)

    # Every row is a full cross-evaluation, which is what makes this MBAR and not a diagonal.
    rows = leg.energies()
    assert sum(len(r) for r in rows) == sum(leg.provenance["samples_per_state"])
    for per_state in rows:
        for row in per_state:
            assert len(row) == 4

    # A-6: the artifact round-trips and the estimator reads it.
    leg.save(str(tmp_path))
    again = smp.SampledLeg.load(str(tmp_path))
    assert again.provenance["n_cycles"] == leg.provenance["n_cycles"]
    result = est.estimate(again.energies(), again.temperature_k)
    assert result.n_lambda == 4


def test_a_sample_is_filed_under_the_state_it_was_sampled_at_not_the_replica():
    """A-4, and it is the subtlest thing in this episode.

    Under exchange a replica changes state. Filing a row under the replica would pool rows
    drawn from DIFFERENT Hamiltonians into one column of `u_kn`, and MBAR would not refuse --
    it would return a confident, wrong number.

    **This test exists in this shape because the first version of it did not bite.** It
    re-implemented the filing instead of calling it, so transposing the two indices in the
    shipped loop left the whole suite green -- measured, and the same shape row 220 had just
    cost a GPU hour for. `file_rows_by_state` is a seam for exactly this.
    """
    # Replica 0 sits at state 2, replica 1 at state 0, replica 2 at state 1: every replica is
    # somewhere other than its own index, so the identity mapping cannot pass by accident.
    assignment = [2, 0, 1]
    rows = [[0.0, 0.0, 0.0], [1.0, 1.0, 1.0], [2.0, 2.0, 2.0]]
    by_state = [[] for _ in range(3)]
    smp.file_rows_by_state(by_state, rows, assignment)

    assert by_state[2] == [[0.0, 0.0, 0.0]], "replica 0 was at state 2, so its row belongs there"
    assert by_state[0] == [[1.0, 1.0, 1.0]]
    assert by_state[1] == [[2.0, 2.0, 2.0]]

    # And it accumulates rather than replacing, since every cycle files one row per state.
    smp.file_rows_by_state(by_state, rows, assignment)
    assert [len(r) for r in by_state] == [2, 2, 2]


def test_the_shipped_loop_files_through_that_seam(tmp_path, monkeypatch):
    """A-4 again, against the real loop: the seam has to be the one the sampler uses.

    A pure function nothing calls is the other half of the row 220 shape. This records every
    call the loop makes and checks the assignment handed over is the one the stepping used.
    """
    monkeypatch.setattr(smp, "ANNEAL_PS", 0.2)
    monkeypatch.setattr(smp, "EXCHANGE_PS", 0.05)
    monkeypatch.setenv("OPENMM_DEFAULT_PLATFORM", "Reference")

    seen = []
    real = smp.file_rows_by_state

    def _spy(rows_by_state, rows, assignment):
        seen.append(list(assignment))
        return real(rows_by_state, rows, assignment)

    monkeypatch.setattr(smp, "file_rows_by_state", _spy)
    built = _tiny_leg(4)
    leg = smp.sample(built, _state_xml(tmp_path, built), ns_per_window=0.001,
                     temperature_k=300.0, timestep_fs=1.0, seed=5)

    assert seen, "the loop never filed through the seam, so the seam proves nothing"
    assert len(seen) == leg.provenance["n_cycles"] - leg.provenance["cycles_discarded"]
    for assignment in seen:
        assert sorted(assignment) == list(range(4)), "a filed assignment was not a permutation"


def test_the_shortened_protocol_is_the_decision_that_was_taken():
    """The user's decision of 2026-12-17, pinned so a later edit is a visible one.

    ATM's own 10 ns a state would be 84.5 GPU-h at the measured 1,383 s/ns against a declared
    18, so the protocol is shortened rather than the cost re-declared. What is NOT shortened is
    the exchange interval -- ATM's own value, because it is cheap against a multi-ns leg.

    **AMENDED 2026-12-21 (asteer row 225, the user's decision).** ~~The annealing is not
    shortened either, at ATM's own 250 ps.~~ It is now 0.0, because job `25450725` ran arm D and
    the shipped preparation on ONE box within one job and both cleared the bar: arm D at
    `1.8897e+02` in 354 s against shipped's `7.8644e+01` in ~815 s. The anneal is ceremony, and
    a decision that moved is pinned at its new value rather than deleted -- that is what this
    test is for.
    """
    assert smp.ANNEAL_PS == 0.0, "arm D's configuration, job 25450725"
    assert smp.EXCHANGE_PS == 5.0, "ATM's own exchange interval"
    # Shortened from ATM's 50 %, because the legs are five times shorter and the annealing
    # does part of the same job.
    assert 0.0 < smp.EQUILIBRATION_FRACTION < 0.5


def test_the_shipped_preparation_is_arm_d_and_names_the_job_that_decided_it():
    """Row 225, the user's decision of 2026-12-21: disable, do not delete.

    Job `25450725` ran both preparations on one box. Arm D -- no anneal, pins HELD -- cleared at
    `1.8897e+02` in 354 s; the shipped 250 ps anneal with the pins released finished at
    `7.8644e+01` in ~815 s. Both are two orders of magnitude under the `2.9237e+04` bar, so the
    operative step is the 150 ps at lambda=1/2 and the rest is ~508 s of ceremony.

    **Both code paths are still there, and that is the decision rather than an oversight**: one
    controlled pair on one box changes a default, it does not delete tested behaviour, and no
    22-window leg has yet run with this preparation. `test_the_pins_go_on_before_annealing_…`
    still covers the release path, and `test_arm_d_holds_the_pins_…` still covers both.
    """
    assert smp.ANNEAL_PS == 0.0
    assert smp.RELEASE_PINS_BEFORE_EQUIL is False
    # The equilibration at the intermediate is what does the work, so it must NOT have moved.
    assert smp.PREP_EQUIL_PS == 150.0, "the operative step"
    assert smp.PREP_TIMESTEP_FS == 1.0, "AToM's preparation timestep"


def test_a_window_that_cannot_be_stepped_is_refused_by_name_before_any_step(tmp_path,
                                                                            monkeypatch):
    """Job `25435318`: a NaN at `integrator.step` named no replica, no state and no lambda.

    That leg spent 7 minutes -- 100 ps of equilibration and 250 ps of annealing -- to produce
    `openmm.OpenMMException: Particle coordinate is NaN`, and which end of the ladder was
    unusable had to be reconstructed afterwards by hand from the saved box. Every one of those
    windows was knowable in the seconds this guard takes.

    The threshold is lowered here rather than building a clashing system, because what is under
    test is the REFUSAL -- that it fires before stepping, names the windows, and carries their
    lambdas and direction.
    """
    monkeypatch.setattr(smp, "ANNEAL_PS", 0.2)
    monkeypatch.setattr(smp, "EXCHANGE_PS", 0.05)
    monkeypatch.setattr(smp, "MAX_START_ENERGY_KJ", 1e-9)
    monkeypatch.setenv("OPENMM_DEFAULT_PLATFORM", "Reference")

    built = _tiny_leg(4)
    with pytest.raises(smp.SamplingFailed) as caught:
        smp.sample(built, _state_xml(tmp_path, built), ns_per_window=0.001,
                   timestep_fs=1.0, seed=5, out_dir=str(tmp_path))

    message = str(caught.value)
    assert "windows cannot be stepped" in message
    # The lambdas and the direction are IN the message, because "window 5 failed" does not say
    # which leg it was on, and the two legs fail for different reasons.
    assert "L1=" in message and "L2=" in message and "dir=" in message
    # And it refused rather than stepping: no samples were written.
    assert not (tmp_path / smp.SAMPLES_FILENAME).exists()


def test_the_annealed_frame_is_saved_so_the_next_run_need_not_re_earn_it(tmp_path, monkeypatch):
    """Also job `25435318`: the annealed state was a local that went out of scope.

    Answering "did 250 ps of annealing help?" then costs another GPU hour. It costs one
    `getState` here -- and on that leg's own box two steps alone took u1 from 1.80e10 to
    8.76e9, so the question was worth being able to ask.
    """
    monkeypatch.setattr(smp, "ANNEAL_PS", 0.2)
    monkeypatch.setattr(smp, "EXCHANGE_PS", 0.05)
    monkeypatch.setenv("OPENMM_DEFAULT_PLATFORM", "Reference")

    built = _tiny_leg(4)
    smp.sample(built, _state_xml(tmp_path, built), ns_per_window=0.001, timestep_fs=1.0,
               seed=5, out_dir=str(tmp_path))
    assert (tmp_path / smp.ANNEALED_FILENAME).exists()
    text = (tmp_path / smp.ANNEALED_FILENAME).read_text()
    assert "<State" in text and "Positions" in text


def test_without_an_out_dir_nothing_is_written_to_the_working_directory(tmp_path, monkeypatch):
    """A library that writes into the CWD litters the tree of whoever imports it.

    The first version of the annealed-frame save used `out_dir or "."`, and two tests in this
    file promptly left an `abfe_annealed.xml` in the repository root. **It was caught by
    `git status`, not by a test** -- which is the whole reason this one exists.
    """
    monkeypatch.setattr(smp, "ANNEAL_PS", 0.2)
    monkeypatch.setattr(smp, "EXCHANGE_PS", 0.05)
    monkeypatch.setenv("OPENMM_DEFAULT_PLATFORM", "Reference")

    built = _tiny_leg(4)
    state_dir = tmp_path / "inputs"
    state_dir.mkdir()
    inputs = _state_xml(state_dir, built)
    work = tmp_path / "cwd"
    work.mkdir()
    monkeypatch.chdir(work)

    smp.sample(built, inputs, ns_per_window=0.001, timestep_fs=1.0, seed=5)
    assert list(work.iterdir()) == [], "no out_dir was given, so nothing may be written here"


def _prepared(tmp_path, monkeypatch):
    """Run the shipped loop on the tiny system and hand back its preparation record.

    **The record is the artifact's, not a harness's.** An earlier version of these tests
    monkey-patched `Context.setParameter` and `Integrator.step` to observe the order; they are
    SWIG proxies and it crashed the interpreter. It would also have proved the order only
    under test, while a GPU leg that prepared wrongly said nothing. `prep_sequence` is in
    provenance for that reason.
    """
    monkeypatch.setattr(smp, "ANNEAL_PS", 0.2)
    monkeypatch.setattr(smp, "EXCHANGE_PS", 0.05)
    monkeypatch.setattr(smp, "PREP_EQUIL_PS", 0.1)
    monkeypatch.setenv("OPENMM_DEFAULT_PLATFORM", "Reference")
    built = _tiny_leg(4)
    leg = smp.sample(built, _state_xml(tmp_path, built), ns_per_window=0.001,
                     timestep_fs=2.0, seed=5, out_dir=str(tmp_path))
    return leg, [tuple(e) for e in leg.provenance["prep_sequence"]]


def _at(seq, action, detail=None):
    return [i for i, (a, d) in enumerate(seq)
            if a == action and (detail is None or d == detail)]


def test_the_softcore_is_widened_for_preparation_and_restored_for_production(tmp_path,
                                                                             monkeypatch):
    """P-2. Leaving the wide softcore in place would estimate a different Hamiltonian.

    `atm.build` and `estimate` both describe the PRODUCTION softcore, so a leg sampled at the
    preparation one would be internally consistent and wrong. Nothing would error -- which is
    exactly why it needs a test.
    """
    from impress_a.abfe import atm

    _, seq = _prepared(tmp_path, monkeypatch)
    umax = [d for a, d in seq if a == "set:Umax"]
    ubcore = [d for a, d in seq if a == "set:Ubcore"]
    assert umax == [pytest.approx(atm.PREP_UMAX_KJ), pytest.approx(atm.UMAX_KJ)], \
        "widened once, restored once"
    assert ubcore == [pytest.approx(atm.PREP_UBCORE_KJ), pytest.approx(atm.UBCORE_KJ)]
    assert atm.PREP_UMAX_KJ > atm.UMAX_KJ and atm.PREP_UBCORE_KJ > atm.UBCORE_KJ

    # Widened BEFORE the anneal and restored AFTER the equilibration, not merely both present.
    assert _at(seq, "set:Umax")[0] < _at(seq, "anneal")[0]
    assert _at(seq, "set:Umax")[1] > _at(seq, "equilibrate")[0]


def test_the_pins_go_on_before_annealing_and_come_off_before_the_equilibration(tmp_path,
                                                                               monkeypatch):
    """P-3. The ORDER, not merely that both happened.

    Releasing them before the anneal would let the ligand chase the water it is clashing with,
    instead of the water moving. Holding them through the equilibration would hand production
    a solute frozen in a pose it never relaxed into.

    **The premise is now declared rather than inherited (2026-12-21).** The shipped default
    HOLDS the pins since row 225, so this test sets `RELEASE_PINS_BEFORE_EQUIL` itself. Its
    subject is unchanged and still live: the release path still exists, and if it is ever taken
    it must be taken in this order. A test that silently followed the default would have
    started asserting the opposite of its own docstring.
    """
    from impress_a.abfe import restraints as rst

    monkeypatch.setattr(smp, "RELEASE_PINS_BEFORE_EQUIL", True)
    _, seq = _prepared(tmp_path, monkeypatch)
    pins = [d for a, d in seq if a == f"set:{rst.PREP_RESTRAINT_PARAMETER}"]
    assert pins == [pytest.approx(rst.prep_restraint_k_kj()), 0.0], "on once, off once"

    on_at, off_at = _at(seq, f"set:{rst.PREP_RESTRAINT_PARAMETER}")
    anneal_at = _at(seq, "anneal")[0]
    equil_at = _at(seq, "equilibrate")[0]
    # Both stages must have ADVANCED THE CLOCK, not merely been recorded: the entry carries
    # the Context's own elapsed picoseconds, which only stepping can produce.
    assert seq[anneal_at][1] > 0.0, "the anneal recorded no simulation time"
    assert seq[equil_at][1] > 0.0, "the equilibration recorded no simulation time"
    assert on_at < anneal_at < off_at < equil_at, (
        f"wrong order: pinned at {on_at}, annealed at {anneal_at}, "
        f"released at {off_at}, equilibrated at {equil_at}")


def test_preparation_runs_at_one_femtosecond_and_production_at_two(tmp_path, monkeypatch):
    """P-4. A clash being relieved moves atoms fast; 2 fs is sized for an equilibrated box."""
    _, seq = _prepared(tmp_path, monkeypatch)
    steps = [d for a, d in seq if a == "timestep_fs"]
    assert steps == [pytest.approx(smp.PREP_TIMESTEP_FS), pytest.approx(2.0)]
    assert smp.PREP_TIMESTEP_FS < 2.0
    first, second = _at(seq, "timestep_fs")
    anneal_at = _at(seq, "anneal")[0]
    assert first < anneal_at < second, "the anneal did not run at the prep timestep"
    # And it really stepped: the clock advanced by about what was asked for, at 1 fs.
    assert seq[anneal_at][1] == pytest.approx(smp.ANNEAL_PS, rel=0.25)


def test_the_bar_leg_two_must_clear_is_derived_from_the_force_not_retyped():
    """P-5. 29,237 kJ/mol, and it must move if alpha or uh move.

    Row 218 is what retyping a constant from the reference costs, so the bar is computed from
    the softplus's own parameters.
    """
    from impress_a.abfe import atm

    assert smp.SOFTPLUS_OVERFLOW_KJ == pytest.approx(29237.0, abs=1.0)
    assert smp.SOFTPLUS_OVERFLOW_KJ == pytest.approx(
        abs(atm.UH_KJ - 709.782712893384 / atm.ALPHA_PER_KJ))
    # Measured on a real ATMForce: `inf` appeared between these two.
    assert 1.06e3 < smp.SOFTPLUS_OVERFLOW_KJ < 3.52e4


def test_the_perturbation_gap_is_reported_after_every_preparation_stage(tmp_path, monkeypatch,
                                                                        capsys):
    """P-5. Job `25435318` could say neither which window failed nor how far prep had got."""
    leg, seq = _prepared(tmp_path, monkeypatch)
    assert len([d for a, d in seq if a == "gap"]) == 4, \
        "a gap before annealing, after it, after equilibration, and at production"
    assert leg.provenance["softplus_overflow_kj"] == pytest.approx(smp.SOFTPLUS_OVERFLOW_KJ)
    assert "prep_gap_kj" in leg.provenance

    err = capsys.readouterr().err
    for stage in ("before annealing", "after annealing",
                  "after the intermediate equilibration", "at the production softcore"):
        assert stage in err, f"no gap reported {stage}"


def test_the_production_rate_is_timed_from_production_not_from_the_leg(tmp_path, monkeypatch):
    """Probe `25444989` reported 4.01 ns/day for a cycle that ran at about 80.

    `started` predates the 815 s of preparation, so the throughput line was understated
    twentyfold -- and a throughput number that silently includes setup is how the NEXT leg
    comes to be sized wrongly. `prep_seconds` and `production_seconds` are now separate, and
    the two must add up to the whole.
    """
    leg, _ = _prepared(tmp_path, monkeypatch)
    prep = leg.provenance["prep_seconds"]
    production = leg.provenance["production_seconds"]
    assert prep > 0.0 and production > 0.0
    assert prep + production == pytest.approx(leg.seconds, abs=1.0), \
        "the two clocks must account for the whole leg between them"


# ---------------------------------------------------------------------------------------
# E7: mixing and hydration -- the instrument, not the method (asteer rows 227, 228).
# ---------------------------------------------------------------------------------------


def test_traversals_count_crossings_and_not_end_touches():
    """S-1. A replica that rattles against one end has traversed nothing.

    This is the mutation the cheap version fails: counting arrivals at either end would score
    the rattler highly, and the rattler is exactly the pathology the statistic exists to find.
    """
    # Replica 0 touches state 0 four times and never reaches the far end.
    rattler = [[0], [1], [0], [1], [0], [1], [0]]
    assert smp.count_traversals(rattler, 4) == ([0], 0)

    # Replica 0 crosses 0 -> 3 (one traversal), then 3 -> 0 (a second; a round trip is two).
    crosser = [[0], [1], [2], [3], [2], [1], [0]]
    assert smp.count_traversals(crosser, 4) == ([2], 2)

    # Touching the same end twice in a row does not re-count.
    assert smp.count_traversals([[0], [0], [3], [3], [0]], 4) == ([2], 2)


def test_traversals_are_per_replica_and_sum():
    """S-1. The per-replica breakdown is what shows one replica carrying the whole statistic."""
    history = [[0, 3], [1, 2], [2, 1], [3, 0], [2, 1], [1, 2], [0, 3]]
    trips, total = smp.count_traversals(history, 4)
    assert trips == [2, 2]
    assert total == 4

    # Degenerate inputs answer rather than raise: an instrument must not be able to kill a leg.
    assert smp.count_traversals([], 4) == ([], 0)
    assert smp.count_traversals([[0, 0]], 1) == ([0, 0], 0)


def test_hydration_measures_both_sites_and_wraps_the_box():
    """S-2. The displaced site is measured at `x + d`, and the wrap is not optional.

    The displaced centroid routinely lands outside the primary cell, and a water across the
    boundary reads as a box-length away without minimum-image -- which would report the
    occupied site as empty at the exact moment it is most clashed.
    """
    from impress_a.abfe import box as bx

    box_nm = [4.0, 4.0, 4.0]
    # The ligand at the origin and the displaced point at x = -2.0, i.e. OUTSIDE the primary
    # cell -- which is the ordinary case at a 2.2 nm displacement, not a contrived one.
    # **THE TWO SITES MUST DIFFER IN BOTH COUNT AND DISTANCE.** The first version of this
    # fixture put one water 0.1 nm from each site, so measuring at `x` instead of `x + d`
    # produced identical numbers and the mutation passed the test. Two waters here, one there,
    # at different distances: now only the right site gives the right answer.
    positions = [
        [0.0, 0.0, 0.0],          # 0: ligand
        [0.1, 0.0, 0.0],          # 1: water O, 0.10 nm from the vacated site
        [0.0, 0.15, 0.0],         # 2: water O, 0.15 nm from the vacated site
        [2.15, 0.0, 0.0],         # 3: water O, 4.15 nm from x+d -- 0.15 nm AFTER the wrap
        [1.0, 1.0, 1.0],          # 4: water O, far from both
    ]
    report = bx.site_hydration(
        positions, box_nm, ligand_indices=[0], water_oxygens=[1, 2, 3, 4],
        displacement_nm=[-2.0, 0.0, 0.0])
    assert report["vacated_waters"] == 2
    assert report["vacated_min_nm"] == pytest.approx(0.1, abs=1e-6)
    # WITHOUT the wrap this reads 0: atom 3 is 4.15 nm from the displaced point in raw
    # coordinates, so the most clashed site in the system would report as empty.
    assert report["occupied_waters"] == 1
    assert report["occupied_min_nm"] == pytest.approx(0.15, abs=1e-6)

    # Measured at `x` rather than `x + d`, both counts would read the vacated site's water.
    same = bx.site_hydration(
        positions, box_nm, ligand_indices=[0], water_oxygens=[1, 2, 3],
        displacement_nm=[0.0, 0.0, 0.0])
    assert same["occupied_min_nm"] == pytest.approx(0.1, abs=1e-6)
    assert same["vacated_waters"] == same["occupied_waters"] == 2


def test_water_oxygens_exclude_hydrogens_ions_and_solute():
    """S-2. A count that included hydrogens would read 3x high and move when a water rotated."""
    from impress_a.abfe import box as bx

    class _El:
        def __init__(self, symbol):
            self.symbol = symbol

    class _Res:
        def __init__(self, name):
            self.name = name

    class _Atom:
        def __init__(self, index, resname, symbol):
            self.index, self.residue, self.element = index, _Res(resname), _El(symbol)

    class _Topo:
        def __init__(self, atoms):
            self._atoms = atoms

        def atoms(self):
            return iter(self._atoms)

    topology = _Topo([
        _Atom(0, "HOH", "O"), _Atom(1, "HOH", "H"), _Atom(2, "HOH", "H"),
        _Atom(3, "WAT", "O"),
        _Atom(4, "NA", "Na"),       # an ion: a solvent resname, but not an oxygen
        _Atom(5, "ALR", "O"),       # the ligand's own oxygen: not solvent
    ])
    assert bx.water_oxygen_indices(topology) == [0, 3]


def _short(monkeypatch):
    """The protocol constants shortened so a leg runs in a test, and nothing else."""
    monkeypatch.setattr(smp, "ANNEAL_PS", 0.2)
    monkeypatch.setattr(smp, "EXCHANGE_PS", 0.05)
    monkeypatch.setattr(smp, "PREP_EQUIL_PS", 0.05)
    monkeypatch.setenv("OPENMM_DEFAULT_PLATFORM", "Reference")


def test_the_leg_reports_traversals_and_says_when_hydration_was_not_measured(
        tmp_path, monkeypatch):
    """S-1, S-2. The instrument lands in provenance, and `[]` means CANNOT PROVE.

    The two-particle system has no prmtop, so hydration genuinely cannot be measured. **That
    must read as absent, not as a profile of zeros** -- zeros would say the sites are dry,
    which is a finding about the solvent, and this system has none.
    """
    _short(monkeypatch)
    built = _tiny_leg(4)
    leg = smp.sample(built, _state_xml(tmp_path, built), ns_per_window=0.001,
                     temperature_k=300.0, timestep_fs=1.0, seed=5)

    assert leg.provenance["site_hydration"] == [], "no topology must read as NOT MEASURED"
    assert leg.provenance["hydration_shell_nm"] > 0.0

    trips = leg.provenance["ladder_traversals_by_replica"]
    assert len(trips) == 4, "one entry per replica, so one replica carrying it all is visible"
    assert all(t >= 0 for t in trips)
    assert leg.provenance["ladder_traversals"] == sum(trips)


def test_arm_d_holds_the_pins_through_the_intermediate_equilibration(tmp_path, monkeypatch):
    """S-7. The seam row 225's missing arm needs, and it must be visible in provenance.

    Arm D is *150 ps at lambda=1/2 with the pins held*. Shipped behaviour releases them, and
    the sequence record has to distinguish the two -- otherwise the arm runs and the artifact
    cannot say which one it was.
    """
    _short(monkeypatch)
    built = _tiny_leg(4)

    monkeypatch.setattr(smp, "RELEASE_PINS_BEFORE_EQUIL", False)
    held = smp.sample(built, _state_xml(tmp_path, built), ns_per_window=0.001,
                      temperature_k=300.0, timestep_fs=1.0, seed=5)
    assert ("pins", "held") in [tuple(s) for s in held.provenance["prep_sequence"]]

    monkeypatch.setattr(smp, "RELEASE_PINS_BEFORE_EQUIL", True)
    released = smp.sample(built, _state_xml(tmp_path, built), ns_per_window=0.001,
                          temperature_k=300.0, timestep_fs=1.0, seed=5)
    assert ("pins", "released") in [tuple(s) for s in released.provenance["prep_sequence"]]


def test_hydration_summary_omits_unmeasured_windows_and_keeps_the_final_frame():
    """S-2. An unmeasured window must not read as a dry one, and a drying window must show.

    The mean alone would hide a window that started wet and dried out, which is the shape a
    far window takes if the configuration it inherited was never relaxed for its Hamiltonian.
    """
    frames = [
        {"vacated_waters": 10, "occupied_waters": 0, "occupied_min_nm": 0.05},
        {"vacated_waters": 0, "occupied_waters": 8, "occupied_min_nm": 0.31},
    ]
    summary = smp.summarise_hydration([frames, [], frames[:1]])

    # Window 1 measured nothing and is ABSENT -- not present with zeros.
    assert [h["window"] for h in summary] == [0, 2]
    assert summary[0]["vacated_waters_mean"] == 5.0
    assert summary[0]["vacated_waters_final"] == 0, "the final frame, not the mean"
    assert summary[0]["occupied_waters_final"] == 8
    assert summary[0]["occupied_min_nm_final"] == 0.31
    assert summary[0]["frames"] == 2
    assert summary[1]["frames"] == 1

    assert smp.summarise_hydration([[], []]) == []
