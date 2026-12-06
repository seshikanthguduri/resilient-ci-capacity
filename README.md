# Resilient CI on Mixed Capacity: EKS, Karpenter, and the Spot Capacity Trap

An architecture case study, with a runnable model, about a failure mode
that shows up in a lot of cost-optimized Kubernetes CI fleets: treating
ephemeral Spot capacity as if it were a capacity guarantee.

## Recruiter overview

- **Portfolio role.** This repo is a production-derived architecture
  case study. The incident pattern, the diagnosis, and the fix are drawn
  from real platform work running self-hosted CI for hundreds of
  engineers. Names, numbers, and environment details are sanitized and
  genericized, and nothing here is any employer's system or code.
- **Problem.** A large self-hosted GitLab CI fleet on Amazon EKS, with
  Karpenter-managed nodes, was moved onto EC2 Spot capacity to cut cost.
  Pipelines started failing with node-not-available errors as Spot
  interruptions and Karpenter consolidation terminated nodes mid-job.
- **Decision.** Tier the capacity instead of picking one pool for
  everything. Interruptible, retry-safe jobs stay on Spot. Stateful or
  long-running jobs move to an on-demand pool, with placement enforced
  by taints, tolerations, and runner tags, rolled out with Terraform.
- **Evidence.** A small discrete-event simulator in this repo
  (`simulator/simulate.py`, Python standard library only) models the
  failure mechanism and compares the two strategies on the same job
  set. In the default seeded run it cuts failed attempts from 62 to 14
  (77 percent fewer) and shortens the makespan, at a higher but bounded
  capacity cost. See `docs/validation.md` for the captured output and
  an honest note on what the model does and does not prove.

## Business problem

CI is a shared service. When pipelines fail for infrastructure reasons,
every team that depends on them pays: engineers re-run jobs, releases
wait, and trust in the platform drops. At the same time, CI fleets are
one of the largest compute cost lines in an engineering organization,
so there is constant pressure to run them on the cheapest capacity
available.

The tension: the cheapest capacity (EC2 Spot) is also the only capacity
that can be taken away with two minutes of warning. A design that
ignores that difference will eventually trade a cost saving for a
reliability problem, and the reliability problem usually costs more.

### Requirements

- Pipeline failures caused by node loss should be rare and visible,
  not a background tax on every team's day.
- Cost savings from Spot should be kept where they are safe: short,
  stateless, retry-safe jobs.
- Placement must be enforced by the platform, not by convention.
  A misconfigured runner should fail loudly, not silently land a
  critical job on interruptible capacity.
- The change must roll out incrementally, pool by pool, with a clean
  rollback path, because CI cannot stop for a migration.
- No change to how engineers write pipelines. The fix belongs to the
  platform layer.

## Existing state and challenges

In the existing state, all CI capacity sits in one Karpenter-managed
Spot pool. Runners pick up jobs with no distinction between a two
minute lint job and a forty minute integration suite.

```mermaid
flowchart TD
    A[Developer pushes code] --> B[GitLab schedules pipeline]
    B --> C[Runner picks up job]
    C --> D[Job runs on Spot node<br/>Karpenter managed]
    D --> E{Node survives<br/>the whole job?}
    E -->|Yes| F[Job passes]
    E -->|Spot interruption<br/>or consolidation| G[Node terminated mid-job]
    G --> H[Job fails:<br/>node not available]
    H --> I[Automatic and manual retries]
    I --> C
    I --> J[Retry storms, queue growth,<br/>pipeline reliability drops]
```

Three structural problems fall out of this design:

1. **Interruption probability grows with job duration.** A five minute
   job rarely meets an interruption. A forty minute job on Spot is a
   coin flip over a large enough fleet and time window. The longest,
   most valuable jobs are exactly the ones most likely to die.
2. **Retries hide the root cause.** Retry logic makes individual
   pipelines eventually green, so the failure shows up as slowness and
   flakiness rather than an outage. Teams blame their tests; the
   platform team sees green dashboards and red queues.
3. **Consolidation works against long jobs.** Karpenter consolidation
   is doing its job when it empties and removes underused nodes. On a
   single mixed pool, that efficiency feature is one more source of
   mid-job node loss.

