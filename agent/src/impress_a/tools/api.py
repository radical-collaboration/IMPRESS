"""The surface an out-of-tree toolkit may rely on.

**Why this module exists.** Until 2026-12-22 the ASD adapters lived in this package and
imported what they needed through the wall: `._subprocess`, `.agent`, `._pdbtools`,
`.rfd3_agents`, one of them a name beginning with an underscore. That worked because they were
inside. They are not any more -- they are `asteer.app.tools` in the application that owns them
-- and the imports that carried them do not exist from outside.

The package already documents two hooks for adding a toolkit without forking it:
`$IMPRESS_A_TOOLKITS` (`registry.py:50`) and `$IMPRESS_A_GATE_MODULES` (`gates.py:28`). **They
let a site DECLARE a tool, and said nothing about what its adapter may then CALL** -- so the
supported way to add a toolkit ended at the spec file, and every real adapter had to reach for
a private name. This module is the other half: the names an adapter outside this package may
import, which will not be renamed without a deprecation.

**It adds no behaviour.** Every name here is re-exported from where it already lived, so
in-tree callers are unchanged and there is one implementation of each. `sidecar_metrics` is the
single rename, from `rfd3_agents._sidecar_metrics` -- the underscore said "ours", and it is now
part of what an anchored-design adapter is expected to read.

**What is deliberately NOT here.** `mock_smb_agents._clamp` -- three lines of
`max(lo, min(hi, x))`, which the mock adapter that wanted it now defines for itself rather than
making this package responsible for a clamp. And nothing from `md` or `abfe` beyond the two
constants below: those two layers are called **as commands**, `python -m impress_a.md` and
`-m impress_a.abfe`, and that boundary is the one the ASD application already crosses well.
"""

from __future__ import annotations

#: The adapter base and the request it is handed. Everything else here exists to serve a
#: `TaskAgent.run`.
from .agent import TaskAgent, TaskRequest

#: Where a task's inputs are and where its work goes, and how to start a child process. An
#: adapter that shells out should use `run_cmd` rather than `subprocess`: it is what gives the
#: command a working directory, an environment and a bound.
from ._subprocess import input_path, run_cmd, workdir_for

#: Structure reading an adapter needs before it can score anything.
from ._pdbtools import cif_gz_to_pdb, secondary_structure_fraction

#: Invoking rfd3, and reading the numbers it wrote beside a design.
from .rfd3_agents import rfd3_invoke
from .rfd3_agents import _sidecar_metrics as sidecar_metrics

#: Naming a design in an rfd3 output directory, and reading its backbone quality. **These
#: three came back into this package on 2026-12-22**: they were inline in `rfd3_invoke`, were
#: deduplicated into the ASD adapter when it became their first caller, and returned when that
#: adapter moved out of tree. `rfd3_invoke` calls them itself, so an adapter that does not get
#: them from here would be running a second copy of the rule.
from .rfd3_agents import NoCandidateModels, backbone_metrics, candidate_models

#: Where this distribution's own non-importable files are. An out-of-tree toolkit whose
#: campaign reads `campaigns/data/alr/` -- the ALR parameterisation that stayed here because
#: it is `impress_a.md`'s test data -- needs to find this checkout without committing where
#: it is. A campaign SPEC says so declaratively, with `impress_a:campaigns/data/alr/md`, which
#: `cli.load_spec` resolves; this is the same answer for an adapter or a probe that has no
#: spec to put it in. It raises `DistributionFileMissing` rather than returning a path that is
#: not there, because the caller is about to open a file.
from ..paths import DistributionFileMissing, campaigns_root

#: Two constants an out-of-tree label adapter must agree with, because it reads files these
#: layers write. Importing them is how it stays in step instead of copying the values.
from ..md.ensemble import DEFAULT_REPLICATES
from ..abfe.__main__ import LABEL_FILENAME

__all__ = [
    "DEFAULT_REPLICATES",
    "DistributionFileMissing",
    "LABEL_FILENAME",
    "NoCandidateModels",
    "TaskAgent",
    "TaskRequest",
    "backbone_metrics",
    "campaigns_root",
    "candidate_models",
    "cif_gz_to_pdb",
    "input_path",
    "rfd3_invoke",
    "run_cmd",
    "secondary_structure_fraction",
    "sidecar_metrics",
    "workdir_for",
]
