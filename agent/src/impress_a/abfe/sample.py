"""Step the ATM lambda windows and record each sample's energy at EVERY window.

**What makes this MBAR and not just a series of runs**: at each saved frame the context is
re-evaluated at every lambda in the schedule, so one sample contributes a whole row of the
`u_kn` matrix. Stepping the windows without that cross-evaluation would leave only the
diagonal, which supports no estimator at all -- it is the single easiest way to spend the GPU
hours and have nothing to estimate from at the end.

**It writes an artifact and returns plain types.** Nothing here holds an OpenMM object past its
own scope, for the same reason `abfe/atm.AtmSystem` deliberately holds no energies: a field
that can carry a number is a field something eventually fills with a plausible one.

**This runs in a CHILD process, never on an adapter thread** -- see `impress_a/abfe/__main__`
for the four measured consequences `md_label` paid for before rows 199/200 moved it.
"""
from __future__ import annotations

import json
import math
import os
import random
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List

from . import atm as _atm
from . import box as _box

#: The file the sampler writes and the adapter reads back. Named like `md_label.json` and for
#: the same reason: the result crosses the process boundary as the artifact the tool already
#: wrote, so there is no second serialisation format to keep in step.
SAMPLES_FILENAME = "abfe_samples.json"

#: Boltzmann's constant, kJ/mol/K -- the same value `estimate.py` carries, repeated rather
#: than imported so the sampler does not depend on the estimator.
_KB_KJ_PER_MOL_K = 0.00831446261815324

#: Steps between saved frames. 1000 at a 2 fs timestep is 2 ps, matching the frame spacing
#: `md_label` settled on in the sampling-provenance episode -- so the two labels' frames are
#: comparable rather than accidentally different.
STEPS_PER_SAMPLE = 1000

#: Equilibration steps at each window before any sample is kept, so a window is not measured
#: while it is still relaxing from the previous lambda.
EQUILIBRATION_STEPS = 500

#: Annealing from the bound end to the alchemical intermediate, picoseconds. **ATM's own
#: value**, and the only number in the shortened protocol that is NOT shortened: it is cheap
#: against a multi-ns leg and it is what makes the rest possible.
#:
#: **WHY ANY OF THIS EXISTS (row 219 (d)).** Episodes E2-E4 each made the leg more correct and
#: none made it runnable: the terminal window went 311.93 kT, then exactly `u1` at 1.75e10
#: kJ/mol, then 1.5e11 kJ/mol on a corrected box. All three are one physical fact -- **the
#: displaced ligand overlaps water, 0.0364 nm from its nearest neighbour** -- and no schedule,
#: unit or restraint moves a water molecule. Only sampling does, and the sampler had no way to
#: reach those configurations: it started every leg from the BOUND frame and gave each window
#: 1 ps to relax. Annealing to `Lambda1 = Lambda2 = 1/2` is what evacuates the displaced site,
#: because at the intermediate the system must accommodate `u0` and `u1` at once.
#:
#: **0.0 SINCE 2026-12-21, AND IT IS A DISABLE RATHER THAN A DELETE** (asteer row 225, the
#: user's decision). ~~250.0, ATM's own annealing length.~~ Job `25450725` ran arm D and the
#: shipped preparation **on one box, within one job**: arm D skipped the anneal, held the pins
#: and cleared at `1.8897e+02` in 354 s; shipped annealed 250 ps, released the pins and
#: finished at `7.8644e+01` in ~815 s. Both clear the `2.9237e+04` bar by over two orders of
#: magnitude. **So what clears it is sitting at lambda=1/2 for `PREP_EQUIL_PS`, and the anneal
#: is ceremony** -- ~508 s of every leg's preparation, against a 22-state leg that costs 16.9 h
#: of a declared 18.
#:
#: **The loop is NOT skipped, it is instantaneous, and the arithmetic below is why**:
#: `anneal_steps` floors at 1 and `per_state` floors at 1, so at 0.0 the schedule is still
#: walked one step per state and the system still arrives at `schedule[half - 1]`. Arm D's
#: literal `0.001` is the same execution; 0.0 is used because 0.001 reads as a typo.
#:
#: **What this does NOT claim**: that the anneal is useless. One controlled pair on one box is
#: enough to change a default and not enough to delete a code path, which is why the block
#: below stays and this is one line to revert.
ANNEAL_PS = 0.0

#: Simulation time between exchange attempts, picoseconds. ATM's own value, unchanged.
EXCHANGE_PS = 5.0

#: Preparation runs at a shorter timestep than production, as AToM's does (`TIME_STEP = 0.001`
#: in `massage_keywords`). A clash being relieved moves atoms fast, and 2 fs is sized for an
#: equilibrated box rather than for one with a water being pushed out of the way.
PREP_TIMESTEP_FS = 1.0

#: Equilibration at the alchemical intermediate after annealing, with the preparation pins
#: RELEASED -- AToM's `do_equil`, whose `EQUILIBRATION_STEPS` default is 150,000 at 1 fs.
PREP_EQUIL_PS = 150.0

