"""K2-K4: the two legs, the seeded ensemble, and the arithmetic behind the three metrics.

**The long run is a separate test and it is marked.** What is here is everything that can be
checked without integrating anything: the leg builder's refusals, the seed derivation, the
sigma convention, and each analysis function against an input whose answer is known by
construction. A protocol whose arithmetic is only ever checked by a full MD run is one whose
arithmetic is checked on an allocation.
"""
from __future__ import annotations

import math
import os
import shutil
from pathlib import Path

import pytest

pytest.importorskip("impress_a", reason="impress-a is not installed in this environment")
np = pytest.importorskip("numpy")

from impress_a.md import analysis, ensemble  # noqa: E402
from impress_a.md.params import LigandParameters  # noqa: E402
from impress_a.md.system import (  # noqa: E402
    CUTOFF_NM,
    nonbonded_for,
    LEGS,
    SWITCH_NM,
    SystemBuildFailed,
    _split_complex,
    _tleap_script,
    build_leg,
)

REPO = Path(__file__).resolve().parents[1]
ALR = REPO / "campaigns" / "data" / "alr"
PARAMS = ALR / "md"
COMPLEX = ALR / "input_pdbs" / "scaffold-with-ALR.pdb"

needs_amber = pytest.mark.skipif(
    shutil.which("tleap") is None and not os.path.exists(
        os.path.join(os.environ.get("AMBERHOME", ""), "bin", "tleap")),
    reason="tleap builds both legs and is not here",
)
needs_openmm = pytest.mark.skipif(
    __import__("importlib").util.find_spec("openmm") is None,
    reason="OpenMM is not installed here (backlog item 77)",
)


# -- K2: the two legs --------------------------------------------------------


def test_the_apo_leg_deletes_the_ligand_and_the_holo_leg_keeps_it(tmp_path):
    """**Audit finding 3: no apo structure exists anywhere in this project's data.**

    So the apo leg is not a control, it is half the measurement -- pre-organisation is the
    difference between the pocket with the ligand and the pocket without it.
    """
    artifact = LigandParameters.load(str(PARAMS))
    for leg, expect_ligand in (("holo", True), ("apo", True)):
        out = tmp_path / leg
        out.mkdir()
        protein, found = _split_complex(str(COMPLEX), str(out),
                                        artifact.pdb_resname, leg)
        assert found is expect_ligand
        text = Path(protein).read_text()
        assert "A:R" not in text, "the protein file never carries the ligand, in either leg"
        assert "HIS" in text
    # **And NEITHER leg writes a pose file.** The holo leg used to write `ligand_pose.pdb` here
    # and nothing in the package ever opened it (backlog 167): tleap `combine`s a parameterised
    # unit and superimposes nothing, so the ligand's coordinates have always come from the mol2.
    # A dead file beside the live one is how a reader concludes the design's pose was in use.
    assert not (tmp_path / "holo" / "ligand_pose.pdb").exists()
    assert not (tmp_path / "apo" / "ligand_pose.pdb").exists()


def test_the_ligand_is_matched_by_its_pdb_name_and_not_its_parameter_name(tmp_path):
    """The structure says `A:R` and the parameter files say `ALR`, because mol2 and tleap
    cannot carry a colon. Matching the parameter unit's name against the structure finds no
    ligand, and a holo build that found no ligand would be an apo build wearing a holo label.
    """
    artifact = LigandParameters.load(str(PARAMS))
    assert artifact.pdb_resname == "A:R" and artifact.resname == "ALR"
    _, by_pdb_name = _split_complex(str(COMPLEX), str(tmp_path), "A:R", "holo")
    _, by_unit_name = _split_complex(str(COMPLEX), str(tmp_path), "ALR", "holo")
    assert by_pdb_name is True
    assert by_unit_name is False, "which is exactly the failure the two fields prevent"


def test_rosetta_hydrogens_are_dropped_so_tleap_can_name_them_itself(tmp_path):
    """**Delta job `24533268`: this is what stopped the first four real designs.**

    `fastrelax.pdb` carries PyRosetta's hydrogens in the PDB v2 style, numeral first -- `1HD1`,
    not `HD11` -- and ff14SB's library knows only its own spelling, so tleap answers
    `Atom .R<CLEU 107>.A<HB1 21> does not have a type` and exits 0 having written nothing.
    The committed `scaffold-with-ALR.pdb` has no hydrogens at all, so the CPU smoke that cleared
    K2 could not have found this; every design out of the real chain has 700-odd of them.

    Heavy atoms must survive untouched: tleap refuses a residue with a missing heavy atom rather
    than guessing one, and that refusal is the protocol's, not a bug to route around.
    """
    rosetta = tmp_path / "complex.pdb"
    rosetta.write_text(
        # Two heavy atoms, then the three hydrogen spellings that reach us: element column set,
        # element column blank with a leading numeral, and element column blank without one.
        "ATOM      1  N   LEU A   3       0.000   0.000   0.000  1.00  0.00           N  \n"
        "ATOM      2  CB  LEU A   3       1.000   0.000   0.000  1.00  0.00           C  \n"
        "ATOM      3 1HD1 LEU A   3       2.000   0.000   0.000  1.00  0.00           H  \n"
        "ATOM      4 2HD1 LEU A   3       3.000   0.000   0.000  1.00  0.00              \n"
        "ATOM      5  HB2 LEU A   3       4.000   0.000   0.000  1.00  0.00              \n"
        "HETATM    6  C1  A:R B 386       5.000   0.000   0.000  1.00  0.00           C  \n"
        "HETATM    7  H1  A:R B 386       6.000   0.000   0.000  1.00  0.00           H  \n"
    )
    protein_path, found = _split_complex(str(rosetta), str(tmp_path), "A:R", "holo")
    kept = [l[12:16].strip() for l in open(protein_path) if l.startswith(("ATOM  ", "HETATM"))]
    assert kept == ["N", "CB"], "every protein hydrogen goes, whatever its spelling"

    # The ligand's own hydrogen is untouched because the splitter never writes the ligand at all:
    # it reports that one is present and stops. Those coordinates reach tleap through a
    # parameterised unit -- K1's committed mol2, or the transcode of it (backlog 167) -- and
    # nothing in this module is entitled to edit them.
    assert found is True
    assert "A:R" not in Path(protein_path).read_text()


