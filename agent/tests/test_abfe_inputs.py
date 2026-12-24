"""Resolving a holo leg: every missing piece refuses **by name**, and the resname is READ.

Two things are guarded here, and both cost real money when they fail. `abfe_label` declares
**18 GPU-h a ligand**, so an input error that surfaces as a `KeyError` three frames into a build
is a bill. And the ligand's residue name is the project's "two names" determination in one
field: the spec says *"read the resname from it, never hardcode"*, because the design structures
say `A:R`, the MD build says `ALR` and boltz says `LIG`.

The fixtures are synthetic on purpose. `inputs.resolve` reads a prmtop's `RESIDUE_LABEL` block
as **text**, so these tests need no OpenMM, no tleap and no GPU -- which is what lets them run
on the CPU job rather than the GPU one.
"""
from __future__ import annotations

import json
import os

import pytest

from impress_a.abfe import inputs as abfe_inputs

PRMTOP_TEMPLATE = """%VERSION  VERSION_STAMP = V0001.000
%FLAG TITLE
%FORMAT(20a4)
holo
%FLAG RESIDUE_LABEL
%FORMAT(20a4)
{labels}
%FLAG POINTERS
%FORMAT(10I8)
       0
"""


def _write_leg(root, *, resname="ALR", labels=None, omit=()):
    """A holo leg with exactly the files `resolve` requires, minus any named in `omit`."""
    leg = os.path.join(root, "holo")
    os.makedirs(leg, exist_ok=True)
    written = {}
    labels = labels if labels is not None else ["VAL", "SER", resname, "WAT", "WAT"]
    for name, body in (
        ("system.prmtop", PRMTOP_TEMPLATE.format(labels=" ".join(labels))),
        ("system.inpcrd", "holo\n     0\n"),
        ("equilibrated.pdb", "END\n"),
        ("equilibrated.xml", "<State/>\n"),
    ):
        if name in omit:
            continue
        path = os.path.join(leg, name)
        with open(path, "w") as handle:
            handle.write(body)
        written[name] = path
    return leg


def _write_params(root, *, alias="ALR"):
    """A K1 ligand artifact carrying the alias registry the resname is read from."""
    params = os.path.join(root, "params")
    os.makedirs(params, exist_ok=True)
    with open(os.path.join(params, "ligand_parameters.json"), "w") as handle:
        json.dump({
            "resname": alias, "smiles": "C", "force_field": "gaff2",
            "aliases": {"amber": alias, "boltz": "LIG", "rosetta": "A:R"},
        }, handle)
    return params


def test_a_complete_leg_resolves(tmp_path):
    root = str(tmp_path)
    leg = _write_leg(root)
    params = _write_params(root)
    resolved = abfe_inputs.resolve(leg, ligand_params_path=params)
    assert resolved.source_leg == leg
    assert resolved.ligand_resname == "ALR"
    assert os.path.basename(resolved.prmtop) == "system.prmtop"
    assert os.path.basename(resolved.equilibrated_xml) == "equilibrated.xml"


@pytest.mark.parametrize("missing", ["system.prmtop", "system.inpcrd",
                                     "equilibrated.pdb", "equilibrated.xml"])
def test_each_missing_file_refuses_by_name(tmp_path, missing):
    """Named, and never a bare FileNotFoundError from inside a build."""
    root = str(tmp_path)
    leg = _write_leg(root, omit=(missing,))
    params = _write_params(root)
    with pytest.raises(abfe_inputs.AbfeInputsMissing) as caught:
        abfe_inputs.resolve(leg, ligand_params_path=params)
    message = str(caught.value)
    assert missing in message, message
    assert "GPU-h" in message or "did not finish" in message, message


def test_the_several_things_a_caller_legitimately_has_all_resolve(tmp_path):
    """The port hands over a leg; `structure_path` may hand the work dir or a file in it."""
    root = str(tmp_path)
    leg = _write_leg(root)
    params = _write_params(root)
    for handed in (leg, root, os.path.join(leg, "system.prmtop")):
        assert abfe_inputs.resolve(handed, ligand_params_path=params).source_leg == leg


def test_no_structure_at_all_names_both_routes(tmp_path):
    with pytest.raises(abfe_inputs.AbfeInputsMissing) as caught:
        abfe_inputs.resolve("", ligand_params_path=str(tmp_path))
    message = str(caught.value)
    assert "structure_path" in message and "L1" in message


def test_no_ligand_params_says_why_the_resname_cannot_be_assumed(tmp_path):
    root = str(tmp_path)
    leg = _write_leg(root)
    with pytest.raises(abfe_inputs.AbfeInputsMissing) as caught:
        abfe_inputs.resolve(leg, ligand_params_path="")
    assert "never hardcode" in str(caught.value)


