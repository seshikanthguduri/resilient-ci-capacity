#!/usr/bin/env python3
"""Tests for simulate.py.

Runs under pytest, or standalone with no test framework installed:

    python3 simulator/test_simulate.py
    python3 -m pytest simulator/test_simulate.py
"""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from simulate import Config, generate_jobs, run_strategy, simulate, DEFAULT_SEED


def test_ondemand_jobs_never_fail_from_interruption():
    """Jobs placed on on-demand capacity are never interrupted."""
    config = Config(num_jobs=60)
    jobs = generate_jobs(config, seed=DEFAULT_SEED)
    # Force every job onto on-demand by using the tiered code path with
    # a placement override: simplest is a config where all jobs count
    # as long, so "tiered" sends everything to on-demand.
    all_long = Config(num_jobs=60, long_job_fraction=1.0)
    jobs = generate_jobs(all_long, seed=DEFAULT_SEED)
    assert all(job.is_long for job in jobs)
    result = run_strategy(jobs, "tiered", all_long, seed=DEFAULT_SEED)
    assert result.failed_attempts == 0
    assert result.retries == 0
    assert result.jobs_completed == all_long.num_jobs


def test_seeded_run_is_deterministic():
    """Same seed, same job set, same results, every time."""
    first = simulate(Config(), seed=DEFAULT_SEED)
    second = simulate(Config(), seed=DEFAULT_SEED)
    assert first == second


def test_tiered_has_fewer_failures_than_all_spot():
    """Under the default seed, tiering removes most interruption failures."""
    results = simulate(Config(), seed=DEFAULT_SEED)
    by_name = {r.strategy: r for r in results}
    assert by_name["all-spot"].failed_attempts > 0
    assert by_name["tiered"].failed_attempts < by_name["all-spot"].failed_attempts


def test_all_jobs_complete_in_both_strategies():
    """Retries eventually land: nothing is left unfinished or given up."""
    results = simulate(Config(), seed=DEFAULT_SEED)
    for result in results:
        assert result.jobs_completed == Config().num_jobs
        assert result.jobs_given_up == 0


def _run_standalone() -> int:
    tests = [
        test_ondemand_jobs_never_fail_from_interruption,
        test_seeded_run_is_deterministic,
        test_tiered_has_fewer_failures_than_all_spot,
        test_all_jobs_complete_in_both_strategies,
    ]
    failures = 0
    for test in tests:
        try:
            test()
        except AssertionError as exc:
            failures += 1
            print(f"FAIL {test.__name__}: {exc}")
        else:
            print(f"PASS {test.__name__}")
    print(f"{len(tests) - failures} passed, {failures} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(_run_standalone())
