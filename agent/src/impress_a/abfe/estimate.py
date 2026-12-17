"""MBAR over the lambda windows: the free energy, its uncertainty, and whether to believe it.

**Pure, and deliberately knows nothing about OpenMM.** It takes a reduced-potential matrix and
returns numbers, which is what makes it testable against an analytic case whose answer is known
independently of this code (`test_abfe_estimate.py`). An estimator checked only against its own
output being finite is not checked: `rosetta/SKILL.md`'s rule is the standing warning -- a
metric that cannot be read is OMITTED, never defaulted -- because `0.0` passes most bounds, and
a `dg_abfe` of 0.0 would read as a 0 kcal/mol binder.

**`pymbar` and not an in-repo UWHAM** (the user's decision, 2026-12-16). Measured against the
live VE before taking it: `pymbar==4.0.3` resolves pulling exactly one new package,
`numexpr`; `numpy` and `scipy` are already there and satisfy it, and `jax`/`jaxlib` are an
extra that is not pulled. It is imported function-locally and refused BY NAME when absent, the
same rule every heavy import in this package follows.

**MBAR is STARTED from BAR, and that is not a second estimator.** pymbar begins at `f_k = 0`,
which is only near the answer when the states are within a few kT; job `25418364`'s real leg
had them **10.685 kT** apart and the solver could not move at all. BAR needs no starting guess,
so the cumulative sum of the neighbouring BAR estimates lands MBAR inside its own basin --
see `_bar_initial_f_k`, which carries the measurement. **The number reported is always MBAR's.**

**What `min_window_overlap` is, and why the gate reads it rather than `dg_abfe`.** It is the
smallest nearest-neighbour entry of MBAR's own overlap matrix. Two adjacent windows that do not
share configuration space have not measured a free energy difference between them, and the sum
over a chain of such windows is a confident wrong number -- which is exactly what the spec's
integrity gate exists to demote rather than file as a weak binder.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence

#: kcal/mol per kJ/mol. The sampler works in kJ/mol because that is OpenMM's unit; the metric
#: `dg_abfe` is kcal/mol because that is what Model C predicts and what supersession compares
#: against. The conversion happens in exactly one place, here, for the reason the ligand's
#: three names have one transcode: a silent unit change is the same defect as a silent rename.
KCAL_PER_KJ = 1.0 / 4.184

#: Boltzmann constant in kJ/(mol K), to reduce potentials.
KB_KJ_PER_MOL_K = 0.00831446261815324


class EstimatorUnavailable(RuntimeError):
    """`pymbar` is not installed. Named, rather than an ImportError three frames away."""


class EstimatorRefused(RuntimeError):
    """The samples cannot support an estimate, and saying so beats returning a number."""


@dataclass
class FreeEnergyEstimate:
    """What one ATM leg measured, in the spec's own metric names.

    `dg_kcal` and `sem_kcal` are `None` when the estimate was refused -- **omitted, never
    defaulted**. The reason travels with them so a caller reports why rather than inventing a
    cause.
    """

    dg_kcal: float | None = None
    sem_kcal: float | None = None
    n_lambda: int = 0
    min_window_overlap: float | None = None
    #: **The two-leg junction discrepancy, kcal/mol.** ATM's ladder is two legs meeting at an
    #: alchemical intermediate, and the last state of leg 1 and the first of leg 2 are
    #: NOMINALLY THE SAME THERMODYNAMIC STATE -- `Lambda1 = Lambda2 = 1/2` on both. They are
    #: equal only if the softcore is odd-symmetric, and ATM's **caps above and not below**, so
    #: a configuration carrying a large clash breaks the symmetry. This is how far the cycle
    #: misses closing, and a large value says the softcore is being asked to do too much rather
    #: than that more sampling is owed. `None` when the ladder has no junction (an odd state
    #: count cannot arise from `lambda_schedule`, but `estimate` is callable on any matrix).
    cycle_closure_kcal: float | None = None
    #: Nearest-neighbour overlaps, window i with i+1, in schedule order.
    neighbour_overlaps: List[float] = field(default_factory=list)
    #: Per-window sample counts, so a leg that lost a window says so rather than averaging it
    #: away.
    samples_per_window: List[int] = field(default_factory=list)
    refused: str = ""
    provenance: Dict[str, Any] = field(default_factory=dict)

    def as_metrics(self) -> Dict[str, float]:
        """The metrics the spec declares, with absent ones OMITTED rather than zeroed."""
        out: Dict[str, float] = {"n_lambda": float(self.n_lambda)}
        if self.dg_kcal is not None:
            out["dg_abfe"] = float(self.dg_kcal)
        if self.sem_kcal is not None:
            out["dg_sem"] = float(self.sem_kcal)
        if self.min_window_overlap is not None:
            out["min_window_overlap"] = float(self.min_window_overlap)
        if self.cycle_closure_kcal is not None:
            out["cycle_closure_kcal"] = float(self.cycle_closure_kcal)
        return out


def reduced_potentials(energies_kj: Sequence[Sequence[Sequence[float]]],
                       temperature_k: float) -> Any:
    """`u_kn[k][n]`: sample `n` evaluated at state `k`, in units of kT.

    `energies_kj` is indexed `[sampled_state][sample][evaluated_state]`, which is the order the
    sampler writes it in -- one row per sample, holding that configuration's energy at EVERY
    lambda. MBAR needs the transpose of that, and doing the flip here rather than in the
    sampler keeps the on-disk artifact in the shape a human reads.
    """
    import numpy as np  # noqa: PLC0415

    beta = 1.0 / (KB_KJ_PER_MOL_K * float(temperature_k))
    per_state = [np.asarray(rows, dtype=float) for rows in energies_kj]
    if not per_state:
        raise EstimatorRefused("no windows were sampled, so there is nothing to estimate")
    n_states = per_state[0].shape[1] if per_state[0].ndim == 2 else 0
    if n_states < 2:
        raise EstimatorRefused(
            f"each sample must be evaluated at every lambda state and this one carries "
            f"{n_states}: MBAR needs the full matrix, not the diagonal"
        )
    stacked = np.concatenate([r for r in per_state if r.size], axis=0)
    return beta * stacked.T


def _bar_initial_f_k(u_kn: Any, n_k: Any) -> Any:
    """A starting `f_k` for MBAR, from BAR over each neighbouring pair.

    **WHY MBAR CANNOT START FROM ZERO ON A REAL LEG, MEASURED (job `25418364`).** pymbar's
    default start is `f_k = 0`, which is only near the answer when the states are within a few
    kT of each other. A real ATM leg is not: that job's eight windows sat **10.685 kT** apart,
    so at `f = 0` every one of the 80 samples had its lowest reduced potential at state 0, the
    weights of states 1-7 underflowed, and the self-consistent iteration had nowhere to go --
    ``sum_n W_nk = [7.999802, 1.97e-04, 0, 0, 0, 0, 0, 0]`` and a gradient of exactly `N_k` on
    the seven starved states, norm `sqrt(7 x 10^2) = 26.4575`. pymbar reported that same column
    sum and that same norm, so the mechanism is confirmed rather than inferred. The solver then
    made **no progress at all** (`max_delta = 0.0` after 9,999 iterations) and
    `check_w_normalized` raised.

    **And its message sends you the wrong way.** It reads *"This generally indicates the free
    energies are not converged"*, which invites more sampling. More sampling would not have
    helped: pairwise BAR solves every neighbouring pair of that same matrix cleanly, because
    the forward and reverse work distributions coincide. The configuration space was shared all
    along; only the starting point was wrong.

    BAR needs no starting guess -- it is a two-state root find -- so the cumulative sum of the
    neighbouring BAR estimates lands MBAR inside its own basin. This is a starting point and
    **not a fallback estimator**: if MBAR disagrees with it, MBAR is what is reported.

    Returns `None` when BAR cannot be formed (fewer than two states, or a pair that raises), so
    the caller falls back to pymbar's own default rather than failing here.
    """
    import numpy as np  # noqa: PLC0415

    try:
        from pymbar import other_estimators as _bar  # noqa: PLC0415
    except ImportError:  # pragma: no cover - pymbar's own layout changing
        return None

    n_states = int(u_kn.shape[0])
    if n_states < 2:
        return None
    # Where each state's own samples live in the concatenated axis; `reduced_potentials`
    # stacked them in schedule order, so the offsets are the running sum of the counts.
    starts = np.concatenate([[0], np.cumsum(np.asarray(n_k, dtype=int))])
    out = [0.0]
    for k in range(n_states - 1):
        here = slice(int(starts[k]), int(starts[k + 1]))
        there = slice(int(starts[k + 1]), int(starts[k + 2]))
        try:
            step = _bar.bar(u_kn[k + 1, here] - u_kn[k, here],
                            u_kn[k, there] - u_kn[k + 1, there])["Delta_f"]
        except Exception:  # noqa: BLE001 - a bad pair means no guess, not a failure
            return None
        out.append(out[-1] + float(step))
    guess = np.asarray(out, dtype=float)
    return guess if np.all(np.isfinite(guess)) else None


def _reraise_pymbar(exc: BaseException, n_states: int) -> None:
    """Turn pymbar's own failure into this package's refusal, or let it through.

    **`_refusal_types()` is deliberately NOT edited for this.** That tuple is the list of
    exceptions *this package* raises on purpose, each with a message naming what was wrong;
    putting a third-party type in it would make the CLI's refusal contract depend on another
    project's class names. The conversion belongs at the call that raises, which is here.

    The consequence is the exit code. `abfe.__main__` returns **3** for a refusal and **4** for
    a crash, and job `25418364` returned 4 with a traceback for a condition the tool can
    describe perfectly well -- which is a defect in this module, not in pymbar.
    """
    try:
        from pymbar import utils as _utils  # noqa: PLC0415
    except ImportError:  # pragma: no cover - pymbar's own layout changing
        return
    # `ConvergenceError` is read by name rather than imported, because it is pymbar's to rename
    # and its absence must not turn a refusal into an ImportError three frames away.
    named = tuple(
        t for t in (getattr(_utils, "ParameterError", None),
                    getattr(_utils, "ConvergenceError", None))
        if isinstance(t, type) and issubclass(t, BaseException)
    )
    if not named or not isinstance(exc, named):
        return
    raise EstimatorRefused(
        f"MBAR could not estimate a free energy over these {n_states} windows, and it is the "
        f"SAMPLES that cannot support one rather than the estimator that broke. pymbar said: "
        f"{exc}. Read that message with care -- it blames convergence, but the usual cause "
        "here is neighbouring windows that share no configuration space, which more sampling "
        "at the same schedule does not fix. `min_window_overlap` is the figure that "
        "distinguishes the two, and the spec's integrity gate exists to demote exactly this "
        "rather than file it as a weak binder"
    ) from exc


def estimate(energies_kj: Sequence[Sequence[Sequence[float]]], temperature_k: float,
             *, provenance: Dict[str, Any] | None = None,
             standard_state_kcal: float | None = None) -> FreeEnergyEstimate:
    """MBAR over every window, returning the end-to-end ΔG and the overlap that qualifies it.

    **The sign convention, stated because it is the easy thing to get silently wrong.** ATM's
    lambda runs from the ligand bound (λ=0) to displaced into bulk (λ=1), so MBAR's
    `f_k[-1] - f_k[0]` is the free energy of REMOVING the ligand. `dg_abfe` is a binding free
    energy, which is the negative of that, and is reported in kcal/mol.

    **`standard_state_kcal` is ADDED, and omitting it is a real choice rather than a default.**
    The ligand is confined by a flat-bottom restraint to `V_site`, in the unbound leg as well
    as the bound one, where a real unbound ligand would roam the whole 1 M standard-state
    volume -- so the raw transfer energy is more negative than the truth and
    `restraints.standard_state_correction_kcal` is the amount to add back. Passing `None`
    leaves `dg_kcal` as the **raw transfer energy**, which is what an unrestrained system or an
    analytic fixture should get; provenance records which of the two happened, so no label is
    ambiguous about it. The uncorrected value is kept there either way, so a reader can undo
    the correction without re-running anything.
    """
    import numpy as np  # noqa: PLC0415

    try:
        from pymbar import MBAR  # noqa: PLC0415
    except ImportError as exc:  # pragma: no cover - exercised by a refusal test
        raise EstimatorUnavailable(
            "pymbar is not installed in this environment, so no free energy can be estimated. "
            "It is pinned in `campaigns/asd_campaign/delta_env_setup.sh` and must also be "
            "present in the live VE -- the two agreeing is criterion D-4. There is no "
            "fallback estimator on purpose: a second implementation of MBAR would be a second "
            "answer to compare against the first"
        ) from exc

    counts = [len(rows) for rows in energies_kj]
    if min(counts, default=0) < 1:
        raise EstimatorRefused(
            f"every window must carry at least one sample; got {counts}. A window with none "
            "is a window that did not run, and averaging over it would hide that"
        )
    u_kn = reduced_potentials(energies_kj, temperature_k)
    n_states = int(u_kn.shape[0])
    if len(counts) != n_states:
        raise EstimatorRefused(
            f"{len(counts)} windows were sampled but each sample is evaluated at {n_states} "
            "states; the schedule and the energy matrix disagree, and MBAR would silently "
            "pair the wrong ones"
        )

    n_k = np.asarray(counts, dtype=int)
    try:
        mbar = MBAR(u_kn, n_k, initial_f_k=_bar_initial_f_k(u_kn, n_k))
        result = mbar.compute_free_energy_differences()
    except Exception as exc:  # noqa: BLE001 - re-raised by name just below
        _reraise_pymbar(exc, n_states)
        raise
    delta_f = np.asarray(result["Delta_f"], dtype=float)
    d_delta_f = np.asarray(result["dDelta_f"], dtype=float)

    # kT -> kJ/mol -> kcal/mol, in that order and in one place.
    kt_kj = KB_KJ_PER_MOL_K * float(temperature_k)
    removal_kj = float(delta_f[0, -1]) * kt_kj
    sem_kj = float(d_delta_f[0, -1]) * kt_kj
    # Binding is the negative of removal; see the docstring.
    dg_raw_kcal = -removal_kj * KCAL_PER_KJ
    dg_kcal = dg_raw_kcal + (0.0 if standard_state_kcal is None else float(standard_state_kcal))
    sem_kcal = abs(sem_kj) * KCAL_PER_KJ

    # Inside the same conversion, because `compute_overlap` normalises the same weight matrix
    # and so refuses for the same reason -- and `min_window_overlap` failing is precisely the
    # case the spec's integrity gate must see as a refusal rather than as a crash.
    try:
        overlap = np.asarray(mbar.compute_overlap()["matrix"], dtype=float)
    except Exception as exc:  # noqa: BLE001 - re-raised by name just below
        _reraise_pymbar(exc, n_states)
        raise
    neighbours = [float(overlap[i, i + 1]) for i in range(n_states - 1)]

    # THE TWO-LEG JUNCTION. `lambda_schedule` emits two equal legs meeting at the alchemical
    # intermediate, so states `mid-1` and `mid` carry the same `Lambda1 = Lambda2 = 1/2` and
    # differ only in `Direction`. Their free-energy difference is therefore a measurement of
    # how far the softcore's ONE-SIDED cap breaks a symmetry the arrangement assumes -- not a
    # quantity that should be anything but zero. Reported as a magnitude, because "closure"
    # names how far from closing; the signed value goes to provenance so nothing is discarded.
    closure_kcal = None
    closure_signed = None
    if n_states >= 4 and n_states % 2 == 0:
        mid = n_states // 2
        closure_signed = float(delta_f[mid - 1, mid]) * kt_kj * KCAL_PER_KJ
        closure_kcal = abs(closure_signed)

    return FreeEnergyEstimate(
        dg_kcal=dg_kcal,
        sem_kcal=sem_kcal,
        n_lambda=n_states,
        min_window_overlap=min(neighbours) if neighbours else None,
        cycle_closure_kcal=closure_kcal,
        neighbour_overlaps=neighbours,
        samples_per_window=list(counts),
        provenance={**(provenance or {}), "estimator": "pymbar.MBAR",
                    "temperature_k": float(temperature_k),
                    "pymbar_version": _pymbar_version(),
                    "cycle_closure_signed_kcal": closure_signed,
                    # BOTH, ALWAYS. A label that carried only the corrected number could not
                    # be re-read if the site definition ever changed, and one that carried
                    # only the raw number would be mistaken for a binding free energy.
                    "dg_uncorrected_kcal": dg_raw_kcal,
                    "standard_state_kcal": standard_state_kcal,
                    "standard_state_applied": standard_state_kcal is not None},
    )


def _pymbar_version() -> str:
    """The version actually loaded, read from the package rather than from a pin.

    **D-4 is about the two agreeing**, and a figure copied from the setup script would make
    them agree by construction without ever checking.
    """
    try:
        import pymbar  # noqa: PLC0415

        return str(getattr(pymbar, "__version__", "") or "unknown")
    except ImportError:  # pragma: no cover
        return "absent"
