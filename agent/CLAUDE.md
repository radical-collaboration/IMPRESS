# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

This project lives in the IMPRESS repository under `agent/`. Paths below are relative to `agent/`,
except documentation paths, which are repo-root-relative — saying so beats letting you infer it from
a mixture.

**What is shared with IMPRESS, and therefore top-level.** CI (one `.github/workflows/ci.yml`), lint
(`tox -e lint`, which checks both packages; each keeps its own `[tool.ruff]` table), tests (one
`tox.ini`), and documentation (one mkdocs site; this project's pages are `docs/impress-a/`).
Changing those is expected rather than forbidden. An earlier version of this file said "nothing here
may change IMPRESS's own `src/`, `tests/`, `examples/`, `docs/` or root packaging" — which is why
this project went unlinted and why the tree the same file called "shipping reference" was published
by nothing.

**What that rule was really protecting, and what still holds:**

- **The dependency firewall.** IMPRESS is `>=3.9` with radical.pilot; this project is `>=3.11` with
  langgraph, rhapsody and biopython. The two share middleware - asyncflow and rhapsody - and
  nothing else: this project does not depend on `impress` any more (its Stages are asyncflow
  blocks; `test_layering.test_nothing_imports_impress`), and the root must never depend on this
  one. Do not merge the two `dependencies` lists, do not put langgraph/rhapsody/biopython in
  front of a root test, and do not add an agent install to the 3.9 leg.
- **`examples/` is IMPRESS's**, not this project's.
- **`agent/.gitignore` stays**, and its trailing `!*.pdb` / `!*.fa` with it — they undo the root
  ignore and three tracked fixtures depend on them. Move files those lines cover out from under
  `agent/` and they go silently untracked.
- **The two pytest configurations stay separate.** `toolkits/*/tools/*/tests/` holds gate fixtures
  rather than collectible tests, so a merged `testpaths` would start trying to collect them.
- **A laptop cannot price anything, and Delta's configuration is the reference.** Taken by the
  user 2026-11-30 (`asteer` `plans/2026-11-30-hpc-only-determination.md`). Delta's configuration
  — **its `OMP`/`MKL`/`OPENBLAS_NUM_THREADS=1` exports included** — is representative of the
  eventual HPC execution and is to be treated that way, not edited around. A development laptop
  has **no useful compute parity** with Delta's CPU cores, so a figure measured on one is not weak
  evidence about Delta; it is evidence about a different machine. **This repo holds the
  declarations that rule is about**: every `cost_model` and `resources` block under `toolkits/`,
  and the `budget`/`spending_limit` of every spec under `campaigns/`. Before changing one, check
  the tracker: eleven rows are marked `HPC ONLY`
  (`asteer` `plans/BACKLOG.md#hpc-only`), scoped to the part of each that cannot be *decided*
  here. Writing a refusal, a validator or a test against such a figure is still laptop work —
  choosing the figure is not.

**Read `README.md` first** for what IMPRESS-A is and how it fits together. This file covers what you need
to *work on* it: commands, invariants that must not be broken, and behaviours that are easy to get wrong.

## Commands

```bash
./scripts/dev_setup.sh           # once: creates .venv and installs BOTH projects editable
source .venv/bin/activate        # do NOT use system Python - see "Environment" below
# ...BUT this .venv is Python 3.10 and `impress_a.core.artifacts` imports `datetime.UTC`, so the
# suite fails AT COLLECTION under it. Use the sibling `asteer` project's 3.13 venv. What the
# suite COSTS and what it leaves FAILING are properties of the shell you run it in, not of the
# suite: read "Three suite floors" below before trusting any single number. The figure this file
# used to carry here -- "927 collected, exit 0, ~13 min", 2026-11-24 -- is stale in both halves.

ruff check src tests                                 # reports; never rewrites. Ceiling: ZERO

# From the REPOSITORY ROOT, shared with IMPRESS (see "What is shared" above):
#   tox -e lint     ruff over BOTH packages, each under its own table; must leave the tree clean
#   tox -e docs     build the site and fail on a broken link or a missing nav target
pytest tests -q                                      # the whole local tier, no allocation
pytest tests -q -m "not slow"                        # ...without group K's five real-MD tests
pytest tests -q -m slow                              # ...ONLY those five. 10 m 38 s on a laptop
#   with AmberTools; skipped for free without $AMBERHOME. They are deliberately NOT deselected
#   by default (backlog 107): they are the only end-to-end check of the MD pipeline, and they
#   are 10 of the suite's 73 minutes, so the mark is not what makes it slow.
pytest tests/test_validation.py -q                   # one file
pytest tests -q -k interlock                         # by name
pytest tests/test_campaign.py::test_lying_tool_is_caught_by_qc -q

impress-a tools                                      # list registered tools
impress-a preflight campaigns/<spec>.yaml            # real-toolkit env check, BEFORE sbatch
impress-a offer campaigns/mock-small-molecule-binding.yaml   # what one invocation would COST
#   and which goals it could address, computed from the toolkit without running anything. A
#   different question from `preflight`: that asks whether this machine can run the binaries,
#   this asks what a caller is buying. `--json` sizes an enclosing manager's own spec and
#   `--validation <validate_tasks.json>` is the only route by which a MEASURED figure enters
#   an offer: docs/impress-a/reference/aucam.md has both, and why declared figures sit above
#   measurement on purpose
impress-a validate-tasks campaigns/<spec>.yaml       # run each Task once and check it, ON
#   hardware. Exits non-zero if any Task fails an INTEGRITY row; an acceptance row that falls
#   short does not fail it (a weak design is not a broken Task). This is what justifies
#   `impress-a trust --assert`, whose --reason cites the job id.
impress-a trust --assert campaigns/<spec>.yaml --replicas 1 --replicas 4 --reason "..."
#   Grants trust before a run, so no allocation is spent re-earning it on a proven Toolkit.
#   Asserts EVERY shape the Planner can compose, not just the declared chain: a Planner may
#   be handed a subset for one call, and that is a different graph with a different
#   signature. The 2026-11-28 smoke found one - arms B and C dropped `rfd3_design` for a
#   cycle and ran `11724f84f2ae9ad3` untrusted, with 6% of margin under the scrutiny cap
#   (backlog 95). A sub-chain's recorded reason says so: `validate-tasks` runs the whole
#   chain, not its subsets.
impress-a compare <run-dir>...                       # the four-arm comparison, scored
#   Takes either the job directory or the campaign directory inside it, because
#   `delta_gpu_run.sh` splits a run across the two - manifest and sacct above, provenance
#   below (backlog 99). Exits non-zero when the comparison must not be published.
#   On Delta: sbatch --partition=gpuA40x4-interactive --time=00:40:00 \
#                    scripts/delta_validate_tasks.sh campaigns/<spec>.yaml
impress-a mock-lab                                   # the mock chain across a knob grid, with
#   figures. ~30s, no allocation. --stage sweep|collect|figures to run one; --only arms.
#   Figures need `pip install -e ".[figures]"`. See docs/impress-a/reference/mock-lab.md
impress-a run campaigns/mock-stabilize.yaml --model D
#   --model  A | B | C | D | null | replay     --no-guard  disables the correction wrapper
#   --control roles          the Specifier/Planner halves rather than the legacy `decide`
#   --specifier X --planner Y    one half from each model (implies --control roles)
#   --model-profile NAME     a models.yaml profile naming a live endpoint (--model B).
#                            Omitted, B runs the deterministic rehearsal and says so.
#   --model C is refused here: it needs `impress-a serve` + `impress-a control` (backlog C6)
```

Without the editable install, prefix with `PYTHONPATH=src` and use `python -m impress_a`.

### Three suite floors, and the shell is what selects between them

**A count with no shell beside it is not a floor.** Group K is gated on `$AMBERHOME/bin/tleap`,
and `AMBERHOME` is set by `delta_env_setup.sh` on Delta **and by the developer's own profile on a
laptop** — so there are three conditions, not the two the Delta note used to imply, and the
laptop is *not* the no-AmberTools one. Every figure below is measured, with the commit and the
date:

| shell | AmberTools | result | when |
|---|---|---|---|
| laptop, `asteer`'s `.venv` (3.13.9) | **22.0** (`$AMBERHOME` from the user's profile) | `-m "not slow"`: ~~3 failed, 981 passed, 13 skipped, 2 m 24 s~~ → **3 failed, 1005 passed, 13 skipped**, **2 m 43 s** · plain `pytest tests -q`: **3 failed, 986 passed**, 12 m 54 s · `-m slow`: **5 passed**, 10 m 38 s | 981 at `a1f3659`, 2026-12-01 (backlog 113); **1005 at `c38ef3b`, 2026-12-02** — backlog 123 added 24 tests and 981 + 24 = 1005 · **was 9 failed and 1 h 02 m 21 s until one `await`**: six failures and **3597.34 s** of that hour were a submission crashing before the engine existed, and the hour itself was one campaign's 3600 s `Idle` sleep waited out in full |
| Delta login node | none; group K **skips** | **955 passed, 5 failed, 16 skipped**, ~2 m 35 s | 2026-11-29, `86c7301` |
| Delta compute node, `delta_env_setup.sh` **sourced** | **26** | ~~955 passed, 11 failed, 10 skipped, 10 m 48 s~~ → `-m "not slow"`: **4 failed, 1024 passed, 10 skipped, 5 deselected**, **127.87 s** · `-m slow`: **1 failed, 4 passed**, 11 m 53 s | ~~job `24782240`~~ → **job `24988747`, 2026-12-04, at `45dc92c` — the commit this checkout is on**. The same four names and 1022 passed in jobs `24876750` (1 m 57 s) and `24878260` (2 m 03 s), both 2026-12-02 at `c38ef3b`; the 1024 is those plus two tests added since |

