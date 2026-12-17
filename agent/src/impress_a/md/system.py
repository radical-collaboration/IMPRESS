"""K2: build the holo and apo systems, and equilibrate them. Production is K3.

**The apo leg is the new thing here, and it is the whole point.** Audit finding 3 of
2026-11-23: *no apo structure and no MD trajectory exists anywhere in this project's data*, so
`preorg_rmsd`, `rotamer_entropy` and `ligand_rmsf` have no measured values at all. Pre-organisation
is the difference between the pocket with the ligand in it and the pocket without -- so the apo
leg is not a control, it is half the measurement, and it has to be generated.

### The two legs

| Leg | What it is |
|---|---|
| `holo` | the design's relaxed complex, ligand included, solvated and neutralised |
| `apo` | **the same structure with the ligand deleted**, re-solvated and re-equilibrated |

Re-solvated and re-equilibrated rather than reused: deleting a ligand leaves a vacuum where it
was, and a water box built around the holo complex has no molecules in that cavity. Equilibrating
the apo leg from the holo box would measure how long it takes water to find the pocket, which is
a property of the starting condition rather than of the design.

### Why tleap builds it and OpenMM runs it

Everything this needs is installed, and that is not a coincidence -- it is why the force field is
what it is (`params.PROTEIN_FORCE_FIELD`). `tleap` assigns ff14SB to the protein, reads the
ligand's GAFF2 `mol2`/`frcmod` from K1's committed artifact, solvates in TIP3P, adds neutralising
ions, and writes `prmtop`/`inpcrd`. **OpenMM reads an Amber prmtop natively**, so there is no
ParmEd in the path and no second topology format to keep in step.

The alternative -- assembling the system in OpenMM from XML force fields -- needs
`openmmforcefields` to turn GAFF2 parameters into residue templates, and then the ligand's
parameters exist in two places in two formats. One builder, one topology.

### The numbers, and which of them are declared rather than measured

**The nonbonded convention follows the force field, and `NONBONDED` is the only place it is
decided.** PME either way, but Amber parameters get a 1.0 nm cutoff with no switching function
and an analytic dispersion correction, while CHARMM parameters get 1.2 nm switching from 1.0 and
no correction. Those are the treatments each family was fitted under, and they are not
interchangeable. Until 2026-11-24 this module declared the CHARMM row and applied it to an Amber
system -- see `NONBONDED`, which also says why that was a defect rather than a conservative
choice.

**A mixed pair cannot even produce a convention.** `nonbonded_for` refuses a protein and a ligand
from different families by name, so "CHARMM36m protein + GAFF2 ligand" is not a thing this
module can be asked to build. That refusal is the mechanism behind K1's determination rather
than a note beside it.

Hydrogen mass repartitioning is **on by default** since 2026-11-24, and the earlier reasoning for
leaving it off is worth correcting rather than deleting: it said HMR *"changes the dynamics of
every rotatable bond, and `rotamer_entropy` is an entropy over exactly those"*. HMR moves mass
between a heavy atom and its hydrogens; it does not touch the potential, so the **equilibrium**
distribution over configurations is unchanged and only kinetics shift. `rotamer_entropy` as
measured here is an entropy over rotamer-bin **occupancy**, which is a configurational average,
as are `preorg_rmsd` and `ligand_rmsf`. What the old note was right about is finite sampling:
faster or slower transitions change how quickly those occupancies converge, which is a reason to
watch the σ rather than a reason to pay 1.83x for every measurement.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional

from .params import PROTEIN_FORCE_FIELD, LigandParameters, ParameterisationFailed

#: The two legs, by name. `holo` first because the apo structure is derived from it.
LEGS = ("holo", "apo")

#: Solvent padding, nanometres. 1.0 nm is the smallest that keeps a periodic image further than
#: the 1.2 nm cutoff from the solute's own atoms in the dimension it is thinnest; below it the
#: protein sees itself.
SOLVENT_PADDING_NM = 1.0

#: Non-bonded cutoff and the radius the force switch starts at, nanometres.
#: **The nonbonded convention is a property of the force field, not of this module.** Keyed on
#: the family the parameters actually come from, because the two conventions are not
#: interchangeable and running one on the other's parameters is a silent error:
#:
#: * **Amber** (ff14SB/GAFF2/TIP3P) was parameterised with an abrupt 0.8-1.0 nm direct-space
#:   cutoff plus an analytic long-range dispersion correction, and with NO Lennard-Jones
#:   switching function. A longer cutoff with a switch is not "more accurate" here; it is a
#:   different nonbonded treatment from the one the parameters were fitted under.
#: * **CHARMM** (CHARMM36m/CGenFF/modified TIP3P) was parameterised with a 1.2 nm cutoff and
#:   switching from 1.0 nm, and without a dispersion correction, which is why the two rows differ
#:   in all three columns rather than only in the cutoff.
#:
#: Until 2026-11-24 this module declared the CHARMM row as module constants and applied it to an
#: Amber system. That was not parameter mixing -- every tleap script here loads only Amber -- but
#: it ran Amber parameters outside the convention they were validated with, which is its own
#: defect and is the one this table fixes.
NONBONDED = {
    "amber": {"cutoff_nm": 1.0, "switch_nm": 0.0, "dispersion_correction": True},
    "charmm": {"cutoff_nm": 1.2, "switch_nm": 1.0, "dispersion_correction": False},
}

#: Force-field name -> family. A name absent from here is refused rather than assumed, because
#: the cost of guessing is a system built under the wrong nonbonded convention.
FAMILY_OF = {
    "ff14sb": "amber", "ff19sb": "amber", "ff99sb": "amber",
    "gaff": "amber", "gaff2": "amber",
    "charmm36": "charmm", "charmm36m": "charmm", "cgenff": "charmm",
}

#: The Amber row, as module constants, because that is the family this protocol builds today.
#: **Read them from `LegPaths.nonbonded` rather than from here** when a built system is in hand:
#: these are the values for the stack as it stands, and that one is the values for the stack that
#: was actually built.
CUTOFF_NM = NONBONDED["amber"]["cutoff_nm"]
SWITCH_NM = NONBONDED["amber"]["switch_nm"]

#: Production temperature and the timestep at it. 2 fs without hydrogen mass repartitioning; see
#: the module docstring for why HMR is not the default.
TEMPERATURE_K = 300.0
TIMESTEP_FS = 2.0
HMR_TIMESTEP_FS = 4.0

#: Langevin friction, per picosecond. 1/ps is the conventional value for a production thermostat:
#: high enough to equilibrate temperature, low enough not to damp the dynamics being measured.
FRICTION_PER_PS = 1.0

#: Equilibration pressure, bar, and how often the barostat attempts a volume move.
PRESSURE_BAR = 1.0
BAROSTAT_INTERVAL = 25

#: Heating and equilibration lengths in picoseconds. Short, and short on purpose: the production
#: run is 15 ns per leg and these are the part that is not measured.
#: Whether a measurement runs at 4 fs with hydrogen-mass repartitioning. **True, and measured:**
#: the same 20 ps of the ALR holo system took 283 s at 2 fs and 154 s at 4 fs + HMR on eight CPU
#: threads (2026-11-24), so 1.83x against a theoretical 2x.
#:
#: It is free for `md_label`'s three labels specifically. HMR moves mass between a heavy atom and
#: its hydrogens and does not touch the potential, so the Boltzmann distribution is unchanged and
#: only kinetics shift -- and `preorg_rmsd`, `ligand_rmsf` and `rotamer_entropy` are all
#: configurational averages. A label that was a *rate* would have to turn it off; none is.
#:
#: The one default. `md_label`'s spec mirrors it and a test asserts the two agree.
DEFAULT_HMR = True

HEAT_PS = 20.0
NPT_PS = 100.0

#: Where a built leg keeps its files.
PRMTOP_NAME = "system.prmtop"
INPCRD_NAME = "system.inpcrd"
EQUILIBRATED_NAME = "equilibrated.pdb"
STATE_NAME = "equilibrated.xml"


def apply_dispersion_correction(system: Any, nonbonded: Dict[str, Any]) -> None:
    """Set the analytic long-range dispersion correction from the convention. **Third column.**

    `createSystem` does not expose it, so it has to be set on the force afterwards -- which is
    exactly why it was being ignored. Amber's parameters were fitted *with* the correction and
    an abrupt cutoff; CHARMM's were fitted *without* it and with a switching function, so the
    two rows differ here as well as in the cutoff and taking OpenMM's default (on) would be
    right for one family and wrong for the other.
    """
    import openmm  # noqa: PLC0415

    want = bool(nonbonded.get("dispersion_correction", True))
    for index in range(system.getNumForces()):
        force = system.getForce(index)
        if isinstance(force, openmm.NonbondedForce):
            force.setUseDispersionCorrection(want)


def nonbonded_for(protein_force_field: str, ligand_force_field: str) -> Dict[str, Any]:
    """The nonbonded treatment for a pair of force fields. **Refuses a mixed pair by name.**

    This is the mechanism behind K1's determination. A CHARMM36m protein with a GAFF2 ligand is
    not merely undesirable, it is unusable: the two families have different combining rules,
    different 1-4 scaling and different nonbonded conventions, and no single set of cutoffs is
    right for both. Rather than documenting that, this function cannot answer the question --
    so nothing downstream can be built from a mixed pair at all.

    Returns the row from `NONBONDED` for the family both belong to.
    """
    pairs = {}
    for role, name in (("protein", protein_force_field), ("ligand", ligand_force_field)):
        key = (name or "").strip().lower()
        if key not in FAMILY_OF:
            raise SystemBuildFailed(
                f"{role} force field {name!r} is not a family this protocol knows. The known "
                f"names are {sorted(FAMILY_OF)}; a name absent from that map is refused rather "
                "than assumed, because the cost of guessing is a system built under the wrong "
                "nonbonded convention and nothing saying so"
            )
        pairs[role] = FAMILY_OF[key]
    if pairs["protein"] != pairs["ligand"]:
        raise SystemBuildFailed(
            f"{protein_force_field} is {pairs['protein']} and {ligand_force_field} is "
            f"{pairs['ligand']}: **mixing force-field families is refused.** The two have "
            "different combining rules, different 1-4 scaling and different nonbonded "
            "conventions, so there is no set of cutoffs that is right for both and a system "
            "built from them is not a usable measurement. Type the ligand in the protein's "
            "family -- CGenFF for CHARMM36m, GAFF2 for ff14SB -- and rebuild K1's artifact"
        )
    return dict(NONBONDED[pairs["protein"]])


class SystemBuildFailed(RuntimeError):
    """A system this module will not hand to a production run, with the reason named."""


@dataclass
class LegPaths:
    """One leg's files and what building it cost."""

    leg: str
    directory: str
    prmtop: str
    inpcrd: str
    n_atoms: int = 0
    n_waters: int = 0
    n_ions: Dict[str, int] = field(default_factory=dict)
    box_nm: List[float] = field(default_factory=list)
    equilibrated_pdb: str = ""
    state_xml: str = ""
    #: The nonbonded treatment THIS system was built under, from `nonbonded_for`. It travels
    #: with the leg rather than being re-derived, because it is a property of the parameters in
    #: this prmtop and not of whatever the module constants happen to say later.
    nonbonded: Dict[str, Any] = field(default_factory=dict)
    force_fields: Dict[str, str] = field(default_factory=dict)
    notes: str = ""

    def as_dict(self) -> Dict[str, Any]:
        return asdict(self)


