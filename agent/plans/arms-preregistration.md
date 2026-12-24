# Pre-registration: the four-arm reasoner comparison

**Frozen before any arm runs.** The sha256 of this file is recorded in every arm's
`manifest.json` as `prereg_sha`, and `impress-a compare` refuses to publish a comparison whose
arms disagree about it. A comparison whose rules were chosen after the numbers arrived is not a
comparison.

> **Amendment 1, 2026-11-08, before any arm had run.** Three arms now carry a live client.
> `--model-profile` reached model B's oracle alone; it now fills model A's per-node seam too
> (backlog H1's last half), and arm C's caller is an `impress-a control` sidecar driving the
> served campaign with that same client. The endpoint is Reflection Beam
> (`Beam-501B-A23B`, the `beam` profile). **D is unchanged and remains the control**: it has no
> reasoner seam to fill. What this amendment touches is §6's A-vs-D row, §7's arm-C
> attribution, §9's H2 entry, §10's procedure and §14's first claim; the hypothesis, the tiers,
> the endpoint, the distinctness rule, the decision rule and every threshold are untouched.
> Made before the first arm was submitted, which is the only time an amendment is legitimate -
> afterwards it voids the comparison, and `compare`'s `prereg_sha` guard is what makes that
> mechanical rather than a matter of trust.

> **Amendment 2, 2026-11-28, before any arm had run.** Both specs' `budget` blocks stated an
> arithmetic that no longer matched the tool specs, and one of them had sized a budget that did
> not do what its own sentence said it was sized to do. One width-4 pass declares **0.756
> gpu-h and 1.280 cpu-h**, not the "~0.68 and ~3.1" both files carried: the gpu figure moved
> because J13 raised `boltz_predict` 0.05 -> 0.069 **after measuring it** (job `24469400`),
> which is the direction A11 asks a cost model to move, and the 3.1 cpu matched no figure in
> any spec. The untrusted cap is **10% of available** rather than of the declared total
> (`runtime/executor.py:837`), so it shrinks with every settled pass - which neither block
> accounted for, and which made the smoke's stated conclusion wrong in both directions at
> once: at `cpu_hours: 15.0` an untrusted admission was not refused on cpu, it was admitted
> twice and the third refused at a cap of 1.244 against 1.280. **`cpu_hours` therefore moves:
> 15.0 -> 20.0 in the smoke**, where all six declared cycles are then admitted untrusted, and
> **60.0 -> 100.0 in production**, which carries 69 untrusted passes rather than 37 - and 37 is
> inside what a four-hour arm at this chain's measured task wall can reach, so the old figure
> could have refused a running arm for a reason that is not the model. **No cost model is
> touched and nothing about the science moves**: not the hypothesis, the tiers, the endpoint,
> the thresholds, the distinctness rule, the decision rule, the parameters, `replicas`,
> `max_cycles`, or the one varied letter. A budget raised rather than a cost model retuned is
> A11's own instruction, which §9's A10 entry repeats. Made before the first arm was
> submitted, which is the only time an amendment is legitimate. Evidence: backlog row 90 and
> `plans/2026-11-28-section-9-verdicts-episode.md` in the `asteer` checkout.

> **Amendment 3, 2026-11-29.** Two changes to how a result is JUDGED, and nothing to what is
> run. §4's distinctness drops its sequence stage: distinctness is the structural merge alone,
> single-linkage at Cα RMSD <= 2.5 Å. And §9's validation gate cites **integrity rows only**;
> an acceptance row in a `validate-tasks` report is an observation of one draw and may not be
> cited as a gate result.
>
> **On the legitimacy of amending now.** Four arms were submitted on 2026-11-28 under job array
> `24732075`, and the rule above is that an amendment is legitimate only before the first arm.
> Those four were declared a **harness shakedown** rather than measurements of this experiment
> (asteer backlog 103): no figure from them is cited, the primary endpoint is not among them,
> and §12's go/no-go has not been reached. On that basis the experiment has not begun and this
> amendment is made before the first arm. **This ruling is not a precedent and is not to be
> cited as one.** It rests on the scientist's authority over the parameters and over the final
> evaluation of a relevant ensemble, exercised here on a named occasion; it is not a general
> rule that a run may be reclassified after the fact.
>
> **Why §4 loses its sequence stage.** It has never merged a pair. Across every arm this
> project has scored - A, B, C, C's replicate `24764028` and D - `merged_by_clustering` is 0
> and `exact_sequences` equals `distinct_t2` in all five; the 0.90 that preceded `theta` merged
> nothing either. And no threshold would work, which is why this retires the stage rather than
> retuning it: the smoke's 100 same-seed pairs (median 0.174, p95 0.6561, max 0.814) and its
> 3060 different-seed pairs (median 0.115, p95 0.191, max 0.816) **overlap almost entirely**,
> so a threshold low enough to merge a re-draw of one seed also merges designs that share
> nothing. The purest same-seed pair this project can produce - jobs `24731776` and `24741414`,
> identical command, identical RFD3 seed `941217679` - measured **0.580**, below the 0.6561 set
> from the smoke. This section's premise, that "anything a re-draw of one seed can produce
> collapses to one cluster", does not hold at the sequence level for this chain. `MAX_CA_RMSD`
> has been doing the work all along, and the reported `cluster_criterion` now says so. **No
> published number moves**: all five arms score identically either way, and `compare --theta
> 0.6561` reproduces every figure dated before today.
>
> **Why §9's gate is integrity-only.** Jobs `24731776` and `24741414` ran a byte-identical
> `validate-tasks` command at the same `prereg_sha` and `spec_sha`. `boltz_predict` passed its
> acceptance gate in one and failed it in the other - `complex_plddt` 0.825 then 0.576,
> `ligand_iptm` 0.78 then 0.244 - with every integrity row green in both, because RFD3 is
> seeded and still does not reproduce coordinates (backlog 102). A single chain is one draw
> from a distribution, and one draw is not evidence about the chain. The implementation already
> drew this line - `Row.blocking` has always been integrity-only - so what changes is this
> text, and the report, which now prints acceptance rows apart from failures and labels them as
> observations rather than leaving a reader to infer it.
>
> **Nothing about the science moves**: not the hypothesis, the tiers, the primary endpoint, the
> thresholds, the decision rule, the parameters, `replicas`, `max_cycles`, the budgets, or the
> one varied letter. Evidence: asteer backlog rows 102 and 103, and IMPRESS `8ac294c`.

> **Amendment 4, 2026-11-29, before the first arm.** **What ends an arm is the allocation.**
> Both spec files now declare `stop_on_satisfaction: false`, and the cycle at which an arm
> first believes itself done becomes a dependent variable rather than a stopping rule. §3's
> common window and §6's early-termination row are the two places this is visible; nothing
> about the science moves - not the hypothesis, the tiers, the primary endpoint, the
> thresholds, the distinctness rule, the decision rule, the parameters, `replicas`,
> `max_cycles`, the budgets, or the one varied letter.
>
> **Why.** The arms spec has always said it: *"What must end an arm is the ALLOCATION, because
> an arm that stops early has had a different draw budget from one that did not, and the
> endpoint is a RATE."* `max_cycles: 200` and `stagnation_limit: 201` were sized so nothing
> but the allocation could bind, and a third rule bound first. In the 2026-11-28 shakedown arm
> A stopped at 3 cycles (14m34s) and arm D at 5 (16m25s), both on *"every spec objective
> satisfied"*, both far inside a one-hour wall, with **5.079 of 16 authorised GPU-h spent -
> 32%**. A rate whose denominator is set by the arm's own notion of done is measuring two
> things at once, and `T_cut = 3.25 h` is unreachable for an arm that stopped at twenty
> minutes.
>
> **This is not a bar being widened** (backlog G1's antipattern, which §9 and both spec files
> already refuse by name). The satisfaction rule is unchanged, the count it asks for is
> unchanged, and it is still evaluated every cycle. What is withdrawn is only its power to end
> the campaign - and what is withheld is narrower still: a **declared** objective stays open, a
> refinement is marked satisfied exactly as before, because a satisfied refinement is what
> frees the Specifier's escalation slot and freezing that would mute half of what the arms
> compare.
>
> **What is bought back.** `spec_satisfied` is written to `transitions` the first time each
> objective's rule holds, through the same `record_reasoning` operation that gives arm C its
> transcript (backlog 92), so a remotely driven arm records it by the same route as an
> in-process one. `impress-a compare` reports **first satisfied at cycle** per arm. Four
> reasoners disagreeing about when they believe the Goal met is a finding; under the old
> behaviour it was also the single number that decided how much allocation each arm drew, and
> it was never recorded. The same commit supplies the missing writer for `_stagnant`, which
> §6 and both spec files call a dependent variable and which `compare`'s `stagnation_trace`
> has been reading off a `transitions` row that nothing wrote.
>
> Evidence: asteer backlog row 94 and `plans/2026-11-28-arms-smoke-result-episode.md` (finding
> 3) in the `asteer` checkout.

> **Amendment 5, 2026-11-29, before the first arm.** **Every shape a Planner can reach is
> asserted, not only the declared chain.** §10's step 2 now enumerates the chains the Planner
> can compose from the six declared stages and asserts each at every width the campaign can
> run; §10's own command line changes accordingly, and §11 gains the matching abort row.
> Nothing about the science moves.
>
> **Why.** §13 claims that per-arm trust dirs, seeded identically, mean *"no arm spends
> allocation re-earning trust on a proven Toolkit"*. In the 2026-11-28 shakedown that held
> only for the arms that never varied their graph. Arms B and C each had a cycle where the
> planner dropped `rfd3_design` and re-designed sequences on backbones it already had; that
> five-tool graph hashes to **`11724f84f2ae9ad3`**, against the two shapes the assertion named
> - `f5b21d82924fbcd0` at width 1 and `78e730c67750a361` at width 4 - and its ledger reads
> `seen` then `clean`: **admitted untrusted**, under the interlock's 10%-of-available scrutiny
> cap. At the moment of admission `spent=6.40`, `available=13.60`, `cap=1.360` against a
> `need` of `1.28`: a **6% margin**. Under the pre-Amendment-2 budget of 15.0 the cap would
> have been 0.860 and **arm B would have been refused mid-run**, which §11 lists as an abort.
> Arms A and D never deviated, so their ledgers stayed byte-identical while B's and C's did
> not. The interlock was therefore taxing an arm for varying its graph - which is the thing
> this experiment is measuring.
>
> **What is enumerated.** The Planner's own rule rather than a guess at it. A Planner may be
> handed a SUBSET of the chain for one call, and `ThresholdPlanner._resolve` then seeds from
> the producers of the ready objectives' targets and, if anything is needed, requires a
> producer for every ranked objective. So the chain for a subset is `required_closure(ranked,
> subset)`, and the reachable set is that closure over every subset: **42 chains** for this
> six-tool chain, which composed at width 1 and width 4 reproduce all three signatures
> hardware has shown, `11724f84f2ae9ad3` among them. Twenty-one further subsets are
> composable and not reachable - eighteen omit a ranked producer and are refused by the
> executor (A8), three carry a tool nothing in them consumes - and asserting those would trust
> shapes that cannot run.
>
> **Widths 1 through 4, not only 1 and 4.** `ThresholdPlanner.replan` answers a `budget` or
> `interlock` rejection by dropping one lineage at a time, so widths 3 and 2 are reachable by
> the same route that made this a finding. The budget is sized so neither gate should bind;
> that is also what was believed about the cap that admitted `11724f84f2ae9ad3`.
>
> **What the assertions rest on, stated rather than assumed.** `impress-a validate-tasks`
> composes the **declared** chain once at width 1 and runs it, so every Task in a sub-chain is
> proven on this hardware, through these adapters, in this venv - and that sub-chain's own
> wiring is not. `trust --assert` therefore records a different `asserted_reason` for a
> sub-chain, naming exactly that gap, because ADR 0003's widened residual risk is carried by
> that field and an assertion that overstated its evidence would be worse than none.
>
> **The cost, on the record.** No composition this Planner can reach now receives the
> interlock's examination - the forced dry-run, the 10% cap, one-instance-in-flight - so a
> consistent novel silent failure in a sub-chain would not be caught by it. That is the same
> trade §13 already took for the declared chain, extended to its subsets on the same evidence,
> and `admissions-under-scrutiny` remains the secondary endpoint that shows whether it bound.
>
> Evidence: asteer backlog row 95 and `plans/2026-11-28-arms-smoke-result-episode.md`
> (finding 2) in the `asteer` checkout.

> **Amendment 6, 2026-11-29, before the first arm.** **Production runs step 1 rather than
> inheriting it**, and the commit it must match is its own validation job's, not the smoke's.
> §10's production paragraph is the only text that moves. Nothing about the science moves -
> not the hypothesis, the tiers, the primary endpoint, the thresholds, the distinctness rule,
> the decision rule, the parameters, `replicas`, `max_cycles`, the budgets, or the one varied
> letter.
>
> **Why the old clause could not be satisfied by anything.** It read *"`git rev-parse HEAD`
> must match the smoke"*, and it was written when the smoke and production were expected to be
> the same code three days apart. Amendments 3, 4 and 5 are each a commit made after the smoke
> arms ran, so the clause as written forbids the document that carries it. It was never met
> even inside the smoke: the arms ran at `ab1056d` and the validation job they cite,
> `24741414`, ran at `6a62cfe`. A condition that nothing has ever satisfied is not a control,
> and tightening it is cheaper than arguing about it.
>
> **What replaces it, and it is stronger.** `git rev-parse HEAD` must match **the validation
> job this run's trust assertion cites**, and `git status --porcelain -uno` must be empty. The
> clause's purpose was that no Task executes in an arm at a commit where no one ran it; naming
> the validation job says exactly that, and naming the smoke only said it by accident.
> Production therefore **re-runs step 1** against `delta-small-molecule-arms.yaml` instead of
> citing the smoke's job - 4.5 minutes on one interactive node, against 64 GPU-h of arms, which
> is not a price worth reasoning around.
>
> **The old sentence's factual claim survives, and was checked rather than assumed.** Between
> `6a62cfe` (the smoke's validation job) and `d051557` the only files under `tools/`, `exec/`
> or `compose/` to change are `mock_agents.py` and `mock_smb_agents.py`; no real adapter and no
> execution path moved. The two specs differ only in `campaign_id`, `max_cycles`,
> `stagnation_limit` and `budget` - the stages, parameters, `replicas` and objectives are
> identical, which is what "identical science" has always meant here. So the smoke's job would
> have been a defensible citation. It is simply no longer the one being made.
>
> Evidence: job `24779275`, `d0515571`, `delta-small-molecule-arms.yaml`, exit 0, six Tasks,
> **zero failing integrity rows**. Its one acceptance shortfall - `metric_in_range[fa_rep]` on
> `fastrelax` - is printed as an observation under Amendment 3 and is not a gate result.

> **Amendment 7, 2026-12-06, AFTER the arms ran — and it changes NO figure this experiment
> reported.** `fastrelax`'s `fa_rep` acceptance bar, one of the five numbers §2 defines **T2**
> with, moved **100.0 -> 168.0** in the shared tool spec (backlog 160). Every figure in the
> production result — the 912 draws, the T1/T2/T3 counts, `impress-a compare`'s contrasts,
> `T2/node-h` of D 5.495 / A 4.746 / B 2.744 / C 2.000, pooled `p_T2` 0.0658 — **was computed
> at 100.0, stands at 100.0, and is not recomputed here.** Each arm's `provenance/results.jsonl`
> records the threshold on the row beside the observation, so the run remains readable against
> the bar it was judged by without anyone trusting this paragraph.
>
> **Why it moved, and why not for this experiment.** The ASD steered arm shares this tool spec
> and at 100.0 the gate rejected **every design it has ever produced** — 80 nodes over five
> jobs, 0 `pass`, `fa_rep` 140.2 to 198.7 — which left `tree.live()` empty and E6 with nothing
> to label. The user's rule was *no tighter than the median of the observed designs*, and
> 167.0006 is that median. Nothing about the four-arm comparison asked for this and nothing in
> it is improved by it: it is a change made for a different campaign that happens to share one
> file.
>
> **What it means for anyone who recounts.** On these 912 nodes the new bar takes acceptance
> from **144 (15.8%) to 385 (42.2%)** — per arm, D 17 -> 84, A 14 -> 90, B 43 -> 98, C 70 ->
> 113. That is a **different endpoint**, not a correction of this one, and a comparison that
> mixes the two is comparing two definitions of T2. If the arms are ever re-judged at 168.0 it
> is a new analysis with its own pre-registration; §5's decision rule is not re-run against it.
> The `ss_fraction >= 0.5`, `total_score <= -250`, `interaction_energy <= -8` and
> `shape_complementarity >= 0.55` halves of T2 did not move, and neither did T3's two.

Spec: `campaigns/delta-small-molecule-arms.yaml`, one file, four arms, `--model` the only
difference. Smoke: `campaigns/delta-small-molecule-arms-smoke.yaml`, identical science.

---

## 1. Hypothesis

Under one fixed workflow, target, draw sequence and budget, the choice of reasoner changes the
rate at which distinct physics-passing designs are produced per node-hour by a factor
detectable at this allocation size.

**D is the control.** A, B and C are each tested against it. D is reproducible end to end, so
it is the baseline the other three have to justify their cost against.

## 2. Tiers, frozen

Computed from the metrics on disk, joined by `(run, lineage)` - never from a node's cached
properties. `analysis/tiers.py` holds the definitions and `T2_THRESHOLDS`/`T3_THRESHOLDS` are
the executable form of this section.

| Tier | Meaning | Condition |
|---|---|---|
| **T1** | plumbing | all six tools ran, no integrity gate failed, **every declared metric reported** |
| **T2** | physics | T1, and every `PROD` threshold except the fold |
| **T3** | the Goal | T2, and the fold bar and the ligand interface |

T2: `total_score <= -250`, `fa_rep <= 100`, `interaction_energy <= -8`,
`shape_complementarity >= 0.55`, `ss_fraction >= 0.5`. T3 adds `complex_plddt >= 0.75` and
`ligand_iptm >= 0.4`.

**`fa_rep <= 100` is the bar THIS experiment was judged by and the line above is left as it was
written.** The tool spec's bar moved to 168.0 on 2026-12-06, after the arms ran; see Amendment 7.
Recomputing T2 here would make this document describe an analysis nobody performed.

Every number is upstream's own calibrated `PROD` instance in
`examples/small_molecule_binding/run_small_molecule_binding.py`, verified against that file
rather than against a copy of it. Two things that must appear beside every T3 figure:
`complex_plddt` is PROD's `fold_min_plddt: 75.0` **rescaled** (that is a 0-100 figure and this
metric is the 0-1 one), and `ligand_iptm >= 0.4` is **stricter than PROD**, which leaves that
gate off entirely.

**Job 22692304 - this project's best run, `6/6 tasks ok`, every stage passing its gates - is
T0**, because `interaction_energy` was computed by nothing. That is pinned as a test, and it is
the measure of how much the calibration changed.

## 3. Primary endpoint

**Distinct T2 designs per billed node-hour**, charging every node an arm held:

    C_T2 / (AllocNodes x gpus_per_node x Elapsed_h)

`AllocNodes` and `Elapsed` from `sacct --json`, written **inside the job**, never from the
campaign's own clock and never from a later query. Scored over a common window
`T_cut = 3.25 h` measured from each arm's **first task start**, so unequal Dragon startup
cannot bias an arm; the full-allocation figure is reported beside it.

**Amendment 4: the window is reachable because nothing but the allocation ends an arm.** A
common window presumes every arm is still drawing at the end of it, and in the shakedown two
arms were not - they stopped on satisfaction at 3 and 5 cycles. `stop_on_satisfaction: false`
is what makes the denominator an allocation rather than a decision. The cycle at which each
arm first believed itself done is reported beside the rate, as a dependent variable.

`C_T3` is reported as the Goal's literal answer, with a **pre-registered expectation of 0**.
Across every run this project has recorded, `complex_plddt` is 0.426 / 0.486 / 0.507 against a
0.75 bound: 0 of 3.

## 4. Distinctness

Clustered, not counted. **Amendment 3: single-linkage clusters on the structural merge
alone** - equal-length pairs within Cα RMSD 2.5 Å. The exact-identity sequence count is
reported beside it as the **upper bound**, over the same population, and the gap between the
two says how much of a yield is re-draws.

**The sequence stage this section used to run first is withdrawn, on its own record.** It was
to merge at amino-acid identity `>= theta`, with `theta` set from the smoke as the 95th
percentile of same-seed pairwise identity, "so anything a re-draw of one seed can produce
collapses to one cluster". Measured, that premise is false for this chain: same-seed identity
runs median 0.174 to a maximum of 0.814 and different-seed identity median 0.115 to 0.816, so
the two distributions overlap and **no threshold separates them**. The purest same-seed pair
obtainable - jobs `24731776` and `24741414`, identical command, identical RFD3 seed - measured
0.580. In practice the stage merged **zero** pairs in every arm ever scored, at 0.90 and at
0.6561 alike. `THETA` is `None` and the stage is off; `compare --theta 0.6561` restores it
exactly, and all five scored arms give identical counts either way.

G7 measured the over-count this removes: same-seed designs share length exactly, have median
Cα RMSD 2.4 Å between them, and are never byte-identical - roughly a 3x over-count if unique
sequences are counted.

**The structural merge is Cα RMSD, not TM-score, and a report must say so.** This section used
to say TM >= 0.8; there is no TM-score implementation here that could be validated, so the
merge ships a Kabsch-superposed Cα RMSD at 2.5 Å and `Clustering.criterion` records which ran.
Sequences come from the LigandMPNN FASTA **on disk**, located through the executor's own job
ledger, never from a reasoner's bookkeeping.

## 5. Decision rule

`C_arm ~ Poisson(mu)`, `log mu = b0 + b_arm + log(node_h)`; three contrasts (A, B, C against
D), Holm-corrected at family alpha = 0.05. For two arms that reduces exactly to a log rate
ratio with a Wald interval, which is what `analysis/tiers.rate_ratio` computes - three lines,
no scipy, hand-checkable.

**An arm wins iff its Holm-adjusted 95% interval lies entirely above 1.3 AND its point estimate
is at least 1.5.**

**Stated now, before the numbers:** at an expected `C_T2` near 14 the interval spans roughly
x/÷ 2.1, so **this experiment can only detect a >= 2.2x difference**. One allocation per arm
gives zero degrees of freedom for overdispersion, and A11's measured 3.2x wall-time swing means
between-allocation variance is **not estimable here**. The honest claim is the interval, not the
p-value. A smaller effect needs 2 replicates per arm (32 node-h), which is out of scope.
`impress-a compare` prints this figure from the counts it got.

## 6. Uninformative outcomes, pre-registered

- All arms `C_T2 = 0` => report the funnel, the cost and the plumbing only.
- An arm shown degraded, fallen back, or to have executed a mock tool => **void**, named as
  void, dropped. `impress-a compare` exits non-zero rather than publishing it.
- An arm terminating before 80% of usable wall clock => **its yield figure is void**.
  **Amendment 4 removes this row's exemption.** It used to read "for any reason other than its
  own stop", and under `stop_on_satisfaction: false` an arm has no legitimate stop of its own
  short of the allocation: `max_cycles: 200` cannot bind in four hours, `stagnation_limit: 201`
  cannot bind at all, and satisfaction no longer ends a campaign. Anything that ends an arm
  early is now a defect or a budget refusal, and both void the figure. The shakedown is what
  showed the exemption swallowing the rule - arm A terminated at 6% of its wall clock, on its
  own stop, and would have been reported.
- **A and D differing by more than the engine's nondeterminism band => the one-variable claim
  fails.** A was behaviourally D before phase 9, so this doubled as the only positive control
  this design had for an uncontrolled variable. **Amendment 1 retires it as a control.** A now
  differs from D in three named ways - it retires an objective the Toolkit cannot measure, it
  moves the diversity knobs, and its four nodes are live calls to Beam - so an A-vs-D
  difference is the thing being measured rather than a check on the harness. What replaces it
  as the positive control is the **null arm's absence**: there is none, and this design has no
  residual check for an uncontrolled variable. Stated plainly rather than papered over. The
  nearest substitute is arm C against arm B, which share a client and a profile and differ
  only in process topology; a large B-vs-C gap is a finding about the control plane, not about
  reasoning.
- Zero `interaction_energy` values => T2 and T3 are undefined.
- Arms not co-resident within +/- 30 min => flagged.
- **An asserted pattern demoting in any arm => the assertion was wrong**, and every figure
  derived from an asserted-trusted admission in that arm is reported as such.
- **Admissions-under-scrutiny differing by more than 2x between arms => the yield comparison
  carries a throttle, not only a decision quality.** An arm that composed novel shapes paid the
  forced dry-run, the 10% cap and one-instance-in-flight; the contrast must be reported beside
  the subset restricted to asserted-shape admissions.

## 7. Attribution: Specifier or Planner

**Specifier.** The composed stage set per cycle, the number of distinct pattern signatures ever
composed, unproducible objectives, and the objectives emitted at campaign start. If an arm's
Specifier emits objectives differing from the spec's four, **the arm is void for the primary
endpoint** - otherwise the arms are not optimising the same thing.

**Planner.** Per-tool parameter values per cycle (from `stages` provenance's `mappings`, which
is why that record carries params at all), `replicas` requested, `parent_node` chosen, backtrack
frequency, `replan` behaviour, **admissions-under-scrutiny**, demotions of an asserted pattern,
and stage pass rates *conditioned on* the parameter vector.

`C_T2`, cost per design and time-to-tenth are **joint and not attributable**.

**Arm C, after amendment 1.** The served process holds the inbox halves and does no reasoning;
the `impress-a control` sidecar is the reasoner, and it drives with **model B on the same
`beam` profile arm B runs in-process**. So arm C is not a fourth model - it is arm B's model
reached over the control plane, and the only difference it can claim is the arrangement.
Read every arm-C figure that way: a B-vs-C gap is plane latency, directive round-trips and the
`--caller-timeout` boundary, never decision quality. Reported as such, or not reported.

## 8. The two dangerous failure modes

> A model-B arm that silently executed mock tools on a GPU allocation, or a model-C arm that
> silently fell back and was reported as model C, is what this design most needs to exclude.
> Both are silent: a mock chain completes `6/6 tasks ok` with plausible metrics, and a
> fallen-back C arm is byte-for-byte a D campaign.

Each gets structural prevention **and** a positive check.

*Mock on GPU.* `_build_b` forwards `stages`; `RehearsalOracle` has no chain of its own and
refuses without one; **gate 6** refuses a mock-toolkit node under `tool_delivery: real`. The
harness then asserts per arm that the tool set is exactly the six real tools and that no task
ran a mock tool. An arm failing this is not published.

*Silent fallback.* Model C's planner defaults to `on_timeout="stop"`, a fallback must be
declared to exist at all, and taking one writes a `caller_timeout` transition naming it.
`impress-a run --model C` is refused outright. The harness requires zero degraded events, and
counts directives per cycle.

## 9. Prerequisite gate

**Blocks the smoke.** X1 (the campaign's `max_cycles` reaches the reasoner) · H3 (a planner
varies a real tool's parameter) · phase 8's adapter selection, with internal sampling at 8 where
the adapter selects and the declared cost and walltime honest at that setting · **H2's live
client probed on a login node for BOTH live autonomous arms** - `--model B` and `--model A`,
each against `campaigns/mock-stabilize.yaml`, each showing a live model id every cycle and
**zero degraded turns**, run long enough to take a corrective retry. One turn is not a probe:
an endpoint that drops `reasoning_content` passes the first turn and fails the second, which
is how 144 degraded turns were once reported as a healthy run. A's is the one that matters,
because its seam has never carried a client · **arm C's sidecar reaching the plane**: `serve`
writes its URL and `impress-a control` connects, which has no test and no prior execution
anywhere · C5+C6 (`serve`/`control`, fail-closed C) ·
G4+G5 (the thresholds, and which interface `filter_shape` measures) · G7 (a recorded seed salt) ·
G1 (`stagnation_limit > max_cycles`, with the characterization tests untouched) · A10 (GPU
pinning on **both** execution loops, and the budget raised rather than the cost models retuned) ·
A6 (`impress-a preflight --quick` in the launcher; the deep form once on a login node) ·
E1/gate 6 · **`impress-a validate-tasks` passing on every Task of the chain, on its INTEGRITY
rows** (Amendment 3) · and **`impress-a trust --assert` applied to every arm's ledger** at
width 1 and width 4, with a reason naming the validation job.

**Integrity, and not acceptance, is what this gate cites.** A validation pass runs the chain
once and says the Tasks work: the real toolkit ran, every declared output is on disk and
non-trivial, every declared metric is finite, and measured cost is near declared. It does not
say the design was good, because one chain is one draw. Jobs `24731776` and `24741414` ran a
byte-identical command at the same `prereg_sha` and `spec_sha` and disagreed about
`boltz_predict`'s acceptance - `complex_plddt` 0.825 then 0.576, `ligand_iptm` 0.78 then 0.244 -
with every integrity row green in both, because RFD3 is seeded and still does not reproduce
coordinates. An acceptance row in a `validate-tasks` report is therefore an **observation**, is
printed as one, and may not be cited here or anywhere else as a gate result.

**Blocks production.** A8 (refusal, and no tail truncation) · G8 (instrumentation) · A11 (budget
sized so gate 5 and the untrusted cap cannot bind - **do not retune the cost models**) · A5
(keep the startup/teardown bounds; a startup timeout voids the arm) · per-arm trust dirs.

**Deferred.** H1's live client · H6 · B1 · C1-C4 · C7 · D1-D7 except D6 · F1-F4.

## 10. Procedure

```bash
export SBATCH_ACCOUNT=<project>-delta-gpu
export WORK_DIR=/work/nvme/<project>/$USER        # MUST be nvme: pyrosetta imports in 471 s off HDD
export IMPRESS_A_ARMS=A,B,C,D
export IMPRESS_A_EXPERIMENT=arms-smoke-$(date +%Y%m%d)
export IMPRESS_A_SEED_SALT=${IMPRESS_A_EXPERIMENT}
# Amendment 1. The profile reaches arms A, B and C; D has no seam and ignores it. The key must
# be in the job's environment, not only in the submitting shell.
export IMPRESS_A_MODEL_PROFILE=beam
export REFLECTION_API_KEY=...
impress-a preflight campaigns/delta-small-molecule-arms-smoke.yaml     # deep, login node, 0 FAIL
impress-a run campaigns/mock-stabilize.yaml --model B --model-profile beam   # H2, both arms
impress-a run campaigns/mock-stabilize.yaml --model A --model-profile beam

# 1. Per-Task validation on real hardware, BEFORE any arm and before any assertion.
sbatch --partition=gpuA40x4-interactive --time=00:40:00 \
       --job-name=impress_a_validate_tasks \
       scripts/delta_validate_tasks.sh campaigns/delta-small-molecule-arms-smoke.yaml

# 2. Only once step 1 is clean: assert trust per arm, citing step 1's job id.
#    Amendment 5: every chain the Planner can narrow to, at every width `replan` can reach.
#    84 shapes at two widths, 168 at four; the declared chain and the sub-chains carry
#    different `asserted_reason` text, because validate-tasks ran the whole chain and not
#    its subsets.
for M in A B C D; do
  IMPRESS_A_TRUST_DIR=${WORK_DIR}/_trust_arms/${IMPRESS_A_EXPERIMENT}/${M} \
  impress-a trust --assert campaigns/delta-small-molecule-arms-smoke.yaml \
      --replicas 1 --replicas 2 --replicas 3 --replicas 4 \
      --reason "proven toolkit from examples/small_molecule_binding; validate-tasks job <id> clean"
  IMPRESS_A_TRUST_DIR=${WORK_DIR}/_trust_arms/${IMPRESS_A_EXPERIMENT}/${M} \
  impress-a trust --list        # every enumerated shape asserted, 0 demotions
done

# 3. The four arms.
sbatch --array=0-3 --partition=gpuA40x4 --time=01:00:00 \
       --job-name=impress_a_arms_smoke \
       scripts/delta_gpu_run.sh campaigns/delta-small-molecule-arms-smoke.yaml
```

4 node-h / **16 GPU-h**. Do **not** override `--output`: `impress_a_%j.out` expands per array
task, which is what the EXIT trap looks for.

**Arm C is one array index like the others, and the launcher knows it.** `impress-a run --model
C` is refused (C6), so `delta_gpu_run.sh` selects `serve` when the arm is C and starts an
`impress-a control` sidecar beside it; the sidecar waits for the 0600 `control_plane.url` that
`serve` writes, takes the campaign id from that file's own directory, and drives with
`--model B --model-profile beam`. Before amendment 1 the procedure above would have had
argparse kill arm C at launch with the other three already queued. Nothing here needs a second
submission, which is what keeps one submit time and one priority across the four arms.

**Production** is the same three steps against `delta-small-molecule-arms.yaml`, with
`--time=04:00:00` and a fresh `IMPRESS_A_EXPERIMENT`. 16 node-h / **64 GPU-h**. ~~The trust
assertion is repeated against the production spec, because the signature is computed at that
spec's own declared width - but it cites the **smoke's** validation job, since nothing about the
Tasks changed between them. `git rev-parse HEAD` must match the smoke and
`git status --porcelain -uno` must be empty.~~ **Amendment 6:** step 1 is **run**, not
inherited - against the production spec, at the commit the arms will run. The trust assertion
is repeated against that spec because the signature is computed at its own declared width, and
it cites **that** job. `git rev-parse HEAD` must match the validation job the assertion cites,
and `git status --porcelain -uno` must be empty.

**One shared seed salt** across all four arms, deliberately: G7 measured the seed as the
dominant variance component (same-seed median TM 0.82 against 0.28 across seeds), so sharing it
removes "arm B drew luckier backbones" as an explanation at an MDE already as coarse as 2.2x. It
is variance reduction, not exact pairing - rfd3 is not reproducible to coordinates (median Cα
RMSD 2.4 Å) - so the paired subset is a secondary, lower-variance analysis.

**Per-arm trust dirs are required, not optional.** Sharing one would let four concurrent
processes each admit an instance of an untrusted signature, breaking one-instance-in-flight
*across processes*, and one arm's evidence would subsidise the other three. Each dir is seeded
identically by `trust --assert`, so no arm spends allocation re-earning trust on a proven
Toolkit. **Amendment 5: that claim held only for an arm that never varied its graph**, and two
of four did - the sub-chains a Planner can narrow to are now asserted as well, with their
weaker evidence named in the ledger. Three consequences on the record: promotion stops being an experimental outcome (there
is nothing to promote for an asserted shape, and `on_clean_run` returns False for a trusted
record, so no phantom evidence accrues); "cycles to first trusted admission" is dropped as a
secondary endpoint, replaced by **admissions-under-scrutiny** and **demotions of an asserted
pattern**; and A10 stops binding, because width 4 could never earn trust under a realistic
budget when the signature includes replica multiplicity.

## 11. Smoke abort criteria

Stop and fix; do not proceed. Any Task failing an integrity row in step 1 · any arm whose ledger
does not show EVERY enumerated shape asserted (Amendment 5), or shows a demotion of one ·
**any admission under scrutiny at all**, which now means the Planner composed a graph the
enumeration did not predict and the enumeration is wrong · any mock-toolkit task · any arm
C fallback or directive-less cycle · a control-model log line disagreeing with `manifest.json` ·
a width-4 run producing fewer than 4 `DesignNode`s, or two lineages with identical metrics · two
lineages sharing a GPU index · zero finite `interaction_energy` · **any** budget/interlock/
objectives rejection (the budget was sized not to bind and the shapes were asserted, so one
means the sizing or the assertion is wrong) · any arm stopping on stagnation, a default
`max_cycles`, or the admission-failure cap · fewer than 3 cycles in 40 min · Dragon startup over
600 s.

## 12. Go/no-go for production

Every row, or no production run.

`validate-tasks` exited 0 with every Task's integrity rows clean and its per-Task table on file
- this is the row the trust assertion rests on, so it is first · every arm's ledger shows both
asserted shapes marked `asserted` rather than earned, with zero demotions, and `graphs`
provenance shows r0001 admitted trusted with no forced dry-run and no cost cap ·
admissions-under-scrutiny recorded per arm · zero mock tasks · arm C: one directive per cycle,
zero fallbacks · arm B: live model id every cycle, zero degraded · control-model log line matches
`manifest.json` · >= 6 cycles per arm with no stagnation/default-`max_cycles`/budget/interlock/
admission-cap stop · **every width-4 run produced 4 `DesignNode`s with distinct metrics** (A10's
independence invariant, first execution) · four distinct GPU indices and >= 2 GPUs busy
simultaneously · finite `interaction_energy` on >= 95% of completed fastrelax tasks · all six new
acceptance gates seen firing on real numbers · `pytest tests -q` green · per-task timestamps and
`cost_measured` on 100% of tasks with `cost_measured/cost_estimated` in [0.05, 1.0] for every
tool - **above 1.0 means a declared figure is below measurement and gate 5 would start refusing
real work** · `sacct.json`, `seff.txt`, `gpusample.csv` present · harness clean on all four dirs
**as the launcher wrote them, with no staging** (backlog 99: `impress-a compare` takes either
the job directory or the campaign directory inside it, and a run that has to be rearranged
before it can be read is a run whose figures nobody can reproduce) with its own suite green · **the distinctness rule frozen** in a commit (Amendment 3: `THETA`
is `None`, structural merge only) · `p_T1 >= 0.6`.

And the tier decision, computed from the 8-sample measurements rather than the one-sample
baseline:

- `p_T2 >= 0.06` => proceed as planned.
- `0.02 <= p_T2 < 0.06` => raise to 1 node x 8 h per arm (32 node-h) with a recorded
  justification.
- `p_T2 < 0.02` => **no-go on the yield comparison.** Re-scope to a plumbing-and-contract
  comparison on T1 per node-h, decision-layer share and refusal behaviour, and report it as
  such.

## 13. Feasibility, and what is unmeasured

At **one** sample per stage: measured per-stage medians give a 173 s serial chain (matching job
22692304's 2 m 53 s); at width 4 with pinning, ~230 s per run; 225 usable minutes => ~58 runs,
~232 draws per arm, 0.069 GPU-h per draw attempted. For `P(X >= 10) >= 0.9` you need
`N ~ 14/p`, so at 58 draws per node-h the threshold is **`p* ~ 0.06`**. Best estimates:
`p_T2 ~ 0.27 x 0.67 x 0.33 ~ 0.06` - at the boundary, before the unmeasured
`interaction_energy` factor, which can only lower it - and `p_T3 <= 0.04` with a point estimate
of 0. **So at one sample per stage, ten T3 designs is not reachable in a 4 h 1-node arm**: at
`p_T3 = 0.01` the Goal needs 24 node-h *per arm*.

At **8** samples per stage this arithmetic does not hold, and it must be **re-measured rather
than re-derived**. Three effects move in different directions and only their product matters:
cycle time rises, sublinearly on the GPU stages (that is the whole reason for the setting);
draws per cycle stay ~1 per lineage, because each stage selects its best member rather than
fanning out, so raw draw count *falls*; and `p` per draw should rise, which is the point - the
reference's median pLDDT of 94.4 comes from best-of-N plus refinement.

The product is **unmeasured** and this document does not guess it. The smoke measures the
8-sample cycle time, and the go/no-go's tier decision uses that and the measured `p_T2` instead
of the baseline numbers above. **If the smoke's cycle time and `p_T2` imply fewer than
~14/`p_T2` draws in 4 h, the sizing is raised there and not after the fact.** Two figures to
watch for a negative result: a per-cycle wall clock more than ~3x the 230 s baseline means the
batch is not amortising, and a GPU-busy share that fails to rise above the <= 17% already
measured means the batch never reached the device.

## 14. What this experiment cannot say

The ten-sequence Goal is **probably not reachable** at this allocation size, and the go/no-go
routes to a plumbing-and-contract comparison if the smoke says so. That is a stated outcome, not
a surprise.

**Amendment 1 makes A, B and C live**, so an A-vs-B difference is now a difference between two
*shapes* of use of one model, and not between two models. **Measured on the login-node probe,
both shapes cost two calls per cycle.** Model A has four nodes but only two of them call the
model - `hypothesize` and `select_tasks`; `analyze` and `parameterize` are deterministic and act
on the strategy the node before them chose. So the difference is what is asked, not how often:
A splits a strategy choice from a task selection and derives the rest by rule, while B answers
`SPEC_SCHEMA` and `STAGE_SCHEMA`. An A-vs-B gap is a finding about prompt decomposition at equal
call cost. Nothing here compares Beam to another vendor, and no figure from this
experiment says anything about which model to use; it says how to spend one. A, B and C
sharing a client is also why their degraded-turn counts must be read together: one endpoint
hiccup shows up in three arms at once, and a correlated dip is a fact about the endpoint rather
than about three reasoners.

And one allocation per arm cannot estimate between-allocation variance, which A11 measured at 3.2x
on wall time alone - so an arm that wins by less than 2.2x has not been shown to win.
