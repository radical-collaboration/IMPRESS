"""The ATM-sized rebuild, and the pose it must not lose -- row 220.

**What this file is really about.** `build_leg` takes its protein from a complex PDB and its
ligand from a mol2, and `tleap`'s `combine` places each where it is given. The ATM rebuild
passed K1's committed `ligand.mol2` -- a parameterisation template sitting near the origin --
so the two reached `tleap` in different coordinate frames. Job `25418364` built, equilibrated,
sampled and estimated a box whose ligand sat **27.2 A from its protein**, and every stage
downstream reported success.

Nothing caught it because nothing looked. These tests are that look.
"""

from __future__ import annotations

import os


import pytest

from impress_a.abfe import solvate as sol

pytest.importorskip("openmm", reason="the contact measurement reads Amber files with OpenMM")

_TEMPLATE_MOL2 = """@<TRIPOS>MOLECULE
LIG
    3     2     1
SMALL
USER_CHARGES

@<TRIPOS>ATOM
      1 C1         0.0000    0.0000    0.0000 c3         1 LIG      -0.100000
      2 O1         1.4000    0.0000    0.0000 oh         1 LIG      -0.400000
      3 N1         0.0000    1.4000    0.0000 n          1 LIG       0.500000
@<TRIPOS>BOND
     1    1    2 1
     2    1    3 1
"""

# The same three atoms, somewhere else entirely -- a pose.
_COMPLEX_PDB = """\
ATOM      1  N   ALA A   1      10.000  10.000  10.000  1.00  0.00           N
ATOM      2  CA  ALA A   1      11.000  10.000  10.000  1.00  0.00           C
HETATM    3  C1  LIG A   2      25.000  26.000  27.000  1.00  0.00           C
HETATM    4  O1  LIG A   2      26.400  26.000  27.000  1.00  0.00           O
HETATM    5  N1  LIG A   2      25.000  27.400  27.000  1.00  0.00           N
END
"""


def _fixtures(tmp_path, pdb=_COMPLEX_PDB):
    mol2 = tmp_path / "ligand.mol2"
    mol2.write_text(_TEMPLATE_MOL2)
    complex_pdb = tmp_path / "equilibrated.pdb"
    complex_pdb.write_text(pdb)
    return str(complex_pdb), str(mol2)


def _coords(path):
    out, section = [], ""
    for line in open(path):
        if line.startswith("@<TRIPOS>"):
            section = line.strip()
            continue
        if section == "@<TRIPOS>ATOM":
            parts = line.split()
            if len(parts) >= 9:
                out.append((parts[1], float(parts[2]), float(parts[3]), float(parts[4])))
    return out


def test_the_posed_mol2_takes_the_complexs_coordinates_not_the_templates(tmp_path):
    """Row 220, in one assertion: the ligand must come out where the complex has it.

    Measured on the real leg: the committed template's centroid is at (-0.29, 0.19, 0.00) A
    while the ligand's actual pose in the equilibrated box is at (25.56, 26.58, 29.82) A. Hand
    `tleap` the first alongside a protein taken from the second and it places them 27 A apart,
    which is exactly what job `25418364` sampled.
    """
    complex_pdb, mol2 = _fixtures(tmp_path)
    out = sol.pose_ligand_mol2(complex_pdb, mol2, "LIG", str(tmp_path / "posed.mol2"))

    posed = _coords(out)
    assert [p[0] for p in posed] == ["C1", "O1", "N1"], "names must survive byte for byte"
    assert posed[0][1:] == pytest.approx((25.0, 26.0, 27.0))
    assert posed[1][1:] == pytest.approx((26.4, 26.0, 27.0))
    assert posed[2][1:] == pytest.approx((25.0, 27.4, 27.0))

    # And the template is untouched -- the pose is written to a new file, not back over K1's
    # committed artifact, which `ligand.frcmod` and every energy downstream were written
    # against.
    assert _coords(mol2)[0][1:] == pytest.approx((0.0, 0.0, 0.0))

    # The bond section has to survive, or tleap reads a unit with no bonds at all.
    assert "@<TRIPOS>BOND" in open(out).read()


