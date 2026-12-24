"""A spec value may name a path inside THIS distribution, and `load_spec` resolves it.

asteer row 245 / C3a, 2026-12-22. The ASD application's campaign specs left this repository
and `campaigns/data/alr/` stayed, because it is `impress_a.md`'s own fixture data -- real
antechamber output that 55 tests here read. A moved spec that still names `data/alr/md`
resolves it beside ITSELF, in another repository, where nothing is; and the loader's own
docstring refuses an absolute value because it *"ties the spec to one checkout on one
machine"*. `impress_a:campaigns/data/alr/md` is the third answer: the distribution says where
it is, at load time, and no YAML file carries a checkout layout.

**What this file does NOT assert is that the resolved file exists.** `load_spec` has never
checked that and does not start here -- `tests/test_validation.py` is where a spec's declared
artifacts are checked against the disk, and keeping the two apart is what lets this one run
without any of them.
"""
from __future__ import annotations

import textwrap
from pathlib import Path

import pytest

pytest.importorskip("impress_a", reason="impress-a is not installed in this environment")

from impress_a import paths  # noqa: E402
from impress_a.cli import DISTRIBUTION_PREFIX, load_spec  # noqa: E402

#: One spec, four path-ish parameters of the four kinds that exist, and one that is not a path
#: at all. Written as a fixture file rather than passed to `_resolve_path_params` directly,
#: because the question is what a campaign author gets, and `load_spec` is what they call.
#:
#: **The prefixed value is UNQUOTED on purpose.** A colon inside a plain scalar is legal YAML
#: when the next character is not a space, so `impress_a:campaigns/...` parses as a string --
#: and if it ever stopped doing so, every campaign using the prefix would fail to load. That
#: is worth a test, and this fixture is it.
SPEC = """\
campaign_id: distribution-paths
goal: {description: resolve four kinds of path}
objectives: [{name: a, direction: minimize}]
params:
  a_tool:
    from_distribution_dir: impress_a:campaigns/data/alr/md
    beside_the_spec_path: data/alr/ALR.params
    already_absolute_path: /etc/hosts
    placeholder_dir: ''
    plain_label: data/alr
"""


@pytest.fixture
def resolved(tmp_path: Path) -> dict[str, str]:
    (tmp_path / "c.yaml").write_text(textwrap.dedent(SPEC))
    return load_spec(tmp_path / "c.yaml").params["a_tool"]


def test_a_distribution_prefixed_value_resolves_against_this_package(resolved):
    """Derived from the imported package, so it is right in a worktree, a sibling checkout
    or an editable install -- the three layouts this project actually has."""
    assert resolved["from_distribution_dir"] == str(
        paths.distribution_root() / "campaigns" / "data" / "alr" / "md")


def test_the_prefix_is_tested_before_absoluteness_and_is_never_joined_to_the_spec(tmp_path,
                                                                                  resolved):
    """The mistake this guards is specific: `impress_a:campaigns/...` is NOT absolute on
    POSIX, so a check that asked `Path(v).is_absolute()` first would join it to the spec's own
    directory and produce `<specdir>/impress_a:campaigns/...` -- a path that does not exist,
    spelled as though someone meant it."""
    assert DISTRIBUTION_PREFIX not in resolved["from_distribution_dir"]
    assert not resolved["from_distribution_dir"].startswith(str(tmp_path))


def test_a_plain_relative_value_still_resolves_beside_the_spec(tmp_path, resolved):
    """Backlog 41 and 165, unchanged. Every campaign in `campaigns/` relies on this."""
    assert resolved["beside_the_spec_path"] == str(tmp_path / "data" / "alr" / "ALR.params")


def test_an_absolute_value_still_passes_through_untouched(resolved):
    assert resolved["already_absolute_path"] == "/etc/hosts"


def test_an_empty_placeholder_is_still_left_alone(resolved):
    """`design_dir: ''` is overwritten per launch from `LaunchRequest.context`; resolving it
    would turn a placeholder the tool refuses by name into a real directory."""
    assert resolved["placeholder_dir"] == ""


def test_a_value_under_a_name_that_is_not_path_ish_is_untouched(resolved):
    """`PATH_PARAM_SUFFIXES` is what makes a value a path, not the look of the string."""
    assert resolved["plain_label"] == "data/alr"


def test_the_prefix_with_nothing_after_it_is_refused_rather_than_resolved(tmp_path):
    """Naming the distribution and then nothing would silently hand a tool the checkout root.

    A tool that then joined its own filename to it would read a file from the top of this
    repository, which is a worse failure than a refusal because it can succeed.
    """
    # Quoted, because a bare `impress_a:` at the end of a line is a YAML mapping key and
    # the file would not parse -- which is itself a refusal, just a less useful one.
    (tmp_path / "c.yaml").write_text(textwrap.dedent(SPEC).replace(
        "impress_a:campaigns/data/alr/md", "'impress_a:'"))
    with pytest.raises(ValueError, match="names this distribution and then nothing"):
        load_spec(tmp_path / "c.yaml")


def test_campaigns_root_refuses_by_name_when_a_wheel_install_has_no_campaigns_dir(monkeypatch,
                                                                                  tmp_path):
    """`campaigns/` sits beside `src/` and no packaging rule carries it, so an installed
    wheel does not have it. Returning the path anyway would move the failure to whichever
    tool opened the file, with a message naming a file instead of the install."""
    monkeypatch.setattr(paths, "distribution_root", lambda: tmp_path)
    with pytest.raises(paths.DistributionFileMissing, match="source checkout only"):
        paths.campaigns_root()


def test_campaigns_root_finds_the_real_directory_in_this_checkout():
    """The other half: the refusal above would also pass if the function always refused."""
    assert (paths.campaigns_root() / "data" / "alr" / "md").is_dir()


def test_this_packages_own_campaigns_do_not_need_the_prefix():
    """They live beside the data, so the relative spelling is still correct for them -- and
    a sweep that rewrote them would be churn with a behaviour risk and no gain."""
    bad = [p.name for p in sorted(paths.campaigns_root().glob("*.yaml"))
           if DISTRIBUTION_PREFIX in p.read_text()]
    assert bad == [], f"these were rewritten and did not need to be: {bad}"
