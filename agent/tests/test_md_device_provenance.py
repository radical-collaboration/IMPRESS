"""Row 203: a label that proves which GPU it ran on.

`md_label.json` carried no device at all until 2026-12-11, so the only record was
`usage.cuda_visible_devices` -- written by `dispatch.py` from `placement.gpu_index`, the device
the scheduler INTENDED. There was never a second value for it to disagree with, which is why
[192]'s criterion 3 was structurally unanswerable rather than merely unanswered.

The criteria these guard are in `plans/2026-12-11-label-device-provenance-episode.md`, written
before the code.
"""
from __future__ import annotations

import json
from dataclasses import fields

import pytest

pytest.importorskip("impress_a", reason="impress-a is not installed in this environment")

from impress_a.md import device as devmod  # noqa: E402
from impress_a.md.protocol import Measured  # noqa: E402


# -- criterion 4, and it asks PRODUCTION: a real OpenMM CPU context ----------------------


def test_a_cpu_run_records_its_thread_count_and_no_card():
    """**Criterion 4.** On CPU there is no card, and the useful fact is the thread count.

    **This is not a consolation prize.** Until 2026-12-11 an MD on the CPU platform ran with
    every logical core it could see -- `OPENMM_CPU_THREADS` was missing from `THREAD_VARS` and
    OpenMM reads none of the other four -- and the only thing that revealed it was NCSA stopping
    the process and sending mail (row 200). A label that records its own thread count makes that
    visible from an artifact instead.

    Uses a REAL `openmm.Context` on the CPU platform, so it asks production rather than a stub.
    It asserts the value is RECORDED and numeric, not what it is: the cap is an environment
    variable OpenMM reads when the platform initialises, so what this process reports depends on
    how it was started. `test_the_thread_cap_only_bites_in_a_fresh_process` is where the cap
    itself is checked, in the only place it can be.
    """
    openmm = pytest.importorskip("openmm")
    system = openmm.System()
    system.addParticle(1.0)
    context = openmm.Context(system, openmm.VerletIntegrator(0.001),
                             openmm.Platform.getPlatformByName("CPU"))
    try:
        out = devmod.observed_device(context, "CPU")
    finally:
        del context
    assert out["platform"] == "CPU"
    assert out.get("threads") and str(out["threads"]).isdigit(), out
    # No card, and no pretence of one.
    assert "pci_bus_id" not in out
    assert "visible_devices" not in out


def test_the_thread_cap_only_bites_in_a_fresh_process_which_is_where_it_is_applied():
    """**The production joint for row 200, and it corrected a belief of mine.**

    `OPENMM_CPU_THREADS` was added to `exec/resources.THREAD_VARS` on 2026-12-11 after NCSA
    stopped a CPU label that had burned **01:03:58 of CPU time in 246 s of wall**. Writing that
    test in-process showed OpenMM report **128** threads with the variable set to 3: it reads the
    variable when the **platform initialises**, so an `os.environ` assignment after `import
    openmm` does nothing at all.

    That does NOT weaken the fix -- `thread_caps` goes into the environment of a CHILD, and since
    the route move (row 199) the MD *is* a child, so it reads the variable at its own start-up.
    But it does mean the only honest place to assert the cap is a fresh interpreter, and that any
    in-process attempt to cap OpenMM is ineffective. Both are worth a standing test.
    """
    import subprocess
    import sys

    code = ("import openmm;"
            "s=openmm.System(); s.addParticle(1.0);"
            "c=openmm.Context(s, openmm.VerletIntegrator(0.001),"
            " openmm.Platform.getPlatformByName('CPU'));"
            "p=c.getPlatform();"
            "print(p.getPropertyValue(c,'Threads'))")
    env = dict(__import__("os").environ, OPENMM_CPU_THREADS="3")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True,
                         env=env, timeout=300)
    assert out.returncode == 0, out.stderr[-500:]
    assert out.stdout.strip() == "3", (
        "OPENMM_CPU_THREADS did not cap a FRESH process, which is the one place it must: "
        f"got {out.stdout.strip()!r}. THREAD_VARS carries it for exactly this path (row 200).")


# -- criterion 1: a bus id, not an index -------------------------------------------------


class _StubPlatform:
    def __init__(self, props):
        self._props = props

    def getPropertyNames(self):
        return list(self._props)

    def getPropertyValue(self, _context, name):
        return self._props[name]


class _StubContext:
    def __init__(self, platform):
        self._platform = platform

    def getPlatform(self):
        return self._platform


def _cuda_context():
    return _StubContext(_StubPlatform({"DeviceIndex": "0", "DeviceName": "NVIDIA A40"}))