def test_matching_is_by_atom_name_and_a_disagreement_refuses(tmp_path):
    """Matching by position instead would scramble the pose and report nothing.

    A silent reordering is the worst available outcome here: the file would parse, `tleap`
    would build, and the leg would sample a molecule whose atoms were in the wrong places.
    """
    scrambled = _COMPLEX_PDB.replace(" N1  LIG", " N9  LIG")
    complex_pdb, mol2 = _fixtures(tmp_path, pdb=scrambled)
    with pytest.raises(sol.AbfeSolvateFailed, match="do not name the same atoms"):
        sol.pose_ligand_mol2(complex_pdb, mol2, "LIG", str(tmp_path / "posed.mol2"))

    # Order, on the other hand, is allowed to differ: the match is by name.
    lines = _COMPLEX_PDB.splitlines()
    reordered = "\n".join(lines[:2] + [lines[4], lines[2], lines[3]] + lines[5:]) + "\n"
    complex_pdb2, mol2_2 = _fixtures(tmp_path / "b", pdb=reordered) if False else (None, None)
    pdb_path = tmp_path / "reordered.pdb"
    pdb_path.write_text(reordered)
    out = sol.pose_ligand_mol2(str(pdb_path), mol2, "LIG", str(tmp_path / "posed2.mol2"))
    assert _coords(out)[0][1:] == pytest.approx((25.0, 26.0, 27.0))


def test_a_complex_without_the_ligand_refuses_rather_than_using_the_template(tmp_path):
    """The failure this whole row is about is a silent fallback to the template."""
    without = "\n".join(l for l in _COMPLEX_PDB.splitlines() if "LIG" not in l) + "\n"
    complex_pdb, mol2 = _fixtures(tmp_path, pdb=without)
    with pytest.raises(sol.AbfeSolvateFailed, match="no residue named"):
        sol.pose_ligand_mol2(complex_pdb, mol2, "LIG", str(tmp_path / "posed.mol2"))


def test_the_contact_guard_refuses_a_rebuild_that_lost_the_pose():
    """The post-condition, which is the part that generalises beyond this one cause.

    Posing the ligand fixes the frame mismatch we found. This catches any other way the two
    could come apart, and it is stated against the SOURCE leg rather than an absolute distance
    -- so what it checks is that the rebuild PRESERVED the pose, not that the pose was good.

    The numbers are the real ones, measured on this leg: 2.73 A in the source, 2.73 A in a
    correct rebuild, 28.07 A in job `25418364`'s box.
    """
    sol.refuse_if_pose_lost(2.731, 2.730)                  # a correct rebuild: 0.000 A drift
    sol.refuse_if_pose_lost(2.731, 3.500)                  # within the budget

    with pytest.raises(sol.AbfeSolvateFailed) as excinfo:
        sol.refuse_if_pose_lost(2.731, 28.074, "/holo")
    message = str(excinfo.value)
    assert "28.07" in message and "2.73" in message, "the refusal must carry both numbers"
    assert "UNBOUND" in message
    assert "/holo" in message, "and name the leg it was compared against"

    # Unmeasurable is not refusable: a ligand-only leg has no receptor contact, and a guard
    # that refused there would block it for having nothing to check.
    sol.refuse_if_pose_lost(None, 28.074)
    sol.refuse_if_pose_lost(2.731, None)


def test_the_drift_tolerance_is_small_enough_to_catch_what_it_was_written_for():
    """A guard loose enough to admit the defect it was written for is not a guard.

    Job `25418364` drifted **25.3 A** on heavy-atom contacts; a correct rebuild of the same leg
    drifted **0.000 A**, measured. The budget sits between those by three orders of magnitude,
    which is the margin to state rather than a number chosen to look careful.
    """
    assert 0.0 < sol.CONTACT_DRIFT_TOLERANCE_A < 2.0
    assert sol.CONTACT_DRIFT_TOLERANCE_A < 25.3


