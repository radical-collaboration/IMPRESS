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
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List

#: The file the sampler writes and the adapter reads back. Named like `md_label.json` and for
#: the same reason: the result crosses the process boundary as the artifact the tool already
#: wrote, so there is no second serialisation format to keep in step.
SAMPLES_FILENAME = "abfe_samples.json"

#: Steps between saved frames. 1000 at a 2 fs timestep is 2 ps, matching the frame spacing
#: `md_label` settled on in the sampling-provenance episode -- so the two labels' frames are
#: comparable rather than accidentally different.
STEPS_PER_SAMPLE = 1000

#: Equilibration steps at each window before any sample is kept, so a window is not measured
#: while it is still relaxing from the previous lambda.
EQUILIBRATION_STEPS = 500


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
           friction_per_ps: float = 1.0) -> SampledLeg:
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

    steps_total = max(1, int(round(ns_per_window * 1e6 / timestep_fs)))
    n_samples = max(1, steps_total // STEPS_PER_SAMPLE)

    _progress(f"start: {len(schedule)} windows x {n_samples} samples x "
              f"{STEPS_PER_SAMPLE} steps (+{EQUILIBRATION_STEPS} eq), "
              f"{system.getNumParticles()} particles, "
              f"platform {context.getPlatform().getName()}")
    report_every = max(1, n_samples // 10)

    out: List[WindowSamples] = []
    for index, params in enumerate(schedule):
        window_started = time.time()
        for name, value in params.items():
            try:
                context.setParameter(name, float(value))
            except Exception as exc:  # noqa: BLE001
                raise SamplingFailed(
                    f"window {index} could not set ATM parameter {name!r}: {exc}. The "
                    "schedule and the force's own parameter names disagree, which would "
                    "otherwise sample the SAME state n times and estimate zero"
                ) from exc
        integrator.step(EQUILIBRATION_STEPS)

        rows: List[List[float]] = []
        for _ in range(n_samples):
            integrator.step(STEPS_PER_SAMPLE)
            # The cross-evaluation. Reading the energy at every lambda from ONE configuration
            # is what fills a row of `u_kn`; without it there is only the diagonal and no
            # estimator can run.
            row: List[float] = []
            for other in schedule:
                for name, value in other.items():
                    context.setParameter(name, float(value))
                energy = context.getState(getEnergy=True).getPotentialEnergy()
                row.append(energy.value_in_unit(unit.kilojoule_per_mole))
            # Put the sampling state back before stepping on.
            for name, value in params.items():
                context.setParameter(name, float(value))
            rows.append(row)
            if len(rows) % report_every == 0 or len(rows) == n_samples:
                elapsed = time.time() - window_started
                simulated_ns = (EQUILIBRATION_STEPS + len(rows) * STEPS_PER_SAMPLE) \
                    * timestep_fs * 1e-6
                _progress(f"window {index}/{len(schedule)}: sample {len(rows)}/{n_samples}, "
                          f"{elapsed:.1f} s, {simulated_ns / elapsed * 86400:.2f} ns/day effective (incl. cross-eval)")

        out.append(WindowSamples(window=index, lambda1=float(params.get("Lambda1", 0.0)),
                                 energies_kj=rows,
                                 seconds=round(time.time() - window_started, 3)))

    _progress(f"done: {len(out)} windows in {time.time() - started:.1f} s")
    leg = SampledLeg(
        windows=out,
        temperature_k=float(temperature_k),
        ns_per_window=float(ns_per_window),
        timestep_fs=float(timestep_fs),
        steps_per_sample=STEPS_PER_SAMPLE,
        device=_device_report(context),
        seconds=round(time.time() - started, 3),
        provenance={
            "n_windows": len(schedule),
            "samples_per_window": n_samples,
            "equilibration_steps": EQUILIBRATION_STEPS,
            "platform": context.getPlatform().getName(),
            "seed": seed,
        },
    )
    del context, integrator
    return leg
