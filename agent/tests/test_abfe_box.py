"""The box rule, which is the finding this episode exists to record (asteer row 205).

**These are the tests that must bite.** The measurement said `md_label`'s holo box cannot host
an ATM displacement; if that stops being refused, the episode's whole claim is gone and 18
declared GPU-h a ligand go into a leg whose displaced ligand meets a periodic image.

The arithmetic needs no OpenMM and no files, on purpose: the rule is testable anywhere, and only
`measure_box` needs an engine and a real leg.
"""
from __future__ import annotations

import os

import pytest

from impress_a.abfe import box

# The measured leg of job 25266523, label 5540ee48, recorded in the episode doc. These are the
# numbers the finding rests on, so they are written here as a fixture rather than re-measured.
MEASURED_BOX_NM = [6.19, 6.04, 5.60]
MEASURED_SOLUTE_EXTENT_NM = [4.26, 4.22, 3.37]
MEASURED_CUTOFF_NM = 1.0


def _report(**over):
    kwargs = dict(
        box_nm=list(MEASURED_BOX_NM),
        solute_extent_nm=list(MEASURED_SOLUTE_EXTENT_NM),
        ligand_centroid_nm=[3.03, 2.99, 2.70],
        clearance_nm=[3.03, 2.99, 2.70],
        n_solute_atoms=1899,
        n_ligand_atoms=44,
        source="job 25266523 label 5540ee48",
    )
    kwargs.update(over)
    return box.BoxReport(**kwargs)


def test_the_measured_md_label_box_cannot_host_an_atm_displacement():
    """**The finding.** 6.19 nm against a rule that wants 6.5-8.5, and it must refuse."""
    with pytest.raises(box.AbfeBoxTooSmall) as caught:
        box.check_box(_report(), displacement_nm=2.2, cutoff_nm=MEASURED_CUTOFF_NM)
    message = str(caught.value)
    # Both numbers, because the caller's next question is always "by how much".
    assert "5.60" in message or "5.6" in message, message
    assert "2.20" in message, message
    assert "8.46" in message, message          # 4.26 + 2.2 + 2 x 1.0, on the worst axis
    assert "periodic image" in message, message
    assert "solvate" in message, message        # the fix is named, not merely the failure


def test_the_rule_is_the_one_the_episode_wrote_down():
    """`edge >= solute_extent + displacement + 2 x cutoff`, quotable and in one place."""
    assert box.required_edge_nm(4.26, 2.2, 1.0) == pytest.approx(8.46)
    # And the inverse agrees with it, so a check and a rebuild cannot disagree.
    assert box.displacement_for_nm(8.46, 4.26, 1.0) == pytest.approx(2.2)


def test_a_box_with_no_room_reports_none_rather_than_a_negative_displacement():
    """"None" is the honest answer; a negative displacement is not a usable quantity."""
    assert box.displacement_for_nm(5.0, 4.26, 1.0) == 0.0


def test_the_padding_to_rebuild_at_follows_from_the_same_rule():
    """`build_leg` pads each side, so the padding is half the edge the rule adds."""
    padding = box.padding_for_nm(2.2, 1.0)
    assert padding == pytest.approx(2.1)
    # And rebuilding at it produces a box the rule then accepts -- the round trip that matters.
    rebuilt_edge = MEASURED_SOLUTE_EXTENT_NM[0] + 2 * padding
    box.check_box(
        _report(box_nm=[rebuilt_edge] * 3, solute_extent_nm=[MEASURED_SOLUTE_EXTENT_NM[0]] * 3),
        displacement_nm=2.2, cutoff_nm=1.0)


def test_a_big_enough_box_is_accepted_so_the_check_is_not_merely_a_refusal():
    box.check_box(_report(box_nm=[9.0, 9.0, 9.0]), displacement_nm=2.2, cutoff_nm=1.0)