# -- building ----------------------------------------------------------------------------


def build_leg(
    *,
    leg: str,
    complex_pdb: str,
    params_dir: str,
    out_dir: str,
    amberhome: str = "",
    padding_nm: float = SOLVENT_PADDING_NM,
    ligand_resname: str = "",
    ligand_mol2: str = "",
) -> LegPaths:
    """Solvate, neutralise and parameterise one leg. **`apo` deletes the ligand first.**

    `complex_pdb` is the design's complex for both legs; which leg this is decides whether the
    ligand's HETATM records survive into what tleap reads.

    **`ligand_resname` is the name the ligand carries IN THIS COMPLEX**, which is not always the
    artifact's `pdb_resname`: since backlog 167 the complex may be boltz's co-folded prediction,
    where the ligand is `LIG`. Defaulting to the artifact keeps every existing caller correct.

    **`ligand_mol2` is where the ligand's COORDINATES come from**, and it is the whole of what
    the transcode changes. tleap `combine`s a parameterised unit with the protein and
    superimposes nothing, so the unit's own coordinates are where the ligand lands. Empty means
    the committed unit, which is right for a chain that keeps the anchor's frame; a transcoded
    unit is the same parameters at the pose the design actually produced.
    """
    if leg not in LEGS:
        raise SystemBuildFailed(f"unknown leg {leg!r}; the two are {list(LEGS)}")
    artifact = LigandParameters.load(params_dir)
    artifact.verify(params_dir)
    os.makedirs(out_dir, exist_ok=True)

    resname = ligand_resname or artifact.pdb_resname or artifact.resname
    protein_pdb, ligand_present = _split_complex(complex_pdb, out_dir, resname, leg)
    if leg == "holo" and not ligand_present:
        raise SystemBuildFailed(
            f"{complex_pdb} carries no {resname!r} residue, so there is no holo leg "
            "to build. Pre-organisation is the difference between the pocket with the ligand "
            "and without it; one leg is not a measurement"
        )

    script = _tleap_script(
        leg=leg, protein_pdb=protein_pdb, params_dir=params_dir, artifact=artifact,
        out_dir=out_dir, padding_nm=padding_nm, ligand_mol2=ligand_mol2,
    )
    script_path = os.path.join(out_dir, "build.leap")
    with open(script_path, "w") as handle:
        handle.write(script)
    _run_tleap(script_path, out_dir=out_dir, amberhome=amberhome)

    prmtop = os.path.join(out_dir, PRMTOP_NAME)
    inpcrd = os.path.join(out_dir, INPCRD_NAME)
    for path in (prmtop, inpcrd):
        if not os.path.exists(path):
            raise SystemBuildFailed(
                f"tleap returned 0 and wrote no {os.path.basename(path)}. Its log is "
                f"{os.path.join(out_dir, 'leap.log')}; the usual cause is a residue the force "
                "field has no template for, which tleap reports and then continues past"
            )
    counts = _census(prmtop, inpcrd)
    # **Decided here, from the artifact, once.** The pair is checked before the convention is
    # returned, so a mixed-family artifact fails at build time with the two names in the
    # message rather than producing a system whose cutoffs are wrong for half of it.
    nonbonded = nonbonded_for(artifact.protein_force_field, artifact.force_field)
    return LegPaths(leg=leg, directory=out_dir, prmtop=prmtop, inpcrd=inpcrd,
                    nonbonded=nonbonded,
                    force_fields={"protein": artifact.protein_force_field,
                                  "ligand": artifact.force_field,
                                  "water": artifact.water_model},
                    **counts)