**Run it on a compute node, not a login node.** At load 47–62 the same suite reached 46% in over
40 minutes. `sbatch -A <project>-delta-gpu --partition=gpuA40x4-interactive --time=01:00:00`, and
put `--output` on `/work/nvme`: a job's `/tmp` is node-local and its log dies with the allocation.

**Treat the failing NAMES as the floor, never the totals** — the names differ by shell, which is
the whole point of the table. **On a sourced compute node the list is exactly four**, read off `24988747`'s own summary
(`asd-runs/e6_run_24988747.log:364-367`) and unchanged across the three jobs above:
`test_full_chain` and `test_three_campaigns` assert no-GPU-no-Dragon and a `dragon` module is
resident from an earlier test in the same session;
`test_real_toolkits::test_every_real_adapter_recovers_its_inputs_by_port`; and
`test_tier1_loop::test_the_real_agent_renders_before_it_refuses_so_the_message_is_useful`.

**That fourth one is attributed, by running it both ways rather than by reasoning about it**
(2026-12-05, `dt-login01`, this HEAD): with `FOUNDRY_SIF_PATH` set it **fails in 2.42 s**, with
`env -u FOUNDRY_SIF_PATH` it **passes in 0.84 s**. The agent still raises `SteeringRefused` — what
moves is *which* refusal, and the Tier-1-unimplemented message it gives when the SIF is present
does not contain the string the test asserts. **The variable comes from the account's `~/.bashrc`,
not from `delta_env_setup.sh`, which never mentions it** — so this is `asteer` backlog 153's class, an inherited
profile value deciding a result, and it fails for the shell rather than for the code.

