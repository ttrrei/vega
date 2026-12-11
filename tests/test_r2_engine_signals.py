"""R2.3 — construction-time signal validation (R2.4 lives in test_r2_config_example)."""

from __future__ import annotations

import time

import numpy as np
import pandas as pd
import pytest

from vega.engine import Rules, Signals, simulate
from vega.errors import BadSignal

N_BARS = 525_000


def _bypass_constructor(**fields: object) -> Signals:
    """Build a ``Signals`` without running ``__post_init__``."""
    sig = object.__new__(Signals)
    for name, value in fields.items():
        object.__setattr__(sig, name, value)
    return sig


def _bool_signals(n: int) -> Signals:
    entry_long = np.zeros(n, dtype=bool)
    entry_long[::200] = True
    exit_long = np.zeros(n, dtype=bool)
    exit_long[100::200] = True
    return Signals(
        entry_long=entry_long,
        entry_short=np.zeros(n, dtype=bool),
        exit_long=exit_long,
        exit_short=np.zeros(n, dtype=bool),
    )


def _synthetic_bars(n: int) -> pd.DataFrame:
    """Vectorised synthetic quotes (no Python loop over bars)."""
    rng = np.random.default_rng(20261211)
    mid = 1.1000 + np.cumsum(rng.normal(0.0, 1e-4, n))
    bid_o = mid - 1e-4
    ask_o = mid + 1e-4
    return pd.DataFrame({
        "time": pd.date_range("2020-01-01", periods=n, freq="5min", tz="UTC"),
        "bid_o": bid_o,
        "bid_l": bid_o - 1e-4,
        "ask_o": ask_o,
        "ask_h": ask_o + 1e-4,
    })


def test_signals_rejects_non_boolean_arrays_at_construction() -> None:
    """R2.3: a non-bool array must be rejected when ``Signals`` is built."""
    good = {
        "entry_short": np.zeros(2, dtype=bool),
        "exit_long": np.zeros(2, dtype=bool),
        "exit_short": np.zeros(2, dtype=bool),
    }
    with pytest.raises(BadSignal):
        Signals(entry_long=np.array([1.0, np.nan]), **good)

    # Every signal slot is validated.
    for slot in ("entry_long", "entry_short", "exit_long", "exit_short"):
        fields = {
            "entry_long": np.zeros(2, dtype=bool),
            "entry_short": np.zeros(2, dtype=bool),
            "exit_long": np.zeros(2, dtype=bool),
            "exit_short": np.zeros(2, dtype=bool),
        }
        fields[slot] = np.array([1.0, np.nan])
        with pytest.raises(BadSignal):
            Signals(**fields)

    # Boolean arrays still construct fine.
    ok = Signals(
        entry_long=np.array([True, False]),
        entry_short=np.zeros(2, dtype=bool),
        exit_long=np.zeros(2, dtype=bool),
        exit_short=np.zeros(2, dtype=bool),
    )
    assert ok.entry_long.dtype == np.bool_


def test_simulate_rejects_non_boolean_arrays_that_bypassed_the_constructor() -> None:
    """R2.3: ``simulate`` keeps its own dtype check as a second line of defence."""
    bars = pd.DataFrame({
        "time": pd.date_range("2024-01-02T10:00:00Z", periods=2, freq="5min", tz="UTC"),
        "bid_o": [99.8, 99.8],
        "bid_l": [99.5, 99.5],
        "ask_o": [100.0, 100.0],
        "ask_h": [100.2, 100.2],
    })
    bypassed = _bypass_constructor(
        entry_long=np.array([1.0, np.nan]),
        entry_short=np.zeros(2, dtype=bool),
        exit_long=np.zeros(2, dtype=bool),
        exit_short=np.zeros(2, dtype=bool),
        timeframe_minutes=5,
    )
    with pytest.raises(BadSignal):
        simulate(bars, bypassed, "EUR_USD", Rules())


def test_525k_bar_simulation_is_bit_identical_with_and_without_construction_validation() -> None:
    """R2.3: the construction-time check must not change any number nor the hot path."""
    bars = _synthetic_bars(N_BARS)
    sigs = _bool_signals(N_BARS)

    started = time.perf_counter()
    trades = simulate(bars, sigs, "EUR_USD", Rules())
    elapsed = time.perf_counter() - started

    # Same signals, but built without running ``__post_init__``.
    bypassed = _bypass_constructor(
        entry_long=sigs.entry_long,
        entry_short=sigs.entry_short,
        exit_long=sigs.exit_long,
        exit_short=sigs.exit_short,
        timeframe_minutes=sigs.timeframe_minutes,
    )
    trades_bypassed = simulate(bars, bypassed, "EUR_USD", Rules())

    assert len(trades) > 1000
    pd.testing.assert_frame_equal(trades, trades_bypassed, check_exact=True)
    for column in ("entry_price", "exit_price", "net_return", "max_adverse"):
        assert trades[column].to_numpy().tobytes() == trades_bypassed[column].to_numpy().tobytes()

    assert elapsed < 5.0, f"simulate over {N_BARS} bars took {elapsed:.3f}s"