def _stub_leg(directory):
    class _Leg:
        leg = "holo"
        prmtop = os.path.join(directory, "system.prmtop")
        inpcrd = os.path.join(directory, "system.inpcrd")
        n_atoms = 10
        box_nm = [5.0, 5.0, 5.0]
        notes = ""
    return _Leg()


def _inputs(tmp_path):
    complex_pdb, mol2 = _fixtures(tmp_path)

    class _In:
        source_leg = str(tmp_path)
        prmtop = str(tmp_path / "system.prmtop")
        equilibrated_pdb = complex_pdb
        equilibrated_xml = str(tmp_path / "equilibrated.xml")
        params_dir = str(tmp_path)
        ligand_resname = "LIG"
        ligand_mol2 = mol2
        nonbonded: dict = {}
    return _In()


def _fake_amberhome(tmp_path):
    home = tmp_path / "amber"
    (home / "bin").mkdir(parents=True)
    (home / "bin" / "tleap").write_text("#!/bin/sh\n")
    (home / "bin" / "tleap").chmod(0o755)
    return str(home)


def test_the_rebuild_hands_tleap_the_posed_ligand_and_not_the_template(tmp_path, monkeypatch):
    """Row 220's fix, wired. **This test exists because the mutation did not bite.**

    Reverting `ligand_mol2=posed` to `ligand_mol2=inputs.ligand_mol2` left the whole suite
    green, because nothing exercised `rebuild_for_atm` -- it needs tleap and a solvated box.
    That is how the defect survived four episodes and a GPU hour in the first place.
    """
    import impress_a.md.system as mdsys

    seen = {}

    def recorder(**kwargs):
        seen.update(kwargs)
        return _stub_leg(kwargs["out_dir"])

    monkeypatch.setattr(mdsys, "build_leg", recorder)
    monkeypatch.setattr(sol, "_contacts", lambda inputs, leg: (2.73, 2.73))

    inputs = _inputs(tmp_path)
    sol.rebuild_for_atm(inputs, out_dir=str(tmp_path / "out"),
                        amberhome=_fake_amberhome(tmp_path))

    assert seen["ligand_mol2"] != inputs.ligand_mol2, (
        "the rebuild is handing tleap K1's committed template again, which is row 220: "
        "tleap's `combine` places the protein and the ligand where each is given, and the "
        "template sits near the origin while the protein comes from the equilibrated complex"
    )
    assert seen["ligand_mol2"].endswith("posed_ligand.mol2")
    assert os.path.exists(seen["ligand_mol2"])
    # And it really carries the complex's coordinates, not just a different filename.
    assert _coords(seen["ligand_mol2"])[0][1:] == pytest.approx((25.0, 26.0, 27.0))


def test_the_rebuild_refuses_when_the_pose_did_not_survive(tmp_path, monkeypatch):
    """The guard, wired. **Also written because its mutation did not bite.**

    Deleting the whole post-condition left the suite green for the same reason. The numbers
    here are job `25418364`'s own, measured: 2.73 A in the source leg, 28.07 A in what the
    rebuild produced.
    """
    import impress_a.md.system as mdsys

    monkeypatch.setattr(mdsys, "build_leg", lambda **kw: _stub_leg(kw["out_dir"]))
    monkeypatch.setattr(sol, "_contacts", lambda inputs, leg: (2.731, 28.074))

    with pytest.raises(sol.AbfeSolvateFailed, match="did not survive"):
        sol.rebuild_for_atm(_inputs(tmp_path), out_dir=str(tmp_path / "out"),
                            amberhome=_fake_amberhome(tmp_path))