Only with the Delta environment sourced: five read the ambient
`OMP_NUM_THREADS`/`MKL_NUM_THREADS`/`OPENBLAS_NUM_THREADS` that `delta_env_setup.sh:170-172` pins
to 1 — **non-hermetic, not regressions**, and the suite therefore failed for following this file's
own first instruction. **`tests/conftest.py` clears those keys** (backlog 105), so the
**four in `test_placement`** are fixed: that file is **15 passed from a clean shell and 15 with
the three exported**, the same 15. The fifth, in `test_remote_session`, **is not attributable on a
laptop**, where that file fails the same 3 tests either way (backlog 113) — so ~~a sourced Delta
run should now read **7 failed, not 11**, or 6 if the fifth was a cap. That is the prediction which
confirms it.~~ **THE PREDICTION RAN 2026-12-02 AND IT READS 4** (job `24876750`, repeated in
`24878260` and `24988747`), which is better than the 7 it predicted, and
`test_remote_session`'s fifth cap-suspect **does not fail at all** — so it was **not** a thread
cap, and that half of backlog 105 is answered. And
`test_md_params::test_parameterising_alr_reproduces_the_committed_artifact`, which is a real
AmberTools-26 difference (backlog 106) and **passes under AT22 on the laptop**, which is how that
was established.

**The laptop had six failures of its own and they are gone, from one `await`** (backlog
113). `test_http_adapter` ×2, `test_remote_session` ×3 and
`test_campaign::test_control_plane_drives_runs_by_id` all came from `CampaignExecutor.submit` not
awaiting `_started` — the readiness event backlog **89** added for exactly this and wired into
`submit_stage` alone, so an `ExperimentIntent` over the control plane still met
`dispatcher is None`. **89's note that the concurrent backend starts too fast to reach that
window is false on a loaded machine**: these three hit it every run at `workers: 3`.