def test_a_cuda_run_records_a_pci_bus_id_and_not_only_an_index(monkeypatch):
    """**Criterion 1, and the reason the whole episode is not a one-liner.**

    OpenMM's `DeviceIndex` is an index into the VISIBLE set, so it answers a placement question
    with the variable the question is about. Job 25191085 had to identify cards by bus id for
    exactly that reason.
    """
    monkeypatch.setattr(devmod, "_nvml_card_for_this_process",
                        lambda: {"pci_bus_id": "00000000:07:00.0", "nvml_name": "NVIDIA A40",
                                 "nvml_index": 0, "source": "nvml-compute-processes"})
    monkeypatch.setenv("CUDA_VISIBLE_DEVICES", "2")
    out = devmod.observed_device(_cuda_context(), "CUDA")
    assert out["pci_bus_id"] == "00000000:07:00.0"
    assert out["source"] == "nvml-compute-processes"
    # OpenMM's own view is kept beside it, now interpretable, and the dispatcher's claim is kept
    # so the two CAN disagree -- which is the entire point of the field.
    assert out["device_index"] == "0"
    assert out["visible_devices"] == "2"


# -- criterion 5: every failure path records absence -------------------------------------


def test_no_pynvml_records_absence_rather_than_device_zero(monkeypatch):
    """**Criterion 5.** A device provenance that guesses is worse than none: it reads as evidence."""
    monkeypatch.setattr(devmod, "_nvml_card_for_this_process", lambda: None)
    out = devmod.observed_device(_cuda_context(), "CUDA")
    assert "pci_bus_id" not in out, "an unmeasurable card must not acquire one"
    assert out["platform"] == "CUDA", "the platform is still known and still recorded"


def test_nvml_raising_is_an_absence_and_not_a_failed_measurement(monkeypatch):
    """A broken diagnostic must not cost the three labels the measurement exists to produce."""
    class _Boom:
        def __getattr__(self, _name):
            raise RuntimeError("no driver here")

    monkeypatch.setitem(__import__("sys").modules, "pynvml", _Boom())
    assert devmod._nvml_card_for_this_process() is None


def test_a_context_with_no_platform_is_absence_too():
    class _Bad:
        def getPlatform(self):
            raise RuntimeError("gone")

    out = devmod.observed_device(_Bad(), "CUDA")
    assert out["platform"] == "CUDA"
    assert "device_index" not in out


# -- criterion 7: a disagreement is reported, never resolved to the first -----------------


def test_replicates_on_different_cards_are_reported_as_disagreeing():
    """**Criterion 7.** Picking the first is the natural shortcut and it reports a fiction.

    Three replicas CAN legitimately land on three cards -- [197]'s replicate spreading would do
    it deliberately -- so collapsing them hides what somebody later wants to see.
    """
    a = {"pci_bus_id": "00000000:07:00.0", "platform": "CUDA"}
    b = {"pci_bus_id": "00000000:46:00.0", "platform": "CUDA"}
    out = devmod.resolve_device([a, b])
    assert "disagreement" in out
    assert {d["pci_bus_id"] for d in out["disagreement"]} == {a["pci_bus_id"], b["pci_bus_id"]}
    assert out.get("pci_bus_id") is None, "a disagreement must not read as a placement"


def test_agreeing_replicates_resolve_to_that_one_card():
    a = {"pci_bus_id": "00000000:07:00.0", "platform": "CUDA"}
    assert devmod.resolve_device([a, dict(a), dict(a)]) == a


def test_nothing_measurable_resolves_to_cannot_prove():
    assert devmod.resolve_device([None, None]) is None
    assert devmod.resolve_device([]) is None


# -- criterion 6: the artifact still round-trips, both ways -------------------------------


def test_the_new_field_is_last_so_no_positional_caller_moves():
    """The field-order discipline [197] added; `tests/test_api_snapshot.py` is asteer's, not ours."""
    assert [f.name for f in fields(Measured)][-1] == "device"


def test_an_artifact_written_before_this_change_still_loads(tmp_path):
    """**The half that would bite silently.** `Measured.load` refuses an UNKNOWN field, so the
    dataclass and the writer must change together -- but a record written BEFORE the change has
    no `device` at all, and 78 of those are on disk."""
    blob = Measured(out_dir=str(tmp_path), ns_per_leg={"apo": 1.0}).as_dict()
    blob.pop("device")
    (tmp_path / "md_label.json").write_text(json.dumps(blob))
    back = Measured.load(str(tmp_path))
    assert back.device is None, "absent must read as CANNOT PROVE"


def test_a_device_survives_the_round_trip(tmp_path):
    card = {"platform": "CUDA", "pci_bus_id": "00000000:07:00.0", "visible_devices": "1"}
    Measured(out_dir=str(tmp_path), device=card).save(str(tmp_path))
    assert Measured.load(str(tmp_path)).device == card