def _split_complex(complex_pdb: str, out_dir: str, resname: str, leg: str) -> tuple:
    """Write what tleap should read for this leg, and say whether the ligand was there.

    The ligand's own coordinates come from K1's committed `mol2`, not from here -- tleap loads
    the parameterised unit and superimposes nothing -- so the holo leg keeps the HETATM records
    only to place it. **The resname is matched exactly**: `A:R` is chosen upstream to defeat CCD
    lookup -- `ALR` is an unrelated compound's code in the Chemical Component Dictionary that
    `foundry.sif` resolves against, and a colon cannot appear in a CCD code
    (`toolkits/rfd3/SKILL.md`) -- and stripping the colon is how a selection stops matching.
    """
    protein: List[str] = []
    ligand: List[str] = []
    for line in open(complex_pdb):
        if line.startswith(("ATOM  ", "HETATM")):
            if line[17:20].strip() == resname[:3] or line[17:21].strip() == resname:
                ligand.append(line)
                continue
            if line[17:20].strip() in _SOLVENT_RESNAMES:
                continue
            if _is_protein_hydrogen(line):
                continue
            if line[12:16].strip() == "OXT":
                # **Dropped for exactly the reason the hydrogens are**: tleap builds the
                # C-terminal oxygen itself, from the `CGLU`-style variant template, and a
                # PDB that already carries one makes it load the plain template instead --
                # which then has no type for the atom it was handed. Measured on job
                # `25411873`: *"FATAL: Atom .R<GLU 97>.A<OXT 16> does not have a type"*.
                #
                # **It had never been hit because of what feeds this.** `md_label` splits a
                # BOLTZ complex, which carries no OXT -- the holo leg on disk that tleap
                # accepted has zero, and tleap added it. ABFE's re-solvation is the first
                # caller to pass an EQUILIBRATED pdb back in, and OpenMM writes the system it
                # built, terminal oxygen included. So this is a round-trip that could not
                # happen until something re-read what the protocol had written.
                continue
            protein.append(line)
    protein_path = os.path.join(out_dir, "protein.pdb")
    with open(protein_path, "w") as handle:
        handle.writelines(protein + ["TER\nEND\n"])
    # **`ligand_pose.pdb` used to be written here and was read by nothing**, in `src/` or
    # anywhere else -- deleted 2026-12-07 with the transcode (backlog 167). It looked like the
    # file that placed the ligand and never was: tleap `combine`s a parameterised unit and
    # superimposes nothing, so the pose has always come from the mol2. Leaving a dead file
    # beside the live one is how the next reader concludes the design's pose was being used.
    return protein_path, bool(ligand)