**What is still open on the laptop** is the stall:
`test_campaign.py::test_a_truncated_chain_does_not_count_toward_stagnation` once sat 51 minutes on
50 s of CPU in `ep_poll` with 16 of 18 threads in `futex_do_wait`, while passing in another run of
the same commit. It has **not** recurred in the four runs since the fix, and four clean runs do
not retire a non-deterministic symptom. **The process catches `SIGTERM` and ignores it**, so
`timeout` reports 124 while the run carries on: use `timeout -s KILL`, and read the dot count
rather than the exit code.

### Environment

Use the project `.venv`, built by **`./scripts/dev_setup.sh`**: one editable install of this
project and the extras its tests guard with. It used to install the root `impress` package first,
because this project depended on that unreleased name and pip would otherwise resolve it against
PyPI. The dependency is gone, and `tests/test_toolchain.py::test_impress_is_not_a_dependency`
keeps that exposure from coming back.

Do not run the tier against the system Python. The reason recorded here was that it carried
`radical.asyncflow` **0.3.1**; measured 2026-11-06 it carries **0.5.1** in `~/.local`, so that
specific claim is stale — but a user-site install that drifts under you is the hazard, not any
particular version, and `rhapsody` there has pointed at a different checkout.

**Verified middleware: `radical.asyncflow` 0.7.0 / `rhapsody-py` 0.7.0**, 510 passed / 1 skipped
(2026-11-11, Python 3.12.12, both installed editable from sibling checkouts). The line this
replaces claimed 0.6.0 while `$WORK_DIR/ve/impress_a` still carried 0.5.1/0.5.0 - so name the
venv a claim was measured in. `docs/impress-a/reference/middleware-integration.md` was written against
0.5.1/0.5.0 and its API notes still hold; check the installed version before trusting any of them.

On Delta, `.venv` is a **symlink** to `$WORK_DIR/ve/impress_a`, and `$WORK_DIR` must be on NVMe
(`/work/nvme/<project>/$USER`). The venv holds PyRosetta and torch, and reading them is the single
largest cost this project pays: measured on HDD-backed `/work/hdd`, `import pyrosetta` alone takes
**471s** (a 598 MB `rosetta.so`, demand-paged) and `import torch` ~280s. That is not a tuning
detail — it is why `packmin` could not start inside its 300s budget in job 22675512. `WORK_DIR`
replaces the older `$SCRATCH`, which was both HDD-backed and ambiguous about whether it already
included `$USER`. `impress-a preflight` flags a venv still on HDD.

## Repository layout

| Path | Role |
|---|---|
| `src/impress_a/` | The package. `runtime/` owns the executor, session and run service; `manager.py` is a facade over them |
| `toolkits/` | Declarative tool specs + skill docs, discovered at runtime — not package data |
| `campaigns/`, `sites/` | Campaign specs and per-machine configuration |
| `../docs/impress-a/` | **Shipping reference, and actually shipped.** `reference/`, `decisions/`, `limitations.md`, `roadmap/` — published in the site's `IMPRESS-A` nav section |
| `src/impress_a/analysis/` | Scoring and figures that run *beside* a campaign, never inside one. May not import `policy` or `control` |
| `plans/` | **Working plans.** `backlog.md` is the live outstanding list; `done/` records completed work *for the rulings it contains*, not the task lists |
| `planning/` | **Process history, not reference.** The design record; superseded in places. Where it disagrees with `docs/` or the code, the code is right |

## Invariants — do not break these

Each exists because of a specific failure mode. Details in `docs/impress-a/reference/architecture.md`.