def test_the_tleap_script_uses_absolute_paths_for_everything_it_reads(tmp_path):
    """tleap runs with `cwd=out_dir` so its scratch lands there, and its answer to a file it
    cannot open is `Fatal Error` followed by carrying on to `saveamberparm` -- which writes
    nothing and exits 0."""
    artifact = LigandParameters.load(str(PARAMS))
    script = _tleap_script(leg="holo", protein_pdb="protein.pdb", params_dir=str(PARAMS),
                           artifact=artifact, out_dir=str(tmp_path), padding_nm=1.0)
    for line in script.splitlines():
        for token in line.split():
            if token.endswith((".pdb", ".mol2", ".frcmod", ".prmtop", ".inpcrd")):
                assert os.path.isabs(token), f"{token} in {line!r} is relative"


def test_the_apo_script_loads_no_ligand_and_the_holo_one_combines_it(tmp_path):
    artifact = LigandParameters.load(str(PARAMS))
    holo = _tleap_script(leg="holo", protein_pdb="p.pdb", params_dir=str(PARAMS),
                         artifact=artifact, out_dir=str(tmp_path), padding_nm=1.0)
    apo = _tleap_script(leg="apo", protein_pdb="p.pdb", params_dir=str(PARAMS),
                        artifact=artifact, out_dir=str(tmp_path), padding_nm=1.0)
    assert "loadmol2" in holo and "combine" in holo
    assert "loadmol2" not in apo and "combine" not in apo
    # Both solvate and both neutralise, and both do it with RANDOMISED ion placement: `addIons`
    # puts ions at the most favourable electrostatic sites, which for a -2 ligand means both
    # sodiums in the pocket -- a starting condition that biases the quantity being measured.
    for script in (holo, apo):
        assert "solvatebox" in script and "TIP3PBOX" in script
        assert "addIonsRand" in script and "addIons " not in script


def test_an_unknown_leg_is_refused_by_name(tmp_path):
    with pytest.raises(SystemBuildFailed, match="unknown leg"):
        build_leg(leg="gas-phase", complex_pdb=str(COMPLEX), params_dir=str(PARAMS),
                  out_dir=str(tmp_path))


def test_a_holo_build_from_an_apo_structure_is_refused(tmp_path):
    apo_only = tmp_path / "apo.pdb"
    apo_only.write_text("".join(l for l in open(COMPLEX) if l.startswith("ATOM")) + "END\n")
    with pytest.raises(SystemBuildFailed, match="one leg is not a measurement"):
        build_leg(leg="holo", complex_pdb=str(apo_only), params_dir=str(PARAMS),
                  out_dir=str(tmp_path / "build"))


def test_the_nonbonded_convention_follows_the_force_field_family():
    """**This test asserted the opposite until 2026-11-24, and that was the defect.**

    It was called `test_the_cutoff_and_the_switch_are_the_charmm_standard_pairing` and pinned
    1.2/1.0 — CHARMM's convention — on a system whose every parameter comes from Amber. That is
    not parameter mixing: every tleap script here loads `leaprc.protein.ff14SB`,
    `leaprc.gaff2` and `leaprc.water.tip3p` and nothing else. But it ran Amber parameters under
    a nonbonded treatment they were not fitted with, which is its own error.

    The two rows differ in all three columns, which is the point: Amber was fitted with an
    abrupt 0.8–1.0 nm cutoff **plus** an analytic dispersion correction, CHARMM with 1.2 nm
    switching from 1.0 and **no** correction.
    """
    amber = nonbonded_for("ff14sb", "gaff2")
    assert (amber["cutoff_nm"], amber["switch_nm"]) == (1.0, 0.0)
    assert amber["dispersion_correction"] is True, (
        "Amber's Lennard-Jones parameters assume the long-range correction is on"
    )
    charmm = nonbonded_for("charmm36m", "cgenff")
    assert (charmm["cutoff_nm"], charmm["switch_nm"]) == (1.2, 1.0)
    assert charmm["dispersion_correction"] is False
    # The module constants are the row for the family this protocol builds today.
    assert (CUTOFF_NM, SWITCH_NM) == (amber["cutoff_nm"], amber["switch_nm"])


@pytest.mark.parametrize(
    ("protein", "ligand"),
    [("charmm36m", "gaff2"), ("ff14sb", "cgenff"), ("charmm36", "gaff")],
)
def test_a_mixed_force_field_pair_cannot_even_produce_a_convention(protein, ligand):
    """**The nonstarter, refused by mechanism rather than by documentation.**

    Two families have different combining rules, different 1-4 scaling and different nonbonded
    conventions, so no single set of cutoffs is right for both and a system built from them is
    not a usable measurement. `nonbonded_for` cannot answer the question, so nothing downstream
    can be built from a mixed pair at all — which is what K1's determination asserts, now as a
    refusal instead of a paragraph.
    """
    with pytest.raises(SystemBuildFailed, match="mixing force-field families is refused"):
        nonbonded_for(protein, ligand)


def test_an_unknown_force_field_is_refused_rather_than_assumed_to_be_amber():
    with pytest.raises(SystemBuildFailed, match="not a family this protocol knows"):
        nonbonded_for("ff14sb", "openff-2.0.0")


def test_the_committed_artifact_is_a_single_family():
    """K1's artifact, read as the build reads it. **The verification this file exists for.**"""
    artifact = LigandParameters.load(str(PARAMS))
    assert (artifact.protein_force_field, artifact.force_field) == ("ff14sb", "gaff2")
    assert artifact.water_model == "tip3p"
    convention = nonbonded_for(artifact.protein_force_field, artifact.force_field)
    assert convention == nonbonded_for("ff14sb", "gaff2")


def test_no_tleap_script_this_project_writes_loads_a_charmm_parameter():
    """Read off the generated scripts rather than asserted about them.

    The one way CHARMM and Amber parameters could end up in one system is a `loadamberparams`
    or `source` line pointing at a CHARMM file, so both script writers are checked: K2's build
    and K5's dry build.
    """
    from impress_a.md import freeenergy

    artifact = LigandParameters.load(str(PARAMS))
    scripts = [
        _tleap_script(leg="holo", protein_pdb="/x/p.pdb", params_dir=str(PARAMS),
                      artifact=artifact, out_dir="/y", padding_nm=1.0),
        _tleap_script(leg="apo", protein_pdb="/x/p.pdb", params_dir=str(PARAMS),
                      artifact=artifact, out_dir="/y", padding_nm=1.0),
        freeenergy._dry_tleap_script(protein_pdb="/x/p.pdb", params_dir=str(PARAMS),
                                     artifact=artifact, out_dir="/y"),
    ]
    for script in scripts:
        sources = [ln for ln in script.splitlines()
                   if ln.startswith(("source ", "loadamberparams", "loadoff", "loadamberprep"))]
        assert sources, script
        for line in sources:
            lowered = line.lower()
            assert "charmm" not in lowered and "cgenff" not in lowered, line
            assert any(k in lowered for k in ("ff14sb", "gaff2", "water.tip3p", ".frcmod")), (
                f"unrecognised parameter source: {line}"
            )


