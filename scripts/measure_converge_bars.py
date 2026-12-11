#!/usr/bin/env python3
"""Measure how many bars every built-in Vega feature needs before it converges.

Why
===
Recursive indicators (EMA, Wilder-smoothed RSI/ATR/ADX, MACD) carry an
internal state: their value depends on every bar of history, and the
dependence decays geometrically instead of ending at the window edge.  A
feature that is "warm" (``warmup_bars``) can still be far away from its
asymptotic value, so a strategy can read a number that is still an artefact of
where the data started.  R4 (ruling A9) records that length as the
``converge_bars`` metadata of every feature.  It is metadata only: it never
enters ``feature_signature`` and never changes ``feature_set_id``.

Procedure
=========
1.  A synthetic random walk of ``--bars`` bars (default 120000) is generated.
    No network access and no market data are needed.  The walk has a small
    positive drift and a per-bar relative volatility of ``VOLATILITY``; the
    bar shape (``mid_o``/``mid_h``/``mid_l``/``mid_c``/``volume``) is what the
    engine itself consumes, so the measurement sees exactly the engine's
    numbers.
2.  The feature is computed once over the whole sample ("full history").
3.  The feature is then computed again over a *restarted* sample: the bars
    from ``--offset`` (default 20000) to the end, computed on their own, so
    the recursion starts from scratch at the offset.  The offset is far
    enough into the sample that the full-history value is already converged,
    so the two series can be compared bar by bar.
4.  Every bar of the restarted series is compared with the full-history value
    at the same bar.  The error of a recursive feature decays geometrically
    away from the restart, so the number of bars the feature needs is the
    last bar whose error is still at or above the threshold - the error has
    to stay below the threshold from that point onwards, touching it once is
    not enough.
5.  The whole measurement is repeated at several restart points and the
    *median* is reported: a single draw must not decide how long a feature
    needs, and the median is robust against one unusual restart.  The
    reported value is the number of bars of history a feature needs before
    its value has converged.

Thresholds
==========
* ``REL_TOL = 1e-12`` is the relative error threshold used for every
  feature whose value carries a recursive state.
* ``ABS_TOL = 1e-9`` is used **instead** for the sliding/oscillator metrics
  ``BBANDS``, ``CCI``, ``MFI`` and ``STOCH``.  Those TA-Lib outputs are built
  from running sums of squares / rolling mean-deviations, whose accumulation
  order depends on where the computation started; restarting the computation
  therefore leaves a rounding residue of roughly 1e-13..1e-11 that never
  decays.  A relative 1e-12 threshold is not reachable for them at all, so
  they are measured against the absolute threshold 1e-9 instead.

A feature whose value only depends on its own window (``SMA``, ``DONCHIAN``,
``BBANDS``, ``WILLR``, ...) has no transient: its value is exact as soon as
the window is full, and the measured ``converge_bars`` is that window size.

Usage
=====
    .venv/bin/python scripts/measure_converge_bars.py            # print the table
    .venv/bin/python scripts/measure_converge_bars.py --write     # write it back
    .venv/bin/python scripts/measure_converge_bars.py --only ema_24,rsi_6
"""

from __future__ import annotations

import argparse
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import numpy as np

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "src") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "src"))

from vega import config, features  # noqa: E402
from vega.schema import FeatureSpec  # noqa: E402

#: Number of synthetic bars.
DEFAULT_BARS = 120_000
#: Bars skipped before the measurement starts, so that the full-history value
#: is already converged and the comparison is not dominated by the start.
DEFAULT_OFFSET = 20_000
#: Distance between the restart points of the repeated measurements.
RESTART_STRIDE = 20_000
#: Number of restart points; the reported value is their median.
DEFAULT_RESTARTS = 5
#: Seed of the synthetic random walk (the script is fully deterministic).
DEFAULT_SEED = 20261211
#: Largest history window the search may report.
MAX_WINDOW = 40_000

#: Per-bar relative volatility of the synthetic walk (0.12%, i.e. roughly 30%
#: annualised for a 5-minute bar).
VOLATILITY = 1.2e-3
#: Per-bar drift of the synthetic walk (~16% per year, a mildly trending
#: market; a drift that large would inflate every oscillator).
DRIFT = 1.5e-6
#: Price the synthetic walk starts from.
START_PRICE = 100.0

