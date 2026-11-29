# Plans

Working notes on what is being built and why. Not shipping reference — `docs/` is that. The split:

| | |
|---|---|
| [`backlog.md`](backlog.md) | **The live list.** Everything outstanding, grouped, with a recommended order |
| [`control-plane-refactor.md`](control-plane-refactor.md) | **The exception to the row below: a full plan, approved and EXECUTED.** The Spec/Planning/Execution split, the Specifier/Planner halves of the four reasoners, and the four-arm experiment. All eleven phases are landed; what remains of it is the experiment itself, which needs an allocation |
| [`arms-preregistration.md`](arms-preregistration.md) | **Frozen before any arm runs.** The four-arm comparison's endpoint, tiers, distinctness rule, decision rule, prerequisite gate and go/no-go. Its sha256 is recorded in every arm's `manifest.json`, and `impress-a compare` refuses to publish a comparison whose arms disagree about it. **Five amendments as of 2026-11-29**, each made before the first arm and each saying so: 1 the live endpoint, 2 the budget arithmetic, 3 distinctness and §9's gate, 4 the allocation ends an arm, 5 every reachable graph shape is asserted. The 2026-11-28 smoke was ruled a harness shakedown rather than a first arm, on the scientist's authority, **explicitly not as a precedent** |
| [`stopping-rules.md`](stopping-rules.md) | G11, and **partly superseded**: `target_front` now counts feasible designs rather than readings, and for the arms satisfaction no longer stops a campaign at all. Read its head note first |
| `*.md` (this directory) | Stubs for the next tracks — enough to start from, not full plans |
| [`done/`](done/) | Completed work, kept for the decisions it records |

## Why `done/` exists

The task lists in there are worthless now; the **rulings** are not. Several decisions made during
that work are load-bearing and are not obvious from reading the code:

- why an untrusted pattern may have only one instance in flight,
- why stagnation counts *informed attempts* rather than runs,
- why the work directory defaults to the process CWD rather than being configured,
- why admission is synchronous even over HTTP,
- why `replicas: N` is a cap in a campaign spec but a request from a policy.

Each is recorded where it was decided, with the evidence that forced it. When one of these looks
arbitrary later, that is the file to read before changing it.

## Convention

A plan states the **problem and the evidence for it** first, then the approach, then how to verify.
A plan that opens with a task list is missing its reason. Where a plan was overruled or its premise
turned out to be wrong, that is recorded in place rather than edited out — being wrong in a
recoverable way is the useful part of the record.