@needs_amber
@needs_openmm
@pytest.mark.slow
def test_both_legs_build_and_differ_by_exactly_the_ligands_counterions(tmp_path):
    """**The counterion arithmetic from K1, showing up in the built system.**

    ALR is -2, so the holo leg needs two more sodiums than the apo leg. Nothing computes that
    here: tleap neutralises whatever charge it finds, and the difference is the ligand's.
    """
    built = {leg: build_leg(leg=leg, complex_pdb=str(COMPLEX), params_dir=str(PARAMS),
                            out_dir=str(tmp_path / leg), padding_nm=0.8)
             for leg in LEGS}
    sodium = {leg: b.n_ions.get("Na+", 0) for leg, b in built.items()}
    assert sodium["holo"] - sodium["apo"] == 2, sodium
    assert LigandParameters.load(str(PARAMS)).counterions == {"NA": 2}
    # The apo leg has no ligand and therefore fewer atoms, and it refills the cavity with water.
    assert built["holo"].n_atoms > built["apo"].n_atoms
    assert built["apo"].n_waters >= built["holo"].n_waters


# -- K2b: the transcode (backlog 167) ----------------------------------------
#
# **The fixture is built, not committed, and that is deliberate.** A boltz complex is a real
# prediction and the only ones this project holds live in job run roots; copying one in would put
# a run's output under version control and date the test to that run. What a boltz ligand IS,
# structurally, is: heavy atoms only, under its own atom names, with CONECT records, in its own
# frame. Every one of those is reproducible from the committed unit, and building it here means
# the answer is known by construction -- the displacement applied is the displacement the output
# must show.

rdkit_chem = pytest.importorskip("rdkit.Chem", reason="the ligand transcode needs rdkit")

from impress_a.md.transcode import (  # noqa: E402
    LIGAND_CONTEXT,
    REGISTERED,
    TranscodeFailed,
    detect_context,
    transcode_ligand,
)

#: Far enough from K1's frame that no committed coordinate could pass for a transcoded one.
POSE_SHIFT = (5.0, -3.0, 2.0)


def _boltz_shaped(tmp_path, *, resname="LIG", shift=POSE_SHIFT, conect=True, sdf=None):
    """A boltz-shaped complex: one protein residue plus the ligand's heavy atoms, displaced.

    Atom names are boltz's style (`C1`..`O9`, by element and running index) and deliberately not
    K1's, because a transcode that happened to work only when the names already agreed would not
    be a transcode.
    """
    from rdkit import Chem

    mol = Chem.MolFromMolFile(str(sdf or (PARAMS / "ligand_with_hydrogens.sdf")),
                              removeHs=False, sanitize=True)
    heavy = Chem.RemoveHs(mol)
    conf = heavy.GetConformer()
    lines = [
        "ATOM      1  N   HIS A   1       0.000   0.000   0.000  1.00  0.00           N  \n",
        "ATOM      2  CA  HIS A   1       1.500   0.000   0.000  1.00  0.00           C  \n",
    ]
    seen: dict[str, int] = {}
    serial = 2
    for index in range(heavy.GetNumAtoms()):
        atom = heavy.GetAtomWithIdx(index)
        element = atom.GetSymbol()
        seen[element] = seen.get(element, 0) + 1
        name = f"{element}{seen[element]}"
        position = conf.GetAtomPosition(index)
        serial += 1
        lines.append(
            f"HETATM{serial:>5} {name:<4}{resname:>4} B 386    "
            f"{position.x + shift[0]:8.3f}{position.y + shift[1]:8.3f}"
            f"{position.z + shift[2]:8.3f}  1.00  0.00          {element:>2}  \n")
    if conect:
        for bond in heavy.GetBonds():
            a = bond.GetBeginAtomIdx() + 3
            b = bond.GetEndAtomIdx() + 3
            lines.append(f"CONECT{a:>5}{b:>5}\n")
    lines.append("END\n")
    path = tmp_path / "boltz_complex.pdb"
    path.write_text("".join(lines))
    return path


def _mol2_coords(path):
    rows = []
    section = ""
    for line in open(path):
        if line.startswith("@<TRIPOS>"):
            section = line.strip()
            continue
        if section == "@<TRIPOS>ATOM" and len(line.split()) >= 9:
            parts = line.split()
            rows.append((parts[1], float(parts[2]), float(parts[3]), float(parts[4])))
    return rows


def test_the_transcode_carries_the_design_pose_and_not_the_committed_one(tmp_path):
    """**The whole scientific point of backlog 167, in one assertion.**

    tleap `combine`s a parameterised unit with the protein and superimposes nothing, so the
    unit's own coordinates are where the ligand lands. Before this, every design was measured
    with K1's committed pose, which worked only because the anchored chain keeps one frame --
    and boltz's is ~2 A outside it. The output must carry the structure's coordinates, exactly.
    """
    artifact = LigandParameters.load(str(PARAMS))
    complex_pdb = _boltz_shaped(tmp_path)
    result = transcode_ligand(str(complex_pdb), source="boltz", target=LIGAND_CONTEXT,
                              artifact=artifact, params_dir=str(PARAMS),
                              out_dir=str(tmp_path / "out"))

    assert result.n_atoms == artifact.n_atoms == 44
    assert result.net_charge == artifact.net_charge == -2
    assert result.target_resname == "ALR" and result.source_resname == "LIG"
    # **A carry, not a fit.** No Kabsch step, so the heavy atoms land where the structure put
    # them to the last decimal the mol2 holds. A non-zero drift means a superposition crept in.
    assert result.heavy_atom_drift < 1e-3, result.heavy_atom_drift

    written = _mol2_coords(result.mol2_path)
    committed = _mol2_coords(PARAMS / artifact.files["mol2"])
    assert [r[0] for r in written] == [r[0] for r in committed], "K1's names, in K1's order"
    # And the pose is the displaced one, which is what says the committed coordinates were not
    # simply copied through.
    moved = max(abs(w[1] - c[1]) for w, c in zip(written, committed))
    assert moved > 1.0, "the output is sitting in the committed frame, not the design's"


