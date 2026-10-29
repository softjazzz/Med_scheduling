"""Public timing helper contracts; deterministic clocks, no database or API mocks."""

from __future__ import annotations

import statistics

import pytest
import timing


def test_measure_excludes_warmup_and_keeps_all_ordered_samples() -> None:
    durations = iter([100.0, 1.0, 2.0])
    now = 0.0

    def operation() -> None:
        nonlocal now
        now += next(durations)

    samples = timing.measure(operation, runs=2, clock=lambda: now)

    assert samples == [1.0, 2.0]
    assert now == 103.0  # Exactly one warmup plus two measured calls.


def test_measure_preserves_outlier_and_median_uses_all_five_samples() -> None:
    durations = iter([100.0, 5.0, 1.0, 1000.0, 2.0, 3.0])
    now = 0.0

    def operation() -> None:
        nonlocal now
        now += next(durations)

    samples = timing.measure(operation, runs=5, clock=lambda: now)

    assert samples == [5.0, 1.0, 1000.0, 2.0, 3.0]
    assert statistics.median(samples) == 3.0


def test_p95_uses_the_existing_exclusive_interpolation() -> None:
    durations = iter([100.0, *range(1, 21)])
    now = 0.0

    def operation() -> None:
        nonlocal now
        now += next(durations)

    samples = timing.measure(operation, runs=20, clock=lambda: now)

    assert len(samples) == 20
    assert timing.p95(samples) == pytest.approx(19.95)


@pytest.mark.parametrize(("warmup", "durations"), [(0, [1.0, 2.0]), (2, [50.0, 90.0, 1.0, 2.0])])
def test_measure_respects_explicit_warmup_count(warmup: int, durations: list[float]) -> None:
    costs = iter(durations)
    now = 0.0

    def operation() -> None:
        nonlocal now
        now += next(costs)

    assert timing.measure(operation, runs=2, warmup=warmup, clock=lambda: now) == [1.0, 2.0]
    assert next(costs, None) is None


@pytest.mark.parametrize("fail_on", [1, 2])
@pytest.mark.parametrize("error_type", [AssertionError, RuntimeError])
def test_measure_propagates_the_original_warmup_or_sample_failure_without_retry(
    fail_on: int, error_type: type[Exception]
) -> None:
    error = error_type("synthetic failure")
    calls = 0

    def operation() -> None:
        nonlocal calls
        calls += 1
        if calls == fail_on:
            raise error

    with pytest.raises(error_type) as caught:
        timing.measure(operation, runs=5)

    assert caught.value is error
    assert calls == fail_on


@pytest.mark.parametrize(("runs", "warmup"), [(0, 1), (-1, 1), (1, -1)])
def test_measure_rejects_invalid_counts_before_calling_the_operation(
    runs: int, warmup: int
) -> None:
    calls = []

    with pytest.raises(ValueError):
        timing.measure(lambda: calls.append(True), runs=runs, warmup=warmup)

    assert calls == []