| Invariant | Enforced in | Why |
|---|---|---|
| **`policy` must not import `tools`, `exec` or `runtime`** | review | Policies emit abstract `ExperimentIntent`. If a policy can reach a tool adapter, control models stop being swappable |
| **`compose` must not import `exec`** | review | Keeps the whole validation path testable with no backend — the entire laptop test tier |
| A QC `FAIL` node is **never** eligible for the Pareto front | `core/qc.py`, `core/pareto.py` | These tools fail *silently*; exit code is never sufficient evidence |
| **P6 tools are inlined, never scheduled** - and until inlining exists, refused at load | `compose/validate.py` gate 4; `tools/spec.py` | Scheduling overhead would exceed the work. A scheduled P6 node is a composer bug. The composer drops P6 tools and nothing runs them in their place, so a P6 declaration is a load-time error rather than a stage that silently vanishes |
| `replicas: N` means **N independent lineages**, one `DesignNode` each | `compose/composer.py`, `runtime/executor._absorb` | Fanning out then funnelling back collapses N candidates into one |
| Pattern signatures ignore **parameter values** — shape only | `compose/graph.py` | Otherwise every parameter tweak resets a pattern's accumulated trust |
| A measurement **supersedes but never deletes** a prediction | `core/tree.ingest_measurement` | The predicted-vs-measured gap is the surrogate-calibration signal |
| The Pareto front is **not monotonic** once measurements arrive | `core/pareto.py` | A node promoted on an optimistic prediction can be demoted by its own assay |
| Rejection triggers **bounded retry per experiment**, not a discarded cycle | `runtime/roles.py::_deploy` *and* an independent cap in `runtime/executor.py` | `Planner.replan` is handed the gate and the reason and gets another attempt. The executor caps admissions separately, because a `conduct` reasoner is under no obligation to honour `max_attempts` |
| A reasoner is a **Specifier/Planner pair or a `conduct` implementation**, never a third thing | `manager.py::_reasoner` raises `TypeError` otherwise | `decide(obs) -> Decision` answered what the campaign is for and which tool runs next in one call, so no transcript could say which half earned a model its cost. Deleted in phase 11, with `CampaignSpec.control` - there is one vocabulary now. `tests/test_layering.py::test_no_module_defines_decide` is the mechanical proof |
| A tool adapter overrides **`run()` only**, and every command it starts goes through **`run_cmd`** | `tools/agent.py`, `tools/_subprocess.py` | The inherited `parameterize` and `post_process` are what make parameter checks and QC unskippable; `run_cmd` is what places a command on the engine and records its argv. A command started any other way runs on the campaign host, unplaced and unrecorded |
| Each real adapter builds its argv in **one pure function**, and every declared parameter reaches it | `tests/test_real_toolkits.py` | It is the only place a reader can learn what the system executes. A declared parameter no command receives is a knob a planner can turn forever with no effect (`ligandmpnn_design.num_seqs`, exempted by name) |
| A tool's `outputs` are **typed `ArtifactRef`s**, never bare strings | `tools/agent.py::_as_artifacts` | The type comes from the spec's declared port, so a handle cannot disagree with what the composer type-checked. Return a `Path` for a file |
| An **untrusted** pattern has at most one instance in flight | `runtime/executor.py::_admit_once` | Promotion counts *consecutive* clean runs; concurrent instances are one draw sampled N times |
| The **executor is the only writer** of campaign state, and decides termination | `runtime/executor.py` | Every mutating block is `await`-free, so an observation is never taken mid-absorb. Adding an `await` inside `observe`/`_absorb` reintroduces torn reads |
| QC gates are deterministic **even for LLM-driven task agents** | `tools/agent.py` | An LLM may author a protocol; it does not judge whether the result passed its clash check |
| Only **integrity** gate failures count against a pattern's trust; **acceptance** failures still FAIL the node | `runtime/executor._record_evidence`, `tools/spec.py` | Counting quality thresholds made promotion a function of target difficulty - job 22702568 ran 30/30 tasks clean and promoted nothing (decision 0013) |
| An adapter **omits** a metric it could not read - never reports 0.0 | `metrics_reported` gate + `ToolSpec` validation | A fabricated zero turns "the tool broke" into "the design is weak", which acceptance gates no longer count against trust |

## Middleware gotchas

Full notes in `docs/impress-a/reference/middleware-integration.md`. The ones that cost the most time:

- **Rhapsody backends are awaitable and must be awaited.** `__await__` triggers state registration.
  Constructing synchronously appears to work, then fails later with
  `Backend 'x' not registered. Available backends: []`.
- **The `WorkflowEngine` and a backend's async init must be built on the loop that will use them.**
  `WorkflowEngine.__init__` captures the running loop and puts its `run-component` dispatch task on
  it. Build one on a throwaway loop (e.g. `asyncio.run(...)` on a helper thread) and you get an
  engine that looks fine and dispatches nothing — every submitted task hangs, silently. Only
  `exec/backend._construct_backend_sync` may be offloaded to a thread. Cost of learning this: two
  full Delta allocations (jobs 22328172, 22328262).
- **Dragon empties the root logger.** `Pool()`/`ProcessGroup()` call `setup_BE_logging`, which calls
  `_clear_root_log_handlers()` — so a run configured with `logging.basicConfig` alone goes mute the
  moment the Dragon backend comes up. Keep handlers on your own logger with `propagate = False`
  (`scripts/delta_run_campaign.py`).