def test_only_the_coordinate_columns_change(tmp_path):
    """Names, GAFF types, charges and the whole bond block are copied byte for byte.

    `ligand.frcmod` is written against those types and `md_label`'s numbers mean what the
    committed force field says they mean. Re-deriving any of them here would be a second
    parameterisation wearing K1's name -- and *"a force field is part of what a measured number
    means"* is why `_require_md_params` refuses to default the params directory at all.
    """
    artifact = LigandParameters.load(str(PARAMS))
    result = transcode_ligand(str(_boltz_shaped(tmp_path)), source="boltz",
                              target=LIGAND_CONTEXT, artifact=artifact,
                              params_dir=str(PARAMS), out_dir=str(tmp_path / "out"))

    def columns(path, wanted):
        out, section = [], ""
        for line in open(path):
            if line.startswith("@<TRIPOS>"):
                section = line.strip()
                continue
            if section == "@<TRIPOS>ATOM" and len(line.split()) >= 9:
                out.append(tuple(line.split()[i] for i in wanted))
        return out

    def bonds(path):
        out, section = [], ""
        for line in open(path):
            if line.startswith("@<TRIPOS>"):
                section = line.strip()
                continue
            if section == "@<TRIPOS>BOND":
                out.append(line.split())
        return out

    committed = str(PARAMS / artifact.files["mol2"])
    # name, GAFF type, charge -- columns 1, 5, 8.
    assert columns(result.mol2_path, (1, 5, 8)) == columns(committed, (1, 5, 8))
    assert bonds(result.mol2_path) == bonds(committed)
    assert bonds(result.mol2_path), "a mol2 with no bond block is not a parameterised unit"


def test_which_equivalent_map_was_used_is_reported_and_stable(tmp_path):
    """ALR's sulfonate oxygens are interchangeable, so the map is NOT unique.

    All the maps are symmetry-equivalent and the built system is physically identical whichever
    is chosen -- but `params.py`'s `template_match_ambiguous` already records why that is not a
    reason to ignore it: *"which mapping was picked decides every atom NAME, so a later run that
    picked the other one produces the same energies under different names."*
    """
    artifact = LigandParameters.load(str(PARAMS))
    runs = [transcode_ligand(str(_boltz_shaped(tmp_path)), source="boltz",
                             target=LIGAND_CONTEXT, artifact=artifact,
                             params_dir=str(PARAMS), out_dir=str(tmp_path / f"out{i}"))
            for i in range(3)]
    assert runs[0].equivalent_maps > 1, "if this is ever 1 the hazard is gone and so is the test"
    assert all(r.atom_map == runs[0].atom_map for r in runs), "the choice must not drift"
    assert all(_mol2_coords(r.mol2_path) == _mol2_coords(runs[0].mol2_path) for r in runs)
    assert set(runs[0].atom_map.values()) <= set(
        r[0] for r in _mol2_coords(PARAMS / artifact.files["mol2"]))


def test_a_structure_without_connectivity_is_refused_by_name(tmp_path):
    """A PDB with no CONECT records cannot say which atom is which.

    Bond orders are assigned from the artifact's SMILES against the structure's graph; with no
    graph, RDKit infers bonds from distance and the refusal becomes a wrong answer.
    """
    artifact = LigandParameters.load(str(PARAMS))
    with pytest.raises(TranscodeFailed, match="no CONECT records"):
        transcode_ligand(str(_boltz_shaped(tmp_path, conect=False)), source="boltz",
                         target=LIGAND_CONTEXT, artifact=artifact,
                         params_dir=str(PARAMS), out_dir=str(tmp_path / "out"))


def test_a_different_molecule_is_refused_rather_than_parameterised(tmp_path):
    """The artifact's SMILES is the authority on what this force field describes."""
    from rdkit import Chem
    from rdkit.Chem import AllChem

    other = Chem.AddHs(Chem.MolFromSmiles("c1ccccc1C(=O)O"))
    AllChem.EmbedMolecule(other, randomSeed=11)
    sdf = tmp_path / "other.sdf"
    Chem.MolToMolFile(other, str(sdf))

    artifact = LigandParameters.load(str(PARAMS))
    with pytest.raises(TranscodeFailed):
        transcode_ligand(str(_boltz_shaped(tmp_path, sdf=sdf)), source="boltz",
                         target=LIGAND_CONTEXT, artifact=artifact,
                         params_dir=str(PARAMS), out_dir=str(tmp_path / "out"))


def test_an_unregistered_conversion_is_refused_even_though_both_names_are_known(tmp_path):
    """`rosetta -> amber` is a pair the artifact can name and this module does not implement.

    Inferring a conversion from the fact that both aliases exist is how backlog 149 happened one
    layer up: both halves present, nothing joining them, three allocations to find out.
    """
    artifact = LigandParameters.load(str(PARAMS))
    assert ("rosetta", "amber") not in REGISTERED
    with pytest.raises(TranscodeFailed, match="no registered transcode"):
        transcode_ligand(str(COMPLEX), source="rosetta", target="amber", artifact=artifact,
                         params_dir=str(PARAMS), out_dir=str(tmp_path))


def test_the_context_is_read_from_the_structure_and_not_from_the_stage(tmp_path):
    """Backlog 167 happened because a port's NAME was trusted over its contents.

    So the caller does not say which convention the file is in; the file does.
    """
    artifact = LigandParameters.load(str(PARAMS))
    assert detect_context(str(_boltz_shaped(tmp_path)), artifact) == "boltz"
    assert detect_context(str(COMPLEX), artifact) == "rosetta"

    nothing = tmp_path / "none.pdb"
    nothing.write_text(
        "ATOM      1  N   HIS A   1       0.000   0.000   0.000  1.00  0.00           N  \nEND\n")
    with pytest.raises(TranscodeFailed, match="carries none of this ligand"):
        detect_context(str(nothing), artifact)


def test_the_splitter_finds_the_ligand_under_boltz_s_name_through_the_alias(tmp_path):
    """Without the alias the holo leg finds no ligand, and that failure is the quiet kind.

    `build_leg` refuses it -- *"one leg is not a measurement"* -- but only because of that
    explicit check: a splitter that silently wrote the ligand into `protein.pdb` would hand
    tleap a residue ff14SB has never heard of, and tleap's answer to that is `Fatal Error`
    followed by exiting 0 with nothing written.
    """
    artifact = LigandParameters.load(str(PARAMS))
    complex_pdb = _boltz_shaped(tmp_path)
    assert artifact.alias("boltz") == "LIG"

    (tmp_path / "holo").mkdir()
    (tmp_path / "wrong").mkdir()
    protein, found = _split_complex(str(complex_pdb), str(tmp_path / "holo"), "LIG", "holo")
    assert found is True
    assert "LIG" not in Path(protein).read_text()
    assert "HIS" in Path(protein).read_text()

    _, by_committed_name = _split_complex(
        str(complex_pdb), str(tmp_path / "wrong"), artifact.pdb_resname, "holo")
    assert by_committed_name is False, "which is the failure the alias prevents"