#: Relative error threshold for features with a recursive state.
REL_TOL = 1e-12
#: Absolute error threshold for the metrics whose TA-Lib output has a
#: floating point noise floor (see the module docstring).
ABS_TOL = 1e-9
#: TA-Lib functions measured against the absolute threshold.
ABSOLUTE_TOL_FUNCS = frozenset({"BBANDS", "CCI", "MFI", "STOCH"})


@dataclass(frozen=True)
class Measurement:
    """Outcome of one feature measurement."""

    name: str
    converge_bars: int
    restarts: tuple[int, ...]
    max_error: float
    threshold: float
    absolute: bool


def synthetic_bars(n: int = DEFAULT_BARS, seed: int = DEFAULT_SEED) -> dict[str, np.ndarray]:
    """Build a deterministic synthetic random walk shaped like engine bars.

    ``mid_c`` is a log random walk with a small positive drift; ``mid_o`` is
    the previous close; ``mid_h``/``mid_l`` extend the bar with a random
    wick; ``volume`` is log-normal.  Every price stays finite and positive.
    """
    rng = np.random.default_rng(seed)
    steps = rng.normal(DRIFT, VOLATILITY, n)
    close = START_PRICE * np.exp(np.cumsum(steps))
    open_ = np.empty(n, dtype=np.float64)
    open_[0] = START_PRICE
    open_[1:] = close[:-1]
    wick = np.abs(rng.normal(0.0, 0.5 * VOLATILITY, n))
    high = np.maximum(open_, close) * (1.0 + wick)
    low = np.minimum(open_, close) * (1.0 - wick)
    volume = rng.lognormal(mean=10.0, sigma=0.5, size=n)
    return {
        "mid_o": open_,
        "mid_h": high,
        "mid_l": low,
        "mid_c": close,
        "volume": volume,
    }


def _func_name(spec: FeatureSpec) -> str:
    return str((spec.params or {}).get("func", "")).upper()


def _eval(spec: FeatureSpec, bars: dict[str, np.ndarray]) -> np.ndarray:
    """Evaluate one feature exactly as ``features.compute_table`` does."""
    return np.asarray(
        features._eval_talib_feature(
            spec,
            bars["mid_o"],
            bars["mid_h"],
            bars["mid_l"],
            bars["mid_c"],
            bars["volume"],
        ),
        dtype=np.float64,
    )


def _slice(bars: dict[str, np.ndarray], start: int, stop: int) -> dict[str, np.ndarray]:
    return {key: value[start:stop] for key, value in bars.items()}


def _error_series(
    spec: FeatureSpec,
    bars: dict[str, np.ndarray],
    full: np.ndarray,
    restart_at: int,
    *,
    absolute: bool,
) -> np.ndarray:
    """Error of a feature that was restarted at ``restart_at``, bar by bar.

    ``full`` holds the value the feature takes with the complete history; the
    restarted value only ever saw the bars from ``restart_at`` onwards.  The
    error of a recursive feature decays geometrically away from the restart.
    """
    window = _eval(spec, _slice(bars, restart_at, len(full)))
    reference = full[restart_at:]
    difference = np.abs(window - reference)
    if absolute:
        return difference
    with np.errstate(divide="ignore", invalid="ignore"):
        return difference / np.abs(reference)


def _converged_at(
    error: np.ndarray,
    threshold: float,
) -> tuple[int, float]:
    """First bar from which the error stays below ``threshold``.

    Returns the index of that bar and the worst error from there on.  The
    *last* violation is used, not the first crossing: an error that dips
    below the threshold and rises again has not converged.
    """
    violations = np.nonzero(~(error < threshold))[0]
    first_ok = int(violations[-1]) + 1 if violations.size else 0
    tail = error[first_ok:]
    worst = float(np.max(tail)) if tail.size else 0.0
    return first_ok, worst


def measure_feature(
    spec: FeatureSpec,
    bars: dict[str, np.ndarray],
    *,
    offset: int = DEFAULT_OFFSET,
    rel_tol: float = REL_TOL,
    abs_tol: float = ABS_TOL,
    restarts: int = DEFAULT_RESTARTS,
    max_window: int = MAX_WINDOW,
) -> Measurement:
    """Measure how many bars ``spec`` needs before its value has converged."""
    absolute = _func_name(spec) in ABSOLUTE_TOL_FUNCS
    threshold = abs_tol if absolute else rel_tol

    full = _eval(spec, bars)
    total = len(full)

    lengths: list[int] = []
    errors: list[np.ndarray] = []
    for index in range(max(1, restarts)):
        restart_at = offset + index * RESTART_STRIDE
        if restart_at >= total:
            break
        error = _error_series(spec, bars, full, restart_at, absolute=absolute)
        first_ok, _ = _converged_at(error, threshold)
        lengths.append(first_ok + 1)
        errors.append(error)

    if not lengths:
        raise ValueError(f"feature '{spec.name}': no room left for a restart")

    converge = int(round(float(np.median(lengths))))
    if converge > max_window:
        converge = max_window
    # The worst error that is still tolerated after the reported convergence
    # point, taken over the restarts (the median restart decides).
    tails = [float(np.max(err[max(0, converge - 1) :])) for err in errors if err.size]
    max_error = float(np.median(tails)) if tails else 0.0
    return Measurement(spec.name, converge, tuple(lengths), max_error, threshold, absolute)