_SOLVENT_RESNAMES = frozenset({"HOH", "WAT", "DOD", "SOL", "NA", "CL", "K", "MG"})


def _is_protein_hydrogen(line: str) -> bool:
    """Protein hydrogens are dropped, and tleap's `loadpdb` puts them back with its own names.

    **Measured, Delta job `24533268`.** Every design this protocol will ever be handed comes out
    of `fastrelax`, and PyRosetta writes hydrogens in the PDB v2 style -- `1HD1`, `2HB`, with the
    numeral leading -- while ff14SB's library names them `HD11`, `HB2`. tleap does not translate
    between the two: it reports `Atom .R<CLEU 107>.A<HB1 21> does not have a type`, four fatals
    per design, and **exits 0 while doing it**, which is why the caller checks for the files.
    The pilot's four designs failed this way at the first build; the committed
    `scaffold-with-ALR.pdb` did not, because it carries no hydrogens at all -- so the CPU smoke
    that cleared K2 could not have caught it.

    Dropping them is the repair, not a workaround: `loadpdb` adds hydrogens to a residue that is
    missing them, and the ones it adds carry ff14SB's own names and geometry. Nothing is lost
    that the force field does not immediately replace, because a hydrogen position out of
    `fastrelax` is not evidence -- minimisation and 120 ps of equilibration follow it.

    **Heavy atoms are never dropped**, which is the line between repair and damage: tleap refuses
    a residue with a missing heavy atom rather than guessing it, and that refusal is wanted.

    The ligand is not touched. Its coordinates come from K1's committed `mol2` through tleap's
    parameterised unit, and its hydrogens with them.
    """
    # Column 77-78 is the element symbol; `.strip()` because it is right-justified in a
    # two-character field. Falling back to the atom name matters for the files that leave the
    # element blank, and the name needs stripping before the first character means anything:
    # a four-character name is written `1HD1` with no padding, a shorter one as ` HB2` with it.
    # PDB v2 puts the numeral first, so a leading digit means the element is the next character.
    element = line[76:78].strip().upper()
    if element:
        return element == "H"
    name = line[12:16].strip()
    if not name:
        return False
    return (name[1:2] if name[0].isdigit() else name[0]).upper() == "H"