def test_the_tleap_script_reads_the_transcoded_unit_when_there_is_one(tmp_path):
    """And the frcmod is unconditionally the committed one, because only coordinates moved."""
    artifact = LigandParameters.load(str(PARAMS))
    posed = tmp_path / "transcode" / "posed_ligand.mol2"
    posed.parent.mkdir()
    posed.write_text("")

    with_transcode = _tleap_script(leg="holo", protein_pdb="p.pdb", params_dir=str(PARAMS),
                                   artifact=artifact, out_dir=str(tmp_path), padding_nm=1.0,
                                   ligand_mol2=str(posed))
    without = _tleap_script(leg="holo", protein_pdb="p.pdb", params_dir=str(PARAMS),
                            artifact=artifact, out_dir=str(tmp_path), padding_nm=1.0)
    assert str(posed) in with_transcode
    assert artifact.files["mol2"] not in with_transcode.replace(str(posed), "")
    assert artifact.files["mol2"] in without
    assert artifact.files["frcmod"] in with_transcode and artifact.files["frcmod"] in without


def test_the_free_energy_topologies_read_the_same_unit_as_the_legs(tmp_path):
    """**The easiest thing in this change to miss.**

    `build_dry_topologies` rebuilds `loadmol2 / loadpdb / combine` from scratch for MM/GBSA. Left
    on the committed unit it would place the ligand in K1's frame while the trajectory it scores
    has it in the design's -- and the result would be a number, not an error.
    """
    from impress_a.md.freeenergy import _dry_tleap_script

    artifact = LigandParameters.load(str(PARAMS))
    posed = tmp_path / "posed_ligand.mol2"
    posed.write_text("")
    script = _dry_tleap_script(protein_pdb="p.pdb", params_dir=str(PARAMS), artifact=artifact,
                               out_dir=str(tmp_path), ligand_mol2=str(posed))
    assert str(posed) in script
    assert artifact.files["mol2"] not in script.replace(str(posed), "")


def test_the_aliases_are_a_registry_and_every_old_reader_still_works():
    """The artifact gained `aliases` and kept `pdb_resname`/`resname`, which is the contract.

    `md/system.py` reads `pdb_resname or resname` and `resolve_pocket` takes an explicit
    `ligand_resname`; neither has been asked to learn a new field.
    """
    artifact = LigandParameters.load(str(PARAMS))
    assert artifact.pdb_resname == "A:R" and artifact.resname == "ALR"
    assert artifact.alias("rosetta") == "A:R"
    assert artifact.alias("amber") == "ALR"
    assert artifact.alias("boltz") == "LIG"
    # An undeclared context gets an empty string rather than a guess: the callers refuse by name
    # on it, and a fallback here would be the normaliser determination 2 still forbids.
    assert artifact.alias("rfd3") == ""


# -- K3: the ensemble --------------------------------------------------------


def test_every_replica_of_every_leg_gets_its_own_reproducible_seed():
    """Derived rather than drawn, so a replica can be re-run; and derived from the leg too,
    because the apo and holo replica 0 are not the same trajectory."""
    seeds = {(leg, i): ensemble.seed_for(leg, i, 7) for leg in LEGS for i in range(8)}
    assert len(set(seeds.values())) == len(seeds), "two replicas sharing a seed are one replica"
    assert all(s > 0 for s in seeds.values()), "0 means 'pick one for me' to OpenMM"
    assert seeds[("holo", 0)] == ensemble.seed_for("holo", 0, 7), "and it is reproducible"
    assert seeds[("holo", 0)] != ensemble.seed_for("holo", 0, 8), "a new base is a new ensemble"


def test_the_replicate_count_is_bounded_by_the_specs_own_ceiling():
    with pytest.raises(ensemble.ProductionFailed, match="outside the spec"):
        ensemble.run_ensemble({}, replicates=ensemble.MAX_REPLICATES + 1)
    with pytest.raises(ensemble.ProductionFailed, match="outside the spec"):
        ensemble.run_ensemble({}, replicates=0)


def test_the_default_is_three_replicas_because_one_has_no_spread():
    assert ensemble.DEFAULT_REPLICATES == 3


def test_the_sigma_is_a_sample_standard_deviation_and_absent_for_one_replica():
    """Sample, not population: the replicas are a sample of the trajectories this design could
    have produced, and the population formula understates the evidence -- at three replicas by
    a factor of 0.82. And `None` rather than 0.0 for one replica, because a zero sigma says
    *measured, with no uncertainty*, which no MD measurement is."""
    assert ensemble.spread([])["value"] is None
    one = ensemble.spread([1.5])
    assert one["value"] == 1.5 and one["sigma"] is None and one["n"] == 1
    three = ensemble.spread([1.0, 1.2, 0.8])
    assert three["value"] == pytest.approx(1.0)
    assert three["sigma"] == pytest.approx(0.2), "sample sd of (1.0, 1.2, 0.8)"
    assert three["sigma"] > math.sqrt(sum((v - 1.0) ** 2 for v in (1.0, 1.2, 0.8)) / 3)


def test_a_non_finite_replica_is_dropped_rather_than_poisoning_the_mean():
    assert ensemble.spread([1.0, float("nan"), 1.2])["n"] == 2


def test_the_energy_drift_is_a_least_squares_slope_in_kcal_per_mol_per_ns(tmp_path):
    """And `None` below two points, because a drift over one sample is zero in the same way an
    average over nothing is zero."""
    path = tmp_path / "scalars.csv"
    # 4.184 kJ/mol per kcal/mol, and 1000 ps per ns: a clean 1 kcal/mol/ns.
    rows = "\n".join(f"{i*100},{i*100.0},{-1000.0},{-1000.0 + i * 0.4184},300.0,30.0"
                     for i in range(11))
    path.write_text('#"Step","Time (ps)","Potential Energy (kJ/mole)",'
                    '"Total Energy (kJ/mole)","Temperature (K)","Box Volume (nm^3)"\n' + rows)
    assert ensemble.energy_drift_kcal_per_ns(str(path)) == pytest.approx(1.0, abs=1e-6)

    short = tmp_path / "short.csv"
    short.write_text('#"Step","Time (ps)","Total Energy (kJ/mole)"\n0,0.0,-1000.0\n')
    assert ensemble.energy_drift_kcal_per_ns(str(short)) is None
    assert ensemble.energy_drift_kcal_per_ns(str(tmp_path / "absent.csv")) is None


def test_the_scalar_log_is_read_by_header_name_and_not_by_column_position(tmp_path):
    """`StateDataReporter`'s headers carry units and change with its arguments, so a column
    read by index silently becomes a different quantity the day somebody logs one more thing."""
    path = tmp_path / "s.csv"
    path.write_text(
        '#"Step","Box Volume (nm^3)","Time (ps)","Total Energy (kJ/mole)"\n'
        "0,30.0,0.0,-4184.0\n1000,31.0,2.0,-4184.0\n")
    rows = ensemble._read_scalars(str(path))
    assert rows["time"] == [0.0, 2.0]
    assert rows["total"] == [-4184.0, -4184.0]
    assert rows["volume"] == [30.0, 31.0]


