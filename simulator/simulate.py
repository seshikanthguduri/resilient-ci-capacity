#!/usr/bin/env python3
"""Simulate CI job reliability on mixed Spot and on-demand EKS capacity.

This is a small discrete-event model of a pattern seen in production:
a self-hosted GitLab CI fleet running on Amazon EKS with Karpenter
managed nodes, where CI capacity was placed on EC2 Spot to cut cost.

Model summary
-------------
- A fixed set of CI jobs is generated once (seeded, so runs repeat).
  Each job is either "short" (retry-safe, a few minutes) or "long"
  (stateful or long running, tens of minutes).
- Jobs run on a fixed number of parallel runner slots.
- A job placed on Spot faces an interruption process: the time until
  its node is reclaimed is drawn from an exponential distribution.
  If the interruption lands before the job finishes, the job fails,
  waits a short backoff, and retries from the start.
- A job placed on on-demand capacity is never interrupted.
- Two strategies are compared:
    (a) all-spot: every job runs on Spot, retries absorb the failures.
    (b) tiered:  long jobs go to on-demand, short jobs stay on Spot.

The simulator reports, per strategy: failed attempts, retries,
wall-clock makespan, and a relative capacity cost (Spot node-minutes
are priced at a fraction of on-demand node-minutes, including the
minutes burned by failed attempts).

It models the failure mechanism, not production telemetry. Numbers
are illustrative of the tradeoff, not measurements of a real system.

Usage:
    python3 simulator/simulate.py
    python3 simulator/simulate.py --jobs 300 --seed 7
"""

from __future__ import annotations

import argparse
import heapq
import random
from dataclasses import dataclass

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Config:
    """Tunable knobs for one simulation run."""

    num_jobs: int = 200
    runner_slots: int = 12          # parallel jobs the fleet can run at once
    long_job_fraction: float = 0.30  # share of jobs that are long / stateful
    short_min_minutes: float = 1.0
    short_max_minutes: float = 8.0
    long_min_minutes: float = 15.0
    long_max_minutes: float = 45.0
    # Mean time to a Spot interruption for one node, in minutes.
    # 50 minutes means a 5 minute job has roughly a 10 percent chance of
    # being interrupted, and a 30 minute job roughly a 45 percent chance.
    spot_mean_minutes_to_interrupt: float = 50.0
    retry_backoff_minutes: float = 0.5
    max_attempts: int = 10          # safety cap so a job cannot loop forever
    spot_cost_per_minute: float = 0.30    # relative units
    ondemand_cost_per_minute: float = 1.00  # relative units


DEFAULT_CONFIG = Config()
DEFAULT_SEED = 42


# ---------------------------------------------------------------------------
# Job generation
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Job:
    job_id: int
    duration: float   # minutes of work needed, per attempt
    is_long: bool     # long / stateful jobs are the ones Spot hurts most


def generate_jobs(config: Config, seed: int) -> list[Job]:
    """Generate the job set once so both strategies face identical work."""
    rng = random.Random(seed)
    jobs: list[Job] = []
    for job_id in range(config.num_jobs):
        is_long = rng.random() < config.long_job_fraction
        if is_long:
            duration = rng.uniform(config.long_min_minutes, config.long_max_minutes)
        else:
            duration = rng.uniform(config.short_min_minutes, config.short_max_minutes)
        jobs.append(Job(job_id=job_id, duration=duration, is_long=is_long))
    return jobs


# ---------------------------------------------------------------------------
# Simulation core (discrete event, slot based)
# ---------------------------------------------------------------------------


@dataclass
class StrategyResult:
    strategy: str
    failed_attempts: int = 0
    retries: int = 0
    jobs_completed: int = 0
    jobs_given_up: int = 0
    makespan_minutes: float = 0.0
    spot_minutes: float = 0.0
    ondemand_minutes: float = 0.0
    # Cost counts every minute actually burned, including minutes
    # wasted on attempts that were interrupted partway through.
    # Filled in by _run, where the config (and prices) are known.
    relative_cost: float = 0.0