#: Whether the preparation pins come off before the intermediate equilibration. ~~**True, which
#: is AToM's order and what every leg so far has run.**~~ **False since 2026-12-21: arm D's
#: configuration is the shipped one** (asteer row 225, the user's decision).
#:
#: **It was a seam for ONE experiment; the experiment ran and this is its answer.** Job
#: `25448585` measured three arms and found the pins HARMFUL -- 250 ps pinned reached
#: `1.85e10` where the same 250 ps unpinned reached `1.11e+02` -- but it could not say whether
#: what clears the bar is *lambda ramping with a free solute* or *sitting at lambda=1/2 with a
#: free solute*, because its unpinned arm cleared during the anneal. **Job `25450725`'s arm D
#: held the pins, skipped the anneal, and cleared anyway at `1.8897e+02`** -- which separates
#: them: releasing the pins is not the mechanism either.
#:
#: **Why the constant survives its own answer.** Its old text said it would be *"deleted along
#: with this constant"* once answered. It is kept because the release branch is kept: one
#: controlled pair justifies changing a default, not deleting tested behaviour, and the
#: 22-window leg has never run with this preparation. Reverting is this one line.
#:
#: It is still a module constant rather than an argument, for the original reason: an argument
#: would invite a config key for a question that is now settled.
RELEASE_PINS_BEFORE_EQUIL = False

#: Where the `Direction=-1` softplus overflows, kJ/mol.
#:
#: **Derived, then confirmed against a real `ATMForce`.** The term is
#: `((L2-L1)/alpha)*log(1+exp(-alpha*(u_sc - uh)))`, and the softcore caps `u_sc` from ABOVE
#: only -- so a large NEGATIVE perturbation passes through untouched and the exponential
#: overflows at float64's limit: `uh - 709.78/alpha`. Measured, `inf` appears between
#: -1.06e3 and -3.52e4 kJ/mol, bracketing this. **Leg 2 is usable only below it**, which is
#: what makes it a bar the preparation has to clear rather than a diagnostic.
#:
#: **Imported from `atm`, not retyped.** The bar is a function of `alpha` and `uh`, so a copy
#: here would silently stop describing the force the moment either moved -- which is exactly
#: what row 218 was.
SOFTPLUS_OVERFLOW_KJ = abs(_atm.UH_KJ - 709.782712893384 / _atm.ALPHA_PER_KJ)

#: The leading fraction of each replica's trajectory discarded before anything is estimated.
#:
#: **A baseline, shortened with the legs.** ATM discards the first 5 ns of 10 -- half -- but
#: its legs are five times ours, and the annealing above does part of the same job. What would
#: move this is `min_window_overlap` or `cycle_closure_kcal` from a real leg, which is why
#: neither is tuned here.
EQUILIBRATION_FRACTION = 0.2


#: The annealed frame, saved beside the samples. See `sample` for why it is not a local.
ANNEALED_FILENAME = "abfe_annealed.xml"

#: Above this, a window is refused rather than stepped. Not a tuned threshold: it is four
#: orders of magnitude above a healthy window of this box (-1.83e6 kJ/mol, measured on job
#: `25435318`) and six below the 1.8e10 that leg 2 actually read there, so nothing plausible
#: sits near it.
MAX_START_ENERGY_KJ = 1e9


def _atm_force(system: Any) -> Any:
    """The one `ATMForce` in the System, or `None`. Named rather than indexed by position."""
    import openmm  # noqa: PLC0415
    for index in range(system.getNumForces()):
        force = system.getForce(index)
        if isinstance(force, openmm.ATMForce):
            return force
    return None


def _perturbation(atm_force: Any, context: Any) -> tuple:
    """`(u1, u0)` in kJ/mol, or `(nan, nan)`.

    **In THAT order, which is OpenMM's.** `getPerturbationEnergy` returns `(u1, u0, energy)`,
    and reading it as `(u0, u1, ...)` silently swaps bound and unbound -- it did, once, in this
    project, and the swapped numbers looked entirely plausible.
    """
    from openmm import unit  # noqa: PLC0415
    if atm_force is None:
        return (float("nan"), float("nan"))
    u1, u0, _ = atm_force.getPerturbationEnergy(context)
    return (u1.value_in_unit(unit.kilojoule_per_mole),
            u0.value_in_unit(unit.kilojoule_per_mole))


def exchange_pairs(cycle: int, n_states: int) -> List[tuple]:
    """Neighbouring state pairs to try this cycle: even pairs, then odd, alternating.

    Every pair must get a turn or part of the ladder is starved, and attempting ALL neighbours
    at once is wrong rather than merely greedy -- a state cannot be swapped twice in one round,
    so overlapping pairs would make the result depend on the order they were visited in.
    Alternating the two disjoint sets is the standard fix and keeps each round independent.
    """
    start = cycle % 2
    return [(i, i + 1) for i in range(start, n_states - 1, 2)]


def swap_delta(row_a: Any, row_b: Any, state_a: int, state_b: int, kt_kj: float) -> float:
    """The reduced-potential cost of swapping two replicas between their states.

    `row_r[k]` is replica `r`'s current configuration evaluated at state `k`, kJ/mol -- which
    is a row of the cross-evaluation `sample` already performs to fill `u_kn`. **So replica
    exchange needs no second energy evaluation**, which is most of why it is a small change.

        Delta = [u_i(x_b) + u_j(x_a)] - [u_i(x_a) + u_j(x_b)]

    Negative means the swap is downhill and is always taken. **Symmetric in the two replicas
    by construction**, and a test asserts it: an asymmetric acceptance would bias the ladder
    in one direction and break detailed balance silently.
    """
    i, j = int(state_a), int(state_b)
    return (float(row_b[i]) + float(row_a[j])
            - float(row_a[i]) - float(row_b[j])) / float(kt_kj)


