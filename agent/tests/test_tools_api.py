"""`impress_a.tools.api` is a promise, so it is tested by name.

The point of a public surface is that removing a name from it is a visible act. A test that
merely imported the module would pass after someone deleted half of it, so each name is
asserted individually and the set is asserted as a whole.
"""

from __future__ import annotations

import importlib
import inspect
import subprocess
import sys

import pytest

API = importlib.import_module("impress_a.tools.api")

#: Every name the ASD adapters imported from this package while they lived in it, as measured
#: from `asteer_design_agents`, `asteer_labels_agents` and `mock_asd_agents` on
#: `pre-c1-decisions` before the move. If an out-of-tree adapter needs something absent here,
#: that is a finding about this list.
EXPECTED = {
    "DEFAULT_REPLICATES",
    "LABEL_FILENAME",
    # The three C3 brought BACK into this package from the ASD adapter, and therefore has to
    # lend out again: `rfd3_invoke` calls them itself, so an out-of-tree adapter that did not
    # get them from here would run a second copy of the rule.
    "NoCandidateModels",
    "backbone_metrics",
    "candidate_models",
    # C3a, and the first name here that is not about running a tool. An out-of-tree campaign
    # reads `campaigns/data/alr/`, which stayed in this repository because it is
    # `impress_a.md`'s fixture data; `campaigns_root` is how it finds this checkout without
    # committing where this checkout is. A spec says the same thing declaratively, with
    # `impress_a:campaigns/data/alr/...`; this is the answer for a caller that has no spec.
    "DistributionFileMissing",
    "campaigns_root",
    "TaskAgent",
    "TaskRequest",
    "cif_gz_to_pdb",
    "input_path",
    "rfd3_invoke",
    "run_cmd",
    "secondary_structure_fraction",
    "sidecar_metrics",
    "workdir_for",
}


@pytest.mark.parametrize("name", sorted(EXPECTED))
def test_each_promised_name_is_importable_and_is_not_none(name):
    """One case per name, so a failure says which name went."""
    assert hasattr(API, name), f"{name} is gone from impress_a.tools.api"
    assert getattr(API, name) is not None


def test_the_surface_is_exactly_what_is_promised_no_more_and_no_less():
    """`__all__` and the measured set agree. A name added without a test is also a failure:
    an accidental export is a promise nobody meant to make."""
    assert set(API.__all__) == EXPECTED


def test_nothing_exported_here_starts_with_an_underscore():
    """The module exists to end private-name imports; it must not re-create them."""
    assert [n for n in API.__all__ if n.startswith("_")] == []


def test_sidecar_metrics_is_the_rfd3_function_and_not_a_copy():
    """The one rename. It must BE the implementation, not a second one that agrees today."""
    from impress_a.tools import rfd3_agents

    assert API.sidecar_metrics is rfd3_agents._sidecar_metrics


def test_the_two_constants_carry_the_values_their_own_layers_hold():
    """A copied constant drifts; an imported one cannot."""
    from impress_a.abfe.__main__ import LABEL_FILENAME
    from impress_a.md.ensemble import DEFAULT_REPLICATES

    assert API.DEFAULT_REPLICATES is DEFAULT_REPLICATES
    assert API.LABEL_FILENAME is LABEL_FILENAME


def test_run_cmd_is_a_coroutine_function_so_an_adapter_awaits_it():
    """Shape, not behaviour: an adapter that forgets the await gets a silent no-op."""
    assert inspect.iscoroutinefunction(API.run_cmd)
    assert inspect.iscoroutinefunction(API.rfd3_invoke)


def test_task_agent_is_a_class_an_adapter_can_subclass():
    assert inspect.isclass(API.TaskAgent)
    assert hasattr(API.TaskAgent, "run")


def test_importing_the_api_pulls_in_no_torch_and_no_numpy():
    """An out-of-tree adapter imports this at module scope. A fresh interpreter is asked,
    because this process has a whole test suite's imports already resident."""
    code = (
        "import sys; import impress_a.tools.api; "
        "heavy = {'torch', 'numpy'} & set(sys.modules); "
        "print(sorted(heavy))"
    )
    out = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, timeout=120
    )
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]", f"api pulled in {out.stdout.strip()}"


def test_campaigns_root_is_the_one_in_paths_and_not_a_second_derivation():
    """Re-exported, not reimplemented. Four places in this package already count parents up
    from a module's `__file__`; the point of `impress_a.paths` is that this is not a fifth."""
    from impress_a import paths

    assert API.campaigns_root is paths.campaigns_root
    assert API.DistributionFileMissing is paths.DistributionFileMissing


def test_campaigns_root_answers_with_this_checkouts_campaigns_directory():
    """Shape and truth: the ALR data an out-of-tree campaign came here for is under it."""
    root = API.campaigns_root()
    assert root.name == "campaigns"
    assert (root / "data" / "alr" / "md").is_dir()
