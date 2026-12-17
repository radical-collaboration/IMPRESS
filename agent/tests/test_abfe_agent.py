"""`abfe_label` no longer refuses -- and what replaced the refusal has to be worth more.

**This file used to keep a refusal honest, and that was the right thing while the sampling did
not exist.** `asteer_labels_agents`' own docstring gives the rule it protected: a label's output
*supersedes a prediction and is never recomputed*, so an invented `dg_abfe` does not merely
report a wrong number once -- it writes itself into the design tree as measured truth, trains
Model C against itself, and leaves no `__superseded` trail saying where the real measurement
should have been.

**S4 removes the refusal by building the thing it named**, so these tests change from *"it
refuses for the true reason"* to *"it runs as an executable task, and what it cannot do it still
names"*. The rule above did not relax: the guards that stop a number being invented moved into
`abfe.estimate` (metrics OMITTED, never defaulted) and `abfe.sample` (a window with no samples
is refused rather than averaged away), each with its own test in `test_abfe_estimate.py`.

**What is asserted here is the ROUTE**, because that is this adapter's whole remaining job: the
windows must leave as a subprocess command and never run on the adapter's thread (asteer rows
199, 200). The four costs of getting that wrong are measured and recorded in
`impress_a/abfe/__main__`'s docstring.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from impress_a.tools.asteer_labels_agents import (
    ABFELabelAgent,
    MissingRootInput,
    _abfe_payload,
    _abfe_timeout_s,
)


class _Spec:
    id = "abfe_label"


class _Req:
    def __init__(self, inputs=None):
        self.inputs = inputs or {}
        self.node_id = "n0"
        self.seed = 7


def _agent():
    agent = ABFELabelAgent.__new__(ABFELabelAgent)
    agent.spec = _Spec()
    return agent


def test_the_root_input_check_still_comes_first():
    """L1's check, before anything expensive.

    Asserted because a tool that now DOES work is exactly where a missing-root check stops
    being noticed: it used to be followed by an unconditional refusal, and now it is the only
    thing between a bad request and an 18 GPU-hour task.
    """
    with pytest.raises(MissingRootInput, match="18 declared GPU-hours"):
        asyncio.run(_agent().run(_Req(), {}))


def test_the_windows_leave_as_a_subprocess_command_and_not_on_this_thread(monkeypatch):
    """D-1's contract at the unit level: this adapter's job is to START a command.

    **This is the test that would have caught `md_label`'s defect before it cost four
    things** -- no device, no wall bound, `launcher.records` empty across all 78 labels on
    disk, and no crash isolation. It asserts the SHAPE of the call rather than its result.
    """
    seen = {}

    async def _fake_run_cmd(cmd, cwd=None, timeout_s=None, **kw):
        seen["cmd"] = list(cmd)
        seen["timeout_s"] = timeout_s
        return None

    import impress_a.tools._subprocess as sub

    monkeypatch.setattr(sub, "run_cmd", _fake_run_cmd)
    monkeypatch.setattr("impress_a.tools.asteer_labels_agents._abfe_payload",
                        lambda work: {"result": "abfe_label", "metrics": {}})

    asyncio.run(_agent().run(_Req(inputs={"structure": "holo.cif"}),
                             {"n_lambda_windows": 8, "ns_per_window": 0.25}))

    cmd = seen["cmd"]
    assert "-m" in cmd and "impress_a.abfe" in cmd, (
        f"the leg did not go out as `python -m impress_a.abfe`: {cmd}"
    )
    assert "--out-dir" in cmd and "--structure" in cmd
    # Passed through, because a leg sized for one hour is not the spec's production default.
    assert "--n-lambda-windows" in cmd and "8" in cmd
    assert seen["timeout_s"] is not None, (
        "an unbounded ATM leg is the `md_label` failure exactly: a hung window held an "
        "adapter thread forever with nothing to stop it"
    )


def test_the_bound_is_derived_from_the_work_and_not_a_constant():
    """A fixed timeout makes a 64-window production leg look like a hang.

    Rows 199/200's point is that the bound and the work are one decision, so the bound must
    MOVE with the windows and the sampling asked for.
    """
    small = _abfe_timeout_s({"n_lambda_windows": 8, "ns_per_window": 0.25})
    large = _abfe_timeout_s({"n_lambda_windows": 64, "ns_per_window": 2.0})
    assert large > small * 10, (
        f"the bound barely moved between a 2 ns leg and a 128 ns one: {small} vs {large}"
    )
    # The default leg is 22 x 2.0 = 44 ns; the measured cost is 126 s/ns (job 25179321).
    assert _abfe_timeout_s({}) > 44 * 126, (
        "the default bound is under the measured cost of the default leg, so a healthy "
        "production run would be killed as a hang"
    )


def test_a_child_that_wrote_no_artifact_is_named_rather_than_crashing_elsewhere(tmp_path):
    """The artifact IS the return channel, so its absence is this adapter's to report."""
    with pytest.raises(Exception) as caught:
        _abfe_payload(str(tmp_path))
    message = str(caught.value)
    assert "abfe_label.json" in message and "stderr" in message, (
        f"the refusal must name the missing file and where to look; got {message!r}"
    )