def test_either_parameter_is_accepted_because_the_spec_names_the_wrong_one(tmp_path):
    """**Row 206.** `abfe_label`'s spec declares only `ligand_params_path`, which in md_label's
    spec is a Rosetta .params; the artifact this tool needs is `md_params_dir`. The spec is a
    finding about item 36's table rather than a local fix, so both routes work here."""
    root = str(tmp_path)
    leg = _write_leg(root)
    params = _write_params(root)
    assert abfe_inputs.resolve(leg, md_params_dir=params).ligand_resname == "ALR"
    assert abfe_inputs.resolve(leg, ligand_params_path=params).ligand_resname == "ALR"


def test_a_rosetta_params_directory_is_refused_and_the_discrepancy_is_named(tmp_path):
    """A directory that is not K1's artifact must not be silently accepted."""
    root = str(tmp_path)
    leg = _write_leg(root)
    rosetta = os.path.join(root, "rosetta")
    os.makedirs(rosetta, exist_ok=True)
    with open(os.path.join(rosetta, "ALR.params"), "w") as handle:
        handle.write("NAME ALR\n")
    with pytest.raises(abfe_inputs.AbfeInputsMissing) as caught:
        abfe_inputs.resolve(leg, ligand_params_path=rosetta)
    message = str(caught.value)
    assert "ligand_parameters.json" in message
    assert "ROSETTA" in message or "Rosetta" in message
    assert "md_params_dir" in message


def test_the_artifact_itself_is_accepted_as_well_as_its_directory(tmp_path):
    root = str(tmp_path)
    leg = _write_leg(root)
    params = _write_params(root)
    artifact = os.path.join(params, "ligand_parameters.json")
    assert abfe_inputs.resolve(leg, md_params_dir=artifact).params_dir == params


def test_the_resname_is_read_from_the_artifact_and_not_assumed(tmp_path):
    """**The mutation guard.** A build that hardcoded `ALR` would pass the test above and fail
    this one, which is the only reason that test is not enough."""
    root = str(tmp_path)
    leg = _write_leg(root, resname="QQQ", labels=["VAL", "QQQ", "WAT"])
    params = _write_params(root, alias="QQQ")
    resolved = abfe_inputs.resolve(leg, ligand_params_path=params)
    assert resolved.ligand_resname == "QQQ"


def test_a_resname_the_topology_does_not_carry_is_refused(tmp_path):
    """The params and the topology must come from the same md_label run."""
    root = str(tmp_path)
    leg = _write_leg(root, labels=["VAL", "SER", "WAT"])
    params = _write_params(root, alias="ALR")
    with pytest.raises(abfe_inputs.AbfeInputsMissing) as caught:
        abfe_inputs.resolve(leg, ligand_params_path=params)
    message = str(caught.value)
    assert "ALR" in message and "not the leg it is claimed to be" in message


def test_a_file_without_a_residue_label_block_is_not_a_prmtop(tmp_path):
    root = str(tmp_path)
    leg = _write_leg(root)
    with open(os.path.join(leg, "system.prmtop"), "w") as handle:
        handle.write("not a prmtop\n")
    params = _write_params(root)
    with pytest.raises(abfe_inputs.AbfeInputsMissing) as caught:
        abfe_inputs.resolve(leg, ligand_params_path=params)
    assert "RESIDUE_LABEL" in str(caught.value)


def test_a_leg_directory_that_does_not_exist_is_named(tmp_path):
    with pytest.raises(abfe_inputs.AbfeInputsMissing) as caught:
        abfe_inputs.resolve(os.path.join(str(tmp_path), "nowhere"),
                            ligand_params_path=str(tmp_path))
    assert "holo" in str(caught.value)


def test_the_leg_nonbonded_block_is_read_when_md_label_recorded_one(tmp_path):
    """The cutoff travels with the leg; see `box.cutoff_from`."""
    root = str(tmp_path)
    leg = _write_leg(root)
    params = _write_params(root)
    with open(os.path.join(root, "md_label.json"), "w") as handle:
        json.dump({"legs": {"holo": {"nonbonded": {"cutoff_nm": 1.2, "switch_nm": 1.0}}}}, handle)
    resolved = abfe_inputs.resolve(leg, ligand_params_path=params)
    assert resolved.nonbonded.get("cutoff_nm") == 1.2


def test_a_leg_without_a_recorded_nonbonded_block_resolves_anyway(tmp_path):
    root = str(tmp_path)
    leg = _write_leg(root)
    params = _write_params(root)
    assert abfe_inputs.resolve(leg, ligand_params_path=params).nonbonded == {}