## Architecture Option 1: all Spot, with aggressive retries

Keep one Spot pool for everything and lean on retries: automatic retry
on infrastructure failure, idempotent job design, and generous retry
budgets.

```mermaid
flowchart LR
    A[GitLab runners<br/>all tags] --> B[Karpenter NodePool:<br/>Spot only]
    B --> C[EC2 Spot capacity<br/>mixed instance types]
    C --> D{Interrupted?}
    D -->|No| E[Job completes]
    D -->|Yes| F[Retry with backoff]
    F --> A
```

**Strengths**

- Lowest raw compute cost per minute.
- One pool to operate. Nothing new to build.
- Works well for the short, stateless majority of jobs.

**Weaknesses**

- Long jobs still fail often; retries multiply their cost and runtime.
- Retry storms during a Spot reclamation wave can saturate the fleet.
- Reliability depends on every job being safely retryable, which is
  not true for stateful setup, long test suites with shared fixtures,
  or jobs that publish artifacts mid-run.

## Architecture Option 2: tiered capacity (recommended)

Two pools with enforced placement. Short, retry-safe jobs run on Spot.
Long or stateful jobs run on an on-demand pool. Karpenter NodePools
carry distinct labels and taints; runner tags and tolerations make the
mapping mechanical rather than advisory.

```mermaid
flowchart LR
    A[GitLab pipeline] --> B{Runner tag}
    B -->|ci-short, retry-safe| C[Runner: spot toleration]
    B -->|ci-long, stateful| D[Runner: on-demand only]
    C --> E[Karpenter NodePool: spot-ci<br/>taint: capacity=spot]
    D --> F[Karpenter NodePool: ondemand-ci<br/>taint: capacity=on-demand]
    E --> G[EC2 Spot<br/>low cost, interruptible]
    F --> H[EC2 On-Demand<br/>stable, full price]
```

**Strengths**

- The jobs that cannot tolerate interruption never face one.
- Spot savings are kept where the risk is genuinely low.
- Failure signal gets clean: a failure on the on-demand pool is a real
  failure, not capacity noise.

**Weaknesses**

- On-demand minutes cost more, and the pool needs cost guardrails.
- Placement is a new contract with pipeline owners: tags must be right.
- Two pools to size, monitor, and upgrade instead of one.

## Tradeoff analysis

| Dimension | Option 1: all Spot + retries | Option 2: tiered capacity |
| --- | --- | --- |
| Capacity cost | Lowest per minute, but retries re-buy failed work | Higher; bounded to the long-job share of the fleet |
| Failure rate from node loss | High for long jobs; grows with job duration | Near zero for critical jobs; short jobs rarely interrupted |
| Makespan / queue latency | Inflated by retries and retry storms | Predictable; long jobs run once |
| Complexity | Low to build, high to debug | Moderate: two pools, tags, taints, guardrails |
| Time to value | Immediate (config only) | Days to weeks: pools, runner changes, phased rollout |
| Operational risk | Silent flakiness, masked root cause | Cost creep and mis-tagged runners (see risk analysis) |

## Recommended strategy: Option 2, phased rollout

1. **Phase 0, measure.** Tag current failures by cause and job
   duration. Confirm the pattern (failures concentrated in long jobs)
   before building anything. This is the step that separates a root
   cause from a hunch.
2. **Phase 1, stand up the on-demand pool.** Add the second NodePool
   with its taint, in Terraform, alongside the existing pool. No runner
   changes yet, so nothing can break.
3. **Phase 2, move the worst offenders.** Re-tag the longest and most
   stateful job classes to the on-demand pool. Watch failure rate and
   cost per pipeline for one to two weeks.
4. **Phase 3, make placement the default contract.** Runner templates
   ship with the right tags and tolerations; a short admission check
   or lint rule flags jobs that declare themselves long-running but
   carry a Spot tag.
5. **Phase 4, tune.** Revisit pool sizing and the short/long cutoff
   with real data. Some jobs tagged long turn out to be retry-safe and
   can move back to Spot for the savings.