def file_rows_by_state(rows_by_state: List[List[List[float]]], rows: List[List[float]],
                       assignment: List[int]) -> None:
    """File each replica's row under THE STATE IT WAS SAMPLED AT, not under the replica.

    **The subtlest thing in replica exchange, and it fails silently.** `assignment[replica]` is
    the state that replica occupied while it was stepped, so that is the column of `u_kn` its
    row belongs to. Filing under the replica index instead would pool rows drawn from DIFFERENT
    Hamiltonians into one column, and MBAR would not refuse -- it would return a confident,
    wrong free energy.

    **It is a function, and not three lines inline, because of row 220.** Inline, the two
    indices are interchangeable without any test noticing: measured, swapping them left the
    whole suite green. A seam is what makes the mutation bite.
    """
    for replica, state_index in enumerate(assignment):
        rows_by_state[state_index].append(rows[replica])


def attempt_exchanges(assignment: List[int], rows: List[List[float]], kt_kj: float,
                      rng: Any, cycle: int) -> tuple:
    """One round of neighbour swaps. Returns the new assignment and what was tried.

    `assignment[r]` is the state replica `r` currently occupies. Returns
    `(assignment, [(state_i, state_j, accepted), ...])`, so the caller can report acceptance
    per pair -- **a ladder that never mixes is the failure mode of this whole method**, and it
    has to be visible in the artifact rather than inferred from a bad free energy.
    """
    occupant = {state: replica for replica, state in enumerate(assignment)}
    out = list(assignment)
    tried = []
    for state_i, state_j in exchange_pairs(cycle, len(assignment)):
        a, b = occupant.get(state_i), occupant.get(state_j)
        if a is None or b is None:
            continue
        delta = swap_delta(rows[a], rows[b], state_i, state_j, kt_kj)
        accepted = delta <= 0.0 or rng.random() < math.exp(-delta)
        if accepted:
            out[a], out[b] = state_j, state_i
            occupant[state_i], occupant[state_j] = b, a
        tried.append((state_i, state_j, bool(accepted)))
    return out, tried


def count_traversals(history: List[List[int]], n_states: int) -> tuple:
    """End-to-end traversals of the ladder, per replica and in total.

    `history[cycle][replica]` is the state replica `r` occupied at that cycle. A replica is
    tagged `up` when it reaches state 0 and `down` when it reaches state `n-1`; a traversal is
    counted on each **flip** of that tag. A round trip is two traversals.

    **WHY THIS AND NOT `replicas_visiting_every_state`, WHICH THE LEG ALREADY REPORTS.** That
    statistic is satisfied the first time a replica drifts across the ladder once, and it stays
    satisfied for the rest of the run however badly the ladder mixes afterwards. Decorrelation
    needs replicas going **back and forth**, so a leg can read `22/22 replicas visited every
    state` and still have sampled one configuration per end.

    **AND NOT END-TOUCHES, WHICH IS THE TEMPTING CHEAP VERSION.** Counting arrivals at either
    end rewards a replica that rattles against one end and never crosses -- which is precisely
    the pathology this is here to detect, so the cheap version reports health in the one case
    that matters. The tag is what makes a crossing a crossing.
    """
    if not history:
        return ([], 0)
    n_replicas = len(history[0])
    trips = [0] * n_replicas
    if int(n_states) < 2:
        return (trips, 0)
    last = int(n_states) - 1
    tag: List[str] = [""] * n_replicas
    for row in history:
        for replica, state in enumerate(row):
            if state == 0:
                if tag[replica] == "down":
                    trips[replica] += 1
                tag[replica] = "up"
            elif state == last:
                if tag[replica] == "up":
                    trips[replica] += 1
                tag[replica] = "down"
    return (trips, sum(trips))


def summarise_hydration(by_state: List[List[Dict[str, Any]]]) -> List[Dict[str, Any]]:
    """Per-window water counts, from the frames actually measured.

    **A window with no frames is OMITTED, never reported as zero.** `[]` out of this function
    means the measurement did not happen -- no topology, or a leg that never reached that
    window -- and a profile of zeros would instead say the sites are dry, which is a claim
    about the solvent. The two are different findings and the artifact has to tell them apart.

    Mean AND final are both kept: the mean is what the profile is read off, and the final frame
    is what the next window inherits, so a window whose mean looks healthy because it started
    wet and dried out is visible rather than averaged away.
    """
    out: List[Dict[str, Any]] = []
    for index, frames in enumerate(by_state):
        if not frames:
            continue
        n = len(frames)
        out.append({
            "window": index,
            "frames": n,
            "vacated_waters_mean": round(sum(f["vacated_waters"] for f in frames) / n, 2),
            "vacated_waters_final": frames[-1]["vacated_waters"],
            "occupied_waters_mean": round(sum(f["occupied_waters"] for f in frames) / n, 2),
            "occupied_waters_final": frames[-1]["occupied_waters"],
            "occupied_min_nm_final": frames[-1]["occupied_min_nm"],
        })
    return out


def _progress(message: str) -> None:
    """One line on stderr, flushed, so a killed leg still shows how far it got.

    **Why this exists: job `25412002`.** Its CLI ran ~43 minutes past equilibration, was killed
    by the script's own timeout, and left a 0-byte log -- so nothing could say whether it was
    on window 0 or window 7. `run_cmd` keeps stderr, so these lines also reach the adapter.
    """
    print(f"[abfe.sample {time.strftime('%H:%M:%S')}] {message}", file=sys.stderr, flush=True)


