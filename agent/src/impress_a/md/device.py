"""Which device did OpenMM actually bind? Measured, not inferred.

**WHY THIS IS NOT A ONE-LINER** (asteer rows 203, 192; episode
`2026-12-11-label-device-provenance`). OpenMM's CUDA platform exposes exactly two device
properties, ``DeviceIndex`` and ``DeviceName``, and **``DeviceIndex`` is an index into the
*visible* set** -- relative to ``CUDA_VISIBLE_DEVICES``. So recording it answers a placement
question with the variable the question is about. Job ``25191085`` had to identify cards by **PCI
bus id** for that exact reason, and a label recording an index would hand the next read-out the
same circular answer.

**So this asks NVML which card is running this process**, which is the authoritative question
``nvidia-smi --query-compute-apps`` answered externally in that job:

* NVML enumerates every device on the machine and **ignores ``CUDA_VISIBLE_DEVICES``**, so its
  answer is machine-absolute and needs no index arithmetic;
* ``nvmlDeviceGetComputeRunningProcesses`` per device, matched against this pid, names the card.

**Everything degrades to ``None``, which means CANNOT PROVE and never "probably device 0".** No
``pynvml``, no NVML driver, a platform with no device, a pid NVML does not list: each records
absence. That rule is the whole value of the field -- a device provenance that guesses is worse
than none, because it reads as evidence.

**On the CPU platform it records ``Threads`` instead**, and that is not a consolation prize: an
MD on the CPU platform ran with every logical core it could see until 2026-12-11, and the only
thing that revealed it was NCSA stopping the process and sending mail (asteer row 200). A label
that records its own thread count makes that visible from an artifact.
"""

from __future__ import annotations

import os
from typing import Any, Dict, Optional

#: What `observed_device` reports when it cannot measure anything at all. A dict rather than
#: `None` so the *platform* is still recorded: "CUDA, and we could not tell which card" is a
#: different and more useful statement than "no information".
UNKNOWN = "unknown"


def _openmm_property(context: Any, platform: Any, name: str) -> Optional[str]:
    """One platform property of a live context, or `None` if it has none of that name."""
    try:
        if name not in list(platform.getPropertyNames()):
            return None
        value = platform.getPropertyValue(context, name)
    except Exception:  # noqa: BLE001 - a property that cannot be read is an absence, not a stop
        return None
    text = str(value).strip()
    return text or None


def _nvml_card_for_this_process() -> Optional[Dict[str, Any]]:
    """The PCI bus id and name of the card running THIS pid, from NVML. `None` if unknown.

    **Machine-absolute by construction**: NVML ignores `CUDA_VISIBLE_DEVICES`, so the bus id it
    reports is the node's own name for the card and cannot be remapped by what the job or Dragon
    set. That is what makes this comparable across replicates, across labels and against a
    `gpusample.csv`.

    Imported function-locally and absent is not an error: this runs inside a measurement whose
    job is to produce three labels, and a missing diagnostic must not cost them.
    """
    try:
        import pynvml  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return None
    pid = os.getpid()
    try:
        pynvml.nvmlInit()
    except Exception:  # noqa: BLE001 - no driver, no permission, not a GPU node
        return None
    try:
        for index in range(pynvml.nvmlDeviceGetCount()):
            handle = pynvml.nvmlDeviceGetHandleByIndex(index)
            try:
                procs = pynvml.nvmlDeviceGetComputeRunningProcesses(handle)
            except Exception:  # noqa: BLE001 - some drivers refuse this per device
                continue
            if pid not in {getattr(p, "pid", None) for p in procs}:
                continue
            info = pynvml.nvmlDeviceGetPciInfo(handle)
            bus = getattr(info, "busId", None)
            if isinstance(bus, bytes):
                bus = bus.decode("ascii", "replace")
            name = pynvml.nvmlDeviceGetName(handle)
            if isinstance(name, bytes):
                name = name.decode("ascii", "replace")
            return {"pci_bus_id": str(bus) if bus else None,
                    "nvml_name": str(name) if name else None,
                    "nvml_index": index,
                    "source": "nvml-compute-processes"}
        return None
    except Exception:  # noqa: BLE001
        return None
    finally:
        try:
            pynvml.nvmlShutdown()
        except Exception:  # noqa: BLE001
            pass


def observed_device(context: Any, platform_name: str) -> Dict[str, Any]:
    """What this replica's MD actually ran on, as far as it can be measured in-process.

    `context` is a live `openmm.Context` -- `simulation.context` -- because a device is only
    bound once a context exists, and the question "which card" has no answer before that.

    Returns a dict that always carries `platform`, and carries whatever else was measurable:

    * CUDA: `pci_bus_id` and `nvml_name` from NVML (machine-absolute), `device_index` and
      `device_name` from OpenMM (visible-set-relative, interpretable once the bus id is there),
      and `visible_devices` -- the `CUDA_VISIBLE_DEVICES` this process was given, which is the
      dispatcher's side of the same fact and is kept so the two can DISAGREE;
    * CPU: `threads`, OpenMM's own `Threads` property (row 200).

    **A key is absent, or present and `None`, when it could not be measured.** Nothing here
    defaults to a device.
    """
    out: Dict[str, Any] = {"platform": platform_name or UNKNOWN}
    try:
        platform = context.getPlatform()
    except Exception:  # noqa: BLE001
        platform = None

    if platform is not None:
        if platform_name == "CPU":
            out["threads"] = _openmm_property(context, platform, "Threads")
        else:
            out["device_index"] = _openmm_property(context, platform, "DeviceIndex")
            out["device_name"] = _openmm_property(context, platform, "DeviceName")

    if platform_name != "CPU":
        # Recorded verbatim, including absent: under Dragon the Policy sets this in the child and
        # under the concurrent backend `Placement.placement_env()` does, so it is the environment's
        # claim about what this process may use. The NVML answer below is what it DID use.
        out["visible_devices"] = os.environ.get("CUDA_VISIBLE_DEVICES")
        card = _nvml_card_for_this_process()
        if card is not None:
            out.update(card)
    return out


def resolve_device(devices: list) -> Optional[Dict[str, Any]]:
    """One device record for a whole measurement, or a reported DISAGREEMENT.

    Three replicates could in principle land on three cards -- that is what
    [197](asteer BACKLOG)'s replicate-spreading would deliberately do -- so collapsing them to
    one value would hide the thing somebody later wants to see.

    * all replicates agree -> that record;
    * they differ -> `{"disagreement": [...]}, which a reader cannot mistake for a placement;
    * nothing measurable -> `None`, meaning CANNOT PROVE.

    **Never the first replicate's value as a stand-in for the rest**: a test pins that, because
    picking the first is the natural shortcut and it would silently report a fiction.
    """
    present = [d for d in devices if d]
    if not present:
        return None
    first = present[0]
    key = lambda d: (d.get("pci_bus_id"), d.get("platform"), d.get("threads"))  # noqa: E731
    if all(key(d) == key(first) for d in present):
        return dict(first)
    return {"disagreement": [dict(d) for d in present]}