# -- K4: the analyses --------------------------------------------------------


def test_the_pocket_is_the_one_model_bs_featuriser_resolves():
    """**Load-bearing**: Model B predicts `preorg_rmsd` over a pocket and this measures it over
    a pocket, so if the two are different residue sets the label and the prediction are about
    different things. One function, imported, not re-implemented."""
    from asteer.features_impl import pocket_geom, structure_io

    residues = analysis.resolve_pocket_residues(str(COMPLEX), "A:R")
    assert len(residues) == 18

    parsed = structure_io.read_structure(str(COMPLEX))
    atoms = parsed.atoms
    topology = pocket_geom.Topology(
        atom_names=tuple(a.name for a in atoms), resnames=tuple(a.resname for a in atoms),
        chains=tuple(a.chain for a in atoms), resnums=tuple(a.resnum for a in atoms),
        elements=tuple(a.element for a in atoms), icodes=tuple(a.icode for a in atoms),
        het=tuple(a.het for a in atoms))
    coords = np.array([(a.x, a.y, a.z) for a in atoms], dtype=float)
    assert list(pocket_geom.resolve_pocket("A:R", topology, coords).residues) == residues


def test_a_structure_with_too_small_a_pocket_is_refused(tmp_path):
    tiny = tmp_path / "tiny.pdb"
    tiny.write_text(
        "ATOM      1  CA  ALA A   1       0.000   0.000   0.000  1.00  0.00           C\n"
        "HETATM    2  C1  A:R B 100       2.000   0.000   0.000  1.00  0.00           C\n"
        "END\n")
    with pytest.raises(analysis.AnalysisFailed, match="not a shape"):
        analysis.resolve_pocket_residues(str(tiny), "A:R")


def test_the_superposition_removes_placement_and_keeps_shape():
    """A rigid-body fit is what makes `preorg_rmsd` a shape difference rather than the fact
    that two trajectories drifted to different corners of the box."""
    shape = np.array([[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 2.0, 0.0], [0.0, 0.0, 3.0]])
    theta = 0.7
    rotation = np.array([[math.cos(theta), -math.sin(theta), 0.0],
                         [math.sin(theta), math.cos(theta), 0.0],
                         [0.0, 0.0, 1.0]])
    moved = (shape @ rotation.T) + np.array([10.0, -5.0, 2.0])
    assert analysis._fitted_rmsd(moved, shape) == pytest.approx(0.0, abs=1e-9)

    # A genuinely different shape does not fit away.
    squashed = shape * np.array([1.0, 1.0, 0.5])
    assert analysis._fitted_rmsd(squashed, shape) > 0.3


def test_carrying_the_ligand_through_the_pockets_own_fit_moves_it_with_the_pocket():
    """`ligand_rmsf` aligns on the pocket and not on the ligand: aligning on the ligand
    measures its internal flexibility and throws away how much it moves inside the site."""
    pocket = np.array([[0.0, 0.0, 0.0], [3.0, 0.0, 0.0], [0.0, 3.0, 0.0], [0.0, 0.0, 3.0]])
    ligand = np.array([[1.0, 1.0, 1.0], [1.5, 1.0, 1.0]])
    shift = np.array([7.0, 7.0, 7.0])
    carried = analysis._align_other(pocket + shift, pocket, ligand + shift)
    assert np.allclose(carried, ligand, atol=1e-9), (
        "a rigid translation of the whole system must leave the ligand where it was"
    )


def test_the_rotamer_entropy_bins_are_three_and_its_ceiling_is_ln_three():
    """Three bins -- gauche+, trans, gauche- -- which is the conventional coarse-graining and
    the one a 15 ns run can populate. A finer binning reports an entropy that mostly measures
    how few frames landed in each bin."""
    assert len(analysis.ROTAMER_BINS) == 3
    assert analysis.ROTAMER_BINS[0][0] == 0.0 and analysis.ROTAMER_BINS[-1][1] == 360.0
    # Contiguous and non-overlapping, so every angle lands in exactly one.
    for (a_lo, a_hi), (b_lo, _) in zip(analysis.ROTAMER_BINS, analysis.ROTAMER_BINS[1:]):
        assert a_hi == b_lo and a_lo < a_hi
    uniform = -sum((1 / 3) * math.log(1 / 3) for _ in range(3))
    assert uniform == pytest.approx(math.log(3.0))


def test_a_measurement_over_one_replica_says_why_it_has_no_sigma():
    one = analysis._measure("preorg_rmsd", [1.2], "angstrom")
    assert one.value == 1.2 and one.sigma is None
    assert "acquisition.rank" in one.reason
    none = analysis._measure("preorg_rmsd", [None, None], "angstrom")
    assert none.value is None and none.reason == "no replica yielded a value"
    three = analysis._measure("preorg_rmsd", [1.0, 1.2, 0.8], "angstrom")
    assert three.sigma == pytest.approx(0.2) and three.reason == ""
    assert three.per_replicate == [1.0, 1.2, 0.8], "the replicas are kept, not just their mean"


def test_a_metric_over_a_single_frame_trajectory_is_refused(tmp_path):
    """Every metric here is a statistic over frames, and one frame makes all of them zero."""
    pytest.importorskip("mdtraj")
    with pytest.raises(analysis.AnalysisFailed, match="no trajectory"):
        analysis._load(str(tmp_path / "absent.dcd"), str(COMPLEX))


# -- what the CPU smoke established -----------------------------------------


def test_the_pocket_comes_from_the_design_complex_and_not_the_equilibrated_frame(tmp_path):
    """**Measured, not assumed, and the numbers are why it matters.**

    The same rule on the design complex gives 18 pocket residues and on the equilibrated holo
    frame gives 20 -- the structure moved during minimisation and equilibration, so residues
    near the 5.0 A boundary crossed it. Nothing is wrong with either set; only one of them is
    the set Model B's featuriser scored, and only that one makes the label and the prediction
    commensurable.

    This asserts the design side, which is what `measure_all` uses. The 20 is recorded in the
    module docstring rather than here, because reproducing it needs an equilibrated frame.
    """
    design = analysis.resolve_pocket_residues(str(COMPLEX), "A:R")
    assert len(design) == 18
    assert all(r.startswith("A") for r in design), "pocket residues are the protein's"