class SamplingFailed(RuntimeError):
    """The windows could not be sampled, named rather than generic."""


@dataclass
class WindowSamples:
    """One window's output: its lambda, and each sample's energy at every lambda."""

    window: int = 0
    lambda1: float = 0.0
    #: `[sample][state]`, kJ/mol. One row per saved frame, holding that configuration's
    #: potential energy evaluated at EVERY window in the schedule.
    energies_kj: List[List[float]] = field(default_factory=list)
    seconds: float = 0.0


@dataclass
class SampledLeg:
    """Every window of one leg, plus what it took, in plain types."""

    windows: List[WindowSamples] = field(default_factory=list)
    temperature_k: float = 300.0
    ns_per_window: float = 0.0
    timestep_fs: float = 0.0
    steps_per_sample: int = STEPS_PER_SAMPLE
    device: str = ""
    seconds: float = 0.0
    provenance: Dict[str, Any] = field(default_factory=dict)

    def energies(self) -> List[List[List[float]]]:
        """`[window][sample][state]`, which is what `estimate.estimate` takes."""
        return [w.energies_kj for w in self.windows]

    def save(self, out_dir: str) -> str:
        path = os.path.join(out_dir, SAMPLES_FILENAME)
        os.makedirs(out_dir, exist_ok=True)
        with open(path, "w") as fh:
            json.dump(asdict(self), fh)
        return path

    @classmethod
    def load(cls, out_dir: str) -> "SampledLeg":
        """Read the artifact back, refusing an absent or skewed one BY NAME.

        The same contract `protocol.Measured.load` carries: a `KeyError` three frames away
        from a missing file is how a tool comes to report someone else's problem.
        """
        path = out_dir if out_dir.endswith(".json") else os.path.join(
            out_dir, SAMPLES_FILENAME)
        if not os.path.exists(path):
            raise SamplingFailed(
                f"the sampler wrote no {SAMPLES_FILENAME} at {path}. The child exited without "
                "producing its artifact, so there is nothing to estimate from -- its stderr "
                "is the thing to read, and `run_cmd` keeps it"
            )
        with open(path) as fh:
            raw = json.load(fh)
        windows = [WindowSamples(**w) for w in raw.pop("windows", [])]
        return cls(windows=windows, **raw)


def _device_report(context: Any) -> str:
    """Which card this actually ran on, by PCI bus id where NVML can say.

    **An index is not an answer and this project measured why** (asteer row 203): each child
    sees one device, so the index into the visible set is `0` whatever card it is, and nine
    consecutive `"0"` records are what made row 192 unreadable. `None`/`""` means CANNOT
    PROVE, never "device 0".
    """
    try:
        import pynvml  # noqa: PLC0415

        pynvml.nvmlInit()
        try:
            pid = os.getpid()
            for i in range(pynvml.nvmlDeviceGetCount()):
                handle = pynvml.nvmlDeviceGetHandleByIndex(i)
                for proc in pynvml.nvmlDeviceGetComputeRunningProcesses(handle):
                    if proc.pid == pid:
                        bus = pynvml.nvmlDeviceGetPciInfo(handle).busId
                        return bus.decode() if isinstance(bus, bytes) else str(bus)
        finally:
            pynvml.nvmlShutdown()
    except Exception:  # noqa: BLE001 - provenance must never fail the measurement
        return ""
    return ""


