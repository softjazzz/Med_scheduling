"""Timing for repeatable read-only API checks; never retry or discard a sample."""

from collections.abc import Callable
from statistics import quantiles
from time import perf_counter


def measure(
    operation: Callable[[], object],
    *,
    runs: int,
    warmup: int = 1,
    clock: Callable[[], float] = perf_counter,
) -> list[float]:
    if runs < 1 or warmup < 0:
        raise ValueError("runs must be positive and warmup must be non-negative")
    for _ in range(warmup):
        operation()
    samples = []
    for _ in range(runs):
        start = clock()
        operation()
        samples.append(clock() - start)
    return samples


def p95(samples: list[float]) -> float:
    """Keep the exclusive interpolation used by the original 20-sample test."""
    return quantiles(samples, n=20)[18]
