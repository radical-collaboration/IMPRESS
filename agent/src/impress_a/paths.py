"""Where this distribution's own non-importable files are, asked of the package itself.

**Why a module and not a constant in the one place that needs it.** `campaigns/`,
`toolkits/` and `models.yaml` sit *beside* `src/`, so nothing imports them and no
`importlib.resources` lookup finds them: the only way to reach them is to count directories
up from a module's `__file__`. `tools/registry.py:52` has done exactly that since it was
written, and `cli/__init__.py` does it three more times for `models.yaml` and for `git`'s
working directory. **That is four copies of one fact, and C3a needed a fifth** -- an
out-of-tree campaign that has to name `campaigns/data/alr/` without committing where this
checkout lives. So the fact is written down once here, where a test can pin it.

**This module imports nothing from `impress_a`**, and its row in `tests/test_layering.py` is
empty for the same reason `md`'s is: a question about the filesystem should not be able to
drag a layer in behind it.

**A wheel install has none of these directories** -- they are outside `src/` and no
`package-data` rule carries them -- which is why `campaigns_root` and `toolkits_root` refuse
by name rather than returning a path that does not exist. `Registry.candidate_paths` makes
the opposite choice deliberately, and says so: *"the last entry is relative to this file, so
it exists only in a source checkout"*, and an empty registry's diagnosis is the difference
between a root that is missing and a root that is empty. Both are right for their callers: a
registry is allowed to find nothing, and a campaign that names a file is not.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["DistributionFileMissing", "campaigns_root", "distribution_root"]


class DistributionFileMissing(FileNotFoundError):
    """A directory that only a source checkout carries was asked for and is not here."""


def distribution_root() -> Path:
    """The `agent/` directory: the parent of `src/`, which holds `campaigns/` and `toolkits/`.

    `parents[2]` from `src/impress_a/paths.py` -- the same count `tools/registry.py` uses from
    `src/impress_a/tools/registry.py` with `parents[3]`, one deeper. Resolved, so a symlinked
    checkout (which `.claude/worktrees/` makes) answers with the real directory.
    """
    return Path(__file__).resolve().parents[2]


def _required(name: str, why: str) -> Path:
    d = distribution_root() / name
    if not d.is_dir():
        raise DistributionFileMissing(
            f"{d} is not here: {why}. This directory sits beside `src/` and is carried by a "
            f"source checkout only, so an installed wheel of impress-a does not have it.")
    return d


def campaigns_root() -> Path:
    """`agent/campaigns/` -- the campaign specs this package ships, and `data/` beside them.

    **The caller this is exported for is out of tree.** `campaigns/data/alr/` is the ALR
    ligand's parameterisation, scaffolds and real antechamber output; it is the fixture data
    of `impress_a.md`'s own tests (55 of them, job `25596528`), which is why it stayed here
    when the ASD application's campaigns left. Those campaigns still need it, and the
    supported way to say so is `impress_a:campaigns/data/alr/...` in a spec -- resolved
    through this function by `cli.load_spec`, never by a path committed to a YAML file.
    """
    return _required("campaigns", "the campaign specs and their data")

