"""Carry one entity's coordinates from the convention that produced them into the one that
parameterises them, **without normalising any name away**.

### Why this exists

`md_label` measures the design's complex. Since backlog 167 that complex is **boltz's co-folded
prediction** -- the capacity to co-fold protein with the small-molecule ligand is part of why
boltz was chosen, so its output is the best representative of a design, and `fastrelax` is a
lightweight stand-in for MD rather than a source of truth.

Boltz writes the ligand as `LIG`, heavy atoms only, under its own atom names. The force field
that says what this ligand *is* -- K1's committed `ligand.mol2` -- names the same 30 heavy atoms
differently and carries 14 hydrogens besides. The two files describe the same molecule in
incompatible notations, so something has to carry one into the other.

### Why it is a transcode and not a normaliser

Determination 2 forbids normalising `A:R` and `ALR` into each other, and the harms it names are
that a normaliser *"downstream finds nothing, and upstream restores the collision the colon
exists to avoid"*. **This does neither.** It is one entity with several identifiers, each
belonging to a context; the output declares which convention it is in, the input keeps its own,
and K1's artifact holds every alias (`LigandParameters.alias`). A silent in-place rename is still
a defect. Amended 2026-12-07 with this module.

### What is copied and what is not

**Coordinates come from the structure; everything else comes from K1.** The output is the
committed mol2 with its coordinate columns substituted -- names, GAFF types, partial charges and
the bond block are copied verbatim, so no parameterisation is redone and a measured number still
means what the committed force field says it means.

**There is no superposition.** The pose is carried, not fitted: heavy-atom coordinates are taken
from the source unchanged, which is what *"preserve boltz's relative geometry"* means and is why
this module has no Kabsch kernel. The repo already has that kernel three times
(`md/analysis.py:299` and `:404`, `analysis/tiers.py:174`); a fourth here would have meant the
pose was being approximated instead of carried.

**Hydrogens are generated, not carried**, because the source has none. Their positions come from
RDKit's geometry rather than K1's sqm-optimised ones, which is defensible on this codebase's own
argument for dropping protein hydrogens (`system._is_protein_hydrogen`): *"a hydrogen position
out of `fastrelax` is not evidence -- minimisation and 120 ps of equilibration follow it."*

### The mapping is ambiguous, and that is recorded rather than hidden

ALR has 4 heavy-atom automorphisms -- the two sulfonates' oxygens are interchangeable -- and 64
once hydrogens are counted. All are symmetry-equivalent, so the built system is physically
identical whichever is chosen, but **which one is chosen decides every atom name**. That is
already a first-class fact in this project (`params.py`'s `template_match_ambiguous`), so the
choice here is deterministic and reported, and a test pins it.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from .params import LigandParameters, ParameterisationFailed

#: The context the force field parameterises in -- the target of every transcode here, because
#: `ligand.mol2` and `ligand.frcmod` are written in it and tleap reads them. Named rather than
#: spelled "amber" at each call site, so the day a second force field is parameterised the
#: callers do not each have to be found.
LIGAND_CONTEXT = "amber"

#: The conversions this module implements, as `(source context, target context)`. **One entry,
#: deliberately.** The `rosetta -> amber` path is not registered because nothing calls it: the
#: fastrelax chain already reaches tleap through `_split_complex`, and an unused half is backlog
#: 149's exact shape -- both ends existed, nothing in production joined them, and it cost three
#: allocations. A second entry belongs here the day a caller does.
REGISTERED: Tuple[Tuple[str, str], ...] = (("boltz", "amber"),)


class TranscodeFailed(ParameterisationFailed):
    """A structure this module will not hand to an MD build, with the reason named.

    Subclasses `ParameterisationFailed` because it is the same class of refusal and
    `md_label` already reports that one: a ligand that reached tleap under the wrong names,
    or with an atom missing, produces a trajectory and three metrics that mean nothing.
    """


@dataclass
class TranscodeResult:
    """What was produced, and enough provenance to say which of the equivalent maps was used."""

    #: The written mol2, in the target convention, with the source's coordinates.
    mol2_path: str
    source_context: str
    target_context: str
    source_resname: str
    target_resname: str
    n_atoms: int
    n_heavy_atoms: int
    net_charge: int
    #: Source atom index -> target atom name. The map that was applied, not a canonical one.
    atom_map: Dict[int, str] = field(default_factory=dict)
    #: How many symmetry-equivalent maps existed. > 1 means the names are a choice; see the
    #: module docstring. Recorded for the same reason `template_match_ambiguous` is.
    equivalent_maps: int = 1
    #: Largest heavy-atom displacement between source and output, in angstrom. **This is a
    #: carry, not a fit, so it is 0.0 and a gate asserts it** -- a non-zero value means
    #: coordinates came from somewhere other than the design.
    heavy_atom_drift: float = 0.0


def transcode_ligand(complex_pdb: str, *, source: str, target: str,
                     artifact: LigandParameters, params_dir: str,
                     out_dir: str) -> TranscodeResult:
    """Write K1's parameterised unit carrying the ligand pose found in `complex_pdb`.

    `source` and `target` are **context names**, resolved to residue names through
    `artifact.alias` -- so the residue names live in the committed artifact and not here.
    """
    if (source, target) not in REGISTERED:
        raise TranscodeFailed(
            f"no registered transcode from {source!r} to {target!r}; this module implements "
            f"{[f'{s}->{t}' for s, t in REGISTERED]}. A conversion is added where it is "
            "declared, rather than inferred from the fact that both names are known"
        )
    src_resname = artifact.alias(source)
    dst_resname = artifact.alias(target)
    unnamed = [c for c, r in ((source, src_resname), (target, dst_resname)) if not r]
    if unnamed:
        raise TranscodeFailed(
            f"the ligand artifact names no alias for {unnamed}. It knows "
            f"{sorted(artifact.aliases) or ['(none)']}; a context it has never been told "
            "about is added to the artifact, which is where the names are declared"
        )
    chem, allchem = _rdkit()

    block, n_conect = _ligand_block(complex_pdb, src_resname)
    if n_conect == 0:
        raise TranscodeFailed(
            f"{os.path.basename(complex_pdb)} carries no CONECT records for {src_resname!r}, so "
            "its bond graph cannot be read and the atom map cannot be established. A PDB "
            "without connectivity is not enough to say which atom is which"
        )
    raw = chem.MolFromPDBBlock(block, removeHs=False, sanitize=False)
    if raw is None:
        raise TranscodeFailed(f"could not parse the {src_resname!r} records of {complex_pdb}")

    template = chem.MolFromSmiles(artifact.smiles)
    try:
        posed = allchem.AssignBondOrdersFromTemplate(template, raw)
    except Exception as why:                                    # noqa: BLE001
        raise TranscodeFailed(
            f"the {src_resname!r} in {os.path.basename(complex_pdb)} is not the ligand this "
            f"artifact parameterised: {why}. The artifact's SMILES is the authority, and a "
            "structure holding a different molecule must not be labelled with its parameters"
        ) from why
    chem.SanitizeMol(posed)
    if chem.GetFormalCharge(posed) != artifact.net_charge:
        raise TranscodeFailed(
            f"formal charge {chem.GetFormalCharge(posed)} from the structure against "
            f"{artifact.net_charge} on the artifact; the counterion count and every energy "
            "downstream are computed from the artifact's value"
        )
    with_h = chem.AddHs(posed, addCoords=True)
    if with_h.GetNumAtoms() != artifact.n_atoms:
        raise TranscodeFailed(
            f"{with_h.GetNumAtoms()} atoms after adding hydrogens against {artifact.n_atoms} "
            "on the artifact; tleap refuses a unit with a missing atom rather than guessing it"
        )

    names, types, charges, atom_lines, tail = _read_mol2(params_dir, artifact)
    reference = _reference_mol(chem, params_dir, artifact)
    matches = reference.GetSubstructMatches(with_h, uniquify=False, useChirality=False,
                                            maxMatches=256)
    if not matches:
        raise TranscodeFailed(
            f"no atom correspondence between the {src_resname!r} in "
            f"{os.path.basename(complex_pdb)} and the committed unit, though both parsed. "
            "Without one there is no way to say which coordinate belongs to which parameter"
        )
    # Deterministic: the equivalent maps differ only by relabelling symmetric atoms, so any is
    # physically identical -- but one run choosing differently from the next would publish the
    # same energies under different names, which `params.py` already names as the hazard.
    chosen = min(matches)

    conformer = with_h.GetConformer()
    coords: List[Optional[Tuple[float, float, float]]] = [None] * artifact.n_atoms
    atom_map: Dict[int, str] = {}
    for src_index, dst_index in enumerate(chosen):
        position = conformer.GetAtomPosition(src_index)
        coords[dst_index] = (position.x, position.y, position.z)
        atom_map[src_index] = names[dst_index]
    if any(c is None for c in coords):
        raise TranscodeFailed(
            "the atom map did not cover every atom of the committed unit, which should be "
            "unreachable after the atom-count check above"
        )

    os.makedirs(out_dir, exist_ok=True)
    mol2_path = os.path.join(out_dir, "posed_ligand.mol2")
    _write_mol2(mol2_path, atom_lines, tail, coords, dst_resname)

    heavy = [i for i in range(with_h.GetNumAtoms())
             if with_h.GetAtomWithIdx(i).GetSymbol() != "H"]
    drift = max(
        max(abs(a - b) for a, b in zip(
            (conformer.GetAtomPosition(i).x, conformer.GetAtomPosition(i).y,
             conformer.GetAtomPosition(i).z), coords[chosen[i]]))
        for i in heavy) if heavy else 0.0
    return TranscodeResult(
        mol2_path=mol2_path, source_context=source, target_context=target,
        source_resname=src_resname, target_resname=dst_resname,
        n_atoms=artifact.n_atoms, n_heavy_atoms=len(heavy),
        net_charge=artifact.net_charge, atom_map=atom_map,
        equivalent_maps=len(matches), heavy_atom_drift=drift)


def detect_context(complex_pdb: str, artifact: LigandParameters) -> str:
    """Which declared context's residue name this structure actually carries.

    **Read from the file, not assumed from where it came.** The caller knows which stage wrote
    the complex, but the stage is not the authority on what is inside it -- backlog 167 happened
    because a port's name was trusted over its contents. Every alias the artifact declares is
    tried and the one present is returned.

    Refuses on none and on more than one. A structure carrying two of the ligand's own aliases
    is not a case this project has: it would mean two residues the force field would both claim,
    and guessing which to parameterise is how a holo build becomes an apo build wearing a holo
    label.
    """
    present: List[str] = []
    for context in sorted(artifact.aliases) or ["rosetta", "amber"]:
        resname = artifact.alias(context)
        if resname and _has_residue(complex_pdb, resname):
            present.append(context)
    if len(present) == 1:
        return present[0]
    known = {c: artifact.alias(c) for c in (sorted(artifact.aliases) or ["rosetta", "amber"])}
    if not present:
        raise TranscodeFailed(
            f"{os.path.basename(complex_pdb)} carries none of this ligand's declared residue "
            f"names {known}. A structure whose ligand has some other name needs that name "
            "added to the artifact's `aliases`, where the names are declared, rather than "
            "inferred here from the stage that wrote the file"
        )
    raise TranscodeFailed(
        f"{os.path.basename(complex_pdb)} carries more than one of this ligand's declared "
        f"names ({present}); which residue the force field is meant to parameterise cannot be "
        "guessed"
    )


def _has_residue(path: str, resname: str) -> bool:
    """The same column test `_split_complex` makes, so the two agree about what the ligand is."""
    with open(path) as handle:
        for line in handle:
            if line.startswith(("ATOM  ", "HETATM")) and (
                    line[17:20].strip() == resname[:3] or line[17:21].strip() == resname):
                return True
    return False


# -- the pieces, each separable so a test can reach it ------------------------------------

def _rdkit() -> Tuple[Any, Any]:
    """RDKit, or a refusal naming it. Function-local, as every heavy import in this package is.

    `md/params.py` imports it the same way and for the same reason: it is installed by
    `delta_env_setup.sh` rather than declared in `pyproject.toml`, so a checkout without it is
    an ordinary condition and must say so by name rather than raise `ModuleNotFoundError` from
    inside a task.
    """
    try:
        from rdkit import Chem, RDLogger                        # noqa: PLC0415
        from rdkit.Chem import AllChem                          # noqa: PLC0415
    except ImportError as missing:                              # pragma: no cover
        raise TranscodeFailed(
            "rdkit is not importable, and the ligand transcode needs it to read a bond graph "
            "and establish the atom map. It is installed by `scripts/delta_env_setup.sh`"
        ) from missing
    RDLogger.DisableLog("rdApp.*")
    return Chem, AllChem


def _ligand_block(complex_pdb: str, resname: str) -> Tuple[str, int]:
    """The ligand's own records plus the file's CONECT block, as a parsable PDB.

    The resname is matched exactly and by column, the same test `_split_complex` makes, so the
    two agree about what the ligand is: a four-character name occupies columns 18-21 and a
    three-character one 18-20.
    """
    ligand: List[str] = []
    conect: List[str] = []
    with open(complex_pdb) as handle:
        for line in handle:
            if line.startswith("CONECT"):
                conect.append(line)
            elif line.startswith(("ATOM  ", "HETATM")):
                if line[17:20].strip() == resname[:3] or line[17:21].strip() == resname:
                    ligand.append(line)
    if not ligand:
        raise TranscodeFailed(
            f"{os.path.basename(complex_pdb)} holds no residue named {resname!r}. That is the "
            "alias the artifact declares for this context; a structure from somewhere else "
            "needs its own alias added there rather than guessed at here"
        )
    return "".join(ligand + conect) + "END\n", len(conect)


def _read_mol2(params_dir: str, artifact: LigandParameters):
    """The committed unit as text: names, types, charges, its ATOM lines and everything after.

    **Parsed as text rather than with RDKit, and the reason is not style.** This mol2 carries
    GAFF atom types (`ne`, `nf`, `s6`) where the format expects SYBYL ones, so
    `Chem.MolFromMol2File` returns `None` on it. The types are what tleap needs and what
    `ligand.frcmod` is written against, so the file is right and the reader has to suit it.
    """
    path = os.path.join(params_dir, artifact.files["mol2"])
    names: List[str] = []
    types: List[str] = []
    charges: List[str] = []
    atom_lines: List[str] = []
    tail: List[str] = []
    section = ""
    with open(path) as handle:
        for line in handle:
            if line.startswith("@<TRIPOS>"):
                section = line.strip()
                if section != "@<TRIPOS>ATOM":
                    tail.append(line)
                continue
            if section == "@<TRIPOS>ATOM":
                parts = line.split()
                if len(parts) >= 9:
                    names.append(parts[1])
                    types.append(parts[5])
                    charges.append(parts[8])
                    atom_lines.append(line)
                    continue
            tail.append(line)
    if len(names) != artifact.n_atoms:
        raise TranscodeFailed(
            f"{artifact.files['mol2']} holds {len(names)} atoms against the artifact's "
            f"{artifact.n_atoms}; the artifact and its files disagree and `verify` is what "
            "settles that, not this function"
        )
    return names, types, charges, atom_lines, tail


def _reference_mol(chem: Any, params_dir: str, artifact: LigandParameters) -> Any:
    """K1's unit as an RDKit molecule, read from the SDF twin of the mol2.

    **The SDF is not a second source of truth, it is the same atoms in the same order**:
    measured 44/44 index-for-index on coordinates against `ligand.mol2`, which is what makes an
    index into one an index into the other. It exists because the mol2's GAFF types defeat
    RDKit's SYBYL parser (see `_read_mol2`).
    """
    sdf = os.path.join(params_dir, "ligand_with_hydrogens.sdf")
    if not os.path.exists(sdf):
        raise TranscodeFailed(
            f"no ligand_with_hydrogens.sdf in {params_dir}. It is the RDKit-readable twin of "
            "the committed mol2 and the transcode reads the bond graph from it, because the "
            "mol2's GAFF atom types are not SYBYL types and RDKit will not parse them"
        )
    mol = chem.MolFromMolFile(sdf, removeHs=False, sanitize=True)
    if mol is None or mol.GetNumAtoms() != artifact.n_atoms:
        raise TranscodeFailed(
            f"ligand_with_hydrogens.sdf did not parse to {artifact.n_atoms} atoms, so it is "
            "not the twin of the committed mol2 that this transcode assumes"
        )
    return mol


def _write_mol2(path: str, atom_lines: List[str], tail: List[str],
                coords: List[Any], resname: str) -> None:
    """The committed mol2 with its coordinate columns replaced, and nothing else touched.

    Written column-wise from the original line rather than reformatted: the atom id, name, type,
    substructure id and charge are the committed values, byte for byte, because they are what
    `ligand.frcmod` and every energy downstream were written against.
    """
    out: List[str] = []
    for line, xyz in zip(atom_lines, coords):
        parts = line.split()
        parts[2], parts[3], parts[4] = (f"{xyz[0]:.4f}", f"{xyz[1]:.4f}", f"{xyz[2]:.4f}")
        parts[7] = resname
        out.append(
            f"{parts[0]:>7} {parts[1]:<8} {parts[2]:>9} {parts[3]:>9} {parts[4]:>9} "
            f"{parts[5]:<6} {parts[6]:>3} {parts[7]:<8} {parts[8]:>10}\n")
    if not any(line.startswith("@<TRIPOS>BOND") for line in tail):
        raise TranscodeFailed(
            "the committed mol2 has no @<TRIPOS>BOND section, which is where the rewritten "
            "ATOM section is placed before. Writing one without it would produce a file tleap "
            "reads as having no bonds at all"
        )
    with open(path, "w") as handle:
        for line in tail:
            if line.startswith("@<TRIPOS>BOND"):
                handle.write("@<TRIPOS>ATOM\n")
                handle.writelines(out)
            handle.write(line)
