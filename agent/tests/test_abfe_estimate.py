"""The free-energy estimator, checked against an answer it did not produce.

**D-3 is the point of this file.** An estimator verified only by its own output being finite is
not verified: `0.0` is finite, passes most bounds, and a `dg_abfe` of 0.0 reads as a 0 kcal/mol
binder. So the test below builds a system whose free energy differences are known **in closed
form**, samples it exactly, and asks MBAR to recover them.

The analytic case is a chain of harmonic oscillators. For `U_k(x) = (1/2) k_k x^2`, the
configurational partition function is `sqrt(2 pi / (beta k_k))`, so

    F_k = -(1/(2 beta)) ln(2 pi / (beta k_k))   and   F_j - F_i = (1/(2 beta)) ln(k_j / k_i).

That difference depends on nothing this package computes, which is what makes it a check rather
than a restatement. Sampling is exact (`numpy.random.normal` at each state's own width), so any
disagreement is the estimator's.
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from impress_a.abfe import estimate as est  # noqa: E402

pytest.importorskip("numpy")
np = pytest.importorskip("numpy")


def _harmonic_samples(force_constants, n_samples, temperature_k, seed=11):
    """Exact samples from each state, cross-evaluated at every state.

    Returns the `[window][sample][state]` shape the sampler writes, so this test exercises the
    SAME entry point the real leg does rather than a tidier one beside it.
    """
    rng = np.random.default_rng(seed)
    beta = 1.0 / (est.KB_KJ_PER_MOL_K * temperature_k)
    out = []
    for k_sampled in force_constants:
        sigma = math.sqrt(1.0 / (beta * k_sampled))
        xs = rng.normal(0.0, sigma, n_samples)
        rows = [[0.5 * k * x * x for k in force_constants] for x in xs]
        out.append(rows)
    return out


def _analytic_differences(force_constants, temperature_k):
    """`F_j - F_0` in kJ/mol, from the closed form. Independent of `impress_a`."""
    beta = 1.0 / (est.KB_KJ_PER_MOL_K * temperature_k)
    k0 = force_constants[0]
    return [0.5 / beta * math.log(k / k0) for k in force_constants]


def test_the_estimator_recovers_a_free_energy_it_did_not_compute():
    """D-3: MBAR against the harmonic-oscillator closed form.

    **The tolerance is a statistical one and is stated, not tuned.** 4000 exact samples per
    state over five states recovers the end-to-end difference to well inside 0.05 kJ/mol in
    practice; 0.15 is a few times that, loose enough not to flake and far tighter than the
    ~1 kcal/mol (4.2 kJ/mol) that would make a binding free energy meaningless.
    """
    pytest.importorskip("pymbar")
    temperature = 300.0
    constants = [10.0, 14.0, 20.0, 28.0, 40.0]
    energies = _harmonic_samples(constants, 4000, temperature)

    result = est.estimate(energies, temperature)

    expected_kj = _analytic_differences(constants, temperature)[-1]
    # `dg_abfe` is the NEGATIVE of the end-to-end difference (binding, not removal), and in
    # kcal/mol. Undoing both here rather than comparing a pre-converted number keeps the sign
    # convention itself under test: an estimator that flipped it would otherwise pass.
    measured_kj = -result.dg_kcal / est.KCAL_PER_KJ

    assert result.dg_kcal is not None, result.refused
    assert abs(measured_kj - expected_kj) < 0.15, (
        f"MBAR recovered {measured_kj:.4f} kJ/mol where the closed form gives "
        f"{expected_kj:.4f}; the estimator and the analytic answer disagree"
    )
    assert result.sem_kcal is not None and result.sem_kcal > 0, (
        "an estimate with no uncertainty is not an estimate"
    )
    assert result.n_lambda == len(constants)


def test_the_sign_convention_is_binding_not_removal():
    """A ligand that is HARDER to hold at the end state must not read as a better binder.

    The convention is the easy thing to get silently wrong, and nothing downstream would
    notice: `dg_abfe` feeds supersession as `dg_corrected`, where a flipped sign turns the
    best binder in a round into the worst and the campaign still runs.
    """
    pytest.importorskip("pymbar")
    temperature = 300.0
    constants = [10.0, 20.0, 40.0]
    result = est.estimate(_harmonic_samples(constants, 3000, temperature), temperature)

    # Removal costs free energy here (F rises with k), so binding -- its negative -- is
    # negative. Asserting the SIGN against the closed form's direction, not against a stored
    # number from a previous run of this same code.
    expected_removal = _analytic_differences(constants, temperature)[-1]
    assert expected_removal > 0, "the fixture is meant to make removal cost free energy"
    assert result.dg_kcal < 0, (
        f"removal costs {expected_removal:.3f} kJ/mol, so binding must be negative; got "
        f"{result.dg_kcal:.4f} kcal/mol"
    )


def test_overlap_falls_when_the_windows_are_pulled_apart():
    """`min_window_overlap` must respond to the thing it claims to measure.

    The integrity gate demotes a leg below 0.1, so a figure that did not move with window
    spacing would be a gate on a constant. Two schedules over the same states: one tightly
    spaced, one with a large jump in the middle.
    """
    pytest.importorskip("pymbar")
    temperature = 300.0
    close = est.estimate(_harmonic_samples([10.0, 11.0, 12.0], 3000, temperature), temperature)
    far = est.estimate(_harmonic_samples([10.0, 400.0, 16000.0], 3000, temperature), temperature)

    assert close.min_window_overlap is not None and far.min_window_overlap is not None
    assert far.min_window_overlap < close.min_window_overlap, (
        f"overlap did not fall when the windows were pulled apart: "
        f"{far.min_window_overlap:.4f} vs {close.min_window_overlap:.4f}"
    )
    assert len(close.neighbour_overlaps) == 2, "one overlap per adjacent pair"


def test_a_window_with_no_samples_is_refused_rather_than_averaged_away():
    """A leg that lost a window has not measured a free energy over that window."""
    pytest.importorskip("pymbar")
    energies = _harmonic_samples([10.0, 14.0, 20.0], 200, 300.0)
    energies[1] = []
    with pytest.raises(est.EstimatorRefused) as caught:
        est.estimate(energies, 300.0)
    assert "did not run" in str(caught.value)


def test_metrics_omit_what_was_not_measured_rather_than_defaulting_it():
    """OMITTED, never defaulted -- 0.0 passes most bounds and reads as a 0 kcal/mol binder."""
    empty = est.FreeEnergyEstimate(n_lambda=8, refused="nothing ran")
    metrics = empty.as_metrics()
    assert "dg_abfe" not in metrics and "dg_sem" not in metrics
    assert "min_window_overlap" not in metrics
    assert metrics["n_lambda"] == 8.0, (
        "the window count is known even when the estimate is not, and omitting it would lose "
        "the one fact that says how the leg was configured"
    )


def test_the_estimator_names_pymbar_and_the_version_it_actually_loaded():
    """D-4: the version is READ from the package, never copied from the pin.

    A figure taken from `delta_env_setup.sh` would make the script and the environment agree
    by construction while proving nothing about what is installed.
    """
    pytest.importorskip("pymbar")
    result = est.estimate(_harmonic_samples([10.0, 14.0], 500, 300.0), 300.0)
    assert result.provenance["estimator"] == "pymbar.MBAR"
    version = result.provenance["pymbar_version"]
    assert version not in ("", "unknown", "absent"), f"unusable version string {version!r}"

    import pymbar

    assert version == pymbar.__version__


def test_the_physical_constants_are_pinned_to_values_from_outside_this_package():
    """The analytic case above is independent of MBAR but NOT of these two numbers.

    **Measured, not supposed** (2026-12-16, D-6): mutating `KCAL_PER_KJ` to `1/4.0` and
    `KB_KJ_PER_MOL_K` to `0.0083` left every other test in this file passing. Both cancel:
    the harmonic fixture draws its samples at `beta` built from the package's own `KB`, and
    `test_..._recovers_a_free_energy...` undoes `dg_kcal` with the package's own
    `KCAL_PER_KJ`, so an error in either appears on both sides of the comparison.

    A free energy carries units; a `dg_abfe` reported in the wrong ones is wrong by a factor
    nothing downstream would question. So the constants are pinned here against literals
    written from outside the package -- CODATA's gas constant and the thermochemical
    calorie, which is EXACTLY 4.184 J by definition -- and this is the only test in the file
    that would catch a typo in them.
    """
    assert est.KCAL_PER_KJ == pytest.approx(1.0 / 4.184, rel=1e-12), (
        "the thermochemical calorie is exactly 4.184 J; this is a definition, not a "
        "measurement, so there is no tolerance to argue about"
    )
    # R = 8.314462618 J/(mol K) (CODATA 2018), i.e. 0.008314462618 kJ/(mol K).
    assert est.KB_KJ_PER_MOL_K == pytest.approx(0.008314462618, rel=1e-9), (
        "the molar gas constant decides every beta in this module, and the harmonic fixture "
        "cannot catch an error in it because it uses the same value"
    )


def _shifted(samples, offsets_kj):
    """Add a per-STATE constant to every cross-evaluation. Returns the same nested shape.

    A constant added to state `k`'s energy shifts `F_k` by exactly that constant and leaves
    state `k`'s Boltzmann distribution untouched -- so the analytic answer stays closed-form
    while the free energies move as far apart as we like. That is the structure a real ATM leg
    has and the harmonic chain alone cannot produce: pulling the force constants apart to widen
    `F` also destroys the overlap, whereas an ATM window's perturbation energy is nearly a
    constant offset (measured: job `25418364`'s W varied by 2-3 kT about 74.8).
    """
    return [[[e + off for e, off in zip(row, offsets_kj)] for row in window]
            for window in samples]


def test_the_estimator_starts_when_the_windows_are_tens_of_kT_apart():
    """E-2: the scale a real leg actually has, which no fixture in this file reached.

    **Why this test exists, measured (job `25418364`).** pymbar starts its solver at
    `f_k = 0`. Every other fixture here separates `F` by at most **3.69 kT** (`k = 10, 400,
    16000`), so zero was always already close to the answer. That job's eight windows sat
    **10.685 kT** apart, and at `f = 0` state 0 took the entire weight while states 1-7
    underflowed -- `sum_n W_nk = [7.999802, 1.97e-04, 0, 0, 0, 0, 0, 0]`, gradient norm
    `26.4568`, both reproducing pymbar's own reported figures. The solver moved by exactly
    `0.0` and the estimate raised.

    So the gap was never a missing assertion; it was that **no fixture was at the scale of the
    instrument's own input**. This one is, and it stays analytic: the force constants give the
    closed-form `ln(k_j/k_i)` term and the offsets give the rest, exactly.
    """
    pytest.importorskip("pymbar")
    temperature = 300.0
    kt_kj = est.KB_KJ_PER_MOL_K * temperature
    force_constants = [10.0, 10.5, 11.0, 11.5, 12.0, 12.5, 13.0, 13.5]
    # Job 25418364's own measured neighbour gap, in kT, turned into a constant per state.
    offsets_kj = [i * 10.685 * kt_kj for i in range(len(force_constants))]
    assert (offsets_kj[-1] - offsets_kj[0]) / kt_kj == pytest.approx(74.795, abs=0.01), (
        "the fixture must reproduce the real leg's 74.8 kT span, or it is not testing the "
        "condition that broke"
    )

    samples = _shifted(_harmonic_samples(force_constants, 400, temperature),
                       offsets_kj)
    result = est.estimate(samples, temperature)

    # F_last - F_0 = (1/2beta) ln(k_last/k_0) + (offset_last - offset_0), in kJ/mol.
    expected_removal_kj = (_analytic_differences(force_constants, temperature)[-1]
                           + offsets_kj[-1] - offsets_kj[0])
    expected_dg_kcal = -expected_removal_kj * est.KCAL_PER_KJ
    assert result.dg_kcal is not None, "the estimate was refused at a scale it must handle"
    assert result.dg_kcal == pytest.approx(expected_dg_kcal, abs=0.1), (
        f"recovered {result.dg_kcal:.3f} kcal/mol against the closed form "
        f"{expected_dg_kcal:.3f}; the windows are {(offsets_kj[1] - offsets_kj[0]) / kt_kj:.3f} "
        f"kT apart, which is where pymbar's f_k = 0 start fails"
    )
    # The states share a distribution by construction, so the overlap must be healthy -- this
    # is what distinguishes "MBAR could not start" from "these windows do not overlap".
    assert result.min_window_overlap is not None
    assert result.min_window_overlap > 0.1, (
        f"min_window_overlap {result.min_window_overlap:.4f} on states that share a "
        "distribution; a poor figure here would mean the fixture, not the estimator"
    )


def test_pymbars_own_failure_crosses_back_as_this_packages_refusal():
    """E-3: a leg that cannot be estimated REFUSES by name instead of raising pymbar's type.

    **The exit code is the point.** `abfe.__main__` sorts exceptions by TYPE into exit 3
    (refused) and exit 4 (crashed), and job `25418364` returned **4 with a traceback** for a
    condition this module can describe perfectly well. A `ParameterError` escaping from here
    is a crash as far as the adapter is concerned.

    The case below is genuinely unestimable rather than merely hard: two harmonic states whose
    widths differ by ten orders of magnitude share no configuration space at all, so BAR cannot
    seed it and MBAR cannot solve it. That is the honest answer, and saying so beats returning
    a number.
    """
    pytest.importorskip("pymbar")
    with pytest.raises(est.EstimatorRefused) as caught:
        est.estimate(_harmonic_samples([1.0, 1e20], 200, 300.0), 300.0)

    message = str(caught.value)
    assert "pymbar said" in message, "the refusal must carry what pymbar actually reported"
    assert "min_window_overlap" in message, (
        "the refusal must name the figure that distinguishes 'no shared configuration space' "
        "from 'not converged yet', because pymbar's own message blames the latter"
    )
    assert caught.value.__cause__ is not None, (
        "the original pymbar exception must travel as __cause__, or the traceback loses what "
        "actually failed"
    )


def test_the_refusal_is_one_the_cli_turns_into_exit_3():
    """E-3, the other half: `EstimatorRefused` must be in `__main__`'s refusal tuple.

    Pinning the two together here is the cheap version of running the CLI: the conversion
    above is worth nothing if `_refusal_types()` does not list the type it converts to.
    """
    from impress_a.abfe.__main__ import EXIT_CRASHED, EXIT_REFUSED, _refusal_types

    assert est.EstimatorRefused in _refusal_types()
    assert est.EstimatorUnavailable in _refusal_types()
    assert EXIT_REFUSED == 3 and EXIT_CRASHED == 4

    # And pymbar's own type must NOT be in there: that tuple is this package's exceptions, and
    # the conversion belongs at the call that raises. See `estimate._reraise_pymbar`.
    names = {t.__name__ for t in _refusal_types()}
    assert "ParameterError" not in names, (
        "a third-party exception in the refusal tuple would make the CLI's exit-code contract "
        "depend on another project's class names"
    )


def test_the_cycle_closure_is_the_gap_between_the_two_intermediate_states():
    """S-5 (row 219): the metric the spec declared in 2026-11 and nothing ever produced.

    ATM's ladder is two legs meeting at an alchemical intermediate. The last state of leg 1 and
    the first of leg 2 carry the same `Lambda1 = Lambda2 = 1/2` and differ only in `Direction`,
    so they are **nominally the same thermodynamic state** and their free-energy difference
    should be zero. It is not, whenever the softcore is doing real work: ATM's `u_sc` caps
    above and not below, so `u_sc(u) != -u_sc(-u)` and the two legs see different potentials at
    the junction.

    That makes this a read on **whether the softcore is being asked to do too much**, which is
    a different question from `min_window_overlap` and is why both are declared.

    The fixture puts a deliberate step between states 3 and 4 of an 8-state ladder, so the
    closure has a value this test knows independently of the estimator.
    """
    kt_kcal = est.KB_KJ_PER_MOL_K * 300.0 * est.KCAL_PER_KJ
    step_kt = 2.0
    # Eight states, flat except for one step at the junction: f_k rises by `step_kt` between
    # state 3 and state 4 and nowhere else.
    offsets = [0.0, 0.0, 0.0, 0.0, step_kt, step_kt, step_kt, step_kt]
    samples = _shifted(_harmonic_samples([25.0] * 8, 600, 300.0),
                       [o * est.KB_KJ_PER_MOL_K * 300.0 for o in offsets])

    result = est.estimate(samples, temperature_k=300.0)
    assert result.refused == "", result.refused
    assert result.cycle_closure_kcal is not None, "an even ladder has a junction to report"
    assert result.cycle_closure_kcal == pytest.approx(step_kt * kt_kcal, abs=0.05), (
        f"closure reads {result.cycle_closure_kcal}, and the fixture put "
        f"{step_kt * kt_kcal:.4f} kcal/mol between the two intermediate states"
    )
    # A magnitude, because "closure" names how far from closing. The sign is kept in
    # provenance rather than discarded.
    assert result.cycle_closure_kcal >= 0.0
    assert result.provenance["cycle_closure_signed_kcal"] == pytest.approx(
        result.cycle_closure_kcal, abs=1e-9)

    # And it reaches the label, which is the whole point of the spec declaring it.
    assert result.as_metrics()["cycle_closure_kcal"] == pytest.approx(
        result.cycle_closure_kcal)


def test_a_ladder_with_no_junction_omits_the_closure_rather_than_zeroing_it():
    """An odd state count has no two-state junction, so there is nothing to report.

    `lambda_schedule` cannot produce one -- it refuses an odd window count -- but `estimate` is
    callable on any matrix, and reporting 0.0 would say "the cycle closes perfectly" about a
    ladder that has no cycle. Omitted, never defaulted, as the dataclass docstring requires.
    """
    result = est.estimate(_harmonic_samples([25.0] * 5, 400, 300.0), temperature_k=300.0)
    assert result.refused == ""
    assert result.cycle_closure_kcal is None
    assert "cycle_closure_kcal" not in result.as_metrics()


def test_the_standard_state_correction_is_added_and_both_numbers_survive():
    """R-7 (row 219 (c)): a label must say what was added, and be undoable.

    `dg_abfe` is a BINDING free energy, which means it carries the standard-state correction.
    But the correction depends on a site radius that is a baseline and could move, so a label
    that carried only the corrected number could never be re-read against a new definition --
    and one that carried only the raw number would be mistaken for a binding free energy.
    Both go to provenance, always, along with whether the correction happened at all.
    """
    samples = _harmonic_samples([10.0, 400.0, 16000.0], 500, 300.0)
    plain = est.estimate(samples, temperature_k=300.0)
    corrected = est.estimate(samples, temperature_k=300.0, standard_state_kcal=0.75)

    assert corrected.dg_kcal == pytest.approx(plain.dg_kcal + 0.75, abs=1e-9)
    # The uncertainty is a property of the sampling and the correction is a constant, so the
    # correction must NOT inflate it.
    assert corrected.sem_kcal == pytest.approx(plain.sem_kcal, abs=1e-12)

    assert corrected.provenance["standard_state_applied"] is True
    assert corrected.provenance["standard_state_kcal"] == pytest.approx(0.75)
    assert corrected.provenance["dg_uncorrected_kcal"] == pytest.approx(plain.dg_kcal, abs=1e-9)

    # Omitting it is a real choice and is recorded as one, not left to be inferred from a
    # missing key: an analytic fixture and an unrestrained system should get no correction.
    assert plain.provenance["standard_state_applied"] is False
    assert plain.provenance["standard_state_kcal"] is None
    assert plain.provenance["dg_uncorrected_kcal"] == pytest.approx(plain.dg_kcal, abs=1e-12)


def test_the_cli_path_passes_a_correction_computed_from_the_restraints_own_tolerance():
    """R-7: the wiring, because a correction nobody passes is a correction nobody applies.

    `estimate` cannot know whether the system behind an energy matrix was restrained, so the
    default is "no correction" and the CLI -- which built that system -- is what supplies one.
    That makes the wiring the thing to test, and it is one line that is easy to lose.
    """
    import inspect

    from impress_a.abfe import __main__ as cli
    from impress_a.abfe import restraints as rst

    source = inspect.getsource(cli)
    assert "standard_state_kcal=" in source, (
        "the CLI no longer passes a standard-state correction, so every label it writes "
        "reports a raw transfer energy under the name dg_abfe"
    )
    assert "standard_state_correction_kcal" in source

    # And the number that wiring produces is the one the restraint's own tolerance implies.
    assert rst.standard_state_correction_kcal(300.0) == pytest.approx(
        -(est.KB_KJ_PER_MOL_K * 300.0 * est.KCAL_PER_KJ)
        * math.log(rst.site_volume_a3(rst.CM_TOL_A) / rst.standard_volume_a3()))
