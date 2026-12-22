"""The OpenMM system ATM would run -- **built, and not run**.

**The engine was here all along.** `abfe_label`'s refusal has said since 2026-11 that it needs
*"an ATM/alchemical engine"*; measured 2026-12-14, the campaign VE holds **OpenMM 8.6.1** and
``openmm.ATMForce`` imports. ATMForce has been native to OpenMM since 8.1, so nothing had to be
installed and nothing external is wrapped. What is genuinely missing is **sampling across the
lambda windows and a free-energy estimator over them** -- which this module deliberately does
not provide, and which `ABFELabelAgent.run` names when it refuses.

**Why this builds and stops.** `asteer.app.tools.labels`' own docstring states the rule (that module was
`impress_a.tools.asteer_labels_agents` until C3, 2026-12-22): a label's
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
from . import restraints as _restraints

__all__ = ["AtmBuildFailed", "AtmSystem", "build", "lambda_schedule", "provenance"]

#: kJ per kcal. **A DEFINITION, NOT A MEASUREMENT** -- the thermochemical calorie is exactly
#: 4.184 J -- so there is no tolerance to argue about and no reason for it to drift. It is
#: named here for the same reason `estimate.KCAL_PER_KJ` is named there: a unit conversion that
#: happens in one visible place is a conversion, and one spread across call sites is a hazard.
KJ_PER_KCAL = 4.184

#: ATM's softplus alchemical potential parameters, **IN kcal/mol, WHICH IS THE UNIT ATM STATES
#: THEM IN**, converted once below where they reach OpenMM.
#:
#: **WHY THIS IS SPELLED OUT (row 218, found 2026-12-17).** These were `ALPHA_PER_KJ = 0.1`,
#: `UMAX_KJ = 200.0`, `UBCORE_KJ = 100.0` -- ATM's own numerals written straight into a kJ/mol
#: API, so three of them were **4.184x too small** and `uh` was 0 where ATM uses 110 kcal/mol.
#: Three independent sources agree on the unit: AToM-OpenMM's `examples/ABFE/temoa-g1` control
#: file (`UMAX = 200.00`, `UBCORE = 100.0`, `ALPHA = 0.10`, `U0 = 110.`), the plugin README's
#: example (`200.0 * kilocalorie_per_mole`), and the AToM control-file reference, which says
#: outright that UMAX and UBCORE are kcal/mol and *"the values of the other arrays are in
#: kcal/mol"*. The ABFE paper's own runs used `umax = 300`, `u0 = 100` kcal/mol.
#:
#: **MEASURED CONSEQUENCE, on the real 185,432-particle system of job `25418364`**: the
#: lambda span goes **75.42 kT -> 311.93 kT**. That is 4.14x WORSE for a fixed window count,
#: and it is correct: 75.42 kT was the measurement of a ceiling set 4.184x too low, and a leg
#: that overlaps because its cap is wrong has measured nothing.
#:
#: **AND `alpha` AND `uh` ARE INERT UNTIL THE SCHEDULE EPISODE (219), MEASURED.** With
#: `Lambda1 = Lambda2` the softplus term carries a factor of `lambda2 - lambda1 = 0`, so
#: neither can reach the energy: the same single-point evaluation reads **75.42 kT both with
#: and without them**, identical to the digit. They are corrected here so the schedule episode
#: inherits them right; **a reader must not credit this diff's `alpha` with an effect it
#: cannot have had**.
#:
#: **Baselines, in this project's sense**: ATM's own published values, and what would move
#: them is a real overlap profile from a leg that can cross them.
ALPHA_PER_KCAL = 0.1
UH_KCAL = 110.0
W0_KCAL = 0.0
#: The soft-core cap and its core parameters: what stops the transformed interaction diverging
#: when the ligand overlaps solvent at intermediate lambda. `ACORE` is **dimensionless** and is
#: the one of the five that was never wrong.
UMAX_KCAL = 200.0
UBCORE_KCAL = 100.0
ACORE = 0.0625

#: The same five in OpenMM's own units, converted ONCE, here. Two places need them -- the
#: `ATMForce` constructor and the per-window parameter dict `lambda_schedule` emits, which
#: reaches `context.setParameter` as a bare float -- and converting at each would be two places
#: to get it wrong rather than one.
#:
#: **`alpha` is an INVERSE energy**, so it is DIVIDED by the factor the energies are multiplied
#: by. Getting that backwards is a 17.5x error rather than a 4.184x one, which is why it is
#: written on its own line with this comment attached.
ALPHA_PER_KJ = ALPHA_PER_KCAL / KJ_PER_KCAL
UH_KJ = UH_KCAL * KJ_PER_KCAL
W0_KJ = W0_KCAL * KJ_PER_KCAL
UMAX_KJ = UMAX_KCAL * KJ_PER_KCAL
UBCORE_KJ = UBCORE_KCAL * KJ_PER_KCAL

#: **The PREPARATION softcore, which is five times wider than production's.** AToM's
#: `abfe_structprep.do_lambda_annealing` and `do_equil` both hardcode `umsc = 1000.0` and
#: `ubcore = 500.0` kcal/mol, against the 200 / 100 its production control files carry -- so
#: the widening is AToM's, not ours, and these are its numerals in its own units.
#:
#: **What it buys, measured rather than assumed.** At the 1.8e10 kJ/mol clash job `25435318`
#: started from, `du_sc/du` is 3.78e-10 with production constants and 2.24e-9 with these --
#: so against that configuration's 3.8e12 kJ/mol/nm the softcore transmits **719 kJ/mol/nm**
#: and **4,262** respectively, at Lambda2 = 0.5. **Both are far above thermal (~25), so this
#: is a 6x improvement and NOT the difference between working and not** -- a claim an earlier
#: draft of this episode made and which these numbers refute.
PREP_UMAX_KCAL = 1000.0
PREP_UBCORE_KCAL = 500.0
PREP_UMAX_KJ = PREP_UMAX_KCAL * KJ_PER_KCAL
PREP_UBCORE_KJ = PREP_UBCORE_KCAL * KJ_PER_KCAL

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
    #: What the site restraint and the positional restraints were built over, including how far
    #: the ligand centroid sits from the pocket centroid.
    restraints: Any = None
    provenance: Dict[str, Any] = field(default_factory=dict)

    @property
    def n_windows(self) -> int:
        return len(self.schedule)


def _leg_lambdas(s: float) -> tuple[float, float]:
    """ATM's two alchemical parameters at fractional position `s` along ONE leg.

    A leg ramps `Lambda2` from 0 to 1/2 over its first half with `Lambda1` held at 0, then
    ramps `Lambda1` from 0 to 1/2 over its second half with `Lambda2` held at 1/2.

    **This rule is not invented here: it is read off AToM-OpenMM's own 22-state table**
    (`examples/ABFE/temoa-g1/temoa-g1_asyncre.cntl`) and reproduces all 22 rows exactly at
    `m = 11`, which `test_abfe_atm.py` checks against the transcribed table rather than against
    this formula. That is the point of transcribing it.

    **Why the asymmetry is the whole mechanism.** OpenMM documents the ATM potential as

        U = select(step(Direction), u0, u1)
            + ((Lambda2 - Lambda1)/Alpha) * log(1 + exp(-Alpha*(usc - Uh)))
            + Lambda2 * usc + W0

    For large positive `usc` the log term vanishes and the slope in `usc` is `Lambda2`; for
    large negative `usc` it goes linear and the slope is `Lambda1`, crossing over at `Uh`. So a
    state with `Lambda1 = 0 < Lambda2` charges **nothing** for a favourable perturbation and
    `Lambda2` for an unfavourable one. Holding the two equal -- which is what this package did
    until row 219 -- multiplies the whole middle term by zero and throws that away, along with
    any effect `Alpha` and `Uh` could have had.
    """
    return 0.5 * max(0.0, 2.0 * s - 1.0), 0.5 * min(1.0, 2.0 * s)


def lambda_schedule(n_windows: int) -> List[Dict[str, float]]:
    """ATM's **two-leg** schedule: the parameters a Context would carry, window by window.

    Leg 1 runs `Direction = +1` from the bound state to the alchemical intermediate at
    `Lambda1 = Lambda2 = 1/2`; leg 2 runs `Direction = -1` from that same intermediate back out
    to the unbound state. Each leg takes `n_windows // 2` states, and leg 2 is leg 1 reversed.

    **"LEG 1" AND "LEG 2" HERE ARE NOT THE APO AND HOLO LEGS, AND THE COLLISION HAS ALREADY
    MISLED A READING OF THIS WORK.** `md/system.py` builds two separately solvated boxes and
    calls them `apo` and `holo`; those are `md_label`'s. **ATM is a single-box method**: there
    is ONE solvated holo box (`solvate.rebuild_for_atm`), the ligand is never deleted and never
    decoupled, and these two "legs" are the two halves of one alchemical path through the
    intermediate -- same box, same waters, same coordinate array, differing only in
    `Direction`. Classical double decoupling, which *does* use a second box for the ligand in
    water, is a different method and is this project's M3 audit instrument, not this path.

    **BOTH ENDS ARE NOW EXACT HAMILTONIANS, WHICH THE SINGLE LINEAR LEG'S WERE NOT.** At
    `Lambda1 = Lambda2 = 0` the softplus term is zero and so is `Lambda2 * usc`, leaving `u0` at
    window 0 and -- because `Direction = -1` selects `u1` as the reference -- `u1` at the last
    window. The old schedule's terminal state was `u0 + usc(u1 - u0)` with `usc` saturated at
    `Umax`, so it was a **capped stand-in for the unbound state** that differed from the real
    one by whatever the cap discarded: 1.75e10 kJ/mol on job `25418364`'s own frame.

    **The free energy needs no second estimator.** Both legs meet at the intermediate, so the
    ladder is connected end to end and `Delta_f[0, -1]` already spans it. Writing
    `dG1 = G(I) - G(bound)` and `dG2 = G(I) - G(unbound)`, `dG*b = dG2 - dG1` -- which is the
    same number `Delta_f[0, -1]` reports, because the intermediate cancels. `estimate.py`'s sign
    convention is therefore unchanged; what changed is that it now means what it says.

    **Window placement within a leg is still a baseline and is still the thing most likely to
    move.** Even spacing assumes nothing about where the transformation is hard, and the
    overlap between neighbours is exactly what `min_window_overlap` measures.
    """
    n = int(n_windows)
    if n < 4:
        raise AtmBuildFailed(
            f"an ATM schedule needs at least 4 windows -- two per leg -- and was asked for {n}. "
            "The spec's own bound is 8 (abfe_label/spec.yaml), and below it the overlap "
            "integrity gate exists precisely because the free energy stops meaning anything."
        )
    if n % 2:
        raise AtmBuildFailed(
            f"an ATM schedule needs an EVEN window count and was asked for {n}. The two legs "
            "must have the same number of states: leg 1 runs the bound end to the alchemical "
            "intermediate and leg 2 runs that intermediate to the unbound end, and an odd "
            f"count would make one leg longer than the other. {n - 1} or {n + 1} both work. "
            "This refuses rather than rounding, because silently sampling a schedule nobody "
            "asked for is exactly the kind of quiet rename this project treats as a defect."
        )
    per_leg = n // 2
    out: List[Dict[str, float]] = []
    for leg, direction in ((0, 1.0), (1, -1.0)):
        for i in range(per_leg):
            # Leg 2 is leg 1 reversed: it starts AT the intermediate and walks back out.
            step = i if leg == 0 else per_leg - 1 - i
            lam1, lam2 = _leg_lambdas(step / float(per_leg - 1))
            out.append({
                "Lambda1": lam1, "Lambda2": lam2,
                "Alpha": ALPHA_PER_KJ, "Uh": UH_KJ, "W0": W0_KJ,
                # PER WINDOW, NOT A CONSTRUCTOR CONSTANT. `Direction` is ATMForce global
                # parameter 8, so it is set like any other; fixing it at +1.0 in the
                # constructor is what made leg 2 impossible to express.
                "Direction": direction,
            })
    return out


def _displacement_vector(report: Any, *, displacement_nm: float,
                         candidates: Any = None) -> List[float]:
    """Where to displace the ligand. **Occupancy first, geometry as the fallback.**

    With `candidates` -- `box.rank_displacement_axes`' output, best first -- this takes the
    accepted axis with the most room between the displaced ligand and the nearest water.
    Without them it keeps the original rule: the roomiest axis, signed away from the box
    centre so the displacement leaves the solute instead of travelling through it.

    **THE GEOMETRY-ONLY RULE WAS NOT WRONG SO MUCH AS ARBITRARY** (asteer row 228). On the
    arms box of job `25448585` the three axes had 7.643 / 7.664 / 7.172 nm of room -- x and y
    tied to 0.3 % -- so which one "roomiest" returned was effectively a coin flip, while the
    minimum ligand-to-water contact over the six candidates spanned 0.103 A to 0.767 A. The
    quantity being optimised was flat and the quantity that matters was not.

    The fallback is kept rather than removed: a caller with no positions in hand -- every
    existing test, and any future one that builds a system without a frame -- still gets a
    valid displacement, and an occupancy tie resolves to exactly what geometry would have
    chosen.
    """
    for candidate in (candidates or []):
        if candidate.get("accepted"):
            return [float(v) for v in candidate["vector_nm"]]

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

    # WHERE THE WATER IS, before deciding where to put the ligand. Reported on failure rather
    # than fatal: an instrument that can refuse a build is worse than the arbitrary choice it
    # replaces, and the geometry rule below is a correct fallback.
    axis_ranking: List[Dict[str, Any]] = []
    try:
        import openmm as _mm  # noqa: PLC0415
        with open(inputs.equilibrated_xml) as _fh:
            _frame = _mm.XmlSerializer.deserialize(_fh.read())
        axis_ranking = _box.rank_displacement_axes(
            report,
            _frame.getPositions(asNumpy=True).value_in_unit(unit.nanometer),
            ligand_indices=ligand_indices,
            water_oxygens=_box.water_oxygen_indices(prmtop.topology),
            displacement_nm=displacement_nm,
            cutoff_nm=cutoff)
    except Exception:  # noqa: BLE001 -- the geometry rule still answers; see below
        axis_ranking = []
    vector = _displacement_vector(report, displacement_nm=displacement_nm,
                                  candidates=axis_ranking)
    # The `*_KJ` names are ATM's kcal/mol values converted once, at the top of this module.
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

    # THE RESTRAINTS GO IN AFTER, AND THE ORDER IS THE WHOLE POINT (row 219 (b)). Everything
    # above was moved INTO the ATMForce; these two must stay in the System, because a force
    # inside the ATMForce is evaluated at the displaced coordinates too -- and a site restraint
    # evaluated there would be violated by the full 22 A displacement instead of restraining
    # anything. AToM does the same: `AtomUtils.addVsiteRestraintForceCMCM` ends
    # `self.system.addForce(force)`. See `abfe/restraints.py` for why that also makes the
    # restraint cancel from every free-energy difference, which is correct and not a defect.
    with open(inputs.equilibrated_xml) as handle:
        state = openmm.XmlSerializer.deserialize(handle.read())
    positions_nm = [[float(v) for v in row] for row in
                    state.getPositions().value_in_unit(unit.nanometer)]
    restraint_report = _restraints.add_restraints(
        system, prmtop.topology, positions_nm, ligand_indices)
    # The preparation pins, added here and INERT: their force constant is a global parameter
    # that defaults to zero, so the system returned is exactly as unrestrained as it was before
    # this line existed. `sample` switches them on for the anneal and off again afterwards --
    # which is one `setParameter` rather than a system rebuild, and the whole leg runs in one
    # Context. See `restraints.add_prep_restraints` for why the solute must be pinned at all.
    n_pinned = _restraints.add_prep_restraints(system, prmtop.topology, positions_nm)

    schedule = lambda_schedule(n_lambda_windows)
    return AtmSystem(
        system=system,
        ligand_indices=ligand_indices,
        displacement_nm=[round(v, 4) for v in vector],
        schedule=schedule,
        box_report=report,
        restraints=restraint_report,
        provenance=provenance(
            inputs=inputs, report=report, vector=vector, cutoff_nm=cutoff,
            n_windows=len(schedule), openmm_version=openmm.version.version,
            restraints=restraint_report, prep_atoms_pinned=n_pinned,
            axis_ranking=axis_ranking,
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
    restraints: Any = None,
    prep_atoms_pinned: int = 0,
    axis_ranking: Sequence[Dict[str, Any]] | None = None,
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
        # WHICH RULE CHOSE IT, and what it chose between. `"geometry"` means the occupancy
        # ranking was unavailable and the roomiest-axis fallback answered -- a different
        # displacement on the same box between two legs would otherwise be invisible, and
        # `abfe.box.rank_displacement_axes` records why this project stopped trusting
        # roominess alone.
        "displacement_rule": "occupancy" if axis_ranking else "geometry",
        "axis_ranking": list(axis_ranking or []),
        "cutoff_nm": cutoff_nm,
        "box_nm": list(getattr(report, "box_nm", [])),
        "solute_extent_nm": list(getattr(report, "solute_extent_nm", [])),
        "n_lambda_windows": n_windows,
        # THE ARRANGEMENT, named in the artifact. Row 219: this package ran a single linear
        # leg until 2026-12-17, whose terminal state was a softcore-capped stand-in for the
        # unbound state rather than the unbound state. A label written by either version
        # carries the same `n_lambda_windows`, so the count alone cannot tell them apart.
        "arrangement": (
            "two legs, Direction +1 then -1, meeting at Lambda1 = Lambda2 = 1/2; both ends "
            "at Lambda1 = Lambda2 = 0, so window 0 is exactly u0 and the last is exactly u1"
        ),
        "n_legs": 2,
        # The site, and the standard state it defines -- one decision, so one block.
        "restraints": (restraints.as_dict() if hasattr(restraints, "as_dict") else restraints),
        "prep_atoms_pinned": prep_atoms_pinned,
        "prep_softcore_kcal": {"umax": PREP_UMAX_KCAL, "ubcore": PREP_UBCORE_KCAL},
        "site_volume_a3": round(_restraints.site_volume_a3(), 4),
        "standard_volume_a3": round(_restraints.standard_volume_a3(), 4),
        # BOTH UNITS, because a label on disk is read by someone who has only the label.
        # ATM states these in kcal/mol and OpenMM takes kJ/mol, and row 218 is what one unit
        # alone costs: a reader of `umax_kj: 200.0` could not tell a correct build from the
        # 4.184x-low one that produced job 25418364.
        "softplus": {
            "alpha_per_kj": ALPHA_PER_KJ, "uh_kj": UH_KJ, "w0_kj": W0_KJ,
            "umax_kj": UMAX_KJ, "ubcore_kj": UBCORE_KJ, "acore": ACORE,
            "alpha_per_kcal": ALPHA_PER_KCAL, "uh_kcal": UH_KCAL, "w0_kcal": W0_KCAL,
            "umax_kcal": UMAX_KCAL, "ubcore_kcal": UBCORE_KCAL,
            "kj_per_kcal": KJ_PER_KCAL,
            "units_source": (
                "ATM states these in kcal/mol: AToM-OpenMM examples/ABFE/temoa-g1, the "
                "openmm-atmmetaforce-plugin README, and the AToM control-file reference"
            ),
        },
        "sampled": False,
        "notes": (
            "built only: no Context, no integrator, no step, and therefore no dg_abfe. "
            "Sampling and the free-energy estimator are the next episode's."
        ),
    }