@needs_amber
@needs_openmm
@pytest.mark.slow
def test_tleap_keeps_the_proteins_residue_numbering_so_the_labels_still_select(tmp_path):
    """**What has to be true for the design-complex pocket to mean anything downstream.**

    If tleap ever renumbered the protein, the residue labels would still *look* fine and would
    select different atoms -- a measurement over the wrong residues, reported under the right
    name. It does not: chain A residues 1-147 survive, and only the ligand is renumbered
    (`B 386 A:R` becomes `A 148 ALR`).
    """
    from asteer.features_impl import structure_io

    from impress_a.md.system import build_leg, equilibrate

    built = build_leg(leg="holo", complex_pdb=str(COMPLEX), params_dir=str(PARAMS),
                      out_dir=str(tmp_path / "holo"), padding_nm=0.8)
    leg = equilibrate(built, platform="CPU", heat_ps=0.2, npt_ps=0.2, seed=1)

    def protein_residues(path):
        atoms = structure_io.read_structure(path).atoms
        return sorted({(a.chain, a.resnum) for a in atoms
                       if not a.het and a.resname not in
                       ("HOH", "WAT", "Na+", "Cl-", "NA", "CL")})

    assert protein_residues(str(COMPLEX)) == protein_residues(leg.equilibrated_pdb)


@needs_amber
@needs_openmm
@pytest.mark.slow
def test_the_cpu_smoke_produces_three_finite_metrics_with_a_non_zero_sigma(tmp_path):
    """**K2-K4's verification bar, on one design.**

    Both legs build, run three seeded replicas each, and the three metrics come out finite with
    a sigma from the replicate spread. Ten picoseconds rather than fifteen nanoseconds, which is
    why `rmsd_plateau_frac` comes back far below the bound it used to carry -- and why
    `pocket_basin_frac` comes back ABOVE its gate, which is the gate's claim being narrow rather
    than the protocol failing. See the two assertions at the end.
    """
    from impress_a.md.ensemble import run_replicate
    from impress_a.md.system import build_leg, equilibrate

    legs, reps = {}, {}
    for leg in LEGS:
        built = build_leg(leg=leg, complex_pdb=str(COMPLEX), params_dir=str(PARAMS),
                          out_dir=str(tmp_path / leg), padding_nm=0.8)
        legs[leg] = equilibrate(built, platform="CPU", heat_ps=0.2, npt_ps=0.2, seed=7)
        reps[leg] = [run_replicate(legs[leg], index=i, base_seed=7, ns=0.004,
                                   platform="CPU", frames_per_ns=2500,
                                   checkpoint_interval_ps=2.0)
                     for i in range(3)]
        assert len({r.seed for r in reps[leg]}) == 3, "three replicas, three seeds"
        assert all(r.n_frames >= 5 for r in reps[leg]), [r.n_frames for r in reps[leg]]

    metrics = analysis.measure_all(
        legs=legs, replicates=reps, complex_pdb=str(COMPLEX),
        design_ligand_resname="A:R", ligand_resname="ALR")

    for name in ("preorg_rmsd", "rotamer_entropy", "ligand_rmsf"):
        m = metrics[name]
        assert m.value is not None and math.isfinite(m.value), (name, m.as_dict())
        assert m.n_replicates == 3
        assert m.sigma is not None and m.sigma > 0.0, (
            f"{name} has no spread: the replicate ensemble is the label's sigma, and a label "
            "without one is what acquisition.rank refuses a candidate for"
        )
    assert metrics["pocket_residues"].value == 18.0

    # **And the integrity gate ADMITS this measurement, which is the gate's claim being narrow
    # rather than the gate failing.** A four-picosecond run barely moves, so it never leaves the
    # basin it settled into and `pocket_basin_frac` clears `md_label`'s 0.2 floor. The gate asks
    # whether the pocket stayed in one conformation, NOT whether the run was long enough; the
    # bound it replaced appeared to catch a short run only because it refused every run,
    # converged or not (backlog 162).
    basin = metrics["pocket_basin_frac"]
    assert basin.value is not None and basin.value >= 0.2, (
        "a run this short does not leave its basin, so the integrity gate must admit it; a "
        "refusal here would mean the statistic is measuring run length instead"
    )
    # `rmsd_plateau_frac` is still reported and is gated by nothing. Asserted so the retirement
    # is visible rather than silent.
    assert metrics["rmsd_plateau_frac"].value is not None


# -- the label window and the basin gate (backlog 162) -----------------------------------
#
# These run the real analysis functions against MDTraj-shaped stand-ins, so the arithmetic is
# checked without an allocation -- which is this module's own opening paragraph applied to the
# statistic that cost E6 a fourth deadlock.


class _Elem:
    def __init__(self, symbol): self.symbol = symbol


class _Chain:
    def __init__(self, index): self.index = index


class _Res:
    def __init__(self, name, resSeq, chain):
        self.name, self.resSeq, self.chain = name, resSeq, chain


class _Atom:
    def __init__(self, index, name, residue, element):
        self.index, self.name, self.residue, self.element = index, name, residue, element


class _Top:
    def __init__(self, atoms): self._atoms = atoms
    @property
    def atoms(self): return iter(self._atoms)
    def atom(self, i): return self._atoms[i]


class _Traj:
    def __init__(self, xyz, atoms):
        self.xyz, self.topology, self.n_frames = xyz, _Top(atoms), len(xyz)


def _fake_traj(pocket_a, ligand_a=None, resname="ALR"):
    """Pocket Ca atoms, then optionally ligand heavy atoms. Coordinates in ANGSTROM."""
    n_pocket = pocket_a.shape[1]
    chain = _Chain(0)
    atoms = [_Atom(i, "CA", _Res("ALA", i + 1, chain), _Elem("C")) for i in range(n_pocket)]
    blocks = [pocket_a]
    if ligand_a is not None:
        for j in range(ligand_a.shape[1]):
            atoms.append(_Atom(n_pocket + j, f"C{j}", _Res(resname, 900, chain), _Elem("C")))
        blocks.append(ligand_a)
    return _Traj(np.concatenate(blocks, axis=1) / 10.0, atoms)   # the code multiplies by 10


POCKET_LABELS = [f"A{i + 1}" for i in range(6)]
BASE_POCKET = np.array([[0.0, 0.0, 0.0], [5.0, 0.0, 0.0], [0.0, 5.0, 0.0],
                        [0.0, 0.0, 5.0], [5.0, 5.0, 0.0], [2.0, 2.0, 4.0]])


def _jitter(shape, n, scale, seed):
    rng = np.random.default_rng(seed)
    return shape[None, :, :] + rng.normal(0.0, scale, size=(n, *shape.shape))