def sample(built: Any, inputs: Any, *, ns_per_window: float, temperature_k: float = 300.0,
           timestep_fs: float = 2.0, seed: int | None = None,
           friction_per_ps: float = 1.0, out_dir: str = "") -> SampledLeg:
    """Run every window of `built.schedule`, cross-evaluating each sample at every lambda.

    `built` is an `abfe.atm.AtmSystem` and `inputs` the `abfe.inputs.AbfeInputs` it was built
    from. **`inputs` is passed rather than read off `built`**: `AtmSystem` deliberately holds
    no coordinates, and reaching into its `provenance` for a path would make a documented
    "holds nothing" into a quiet "holds something".

    **Windows run in sequence in one process and one context**, re-using the positions from
    the previous window: that is the cheap form of equilibration between neighbouring lambdas,
    and it is also why `EQUILIBRATION_STEPS` is short rather than absent.
    """
    import openmm  # noqa: PLC0415
    from openmm import unit  # noqa: PLC0415

    schedule = list(getattr(built, "schedule", []) or [])
    if len(schedule) < 2:
        raise SamplingFailed(
            f"a leg needs at least two lambda windows and this one has {len(schedule)}; "
            "the spec's own floor is 8 (abfe_label/spec.yaml)"
        )
    system = getattr(built, "system", None)
    if system is None:
        raise SamplingFailed("the built ATM system is empty, so there is nothing to step")

    started = time.time()
    integrator = openmm.LangevinMiddleIntegrator(
        temperature_k * unit.kelvin,
        friction_per_ps / unit.picosecond,
        timestep_fs * unit.femtosecond,
    )
    if seed is not None:
        integrator.setRandomNumberSeed(int(seed) % (2 ** 31))

    # **No `properties` dict, deliberately.** Every OpenMM platform in this package is built
    # without one, and a test refuses any `properties` in `impress_a.md` to keep an
    # in-process device patch out: the device is Dragon's to place, through the executable
    # task this runs as, and placing it by a second mechanism beside that one is how an
    # intention comes to be mistaken for a measurement (asteer rows 199, 203).
    context = openmm.Context(system, integrator)
    # The equilibrated holo frame, which is the whole reason `md_label` writes one. It carries
    # positions AND box vectors, so restoring the State is not the same as setting positions:
    # a box taken from the prmtop instead would be the pre-equilibration one.
    state_xml = str(getattr(inputs, "equilibrated_xml", "") or "")
    if not state_xml or not os.path.exists(state_xml):
        raise SamplingFailed(
            f"no equilibrated state at {state_xml!r}. The holo leg's equilibrated frame is "
            "what this samples from; without it there is nothing to start from, and starting "
            "from the prmtop coordinates would silently sample an unequilibrated box"
        )
    with open(state_xml) as fh:
        context.setState(openmm.XmlSerializer.deserialize(fh.read()))
    context.setVelocitiesToTemperature(temperature_k * unit.kelvin)

    kt_kj = _KB_KJ_PER_MOL_K * float(temperature_k)
    n_states = len(schedule)
    half = n_states // 2
    exchange_steps = max(1, int(round(EXCHANGE_PS * 1000.0 / timestep_fs)))
    total_steps = max(exchange_steps, int(round(ns_per_window * 1e6 / timestep_fs)))
    n_cycles = max(1, total_steps // exchange_steps)
    discard = int(n_cycles * EQUILIBRATION_FRACTION)

    def _set(params):
        for name, value in params.items():
            try:
                context.setParameter(name, float(value))
            except Exception as exc:  # noqa: BLE001
                raise SamplingFailed(
                    f"could not set ATM parameter {name!r}: {exc}. The schedule and the "
                    "force's own parameter names disagree, which would otherwise sample the "
                    "SAME state n times and estimate zero"
                ) from exc

    # ---- ANNEALING ----------------------------------------------------------------------
    # Walk LEG 1's OWN STATES to the alchemical intermediate. This is not a second lambda path
    # invented here: it is the first half of the ladder, run fast. At Lambda1 = Lambda2 = 1/2
    # the system must accommodate u0 and u1 at once, which is what evacuates the water sitting
    # where the displaced ligand has to go.
    from . import restraints as _restraints  # noqa: PLC0415

    atm_force = _atm_force(system)
    u1_before, u0_before = _perturbation(atm_force, context)

    prep_sequence: List[List[Any]] = []

    def _clock_ps() -> float:
        """The Context's OWN simulation clock, picoseconds.

        **Recorded because a stage that did not run must not look like one that did.** The
        first version logged `("equilibrate", PREP_EQUIL_PS)` -- the value ASKED FOR -- and
        deleting the `integrator.step` call left the whole suite green. A clock delta can only
        come from stepping. Third time this exact shape has appeared in this work.
        """
        return float(context.getState().getTime().value_in_unit(unit.picosecond))

    def _record(action: str, detail: Any = None) -> None:
        """Append to the preparation's own record of what it did, in order.

        **This is in the artifact rather than in a test harness, and that is deliberate.** The
        first version of these tests monkey-patched `Context.setParameter` and
        `Integrator.step` to observe the order -- which crashed the interpreter, because they
        are SWIG proxies. More to the point it would have proved the order only in a test. A
        leg that prepared in the wrong order on a GPU node would have said nothing.
        """
        prep_sequence.append([action, detail])

    def _set_global(name: str, value: float) -> bool:
        """Set a Context global, reporting LOUDLY when the system has no such parameter.

        **Silence here would be the worst outcome.** A system built without the preparation
        pins would simply not be pinned, the annealing would proceed, and the leg would look
        exactly like a prepared one -- so absence is announced rather than tolerated quietly.
        It is not fatal, because a caller may legitimately hand in a system built elsewhere.
        """
        if name not in context.getParameters():
            _progress(f"NOT PREPARED: this system has no {name!r} parameter, so that part of "
                      "the preparation did not happen. A system from `atm.build` always has "
                      "it; one built another way may not")
            return False
        context.setParameter(name, float(value))
        _record(f"set:{name}", float(value))
        return True

    def _report_gap(label: str) -> float:
        """`u1 - u0` against the bar leg 2 has to clear, after every preparation stage.

        **The bar is not a style choice.** `Direction=-1` evaluates the softplus on a NEGATIVE
        perturbation, which the softcore does not cap, so once `u1 - u0` exceeds
        `SOFTPLUS_OVERFLOW_KJ` the exponential overflows and the window reads `inf`. Reporting
        it here is what turns "the leg died" into "the preparation got this far".
        """
        u1, u0 = _perturbation(atm_force, context)
        gap = u1 - u0
        verdict = "under the bar" if abs(gap) < SOFTPLUS_OVERFLOW_KJ else "OVER THE BAR"
        _progress(f"{label}: u0={u0:.4e} u1={u1:.4e} u1-u0={gap:.4e} kJ/mol "
                  f"({verdict}; bar {SOFTPLUS_OVERFLOW_KJ:.4e})")
        return gap

    # ---- PREPARATION ---------------------------------------------------------------------
    # AToM's `abfe_structprep`, whose two halves we did not have: pin the solute so only the
    # solvent reorganises, and widen the softcore while that happens. Minimisation and NPT are
    # already done upstream by `rebuild_for_atm` on a system that has no ATMForce at all --
    # which is also where AToM does them.
    integrator.setStepSize(PREP_TIMESTEP_FS * unit.femtosecond)
    _record("timestep_fs", PREP_TIMESTEP_FS)
    pinned = _set_global(_restraints.PREP_RESTRAINT_PARAMETER,
                         _restraints.prep_restraint_k_kj())
    _set_global(openmm.ATMForce.Umax(), _atm.PREP_UMAX_KJ)
    _set_global(openmm.ATMForce.Ubcore(), _atm.PREP_UBCORE_KJ)
    _record("gap", _report_gap("before annealing"))

    anneal_started = time.time()
    anneal_clock = _clock_ps()
    anneal_steps = max(1, int(round(ANNEAL_PS * 1000.0 / PREP_TIMESTEP_FS)))
    per_state = max(1, anneal_steps // max(1, half))
    _progress(f"annealing: {ANNEAL_PS:.0f} ps over {half} states to the intermediate "
              f"({per_state} steps each at {PREP_TIMESTEP_FS:.0f} fs, solute pinned, "
              f"softcore umax={_atm.PREP_UMAX_KCAL:.0f} ubcore="
              f"{_atm.PREP_UBCORE_KCAL:.0f} kcal/mol)")
    for index in range(half):
        _set(schedule[index])
        integrator.step(per_state)
    anneal_seconds = round(time.time() - anneal_started, 3)
    _progress(f"annealed in {anneal_seconds:.1f} s; at Lambda1=Lambda2="
              f"{schedule[half - 1].get('Lambda1', 0.0):.2f}")
    _record("anneal", round(_clock_ps() - anneal_clock, 4))
    _record("gap", _report_gap("after annealing"))

    # RELEASE THE PINS, THEN EQUILIBRATE AT LAMBDA=1/2 -- in that order, which is AToM's.
    # The pins exist to make the solvent do the moving; holding them through the equilibration
    # would hand production a solute frozen in a pose it never relaxed into.
    released = bool(pinned) and RELEASE_PINS_BEFORE_EQUIL
    if released:
        _set_global(_restraints.PREP_RESTRAINT_PARAMETER, 0.0)
    _record("pins", "released" if released else ("held" if pinned else "never set"))
    equil_steps = max(1, int(round(PREP_EQUIL_PS * 1000.0 / PREP_TIMESTEP_FS)))
    _progress(f"equilibrating {PREP_EQUIL_PS:.0f} ps at the intermediate, pins "
              f"{'released' if released else 'HELD'} ({equil_steps} steps)")
    equil_started = time.time()
    equil_clock = _clock_ps()
    _set(schedule[half - 1])
    integrator.step(equil_steps)
    equil_seconds = round(time.time() - equil_started, 3)
    _record("equilibrate", round(_clock_ps() - equil_clock, 4))
    _record("gap", _report_gap("after the intermediate equilibration"))

    # Back to production: the softcore the SCHEDULE was built against, and the production
    # timestep. Leaving the wide one in place would estimate a different Hamiltonian from the
    # one `atm.build` and `estimate` both describe.
    _set_global(openmm.ATMForce.Umax(), _atm.UMAX_KJ)
    _set_global(openmm.ATMForce.Ubcore(), _atm.UBCORE_KJ)
    integrator.setStepSize(timestep_fs * unit.femtosecond)
    _record("timestep_fs", float(timestep_fs))
    prep_gap = _report_gap("at the production softcore")
    _record("gap", prep_gap)

    # Every replica starts from the ANNEALED configuration, not from the bound frame. That is
    # the point of annealing: the far windows are entered from a box that has already made
    # room for the displaced ligand.
    annealed = context.getState(getPositions=True, getVelocities=True)

    # THE ANNEALED FRAME IS SAVED, AND u0/u1 REPORTED EITHER SIDE OF THE ANNEALING.
    #
    # **Why, measured: job `25435318`.** It annealed for 250 s, took a `Particle coordinate is
    # NaN` on the first exchange step, and left NOTHING that could say whether the annealing
    # had helped -- the annealed state was a local that went out of scope. Answering "did 250
    # ps clear the overlap?" then costs another GPU hour. It costs one `getState` here.
    # **Only when there is a leg directory to put it in.** `out_dir or "."` wrote it into the
    # working directory instead, which on a login node means into the repository -- caught by
    # `git status` after this very change, which is exactly how a library comes to litter the
    # tree of whoever imports it.
    if out_dir:
        try:
            with open(os.path.join(out_dir, ANNEALED_FILENAME), "w") as fh:
                fh.write(openmm.XmlSerializer.serialize(annealed))
        except OSError as exc:  # noqa: BLE001  -- a leg must not die for want of a diagnostic
            _progress(f"could not save the annealed frame: {exc}")
    _progress(f"annealing moved u0 {u0_before:.4e} -> {_perturbation(atm_force, context)[1]:.4e}"
              f" and u1 {u1_before:.4e} -> {_perturbation(atm_force, context)[0]:.4e} kJ/mol")

    # A WINDOW THAT CANNOT BE STEPPED IS NAMED NOW, NOT DISCOVERED BY A NaN LATER.
    #
    # Job `25435318` again: the traceback came from `integrator.step` and named no replica, no
    # state and no lambda, so which end of the ladder was unusable had to be reconstructed
    # afterwards by hand. Measured on that leg's own box, windows 5 and 6 read `inf` and
    # windows 4 and 7 carried forces of 1.9e12 and 3.8e12 kJ/mol/nm -- every one of them
    # knowable in the two seconds this loop takes, before a single step is run.
    unusable = []
    for index, params in enumerate(schedule):
        _set(params)
        energy = context.getState(getEnergy=True).getPotentialEnergy().value_in_unit(
            unit.kilojoule_per_mole)
        if not math.isfinite(energy) or abs(energy) > MAX_START_ENERGY_KJ:
            unusable.append((index, params.get("Lambda1", 0.0), params.get("Lambda2", 0.0),
                             params.get("Direction", 1.0), energy))
    if unusable:
        rows = "; ".join(f"window {i} (L1={l1:.2f} L2={l2:.2f} dir={d:+.0f}) U={e:.4e}"
                         for i, l1, l2, d, e in unusable)
        raise SamplingFailed(
            f"{len(unusable)} of {n_states} windows cannot be stepped from the annealed frame: "
            f"{rows}. A window reading `inf` or |U| above {MAX_START_ENERGY_KJ:.0e} kJ/mol is "
            "not a sampling problem and more steps will not reach it -- it is a configuration "
            "that has never accommodated the displaced ligand. **On a Direction=-1 leg the "
            "softcore does NOT protect this**: it caps the perturbation from ABOVE only, so a "
            "large NEGATIVE u0-u1 passes through uncapped and the softplus overflows. The leg "
            "needs a starting configuration for its second leg, which annealing to Lambda=1/2 "
            "did not produce"
        )
    states = [annealed] * n_states
    assignment = list(range(n_states))          # assignment[replica] -> state

    _progress(f"start: {n_states} replicas x {n_cycles} cycles x {exchange_steps} steps "
              f"({EXCHANGE_PS:.0f} ps), discarding the first {discard}, "
              f"{system.getNumParticles()} particles, "
              f"platform {context.getPlatform().getName()}")

    # PRODUCTION'S OWN CLOCK, separate from the leg's. Probe `25444989` reported "4.01 ns/day
    # aggregate" for a cycle that actually ran at ~80 -- because `started` predates the 815 s
    # of preparation, so the rate was understated twentyfold. A throughput number that silently
    # includes setup is how a leg comes to be sized wrongly.
    production_started = time.time()
    prep_seconds = round(production_started - started, 3)
    rows_by_state: List[List[List[float]]] = [[] for _ in range(n_states)]
    seconds_by_state = [0.0] * n_states
    attempts: Dict[str, List[int]] = {}
    visited = [{i} for i in range(n_states)]
    rng = random.Random(seed if seed is not None else 0)
    report_every = max(1, n_cycles // 10)

    # WHERE THE WATER IS, PER STATE. Resolved once, outside the loop: the topology does not
    # change and re-reading the prmtop every cycle would cost more than the measurement.
    # `water_oxygens` is empty when the topology cannot be read, and the hydration record is
    # then omitted entirely rather than filled with zeros -- a zero count and "not measured"
    # are different findings and only one of them is about the solvent.
    ligand_indices = [int(i) for i in (getattr(built, "ligand_indices", None) or [])]
    displacement = [float(v) for v in (getattr(built, "displacement_nm", None) or [0.0] * 3)]
    water_oxygens: List[int] = []
    try:
        import openmm.app as _app  # noqa: PLC0415
        water_oxygens = _box.water_oxygen_indices(
            _app.AmberPrmtopFile(str(getattr(inputs, "prmtop", ""))).topology)
    except Exception as exc:  # noqa: BLE001 -- reported, never fatal: this is an instrument
        _progress(f"hydration: NOT MEASURED, could not read the topology ({exc})")
    hydration_by_state: List[List[Dict[str, Any]]] = [[] for _ in range(n_states)]
    history: List[List[int]] = []
    measuring_hydration = bool(water_oxygens and ligand_indices)
    if measuring_hydration:
        _progress(f"hydration: {len(water_oxygens)} water oxygens, "
                  f"{len(ligand_indices)} ligand atoms, shell "
                  f"{_box.HYDRATION_SHELL_NM:.2f} nm")

    for cycle in range(n_cycles):
        rows: List[List[float]] = [[] for _ in range(n_states)]
        for replica in range(n_states):
            replica_started = time.time()
            state_index = assignment[replica]
            context.setState(states[replica])
            _set(schedule[state_index])
            integrator.step(exchange_steps)
            # The cross-evaluation, which fills a row of u_kn AND is exactly the matrix the
            # exchange test needs -- so replica exchange costs no second energy evaluation.
            row: List[float] = []
            for other in schedule:
                _set(other)
                row.append(context.getState(getEnergy=True).getPotentialEnergy()
                           .value_in_unit(unit.kilojoule_per_mole))
            rows[replica] = row
            states[replica] = context.getState(getPositions=True, getVelocities=True)
            # FILED UNDER THE STATE IT WAS SAMPLED AT, for the same reason the energy rows are
            # (`file_rows_by_state`): hydration is a property of the lambda window, and filing
            # it under the replica would pool frames drawn from different Hamiltonians.
            if measuring_hydration:
                hydration_by_state[state_index].append(_box.site_hydration(
                    states[replica].getPositions(asNumpy=True).value_in_unit(unit.nanometer),
                    [states[replica].getPeriodicBoxVectors()
                     .value_in_unit(unit.nanometer)[i][i] for i in range(3)],
                    ligand_indices=ligand_indices,
                    water_oxygens=water_oxygens,
                    displacement_nm=displacement))
            seconds_by_state[state_index] += time.time() - replica_started

        # Filed BEFORE the exchange, under the assignment the stepping actually used.
        if cycle >= discard:
            file_rows_by_state(rows_by_state, rows, assignment)
        # The assignment the stepping ACTUALLY used, appended before the swap rewrites it.
        history.append(list(assignment))

        assignment, tried = attempt_exchanges(assignment, rows, kt_kj, rng, cycle)
        for state_i, state_j, accepted in tried:
            key = f"{state_i}-{state_j}"
            counts = attempts.setdefault(key, [0, 0])
            counts[0] += 1
            counts[1] += int(accepted)
        for replica, state_index in enumerate(assignment):
            visited[replica].add(state_index)

        if (cycle + 1) % report_every == 0 or cycle + 1 == n_cycles:
            elapsed = time.time() - production_started
            done = (cycle + 1) * exchange_steps * n_states * timestep_fs * 1e-6
            taken = sum(c[1] for c in attempts.values())
            offered = sum(c[0] for c in attempts.values()) or 1
            _progress(f"cycle {cycle + 1}/{n_cycles}: {elapsed:.1f} s, "
                      f"{done / elapsed * 86400:.2f} ns/day aggregate (incl. cross-eval), "
                      f"exchange acceptance {taken / offered:.2f}")

    out = [WindowSamples(window=index,
                         lambda1=float(schedule[index].get("Lambda1", 0.0)),
                         energies_kj=rows_by_state[index],
                         seconds=round(seconds_by_state[index], 3))
           for index in range(n_states)]

    # MIXING, REPORTED RATHER THAN INFERRED. A ladder that never exchanges is the failure mode
    # of this whole method, and it looks exactly like a ladder that did -- same artifact, same
    # window count, a free energy that is simply wrong. These are what distinguish them.
    acceptance = {key: round(c[1] / c[0], 4) for key, c in sorted(attempts.items()) if c[0]}
    traversed = sum(1 for seen in visited if len(seen) == n_states)
    trips, total_trips = count_traversals(history, n_states)
    _progress(f"done: {n_cycles} cycles in {time.time() - started:.1f} s; "
              f"{traversed}/{n_states} replicas visited every state; "
              f"{total_trips} end-to-end ladder traversals "
              f"({sum(1 for t in trips if t)} of {n_states} replicas crossed at least once)")

    # THE HYDRATION PROFILE, WHICH IS THE PART THAT SPEAKS TO PHYSICS. Mean waters in the
    # vacated site should RISE with state index -- near the bound value at window 0 and at
    # bulk density by the last window of leg 2 -- because the ligand's real coordinates never
    # move and the unbound end is only physical once water has filled the space it leaves.
    # **A FLAT PROFILE IS THE FINDING, NOT A NULL RESULT**: it would mean the far windows are
    # sampling a cavity that should not be there, and no amount of ladder tuning fixes that.
    hydration = summarise_hydration(hydration_by_state)
    if hydration:
        _progress("hydration by window (vacated/occupied mean waters): " + ", ".join(
            f"{h['window']}:{h['vacated_waters_mean']:.1f}/{h['occupied_waters_mean']:.1f}"
            for h in hydration))

    leg = SampledLeg(
        windows=out,
        temperature_k=float(temperature_k),
        ns_per_window=float(ns_per_window),
        timestep_fs=float(timestep_fs),
        steps_per_sample=exchange_steps,
        device=_device_report(context),
        seconds=round(time.time() - started, 3),
        provenance={
            "n_windows": n_states,
            "sampling": "Hamiltonian replica exchange",
            "n_cycles": n_cycles,
            "exchange_ps": EXCHANGE_PS,
            "exchange_steps": exchange_steps,
            "cycles_discarded": discard,
            "equilibration_fraction": EQUILIBRATION_FRACTION,
            "anneal_ps": ANNEAL_PS,
            "anneal_seconds": anneal_seconds,
            # What the annealing DID, not only what it was asked for -- a provenance key that
            # records the request alone cannot tell a run that annealed from one that skipped
            # it, which is a mutation that measured no effect until these two were added.
            "anneal_steps_per_state": per_state,
            # WHAT PREPARATION DID, IN ORDER. Every claim about the preparation -- widened
            # then restored, pinned then released, prep timestep then production -- is a
            # claim about SEQUENCE, and a final state cannot carry one.
            "prep_sequence": prep_sequence,
            "prep_equil_ps": PREP_EQUIL_PS,
            "prep_timestep_fs": PREP_TIMESTEP_FS,
            "prep_gap_kj": prep_gap,
            "prep_seconds": prep_seconds,
            "production_seconds": round(time.time() - production_started, 3),
            "softplus_overflow_kj": SOFTPLUS_OVERFLOW_KJ,
            "anneal_states": half,
            "exchange_acceptance": acceptance,
            "replicas_visiting_every_state": traversed,
            # MIXING, THE STATISTIC THAT CAN FALL. See `count_traversals`: coverage above is
            # satisfied once and forever, traversals keep counting. A round trip is two.
            "ladder_traversals": total_trips,
            "ladder_traversals_by_replica": trips,
            # `[]` means NOT MEASURED -- the topology could not be read -- and is not the same
            # as a profile of zeros, which would mean the sites are dry.
            "site_hydration": hydration,
            "hydration_shell_nm": _box.HYDRATION_SHELL_NM,
            "samples_per_state": [len(r) for r in rows_by_state],
            "platform": context.getPlatform().getName(),
            "seed": seed,
        },
    )
    del context, integrator
    return leg