Rollback at every phase is a tag change or a Terraform revert, because
the Spot pool never goes away.

## Risk analysis

| Risk | Why it matters | Mitigation |
| --- | --- | --- |
| Retry storms mask the root cause | Retries make pipelines eventually pass, so an interruption problem presents as flakiness and never gets fixed | Track first-attempt success rate as the headline CI reliability metric; alert on interruption-caused failures separately from test failures |
| On-demand cost creep | Teams route more jobs to the stable pool over time and the cost saving evaporates | Budget the on-demand pool as a share of total CI minutes with an alert threshold; review the top consumers monthly; move retry-safe jobs back to Spot |
| Mis-tagged runners land critical jobs on Spot | One wrong tag silently re-exposes a critical job to interruption | Enforce placement with taints and tolerations, not tags alone; a job without the on-demand toleration cannot schedule on the wrong pool in reverse, and CI lint checks flag long jobs carrying Spot tags |
| On-demand capacity unavailable at scale-up | A regional capacity crunch could starve the critical pool | Spread the pool across multiple instance families and zones; keep a small reserved baseline for the most critical job classes |

## Validation

The simulator in `simulator/` is a discrete-event model of the failure
mechanism, built with the Python standard library only:

- It generates one seeded job set (short retry-safe jobs and long
  stateful jobs) and runs both strategies against exactly that set.
- Spot jobs face an exponential interruption process; an interruption
  before completion fails the attempt, burns the minutes already spent,
  and retries after a short backoff.
- On-demand jobs are never interrupted.
- It reports failed attempts, retries, jobs given up, wall-clock
  makespan on a fixed number of runner slots, and a relative capacity
  cost that charges for wasted minutes too.

In the default run (200 jobs, seed 42), failed attempts drop from 62
(all Spot) to 14 (tiered), and makespan drops from about 324 minutes
to about 222 minutes, because long jobs stop re-running from zero.
Relative cost rises, which is the honest shape of the tradeoff: the
tiered design spends on-demand money only on the jobs that were
generating the failures. Full captured output and test results are in
`docs/validation.md`.

Run it yourself:

```bash
python3 simulator/simulate.py
python3 simulator/test_simulate.py   # or: python3 -m pytest simulator/
```

## Repository layout

```text
.
├── README.md                  # this case study
├── docs/
│   └── validation.md          # captured simulator output and test results
├── terraform/
│   └── main.tf                # EKS-side variables sketch for the two pools
├── k8s/
│   └── nodepools/
│       ├── spot-ci.yaml       # Karpenter NodePool + EC2NodeClass: Spot tier
│       └── ondemand-ci.yaml   # Karpenter NodePool + EC2NodeClass: on-demand tier
└── simulator/
    ├── simulate.py            # discrete-event strategy comparison
    └── test_simulate.py       # pytest-style tests, also runnable standalone
```

## Skills demonstrated

- **Amazon EKS and Karpenter**: NodePool and EC2NodeClass design,
  consolidation behavior, taints and labels as a placement contract.
- **Terraform**: infrastructure as code for the pool rollout, phased
  and reversible.
- **GitLab CI**: runner tags, retry behavior, and fleet-level
  reliability metrics for a self-hosted runner fleet.
- **SRE reliability practice**: root cause analysis that separates
  capacity noise from real failures, first-attempt success as a
  service-level indicator, blameless measurement before redesign.
- **Cost engineering**: keeping Spot savings where the risk is low,
  budgeting the on-demand tier, and pricing wasted retry minutes into
  the comparison instead of comparing sticker prices.

## Future enhancements

- Feed the simulator real job duration distributions and interruption
  rates exported from a CI system, instead of synthetic ranges.
- Model a third strategy: Spot with checkpointable jobs that resume
  instead of restarting, and find the duration where checkpointing
  beats on-demand pricing.
- Add a per-job-class cost report to the simulator output, so the
  short/long cutoff can be tuned from the model.
- Extend the Terraform sketch into a full module with the GitLab
  runner Helm values for both tiers.

## License

MIT, see `LICENSE`. The case study text and the simulator are original
work written for this portfolio. The production incident that motivated
the pattern is described in general terms only.