def _tleap_script(*, leg: str, protein_pdb: str, params_dir: str,
                  artifact: LigandParameters, out_dir: str, padding_nm: float,
                  ligand_mol2: str = "") -> str:
    """The build, as tleap reads it. One script per leg, written out so it is reviewable.

    `addIonsRand` and not `addIons`: the second places ions at the most favourable electrostatic
    sites, which for a **-2 ligand** means putting both sodiums in the pocket. That is a
    starting condition that biases exactly the quantity being measured, and the randomised
    placement is what avoids it.
    """
    # **Absolute, every one of them.** tleap runs with `cwd=out_dir` so that its own scratch
    # lands there, which makes every relative path in the script resolve against the wrong
    # directory -- and tleap's answer to a file it cannot open is `Fatal Error` followed by
    # carrying on to `saveamberparm`, which then writes nothing and exits 0.
    # The TRANSCODED unit when there is one, the committed one otherwise. Only its coordinates
    # differ -- names, GAFF types, charges and bonds are copied from the committed file -- so
    # `frcmod` is unconditionally the committed one and still describes this unit exactly.
    mol2 = os.path.abspath(ligand_mol2 or os.path.join(params_dir, artifact.files["mol2"]))
    frcmod = os.path.abspath(os.path.join(params_dir, artifact.files["frcmod"]))
    protein_pdb = os.path.abspath(protein_pdb)
    out_dir = os.path.abspath(out_dir)
    lines = [
        "source leaprc.protein.ff14SB",
        "source leaprc.gaff2",
        "source leaprc.water.tip3p",
        f"loadamberparams {frcmod}",
    ]
    if leg == "holo":
        lines += [
            f"LIG = loadmol2 {mol2}",
            f"PROT = loadpdb {protein_pdb}",
            "system = combine {PROT LIG}",
        ]
    else:
        # The apo leg: the same protein, and the ligand simply absent. Not a mutation and not a
        # different structure -- the same coordinates, re-solvated into the cavity the ligand
        # left, which is what pre-organisation is measured against.
        lines += [f"system = loadpdb {protein_pdb}"]
    padding_angstrom = padding_nm * 10.0
    lines += [
        f"solvatebox system TIP3PBOX {padding_angstrom:.1f}",
        # Neutralise whatever is left: the protein's own charge plus, in the holo leg, the
        # ligand's -2. Randomised placement; see this function's docstring.
        "addIonsRand system Na+ 0",
        "addIonsRand system Cl- 0",
        f"saveamberparm system {os.path.join(out_dir, PRMTOP_NAME)} "
        f"{os.path.join(out_dir, INPCRD_NAME)}",
        "quit",
        "",
    ]
    return "\n".join(lines)