def _builtin_specs() -> list[FeatureSpec]:
    """The built-in feature registry, straight from the repo YAML."""
    return features._load_yaml_specs(config.builtin_features_dir())


def write_converge_bars(path: Path, values: dict[str, int]) -> None:
    """Write the measured ``converge_bars`` back into the feature YAML.

    The file is edited line by line so that every other byte of the registry
    (comments, ordering, formatting) is preserved.
    """
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    out: list[str] = []
    current: str | None = None
    for line in lines:
        name_match = re.match(r"^\s*-\s+name:\s*(\S+)\s*$", line)
        if name_match:
            current = name_match.group(1)
        if re.match(r"^\s*converge_bars:", line):
            continue  # rewritten below
        out.append(line)
        warmup_match = re.match(r"^(\s*)warmup_bars:\s*(\d+)\s*$", line)
        if warmup_match and current is not None and current in values:
            out.append(f"{warmup_match.group(1)}converge_bars: {values[current]}\n")
    path.write_text("".join(out), encoding="utf-8")


def _print_table(measurements: list[Measurement]) -> None:
    header = (
        f"{'feature':<24}{'converge_bars':>15}{'restarts':>16}"
        f"{'max_error':>13}{'threshold':>12}  metric"
    )
    print(header)
    print("-" * len(header))
    for m in measurements:
        kind = "absolute" if m.absolute else "relative"
        spread = f"{min(m.restarts)}..{max(m.restarts)}"
        print(
            f"{m.name:<24}{m.converge_bars:>15d}{spread:>16}"
            f"{m.max_error:>13.3e}{m.threshold:>12.1e}  {kind}"
        )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--bars", type=int, default=DEFAULT_BARS)
    parser.add_argument("--offset", type=int, default=DEFAULT_OFFSET)
    parser.add_argument("--seed", type=int, default=DEFAULT_SEED)
    parser.add_argument("--rel-tol", type=float, default=REL_TOL)
    parser.add_argument("--abs-tol", type=float, default=ABS_TOL)
    parser.add_argument("--max-window", type=int, default=MAX_WINDOW)
    parser.add_argument(
        "--restarts",
        type=int,
        default=DEFAULT_RESTARTS,
        help="number of restart points; the median of their results is reported",
    )
    parser.add_argument(
        "--only",
        default="",
        help="comma separated feature names to measure (default: all built-ins)",
    )
    parser.add_argument(
        "--yaml",
        type=Path,
        default=REPO_ROOT / "features" / "builtin_talib.yaml",
        help="feature YAML to read from and to write back into",
    )
    parser.add_argument(
        "--write",
        action="store_true",
        help="write the measured converge_bars into the feature YAML",
    )
    args = parser.parse_args(argv)

    specs = _builtin_specs()
    wanted = {name.strip() for name in args.only.split(",") if name.strip()}
    if wanted:
        specs = [spec for spec in specs if spec.name in wanted]
    if not specs:
        print("no features selected", file=sys.stderr)
        return 1

    bars = synthetic_bars(n=args.bars, seed=args.seed)
    measurements: list[Measurement] = []
    for spec in specs:
        measurement = measure_feature(
            spec,
            bars,
            offset=args.offset,
            rel_tol=args.rel_tol,
            abs_tol=args.abs_tol,
            restarts=args.restarts,
            max_window=args.max_window,
        )
        measurements.append(measurement)
        print(
            f"measured {measurement.name:<24} converge_bars={measurement.converge_bars}"
            f"  max_error={measurement.max_error:.3e}",
            file=sys.stderr,
        )

    _print_table(measurements)

    if args.write:
        values = {m.name: m.converge_bars for m in measurements}
        write_converge_bars(args.yaml, values)
        print(f"wrote {len(values)} converge_bars values into {args.yaml}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
