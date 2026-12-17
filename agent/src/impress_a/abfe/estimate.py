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


def estimate(energies_kj: Sequence[Sequence[Sequence[float]]], temperature_k: float,
             *, provenance: Dict[str, Any] | None = None) -> FreeEnergyEstimate:
    """MBAR over every window, returning the end-to-end ΔG and the overlap that qualifies it.

    **The sign convention, stated because it is the easy thing to get silently wrong.** ATM's
    lambda runs from the ligand bound (λ=0) to displaced into bulk (λ=1), so MBAR's
    `f_k[-1] - f_k[0]` is the free energy of REMOVING the ligand. `dg_abfe` is a binding free
    energy, which is the negative of that, and is reported in kcal/mol.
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

    mbar = MBAR(u_kn, np.asarray(counts, dtype=int))
    result = mbar.compute_free_energy_differences()
    delta_f = np.asarray(result["Delta_f"], dtype=float)
    d_delta_f = np.asarray(result["dDelta_f"], dtype=float)

    # kT -> kJ/mol -> kcal/mol, in that order and in one place.
    kt_kj = KB_KJ_PER_MOL_K * float(temperature_k)
    removal_kj = float(delta_f[0, -1]) * kt_kj
    sem_kj = float(d_delta_f[0, -1]) * kt_kj
    # Binding is the negative of removal; see the docstring.
    dg_kcal = -removal_kj * KCAL_PER_KJ
    sem_kcal = abs(sem_kj) * KCAL_PER_KJ

    overlap = np.asarray(mbar.compute_overlap()["matrix"], dtype=float)
    neighbours = [float(overlap[i, i + 1]) for i in range(n_states - 1)]

    return FreeEnergyEstimate(
        dg_kcal=dg_kcal,
        sem_kcal=sem_kcal,
        n_lambda=n_states,
        min_window_overlap=min(neighbours) if neighbours else None,
        neighbour_overlaps=neighbours,
        samples_per_window=list(counts),
        provenance={**(provenance or {}), "estimator": "pymbar.MBAR",
                    "temperature_k": float(temperature_k),
                    "pymbar_version": _pymbar_version()},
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
