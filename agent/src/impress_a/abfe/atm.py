"""The OpenMM system ATM would run -- **built, and not run**.

**The engine was here all along.** `abfe_label`'s refusal has said since 2026-11 that it needs
*"an ATM/alchemical engine"*; measured 2026-12-14, the campaign VE holds **OpenMM 8.6.1** and
``openmm.ATMForce`` imports. ATMForce has been native to OpenMM since 8.1, so nothing had to be
installed and nothing external is wrapped. What is genuinely missing is **sampling across the
lambda windows and a free-energy estimator over them** -- which this module deliberately does
not provide, and which `ABFELabelAgent.run` names when it refuses.

**Why this builds and stops.** `asteer_labels_agents`' own docstring states the rule: a label's
output *supersedes a prediction and is never recomputed*, so an invented ``dg_abfe`` writes
itself into the design tree as measured truth, trains Model C against itself, and leaves no
``__superseded`` trail. A half-built ATM system that reported a number would be precisely that
failure. So `build` returns a `System` and a schedule; there is **no `Context`, no integrator,
no platform and no step** anywhere in this module, and that absence is the design.

**What a reviewer should check here.** The pieces that are cheap to get wrong and expensive to
discover at 18 GPU-h a ligand:

* every particle is added to the `ATMForce` **in System order**, which OpenMM requires;
* the displacement is applied to the **ligand** particles only, and the ligand is the residue
  the K1 artifact names (`abfe.inputs`), never one assumed by spelling;
* the forces are **moved** into the `ATMForce`, not copied beside the originals, or the system
  would carry each interaction twice;
* the box can host the displacement at all, which is `abfe.box`'s refusal and is checked
  before any of this.

**The softplus parameters and the window placement are baselines.** Their values are ATM's
documented defaults; what would move them is a measured overlap profile from a real leg, which
belongs to the sampling episode. The **leg arrangement** -- one transfer, or the two-leg
arrangement whose closure the declared ``cycle_closure_kcal`` metric reports -- is likewise
deferred, and is why this module reports no metric at all.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Dict, List, Sequence

from . import box as _box

__all__ = ["AtmBuildFailed", "AtmSystem", "build", "lambda_schedule", "provenance"]

#: ATM's softplus alchemical potential parameters, at OpenMM's documented defaults.
#: **Baselines, in this project's sense**: each is defensible now and each is measurable later
#: against a real overlap profile. They are named here rather than inlined so a change to one is
#: a visible diff rather than a magic number moving.
ALPHA_PER_KJ = 0.1
UH_KJ = 0.0
W0_KJ = 0.0
#: The soft-core cap and its core parameters: what stops the transformed interaction diverging
#: when the ligand overlaps solvent at intermediate lambda.
UMAX_KJ = 200.0
UBCORE_KJ = 100.0
ACORE = 0.0625

#: The method, as it should read in a provenance block.
METHOD = "ATM (alchemical transfer), OpenMM ATMForce, softplus"


class AtmBuildFailed(RuntimeError):
    """The ATM system could not be constructed, named rather than generic."""


@dataclass
class AtmSystem:
    """A built ATM system and everything needed to say what was built.

    Deliberately holds **no** energies, no samples and no free energy: there is nothing to hold
    one of yet, and a field that could carry a number is a field something will eventually fill
    with a plausible one.
    """

    system: Any = None
    #: Indices of the ligand particles the displacement is applied to, in System order.
    ligand_indices: List[int] = field(default_factory=list)
    #: The displacement vector, nm.
    displacement_nm: List[float] = field(default_factory=list)
    #: One dict per window: the lambda parameters a Context would be set to.
    schedule: List[Dict[str, float]] = field(default_factory=list)
    #: The box measurement this was built against.
    box_report: Any = None
    provenance: Dict[str, Any] = field(default_factory=dict)

    @property
    def n_windows(self) -> int:
        return len(self.schedule)


def lambda_schedule(n_windows: int) -> List[Dict[str, float]]:
    """``n_windows`` evenly spaced lambda values, as the parameters a Context would carry.

    **Linear placement is a baseline and is the thing most likely to move.** Even spacing is the
    honest starting point -- it assumes nothing about where the transformation is hard -- and the
    overlap between neighbours is exactly what `min_window_overlap` measures. When a real leg
    says the middle windows are starved, this is the function that changes, and the spec's own
    bounds (8 to 64) are the room it has to move in.

    `lambda1` and `lambda2` are held equal, which is ATM's linear-alchemical form; separating
    them is a second decision and is not taken here.
    """
    n = int(n_windows)
    if n < 2:
        raise AtmBuildFailed(
            f"an ATM schedule needs at least 2 windows and was asked for {n}. The spec's own "
            "bound is 8 (abfe_label/spec.yaml), and below it the overlap integrity gate exists "
            "precisely because the free energy stops meaning anything."
        )
    out: List[Dict[str, float]] = []
    for i in range(n):
        lam = i / float(n - 1)
        out.append({
            "Lambda1": lam, "Lambda2": lam,
            "Alpha": ALPHA_PER_KJ, "Uh": UH_KJ, "W0": W0_KJ,
        })
    return out


def _displacement_vector(report: Any, *, displacement_nm: float) -> List[float]:
    """Displace along the roomiest axis, away from the solute's centre.

    The axis is chosen from the measurement rather than fixed at *x*: a box is not cubic after a
    barostat has worked on it, and the roomiest axis is the one most likely to clear the rule in
    `abfe.box`. The sign points the ligand away from the box centre, so the displacement leaves
    the solute instead of travelling through it.
    """
    box = list(report.box_nm)
    extent = list(report.solute_extent_nm)
    centroid = list(report.ligand_centroid_nm)
    room = [box[a] - extent[a] for a in range(3)]
    axis = max(range(3), key=lambda a: room[a])
    sign = 1.0 if centroid[axis] <= box[axis] / 2.0 else -1.0
    vector = [0.0, 0.0, 0.0]
    vector[axis] = sign * float(displacement_nm)
    return vector


def build(
    inputs: Any,
    *,
    n_lambda_windows: int = 22,
    displacement_nm: float = _box.DEFAULT_DISPLACEMENT_NM,
    hmr: bool = False,
) -> AtmSystem:
    """Build the ATM system for one resolved holo leg. **Runs nothing.**

    `inputs` is an `abfe.inputs.AbfeInputs`. The box is measured and checked first, so a leg
    that cannot host the displacement is refused before any system is created -- the cheap
    refusal, rather than the one 18 GPU-h later.
    """
    import openmm  # noqa: PLC0415
    import openmm.app as app  # noqa: PLC0415
    from openmm import unit  # noqa: PLC0415

    cutoff = _box.cutoff_from(getattr(inputs, "nonbonded", None))
    report = _box.measure_box(
        inputs.prmtop, inputs.equilibrated_xml, ligand_resname=inputs.ligand_resname)
    # Refuses with both numbers; see `abfe.box` for why this is the first thing that happens.
    _box.check_box(report, displacement_nm=displacement_nm, cutoff_nm=cutoff)

    nonbonded = dict(getattr(inputs, "nonbonded", None) or {})
    switch_nm = float(nonbonded.get("switch_nm", 0.0))
    prmtop = app.AmberPrmtopFile(inputs.prmtop)
    system = prmtop.createSystem(
        nonbondedMethod=app.PME,
        nonbondedCutoff=cutoff * unit.nanometer,
        switchDistance=switch_nm * unit.nanometer,
        constraints=app.HBonds,
        rigidWater=True,
        hydrogenMass=(3.0 * unit.amu if hmr else None),
    )

    resname = inputs.ligand_resname
    ligand_indices = [
        atom.index for atom in prmtop.topology.atoms()
        if atom.residue.name == resname or atom.residue.name == resname[:3]
    ]
    if not ligand_indices:
        raise AtmBuildFailed(
            f"no particles belong to residue {resname!r} in {inputs.prmtop}. `abfe.inputs` "
            "cross-checks this against RESIDUE_LABEL, so reaching here means the topology and "
            "the parameter artifact disagree."
        )

    vector = _displacement_vector(report, displacement_nm=displacement_nm)
    atm = openmm.ATMForce(
        0.0, 0.0, ALPHA_PER_KJ / unit.kilojoule_per_mole, UH_KJ * unit.kilojoule_per_mole,
        W0_KJ * unit.kilojoule_per_mole, UMAX_KJ * unit.kilojoule_per_mole,
        UBCORE_KJ * unit.kilojoule_per_mole, ACORE, 1.0,
    )

    # EVERY particle, in System order -- OpenMM requires it, and a short list here is a silent
    # mis-mapping rather than an error. The ligand's entry carries the displacement; everything
    # else is displaced by nothing.
    zero = openmm.Vec3(0.0, 0.0, 0.0) * unit.nanometer
    moved = openmm.Vec3(*vector) * unit.nanometer
    ligand = set(ligand_indices)
    for index in range(system.getNumParticles()):
        atm.addParticle(moved if index in ligand else zero, zero)

    # Move the forces into the ATMForce: it evaluates the forces it owns, so leaving them in
    # the System as well would double every interaction -- and the System would still run,
    # which is the kind of defect that is only ever found in the numbers.
    #
    # **COPY FIRST, THEN REMOVE, AND THE ORDER IS NOT STYLE** (measured, job 25290622). OpenMM's
    # ownership model is the reason: adding a Force to a System transfers ownership, so the
    # wrapper's ``thisown`` becomes False -- verified directly -- and `ATMForce.addForce`
    # refuses such an object with *"the ATMForce object does not own its corresponding OpenMM
    # object"*. Worse, ``System.removeForce`` DELETES the underlying C++ force, so taking it
    # out first to hand it over leaves a dangling wrapper. ``copy.deepcopy`` returns a
    # Python-owned force (``thisown`` True) that the ATMForce can take, which is why the
    # originals are copied in and then dropped.
    #
    # The barostat and the centre-of-mass remover are left in the System deliberately: neither
    # is part of the alchemical potential, so neither belongs to the ATMForce.
    _KEEP = (openmm.MonteCarloBarostat, openmm.CMMotionRemover)
    for index in range(system.getNumForces()):
        force = system.getForce(index)
        if not isinstance(force, _KEEP):
            atm.addForce(copy.deepcopy(force))
    for index in reversed(range(system.getNumForces())):
        if not isinstance(system.getForce(index), _KEEP):
            system.removeForce(index)
    system.addForce(atm)

    schedule = lambda_schedule(n_lambda_windows)
    return AtmSystem(
        system=system,
        ligand_indices=ligand_indices,
        displacement_nm=[round(v, 4) for v in vector],
        schedule=schedule,
        box_report=report,
        provenance=provenance(
            inputs=inputs, report=report, vector=vector, cutoff_nm=cutoff,
            n_windows=len(schedule), openmm_version=openmm.version.version,
        ),
    )


def provenance(
    *,
    inputs: Any,
    report: Any,
    vector: Sequence[float],
    cutoff_nm: float,
    n_windows: int,
    openmm_version: str,
) -> Dict[str, Any]:
    """What was built, inspectable without rebuilding it.

    Mirrors `md/freeenergy.py`'s `provenance` in intent: the point is that a later reader can
    tell which protocol produced a thing, rather than inferring it from whatever the constants
    say by then. **It reports no measurement**, because there is none.
    """
    return {
        "method": METHOD,
        "openmm": openmm_version,
        "source_leg": getattr(inputs, "source_leg", ""),
        "ligand_resname": getattr(inputs, "ligand_resname", ""),
        "n_ligand_atoms": getattr(report, "n_ligand_atoms", 0),
        "displacement_nm": [round(float(v), 4) for v in vector],
        "cutoff_nm": cutoff_nm,
        "box_nm": list(getattr(report, "box_nm", [])),
        "solute_extent_nm": list(getattr(report, "solute_extent_nm", [])),
        "n_lambda_windows": n_windows,
        "softplus": {
            "alpha_per_kj": ALPHA_PER_KJ, "uh_kj": UH_KJ, "w0_kj": W0_KJ,
            "umax_kj": UMAX_KJ, "ubcore_kj": UBCORE_KJ, "acore": ACORE,
        },
        "sampled": False,
        "notes": (
            "built only: no Context, no integrator, no step, and therefore no dg_abfe. "
            "Sampling and the free-energy estimator are the next episode's."
        ),
    }