- **`ConcurrentExecutionBackend` is in rhapsody, not asyncflow.** asyncflow exports only
  `NoopExecutionBackend` and `LocalExecutionBackend`. Real backends resolve *by name* via
  `rhapsody.backends.get_backend()`; keep rhapsody unnamed outside `exec/backend.py`.
- **asyncflow task names come from `fn.__name__`** — the decorators take no `name=` kwarg. Setting
  `__name__` before decorating is what lets one generic factory serve every DAG node.
- **Two asyncflow idioms, not interchangeable.** Unawaited futures as call arguments express DAG *edges*;
  `asyncio.gather` awaits *independent* work.
- **Resource shapes are not portable** across backends; `exec/resources.py` owns the translation
  (`Placement.describe`), and holds the package's only - lazy - `dragon` import.
- **A node is two kinds of engine work.** The adapter (pre-process through QC) is a function task on
  the `local` route - a thread in this process, under its own `asyncio.run`. Each command it starts
  through `run_cmd` is an executable task on `compute`, placed per backend (`exec/launch.py`). An
  adapter that shelled out any other way would run its binary on the campaign host, unplaced.
- **A cancel does not kill a running command on the concurrent backend** (rhapsody 0.7.0). There,
  and ONLY there, each command carries its own `timeout --kill-after` for that reason. **Never add
  that wrapper under Dragon**: `timeout` leads its own process group, Dragon's local services reaps
  only its own, so the wrapper becomes an unreaped zombie and the task never completes — it hung job
  23814643 at stage 1. Dragon is given `walltime_s + KILL_GRACE_S` as the task's own `timeout`
  instead. See `docs/impress-a/limitations.md`.
- **No retry primitive, no durable job state** in asyncflow. Both are ours (`exec/ledger.py`).
- asyncflow writes `asyncflow.session.*` into the CWD on every engine run *unless given a `work_dir`*.
  `make_engine`/`make_engine_bounded` take one, and the executor passes the campaign root, so sessions
  land beside provenance. Any new direct engine construction (tests included) must pass it too, or the
  checkout fills up again - 516 empty ones had to be deleted.

## Adding a tool

`toolkits/<toolkit>/tools/<id>/spec.yaml` + a `TaskAgent` subclass (`entry:` points at it) with its
command in one pure builder function + a mention in that toolkit's `SKILL.md`. Full guide:
`docs/impress-a/reference/authoring-tools.md`; how a spec becomes a running command, and what each
shipped tool runs: `docs/impress-a/reference/invocation.md`.

**Never edit the composer, validator or manager to add a tool.** If you need to, the layering is wrong.

Loading is **validating**: a default outside its own range, an unknown QC gate id, a `P1` tool declaring
no GPU, or a `SKILL.md` missing a required section is a load-time error — and a toolkit that fails
anywhere registers **nothing**, never a partial set. `qc_gates` are mandatory for non-P6 tools, and gate
implementations are shared by id from `tools/gates.py` rather than reimplemented.

## Testing