def test_the_payload_reports_only_metrics_the_child_measured(tmp_path):
    """OMITTED, never defaulted -- `0.0` passes most bounds and reads as a 0 kcal/mol binder.

    `metrics_reported` then fails the task, which is the correct outcome for a leg that
    produced no free energy.
    """
    (tmp_path / "abfe_label.json").write_text(json.dumps({
        "result": "abfe_label",
        "metrics": {"n_lambda": 8.0},
        "provenance": {"estimator": "pymbar.MBAR"},
    }))
    out = _abfe_payload(str(tmp_path))
    assert "dg_abfe" not in out["metrics"], "a free energy nobody measured must not appear"
    assert out["metrics"]["n_lambda"] == 8.0
    assert out["provenance"]["estimator"] == "pymbar.MBAR"
    assert "model_versions" not in out, (
        "model_versions is the SURROGATE attribution (backlog 211); a label supersedes a "
        "prediction rather than making one, and an empty dict would claim it asked a model"
    )


def test_a_rebuilt_leg_strips_the_terminal_oxygen_tleap_will_add_itself(tmp_path):
    """The round trip ABFE's re-solvation is the first caller to make.

    `md_label` splits a BOLTZ complex, which carries no `OXT`; the holo legs on disk that
    tleap accepted have zero of them and tleap added the terminal oxygen from the C-terminal
    variant template. ABFE re-solvates from the EQUILIBRATED pdb, which OpenMM wrote with the
    system it built -- terminal oxygen included -- and tleap then loads the plain `GLU`
    template and refuses: *"Atom .R<GLU 97>.A<OXT 16> does not have a type"* (job 25411873).

    So `OXT` is dropped for exactly the reason protein hydrogens are, and this pins it: the
    filter must remove it, and must leave the rest of the residue alone.
    """
    from impress_a.md.system import _split_complex

    pdb = tmp_path / "equilibrated.pdb"
    pdb.write_text(
        "ATOM      1  N   GLU A  97      0.000   0.000   0.000  1.00  0.00           N\n"
        "ATOM      2  C   GLU A  97      1.000   0.000   0.000  1.00  0.00           C\n"
        "ATOM      3  O   GLU A  97      2.000   0.000   0.000  1.00  0.00           O\n"
        "ATOM      4  OXT GLU A  97      3.000   0.000   0.000  1.00  0.00           O\n"
        "HETATM    5  C1  ALR A  98      4.000   0.000   0.000  1.00  0.00           C\n"
    )
    # **`ALR`, not `A:R`.** The ligand has several names and the MD build's is `ALR` (the
    # declared transcode, backlog 167); `A:R` is the DESIGN-structure name, chosen upstream to
    # defeat CCD lookup. Passing the wrong one here matches nothing, which is exactly what the
    # first version of this fixture did.
    protein_path, had_ligand = _split_complex(str(pdb), str(tmp_path), "ALR", "holo")
    written = [ln for ln in open(protein_path) if ln.startswith("ATOM")]

    assert not any(ln[12:16].strip() == "OXT" for ln in written), (
        "OXT survived the split; tleap will load the plain GLU template and refuse it"
    )
    assert len(written) == 3, (
        f"the rest of the residue must be untouched, got {len(written)} atoms: "
        f"{[ln[12:16].strip() for ln in written]}"
    )
    assert had_ligand, "the ligand is matched on the exact resname and must still be found"


def test_the_rebuild_padding_clears_the_check_it_will_be_measured_against():
    """A rebuild must not land exactly ON the bar it is then judged by.

    **`box.padding_for_nm` is the equality case**: `build_leg` gives an edge of
    `extent + 2 x padding` and `check_box` demands `extent + displacement + 2 x cutoff`, equal
    precisely when `padding = displacement/2 + cutoff`. A leg rebuilt at that exact value has
    zero margin, and the NPT equilibration this path runs then compresses the water and takes
    it under -- measured on job 25411945 at 9.97 nm against a required 10.40.

    So the arithmetic is asserted rather than the constant: whatever the margin is, the
    rebuilt edge must EXCEED the required one.
    """
    from impress_a.abfe import box as _box
    from impress_a.abfe.solvate import atm_padding_nm

    displacement, cutoff, extent = 2.2, 1.0, 4.1
    exact = _box.padding_for_nm(displacement, cutoff)
    required = _box.required_edge_nm(extent, displacement, cutoff)

    assert abs((extent + 2 * exact) - required) < 1e-9, (
        "the premise of this test is that box.padding_for_nm is the equality case; if that "
        "changed, this test is what should be read first"
    )
    rebuilt_edge = extent + 2 * atm_padding_nm(displacement, cutoff)
    assert rebuilt_edge > required, (
        f"a leg rebuilt at {atm_padding_nm(displacement, cutoff):.2f} nm gives an edge of "
        f"{rebuilt_edge:.2f} nm against a required {required:.2f}; it has no room to lose"
    )
    # And the margin must cover what equilibration was actually measured to take away.
    assert rebuilt_edge - required > 0.43, (
        "the margin is at or below the 0.43 nm shortfall measured on job 25411945, so the "
        "same run would fail again"
    )