def test_the_worst_axis_decides_rather_than_the_roomiest():
    """Picking the roomiest axis would make the check pass by choosing where to look."""
    report = _report(box_nm=[12.0, 12.0, 5.60])
    with pytest.raises(box.AbfeBoxTooSmall):
        box.check_box(report, displacement_nm=2.2, cutoff_nm=1.0)


def test_the_cutoff_comes_from_the_leg_that_was_built_not_a_module_constant():
    """`LegPaths.nonbonded` carries it because it is a property of THIS prmtop."""
    assert box.cutoff_from({"cutoff_nm": 1.2}) == 1.2
    # A CHARMM leg's 1.2 nm must not quietly become Amber's 1.0.
    with pytest.raises(box.AbfeBoxTooSmall) as caught:
        box.check_box(_report(box_nm=[8.4] * 3), displacement_nm=2.2,
                      cutoff_nm=box.cutoff_from({"cutoff_nm": 1.2}))
    assert "2.40" in str(caught.value) or "1.20" in str(caught.value)


def test_a_leg_that_predates_the_nonbonded_field_falls_back_to_the_documented_default():
    assert box.cutoff_from(None) == 1.0
    assert box.cutoff_from({}) == 1.0


def test_a_schedule_shorter_than_two_windows_is_refused():
    from impress_a.abfe import atm
    with pytest.raises(atm.AtmBuildFailed) as caught:
        atm.lambda_schedule(1)
    assert "8" in str(caught.value)  # the spec's own bound is named


# -- against a real leg, when one is on disk ------------------------------------------------

_REAL_LEG = os.environ.get("ABFE_TEST_HOLO_LEG", "")


@pytest.mark.skipif(not _REAL_LEG or not os.path.isdir(_REAL_LEG),
                    reason="set ABFE_TEST_HOLO_LEG to an md_label holo leg to measure a real box")
def test_measure_box_reads_a_real_md_label_leg():
    """The measurement itself, on the data the finding came from."""
    report = box.measure_box(
        os.path.join(_REAL_LEG, "system.prmtop"),
        os.path.join(_REAL_LEG, "equilibrated.xml"),
        ligand_resname=os.environ.get("ABFE_TEST_RESNAME", "ALR"))
    assert report.n_ligand_atoms > 0
    assert report.n_solute_atoms > report.n_ligand_atoms
    assert len(report.box_nm) == 3 and all(v > 0 for v in report.box_nm)
    # The solute must fit in its own box, or the measurement is wrong rather than the box.
    assert report.max_solute_extent_nm < report.min_box_nm
    # And the finding must reproduce: this box cannot host the default displacement.
    with pytest.raises(box.AbfeBoxTooSmall):
        box.check_box(report, displacement_nm=box.DEFAULT_DISPLACEMENT_NM,
                      cutoff_nm=box.cutoff_from(None))


@pytest.mark.skipif(not _REAL_LEG or not os.path.isdir(_REAL_LEG), reason="needs a real leg")
def test_measure_box_refuses_a_resname_that_is_not_in_the_topology():
    with pytest.raises(ValueError) as caught:
        box.measure_box(
            os.path.join(_REAL_LEG, "system.prmtop"),
            os.path.join(_REAL_LEG, "equilibrated.xml"),
            ligand_resname="ZZZ")
    assert "ZZZ" in str(caught.value)


def test_measure_box_refuses_an_empty_resname_rather_than_measuring_nothing():
    with pytest.raises(ValueError) as caught:
        box.measure_box("/nonexistent/system.prmtop", "/nonexistent/equilibrated.xml",
                        ligand_resname="")
    assert "READ" in str(caught.value) or "read" in str(caught.value)


def test_measure_box_names_the_file_it_cannot_find():
    with pytest.raises(FileNotFoundError) as caught:
        box.measure_box("/nonexistent/system.prmtop", "/nonexistent/equilibrated.xml",
                        ligand_resname="ALR")
    assert "prmtop" in str(caught.value)