def test_the_window_refuses_a_run_too_short_to_leave_two_frames_in_it():
    """A one-frame window makes every dispersion zero, and zero is what a rigid pocket reads.

    `_load` already refuses a one-frame trajectory for the same reason; this is that refusal
    moved to the window the labels are actually computed over.
    """
    assert analysis._window(100) == 50 and analysis._window(5) == 2
    with pytest.raises(analysis.AnalysisFailed, match="label window"):
        analysis._window(2)


def test_the_basin_fraction_is_the_share_of_frames_inside_the_shape_the_run_settled_into():
    """Counted over EVERY frame, against the LABEL WINDOW's mean.

    A run that spent its first 40% in another conformation must say so -- the three labels are
    configurational averages and they assume one conformation.
    """
    settled = _jitter(BASE_POCKET, 60, 0.05, seed=1)
    # A shape change, not a displacement: a rigid shift fits away, which is the point of the fit.
    elsewhere = _jitter(BASE_POCKET * np.array([1.0, 1.0, 1.9]), 40, 0.05, seed=2)
    frames = np.concatenate([elsewhere, settled], axis=0)
    assert analysis._basin_fraction(frames, radius=1.0) == pytest.approx(0.60, abs=0.02)
    # And a run that never left reads ~1.
    assert analysis._basin_fraction(_jitter(BASE_POCKET, 100, 0.05, seed=3), 1.0) > 0.99


def test_the_basin_fraction_does_not_shrink_with_the_length_of_the_run(monkeypatch):
    """**Backlog 162 as a unit test, and the reason the gate moved.**

    `rmsd_plateau_frac` takes its ceiling from inside the window it must then leave empty, so a
    PERFECTLY equilibrated run -- stationary noise -- reads near zero, and reads *lower* the
    longer it runs. Measured on real data: 0.005-0.165 at 1 ns against 0.000-0.060 at 5 ns,
    lower at the longer leg in 4 of 4 paired designs. A statistic a converged run fails cannot
    be an integrity gate, and a statistic that gets worse with more sampling is backwards.
    """
    runs = [("t.dcd", "t.pdb")]
    plateau, basin = {}, {}
    # **Averaged over draws, because one draw of a near-zero statistic is mostly noise** -- the
    # recorded figures (0.043 at 100 frames, 0.0097 at 500, 0.0032 at 1500) are means over 200.
    for n in (100, 500, 1500):
        p_of_n, b_of_n = [], []
        for seed in range(10):
            traj = _fake_traj(_jitter(BASE_POCKET, n, 0.05, seed=1000 * seed + n))
            monkeypatch.setattr(analysis, "_load", lambda *a, _t=traj, **k: _t)
            b_of_n.append(analysis.pocket_basin_frac(runs=runs, residues=POCKET_LABELS).value)
            p_of_n.append(analysis.rmsd_plateau_frac(runs=runs, residues=POCKET_LABELS).value)
        basin[n], plateau[n] = min(b_of_n), float(np.mean(p_of_n))

    assert all(v >= 0.9 for v in basin.values()), basin
    assert all(v < 0.2 for v in plateau.values()), plateau
    assert plateau[1500] < plateau[500] < plateau[100], (
        f"the retired statistic must still get WORSE with length -- {plateau} -- or this test "
        "has stopped reproducing what it was written to record"
    )


def test_nothing_before_the_label_window_reaches_any_of_the_three_labels(monkeypatch):
    """Two runs identical from the window's first frame on, with unrelated first halves.

    All three labels must come out bit-identical. This bites four places at once: `preorg_rmsd`'s
    slice, `_mean_pocket`'s per-run slice, `rotamer_entropy`'s slice, and -- because frame 0 is
    in the discarded half -- `ligand_rmsf`'s alignment reference, which was `pocket[0]` until
    2026-12-06. Aligning the kept frames onto a frame the label no longer uses measures the
    drift away from it as ligand fluctuation.
    """
    import mdtraj

    window = _jitter(BASE_POCKET, 50, 0.08, seed=21)
    ligand = _jitter(np.array([[1.0, 1.0, 1.0], [1.6, 1.2, 1.1], [1.2, 1.8, 1.4]]),
                     50, 0.05, seed=22)
    first = {
        "a": _jitter(BASE_POCKET * np.array([1.0, 1.0, 2.2]), 50, 0.30, seed=23),
        "b": _jitter(BASE_POCKET * np.array([2.4, 1.0, 1.0]), 50, 0.30, seed=24),
    }
    lig_first = {k: _jitter(np.array([[9.0, 9.0, 9.0], [9.6, 9.2, 9.1], [9.2, 9.8, 9.4]]),
                            50, 0.4, seed=25 + i) for i, k in enumerate(first)}

    # chi1 over one sidechain: the window splits 50/50 between two bins, the first half does not.
    angles = {k: np.concatenate([np.full(50, 0.3), np.tile([0.3, 2.5], 25)])[:, None]
              for k in first}
    angles["b"] = np.concatenate([np.full(50, 5.9), np.tile([0.3, 2.5], 25)])[:, None]
    monkeypatch.setattr(mdtraj, "compute_chi2", lambda t: (np.zeros((0, 4), int),
                                                           np.zeros((len(t.xyz), 0))))

    out = {}
    for key in ("a", "b"):
        holo = _fake_traj(np.concatenate([first[key], window], axis=0),
                          np.concatenate([lig_first[key], ligand], axis=0))
        apo = _fake_traj(np.concatenate([first[key], window], axis=0))
        monkeypatch.setattr(mdtraj, "compute_chi1",
                            lambda t, _a=angles[key]: (np.array([[0, 1, 2, 3]]), _a))
        monkeypatch.setattr(analysis, "_load",
                            lambda path, top, _h=holo, _a=apo: _h if path == "holo" else _a)
        out[key] = {
            "preorg_rmsd": analysis.preorg_rmsd(apo=[("apo", "p")], holo=[("holo", "p")],
                                                residues=POCKET_LABELS).value,
            "rotamer_entropy": analysis.rotamer_entropy(runs=[("holo", "p")],
                                                        residues=POCKET_LABELS).value,
            "ligand_rmsf": analysis.ligand_rmsf(runs=[("holo", "p")], residues=POCKET_LABELS,
                                                ligand_resname="ALR").value,
        }
    for name in ("preorg_rmsd", "rotamer_entropy", "ligand_rmsf"):
        assert out["a"][name] == pytest.approx(out["b"][name], abs=1e-9), (
            f"{name} moved when only the discarded half changed: {out}"
        )
    # The window's chi1 is an even split between two of the three bins, so ln 2 and not ln 3.
    assert out["a"]["rotamer_entropy"] == pytest.approx(math.log(2.0), abs=1e-9)
