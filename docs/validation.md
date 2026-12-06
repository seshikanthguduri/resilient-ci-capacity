# Validation

This page holds the real, captured output of the simulator and its
tests, run locally with Python 3.12.3. Nothing here is hand-typed
summary: the blocks below are what the commands printed.

## Simulator output

Command:

```bash
python3 simulator/simulate.py
```

Output:

```text
CI capacity strategy simulation
jobs: 200 (about 60 long/stateful), runner slots: 12, seed: 42
Spot mean time to interruption: 50 min per node

strategy    failed  retries  gave up   makespan  rel. cost
----------------------------------------------------------
all-spot        62       62        0    323.6 m      966.2
tiered          14       14        0    222.3 m     2091.2

Tiered cuts failed attempts by 77 percent versus all-spot in this run.
Tiered relative cost is +116 percent versus all-spot (buys reliability with on-demand minutes for long jobs only).
```

Reading the numbers:

- **Failed attempts fall from 62 to 14 (77 percent fewer).** The
  remaining 14 are short jobs on Spot, where an interruption is a
  cheap retry rather than a lost half hour of work.
- **Makespan falls from 323.6 to 222.3 minutes.** Long jobs stop
  restarting from zero, so the whole batch finishes sooner even
  though the tiered run uses the same number of runner slots.
- **Relative cost rises from 966.2 to 2091.2 (about 116 percent
  higher).** That is the honest price of the fix in this model:
  on-demand minutes for the 30 percent of jobs that are long cost
  more than Spot minutes, even after counting the Spot minutes the
  all-spot strategy wastes on interrupted attempts. The case study
  argues this is money spent on the exact jobs that were generating
  the failures, and that pool-level CPU limits keep it bounded.
- **No job gives up in either strategy.** Retries eventually land,
  which matches the production symptom: pipelines went green in the
  end, but slowly and flakily.

## Test results

Command (standalone runner; the tests are also pytest compatible):

```bash
python3 simulator/test_simulate.py
```

Output:

```text
PASS test_ondemand_jobs_never_fail_from_interruption
PASS test_seeded_run_is_deterministic
PASS test_tiered_has_fewer_failures_than_all_spot
PASS test_all_jobs_complete_in_both_strategies
4 passed, 0 failed
```

Note: pytest was not installed in the environment where this was
captured, so the standalone runner was used. The same test functions
run unchanged under `python3 -m pytest simulator/` where pytest is
available. A repeated simulator run produces byte-identical output
(verified by checksum), which is what the determinism test asserts at
the result level.

## What the model does and does not prove

**What it does show**

- The failure mechanism is real and structural: with an exponential
  interruption process, failure probability grows with job duration,
  so a single mixed Spot pool concentrates its failures in exactly the
  longest, most expensive jobs.
- Tiering removes that mechanism for the jobs it hurts most, without
  giving up Spot pricing for the short-job majority.
- Retries are not free: the model charges for wasted minutes, which
  is why all-spot looks less cheap here than a sticker-price
  comparison suggests.

**What it does not show**

- It is not production telemetry. Job durations are synthetic ranges,
  the interruption rate is one configurable constant, and real fleets
  see correlated reclamation waves, queueing effects, cache warmth,
  and runner startup costs that this model leaves out.
- It does not prove the exact percentages for any real fleet. The
  77 percent figure belongs to this seeded run and these parameters.
  The directional claim (tiering removes most interruption failures
  and shortens makespan, at a bounded cost increase) is the result to
  take away, and it holds across the seed and job-count variations
  the flags allow.
- It says nothing about whether any specific employer's fleet behaves
  this way. The case study is a pattern, documented in general terms.
