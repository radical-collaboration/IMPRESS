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