`tests/test_core.py` (pure logic) · `test_validation.py` (the five gates + interlock) ·
`test_campaign.py` (full campaigns on `ConcurrentExecutionBackend` with mock tools) ·
`test_stage_block.py` (each Stage as one asyncflow block: attribution, cancel cascade, parity with
the `Dispatcher` it replaced, against `tests/data/dispatcher_parity_campaign.json`) ·
`test_placement.py` (each tool command as an engine task, and its placement per backend) ·
`test_engine_routes.py` (the engine's `compute` and `local` routes) ·
`test_telemetry.py` (the engine's own telemetry, on: a span per Stage block; needs the
`[telemetry]` extra) ·
`test_real_toolkits.py` (the real specs, without executing any real binary) ·
`test_backend_bound.py` (backend-construction timeout/heartbeat, against a fake backend
that blocks its own thread's event loop the way Dragon's `Batch()` does) ·
`test_http_adapter.py` (a campaign driven end to end over a loopback socket) ·
`test_layering.py` (the import contract, walked with `ast` rather than trusted to review) ·
`test_gate_fixtures.py` (each real tool's gates against its known-bad fixtures, and the
registry against the tool directories on disk) ·
`test_aucam.py` (a real campaign as one AuCaM workflow, driven through AuCaM's own reporter;
skipped without the `aucam` extra, which CI installs - see
../docs/impress-a/reference/aucam.md) ·
`test_toolchain.py` (that `impress` is not a dependency, that the local `[tool.ruff]` table
exists with `fix = false`, and that the `aucam` extra pins a commit rather than a branch).

**Counts are not restated in prose.** `test_gate_fixtures.py` derives the tool count from the
toolkit directories rather than asserting 11, and there is no asserted test count.

**The lint ceiling is ZERO**, and that is the one number worth stating. It used to be quoted as
41 and did not reproduce, because no `[tool.ruff]` table existed here and ruff resolved to the
root project's config: 449 findings against that, 9 against ruff's own defaults. With a local
table at `line-length = 100` the residual was 57; all 57 were fixed and `N818` was declined with
its reason in `pyproject.toml` (as was `UP042`, when the target moved to py311). So a finding now
is a regression, not a budget — which is the only form in which a ceiling is worth anything.

**A magic number in a test is often a bug report.** `stagnation_limit = 10_000` appeared in three
tests before anyone noticed the defect was in the executor, not the test setup. If a test needs an
engine parameter pushed to an absurd value to be meaningful, suspect the engine first.

The bundled `mock_noodle` tool **lies**: it completes successfully, reports a confident `designability`,
and produces a structure with no secondary structure. It exists so the QC layer is tested at campaign
scale. When adding mocks, let some of them return plausible-but-wrong output — silent failure is the
dominant hazard, so the suite has to manufacture some.

## Known open risks

**One campaign has completed.** Job 22692304 ran all six stages — `rfd3_design ->
ligandmpnn_design -> packmin -> fastrelax -> filter_shape -> boltz_predict` — to `6/6 tasks ok`
in 2m53s, admitted on the *first* attempt, every stage passing its gates, and terminated with a
one-node Pareto front. All four campaign objectives carry real values (`total_score` −272.0,
`shape_complementarity` 0.591, `complex_plddt` 0.507, `ligand_iptm` 0.752). Per-tool cost is
measured for all six.

Read that as a floor, not a result: it is one lineage, one cycle, one draw.

**Width 2 has since run, on the one-engine loop.** Job 23815248 ran `replicas: 2` to `12/12 tasks
ok` in 3m45s, lineage 0 pinned to GPU 0 and lineage 1 to GPU 1 by Dragon's `Policy(gpu_affinity=…)`
with GPUs 2-3 idle, one telemetry block span per Stage, Dragon up in 4.5 s and down in 2 s. The two
lineages produced different metrics, so the independence invariant has now been exercised — at 2,
not at the declared width of 4. Both nodes failed acceptance gates only, so the front was empty.

**Width 4 has since run, on four arms at once.** Job array `24732075` (2026-11-28) put four
lineages on four distinct devices, evenly, in every cycle of every arm - the independence
invariant at the declared width, which is what backlog A10 was short of. Both backends were
checked: Dragon is handed `Policy(gpu_affinity=[0..3])` with no `CUDA_VISIBLE_DEVICES` in the
template env, and the concurrent backend is handed the variable.

Still untested: a cancel reaching a command already running under Dragon; Dragon's own task
timeout; a locally hosted reasoner (the `local-dragon` profile names no model yet). And no
measurement has ever superseded a prediction, so the calibration machinery is untested against
reality.

**The trusted path has executed, and held.** Job 22728140 promoted after r0002 and ran three
consecutive trusted cycles with no demotion and no integrity failure (`plans/next-run-sustained-trust.md`).
It also exposed an off-by-one, now fixed: the driver counted a Backtrack as a cycle, so every trust
run asked for 6 cycles and ran 5. Before that, job 22726105 promoted the six-stage pattern after r0002,
exactly as predicted from a replay of 22702568's metrics, and admitted r0003 and r0004 trusted -
no forced dry-run, no cost cap, normal QC verdict. It took decision 0013 to get there: under the
old all-gates rule, 22702568 ran 30/30 tasks clean and promoted nothing. r0004 was then demoted by
packmin's `total_score <= 1000` integrity bound over a +1064.5 pose that relaxed normally, so that
bound is gone: whether a pose exploded is fastrelax's call, by whether it converges. What has
still never happened is a node reaching plain `pass`: all five trusted nodes so far missed an
acceptance threshold, and the one-in-three acceptance rate makes that a matter of more draws.

**Wall time is not stable, and cost models must not be tuned as if it were.** `rfd3_design` took
145.7s in job 22684607 and 45.0s in 22692304 — same campaign, same allocation, same parameters,
3.2× apart. `cost_model` figures feed gate 5 and the untrusted-pattern cap, which *refuse*
graphs, so they sit a few multiples above measurement on purpose. Over 17 rfd3 tasks that swing
is one outlier — 15 are 40–45s — but the conclusion is unchanged: every declared figure is still
≥2.25× the worst task observed, and that headroom is the point (backlog A11).

Four defects reached real hardware before anything caught them, and each was invisible to a dry run:

- **What a tool writes.** The `*.cif.gz` glob selected a diffusion *trajectory* rather than the
  design - same extension, and `denoised` sorts first. Discovery goes through `*_model_*.json` now.
- **Whether a tool can import.** LigandMPNN died in `run.py`'s module-level imports: a missing
  `ml_collections`, then `np.int`, removed in numpy 1.24 and still used by its vendored openfold.
  It runs through `MPNN_SHIM` now, never directly.
- **Where the bytes live.** `import pyrosetta` cost **471s** off HDD-backed Lustre, so `packmin`
  could not finish starting inside its 300s budget. On NVMe it is seconds. This one nearly caused a
  second bug: the fix queued up was to raise three walltimes to 1800/3600/1200, which would have
  hidden the real cost behind timeouts six times too large. See `docs/impress-a/limitations.md`.
- **An estimate that refuses work.** The `cost_model` figures were literature guesses 6-69x over
  measurement. Gate 5 and the untrusted-pattern cap refuse graphs against them, so the inflated
  gpu side summed past the cap and the policy truncated `boltz_predict` off the chain - silently,
  because nothing checks that a graph can still produce the campaign's objectives. It warns now
  (`runtime/executor._objectives_without_a_producer`), and it is a heuristic, not a gate.

The pattern worth carrying forward: **"checked against the binary" is not "executed,"** and a
plausible explanation is not a diagnosis - the trajectory bug was a convincing cause for a
LigandMPNN failure it had nothing to do with. `impress-a preflight` first. See
`plans/first-real-run.md` and backlog A1/A4/A6.

**Dragon backend construction is synchronous and can hang the event loop.** `Batch()` builds with no
`await` points, so a stall there is invisible — no heartbeat, no campaign log, nothing — until
whatever wall-clock limit kills the job (measured: job 22318678 spent its full 2-hour allocation this
way). Bounded now by `CampaignSpec.backend_startup_timeout_s`/`backend_startup_heartbeat_s`
(`exec/backend.make_engine_bounded` runs the *synchronous* construction on a daemon thread so the
bound stays effective, and builds the backend's async init and the engine on the caller's own loop —
see the loop-ownership gotcha above); 0 disables it, the default for every non-Delta campaign. See
`docs/impress-a/limitations.md`.

**Dragon teardown can hang too, and it is the more expensive end.** Measured on the reference
IMPRESS pipeline (job 22491438): `flow.shutdown()` never returned after every pipeline had finished,
and the job sat 60 minutes before being cancelled by hand — ~64 GPU-hours, 37% of its billed total,
spent *after* the science was done. Bounded by `CampaignSpec.backend_shutdown_timeout_s` (0 disables;
300s in both Delta campaigns). On expiry the teardown is abandoned with a warning, never raised:
results are already durable in provenance and the ledger by then, so the cost is leaked backend state
in an exiting process — whereas raising would report a campaign that succeeded as failed. The
reference pipeline declined this fix and relies on an operator watching the log; we do not.

**Cancellation is advisory.** Measured rather than assumed: the concurrent backend's `Future.cancel()`
returns `False` once a callable has started, and asyncflow discards that answer — so queued work is
reclaimed, running work is not, and you cannot learn which happened. A run's terminal state must always
come from collecting it, never from the fact that cancel was called. Backtracking sidesteps this by
*branching the tree*. Reclaiming a GPU from an abandoned run remains unsolved.

**QC for the real toolkits leans on self-reported confidence.** Their quality gates are
`metric_in_range` against a number the tool chose to report about itself, which is precisely what a
confidently-wrong tool passes. Since decision 0013 those are *acceptance* gates, so trust rests on the
*integrity* gates alone: presence checks, `has_secondary_structure`, and the Rosetta divergence bounds.
There are still no structural gates (backlog B1). Known-bad fixtures exist for every real tool, and each
must fail an integrity gate or declare itself `acceptance_only`.

Full list: `plans/backlog.md`. Shipping-facing summary: `docs/impress-a/limitations.md`.