def _run_tleap(script_path: str, *, out_dir: str, amberhome: str) -> None:
    amberhome = amberhome or os.environ.get("AMBERHOME", "")
    binary = os.path.join(amberhome, "bin", "tleap") if amberhome else ""
    if not (binary and os.path.exists(binary)):
        binary = shutil.which("tleap") or ""
    if not binary:
        raise SystemBuildFailed(
            "tleap is not on PATH and AMBERHOME does not hold it. AmberTools builds both legs "
            "(K2); there is no second path, deliberately -- a system assembled two ways is a "
            "ligand whose parameters exist in two formats"
        )
    env = dict(os.environ)
    if amberhome:
        env["AMBERHOME"] = amberhome
    out = subprocess.run([binary, "-f", os.path.basename(script_path)],
                         cwd=out_dir, env=env, capture_output=True, text=True)
    with open(os.path.join(out_dir, "tleap.log"), "w") as handle:
        handle.write(out.stdout + "\n--- stderr ---\n" + out.stderr)
    # **tleap exits 0 on a fatal error**, which is why the caller checks for the files and why
    # this scans the output: a missing parameter is reported as "FATAL" and then the script
    # continues to `saveamberparm`, which writes nothing.
    if "FATAL" in out.stdout or out.returncode != 0:
        fatal = [line for line in out.stdout.splitlines() if "FATAL" in line or "Error" in line]
        raise SystemBuildFailed(
            f"tleap reported a fatal error (exit {out.returncode}): "
            f"{' | '.join(fatal[:4]) or out.stdout.strip()[-600:]}"
        )


def _census(prmtop: str, inpcrd: str) -> Dict[str, Any]:
    """Atom, water and ion counts, read from the topology OpenMM will read.

    From the prmtop rather than from tleap's log, because the log says what tleap intended and
    the prmtop is what a run will actually integrate.
    """
    from openmm import app  # noqa: PLC0415

    topology = app.AmberPrmtopFile(prmtop).topology
    waters = sum(1 for r in topology.residues() if r.name in ("WAT", "HOH"))
    ions: Dict[str, int] = {}
    for residue in topology.residues():
        if residue.name.strip() in ("Na+", "Cl-", "NA", "CL"):
            ions[residue.name.strip()] = ions.get(residue.name.strip(), 0) + 1
    box = app.AmberInpcrdFile(inpcrd).boxVectors
    box_nm = ([round(box[i][i].value_in_unit_system(_md_unit()), 4) for i in range(3)]
              if box is not None else [])
    return {"n_atoms": topology.getNumAtoms(), "n_waters": waters, "n_ions": ions,
            "box_nm": box_nm}


def _md_unit():
    from openmm import unit  # noqa: PLC0415

    return unit.md_unit_system


# -- equilibrating -----------------------------------------------------------------------


