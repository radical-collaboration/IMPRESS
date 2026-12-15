"""`abfe_label`'s protocol: resolve a holo leg, size a box ATM can use, build the system.

**It builds and it does not run, and that is the design.** `ABFELabelAgent` still refuses --
one layer later than it used to, and for the reason that is actually true. What is missing is
**sampling across the lambda windows and a free-energy estimator over them**; what is no longer
missing is the engine.

**Three things were measured on 2026-12-14** (asteer rows [132], [205]; episode
`2026-12-14-abfe-first-leg`), and together they are why this package exists:

1. **The ATM engine is present.** The campaign VE holds **OpenMM 8.6.1** and
   ``openmm.ATMForce`` imports -- native since OpenMM 8.1. The refusal's *"an ATM/alchemical
   engine that nothing here has"* was stale.
2. **The equilibrated holo frame is present, 114 times over.** Every `md_label` leg on disk
   carries ``system.prmtop``, ``system.inpcrd``, ``equilibrated.pdb`` and ``equilibrated.xml``
   -- the last a real ``State``, 20 942 positions after 30 000 equilibration steps.
3. **But that frame's box is too small for ATM**, which nothing recorded. Measured: box
   **6.19 x 6.04 x 5.60 nm** against a solute extent of **4.26 x 4.22 x 3.37 nm**, about
   **0.97 nm of water a side**, where the rule in `abfe.box` wants **6.5-8.5 nm**. So a holo
   frame is **necessary and not sufficient**, and ABFE re-solvates rather than inherits.

**The modules, and the order they are used in:**

=============== ===============================================================
`inputs`        resolve a holo leg, or refuse by name; read the ligand resname
`box`           measure the box; decide whether it can host a displacement
`solvate`       rebuild at the ATM padding, reusing `md/system.py`'s `build_leg`
`atm`           construct the `System` and its `ATMForce`; run nothing
=============== ===============================================================

**Nothing in this package reports a metric**, and that is deliberate rather than unfinished. A
label's output supersedes a prediction and is never recomputed, so an invented ``dg_abfe`` would
write itself into the design tree as measured truth and train Model C against itself. The
deliverable here is a system and a refusal.

**When sampling lands it goes out through ``run_cmd``, as an executable task on the `compute`
route** -- rows [199] and [200] settled that for `md_label` after in-process OpenMM on an
adapter thread cost this project a device, a wall bound and its accounting. That is binding for
the next episode, which is why there is no CLI here yet: nothing steps.
"""
from __future__ import annotations

from .atm import AtmBuildFailed, AtmSystem, build, lambda_schedule
from .box import AbfeBoxTooSmall, BoxReport, check_box, measure_box, required_edge_nm
from .inputs import AbfeInputs, AbfeInputsMissing, resolve
from .solvate import AbfeSolvateFailed, rebuild_for_atm

__all__ = [
    "AbfeBoxTooSmall",
    "AbfeInputs",
    "AbfeInputsMissing",
    "AbfeSolvateFailed",
    "AtmBuildFailed",
    "AtmSystem",
    "BoxReport",
    "build",
    "check_box",
    "lambda_schedule",
    "measure_box",
    "rebuild_for_atm",
    "required_edge_nm",
    "resolve",
]