def _run(
    jobs: list[Job],
    placement: dict[int, str],
    config: Config,
    seed: int,
    strategy_name: str,
) -> StrategyResult:
    """Run one strategy.

    placement maps job_id -> "spot" or "ondemand".
    Events are (time, sequence, kind, job_id) on a heap; kinds are
    "finish" (job completed an attempt successfully) and "fail"
    (the node was interrupted mid-attempt).
    """
    rng = random.Random(seed)
    result = StrategyResult(strategy=strategy_name)

    attempts: dict[int, int] = {job.job_id: 0 for job in jobs}
    # Jobs waiting for a free slot: (ready_time, job_id)
    waiting: list[tuple[float, int]] = [(0.0, job.job_id) for job in jobs]
    heapq.heapify(waiting)
    events: list[tuple[float, int, str, int]] = []
    seq = 0
    free_slots = config.runner_slots
    now = 0.0
    job_by_id = {job.job_id: job for job in jobs}

    def start_attempt(job: Job, start_time: float) -> None:
        nonlocal seq
        attempts[job.job_id] += 1
        pool = placement[job.job_id]
        if pool == "spot":
            # Draw the time until this node is reclaimed.
            time_to_interrupt = rng.expovariate(
                1.0 / config.spot_mean_minutes_to_interrupt
            )
            if time_to_interrupt < job.duration:
                end = start_time + time_to_interrupt
                heapq.heappush(events, (end, seq, "fail", job.job_id))
                seq += 1
                result.spot_minutes += time_to_interrupt
                return
            result.spot_minutes += job.duration
        else:
            result.ondemand_minutes += job.duration
        heapq.heappush(events, (start_time + job.duration, seq, "finish", job.job_id))
        seq += 1

    while waiting or events:
        # Start as many waiting jobs as free slots and ready times allow.
        started = True
        while started:
            started = False
            if free_slots > 0 and waiting and waiting[0][0] <= now:
                _, job_id = heapq.heappop(waiting)
                free_slots -= 1
                start_attempt(job_by_id[job_id], now)
                started = True
        if not events:
            # Nothing running; jump the clock to the next ready job.
            now = waiting[0][0]
            continue
        # Advance the clock to the next event.
        now, _, kind, job_id = heapq.heappop(events)
        free_slots += 1
        if kind == "finish":
            result.jobs_completed += 1
            result.makespan_minutes = max(result.makespan_minutes, now)
        else:  # "fail": node interrupted mid-attempt
            result.failed_attempts += 1
            if attempts[job_id] >= config.max_attempts:
                result.jobs_given_up += 1
            else:
                result.retries += 1
                ready_at = now + config.retry_backoff_minutes
                heapq.heappush(waiting, (ready_at, job_id))

    result.relative_cost = (
        result.spot_minutes * config.spot_cost_per_minute
        + result.ondemand_minutes * config.ondemand_cost_per_minute
    )
    return result


def run_strategy(
    jobs: list[Job], strategy: str, config: Config, seed: int
) -> StrategyResult:
    """Run one named strategy: "all-spot" or "tiered"."""
    if strategy == "all-spot":
        placement = {job.job_id: "spot" for job in jobs}
    elif strategy == "tiered":
        placement = {
            job.job_id: ("ondemand" if job.is_long else "spot") for job in jobs
        }
    else:
        raise ValueError(f"unknown strategy: {strategy}")
    return _run(jobs, placement, config, seed, strategy)


def simulate(
    config: Config = DEFAULT_CONFIG, seed: int = DEFAULT_SEED
) -> list[StrategyResult]:
    """Generate one job set and run both strategies against it."""
    jobs = generate_jobs(config, seed)
    return [
        run_strategy(jobs, "all-spot", config, seed),
        run_strategy(jobs, "tiered", config, seed),
    ]


# ---------------------------------------------------------------------------
# Reporting
# ---------------------------------------------------------------------------


def format_results(results: list[StrategyResult], config: Config, seed: int) -> str:
    long_count = int(config.num_jobs * config.long_job_fraction)
    lines = [
        "CI capacity strategy simulation",
        f"jobs: {config.num_jobs} (about {long_count} long/stateful), "
        f"runner slots: {config.runner_slots}, seed: {seed}",
        f"Spot mean time to interruption: "
        f"{config.spot_mean_minutes_to_interrupt:.0f} min per node",
        "",
        f"{'strategy':<10} {'failed':>7} {'retries':>8} {'gave up':>8} "
        f"{'makespan':>10} {'rel. cost':>10}",
        "-" * 58,
    ]
    for r in results:
        lines.append(
            f"{r.strategy:<10} {r.failed_attempts:>7} {r.retries:>8} "
            f"{r.jobs_given_up:>8} {r.makespan_minutes:>8.1f} m "
            f"{r.relative_cost:>10.1f}"
        )
    if len(results) == 2:
        a, b = results
        if a.failed_attempts:
            drop = 100.0 * (a.failed_attempts - b.failed_attempts) / a.failed_attempts
            lines.append("")
            lines.append(
                f"Tiered cuts failed attempts by {drop:.0f} percent versus "
                f"all-spot in this run."
            )
        if a.relative_cost:
            rise = 100.0 * (b.relative_cost - a.relative_cost) / a.relative_cost
            lines.append(
                f"Tiered relative cost is {rise:+.0f} percent versus all-spot "
                f"(buys reliability with on-demand minutes for long jobs only)."
            )
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jobs", type=int, default=DEFAULT_CONFIG.num_jobs)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    args = parser.parse_args()
    config = Config(num_jobs=args.jobs)
    results = simulate(config, args.seed)
    print(format_results(results, config, args.seed))


if __name__ == "__main__":
    main()