def equilibrate(
    leg: LegPaths,
    *,
    platform: str = "CPU",
    heat_ps: float = HEAT_PS,
    npt_ps: float = NPT_PS,
    hmr: bool = False,
    seed: int = 0,
) -> LegPaths:
    """Minimise, heat, and equilibrate at constant pressure. **The barostat stops here.**

    Production is NVT (K3), and the barostat is the reason: a Monte Carlo barostat changes the
    box volume by rejecting and accepting trial moves, which makes the trajectory
    non-deterministic in a way that has nothing to do with the replicate seed -- and the
    replicate spread is the label's sigma. So the volume is settled under NPT and then held.

    `seed` seeds the initial velocities, which is what makes equilibration itself reproducible;
    K3 reseeds per replica, which is what makes the replicas independent.
    """
    import openmm  # noqa: PLC0415
    from openmm import app, unit  # noqa: PLC0415

    # **The convention this system was built under, not the module's current constants.** A leg
    # built before `nonbonded` existed, or by hand, falls back to the family its own force
    # fields name -- never to a bare default, because a default is how a CHARMM system would
    # quietly acquire Amber cutoffs.
    nonbonded = leg.nonbonded or nonbonded_for(
        leg.force_fields.get("protein", PROTEIN_FORCE_FIELD),
        leg.force_fields.get("ligand", "gaff2"))
    prmtop = app.AmberPrmtopFile(leg.prmtop)
    inpcrd = app.AmberInpcrdFile(leg.inpcrd)
    system = prmtop.createSystem(
        nonbondedMethod=app.PME,
        nonbondedCutoff=nonbonded["cutoff_nm"] * unit.nanometer,
        switchDistance=nonbonded["switch_nm"] * unit.nanometer,
        constraints=app.HBonds,
        rigidWater=True,
        hydrogenMass=(3.0 * unit.amu if hmr else None),
    )
    apply_dispersion_correction(system, nonbonded)
    timestep = (HMR_TIMESTEP_FS if hmr else TIMESTEP_FS) * unit.femtosecond
    integrator = openmm.LangevinMiddleIntegrator(
        TEMPERATURE_K * unit.kelvin, FRICTION_PER_PS / unit.picosecond, timestep)
    integrator.setRandomNumberSeed(int(seed))
    barostat = openmm.MonteCarloBarostat(
        PRESSURE_BAR * unit.bar, TEMPERATURE_K * unit.kelvin, BAROSTAT_INTERVAL)
    barostat_index = system.addForce(barostat)

    simulation = app.Simulation(
        prmtop.topology, system, integrator,
        openmm.Platform.getPlatformByName(platform))
    simulation.context.setPositions(inpcrd.positions)
    if inpcrd.boxVectors is not None:
        simulation.context.setPeriodicBoxVectors(*inpcrd.boxVectors)

    simulation.minimizeEnergy()
    simulation.context.setVelocitiesToTemperature(TEMPERATURE_K * unit.kelvin, int(seed))
    simulation.step(max(1, int(heat_ps * 1000.0 / (timestep / unit.femtosecond))))
    simulation.step(max(1, int(npt_ps * 1000.0 / (timestep / unit.femtosecond))))

    # The volume is settled; from here it is held. Removed rather than disabled, so a
    # production run cannot re-enable it by setting a parameter.
    system.removeForce(barostat_index)

    state = simulation.context.getState(getPositions=True, getVelocities=True)
    pdb_path = os.path.join(leg.directory, EQUILIBRATED_NAME)
    with open(pdb_path, "w") as handle:
        app.PDBFile.writeFile(simulation.topology, state.getPositions(), handle)
    xml_path = os.path.join(leg.directory, STATE_NAME)
    with open(xml_path, "w") as handle:
        handle.write(openmm.XmlSerializer.serialize(state))

    box = state.getPeriodicBoxVectors()
    leg.equilibrated_pdb = pdb_path
    leg.state_xml = xml_path
    leg.box_nm = [round(box[i][i].value_in_unit(unit.nanometer), 4) for i in range(3)]
    return leg


def build_both_legs(
    *,
    complex_pdb: str,
    params_dir: str,
    out_dir: str,
    amberhome: str = "",
    padding_nm: float = SOLVENT_PADDING_NM,
    platform: str = "CPU",
    heat_ps: float = HEAT_PS,
    npt_ps: float = NPT_PS,
    hmr: bool = False,
    seed: int = 0,
) -> Dict[str, LegPaths]:
    """Both legs, built and equilibrated. `holo`'s equilibrated frame is what ABFE starts from.

    That frame is the second output `md_label`'s ToolSpec declares -- `structure: Complex` --
    and `ABFELabelAgent` refuses for want of *an equilibrated holo frame from md_label*. So it
    is a deliverable rather than an intermediate, and it is why the holo leg is built first.
    """
    out: Dict[str, LegPaths] = {}
    for leg in LEGS:
        built = build_leg(leg=leg, complex_pdb=complex_pdb, params_dir=params_dir,
                          out_dir=os.path.join(out_dir, leg), amberhome=amberhome,
                          padding_nm=padding_nm)
        out[leg] = equilibrate(built, platform=platform, heat_ps=heat_ps, npt_ps=npt_ps,
                               hmr=hmr, seed=seed)
    return out
