from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from vega.engine import TRADES_COLUMNS, Rules, Signals, simulate
from vega.errors import (
    BadPrice,
    BadSignal,
    DuplicateTime,
    LengthMismatch,
    MissingQuoteColumns,
    UnsortedBars,
)


def _make_bars(rows: list[dict[str, float]], start: str = "2024-01-02T10:00:00Z", freq: str = "5min") -> pd.DataFrame:
    times = pd.date_range(start=start, periods=len(rows), freq=freq, tz="UTC")
    df = pd.DataFrame(rows)
    df.insert(0, "time", times)
    return df


def _make_signals(
    n: int,
    *,
    entry_long: list[int] | None = None,
    entry_short: list[int] | None = None,
    exit_long: list[int] | None = None,
    exit_short: list[int] | None = None,
    timeframe_minutes: int = 5,
) -> Signals:
    def _mask(indices: list[int] | None) -> np.ndarray:
        arr = np.zeros(n, dtype=bool)
        if indices:
            arr[indices] = True
        return arr

    return Signals(
        entry_long=_mask(entry_long),
        entry_short=_mask(entry_short),
        exit_long=_mask(exit_long),
        exit_short=_mask(exit_short),
        timeframe_minutes=timeframe_minutes,
    )


def test_engine_long_stop_gap() -> None:
    bars = _make_bars([
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
        {"bid_o": 99.9, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.3},
        {"bid_o": 97.5, "bid_l": 97.0, "ask_o": 97.7, "ask_h": 98.0},
    ])
    sigs = _make_signals(len(bars), entry_long=[0])
    trades = simulate(bars, sigs, "EUR_USD", Rules())

    assert list(trades.columns) == TRADES_COLUMNS
    assert len(trades) == 1
    row = trades.iloc[0]
    assert row["instrument"] == "EUR_USD"
    assert row["side"] == "long"
    assert row["signal_time"] == pd.Timestamp("2024-01-02T10:05:00Z")
    assert row["entry_time"] == pd.Timestamp("2024-01-02T10:05:00Z")
    assert row["entry_price"] == pytest.approx(100.0)
    assert row["exit_time"] == pd.Timestamp("2024-01-02T10:10:00Z")
    assert row["exit_price"] == pytest.approx(97.5)
    assert row["exit_reason"] == "stop_gap"
    assert row["net_return"] == pytest.approx(-0.025)
    assert row["max_adverse"] == pytest.approx(0.025)  # closing bar bid_l=97.0 excluded
    assert row["bars_held"] == 1


def test_engine_long_intraday_stop_loss() -> None:
    bars = _make_bars([
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
        {"bid_o": 99.8, "bid_l": 99.0, "ask_o": 100.0, "ask_h": 100.3},
        {"bid_o": 99.2, "bid_l": 97.2, "ask_o": 99.4, "ask_h": 99.6},
    ])
    sigs = _make_signals(len(bars), entry_long=[0])
    trades = simulate(bars, sigs, "EUR_USD", Rules())

    assert len(trades) == 1
    row = trades.iloc[0]
    assert row["exit_reason"] == "stop_loss"
    assert row["exit_price"] == pytest.approx(98.0)
    assert row["net_return"] == pytest.approx(-0.02)
    assert row["max_adverse"] == pytest.approx(0.02)
    assert row["bars_held"] == 2


def test_engine_short_quotes_gap_and_intraday_and_structure_exit() -> None:
    # 1) short gap stop: enter at bid_o=100.0, stop=102.0, next bar ask_o=102.5 -> stop_gap
    bars_gap = _make_bars([
        {"bid_o": 100.0, "bid_l": 99.8, "ask_o": 100.2, "ask_h": 100.4},
        {"bid_o": 100.0, "bid_l": 99.7, "ask_o": 100.2, "ask_h": 100.5},
        {"bid_o": 102.3, "bid_l": 102.0, "ask_o": 102.5, "ask_h": 103.0},
    ])
    t_gap = simulate(bars_gap, _make_signals(3, entry_short=[0]), "USD_JPY", Rules())
    assert len(t_gap) == 1
    assert t_gap.iloc[0]["side"] == "short"
    assert t_gap.iloc[0]["entry_price"] == pytest.approx(100.0)
    assert t_gap.iloc[0]["exit_price"] == pytest.approx(102.5)
    assert t_gap.iloc[0]["exit_reason"] == "stop_gap"
    assert t_gap.iloc[0]["net_return"] == pytest.approx(-0.025)
    assert t_gap.iloc[0]["max_adverse"] == pytest.approx(0.025)
    assert t_gap.iloc[0]["bars_held"] == 1

    # 2) short intraday stop + structure exit
    bars_mix = _make_bars([
        {"bid_o": 100.0, "bid_l": 99.8, "ask_o": 100.2, "ask_h": 100.4},
        {"bid_o": 100.0, "bid_l": 99.5, "ask_o": 100.2, "ask_h": 102.8},  # intraday stop on entry bar
        {"bid_o": 100.0, "bid_l": 99.0, "ask_o": 100.2, "ask_h": 101.0},  # signal at bar 1 close enters here
        {"bid_o": 98.0, "bid_l": 97.5, "ask_o": 98.2, "ask_h": 98.5},    # structure exit at bar 3 open
    ])
    sigs_mix = _make_signals(4, entry_short=[0, 1], exit_short=[2])
    t_mix = simulate(bars_mix, sigs_mix, "USD_JPY", Rules())
    assert len(t_mix) == 2

    r0 = t_mix.iloc[0]
    assert r0["exit_reason"] == "stop_loss"
    assert r0["exit_price"] == pytest.approx(102.0)
    assert r0["net_return"] == pytest.approx(-0.02)
    assert r0["max_adverse"] == pytest.approx(0.02)
    assert r0["bars_held"] == 1

    r1 = t_mix.iloc[1]
    assert r1["exit_reason"] == "structure_exit"
    assert r1["entry_price"] == pytest.approx(100.0)
    assert r1["exit_price"] == pytest.approx(98.2)
    assert r1["net_return"] == pytest.approx(1.0 - 98.2 / 100.0)
    assert r1["max_adverse"] == pytest.approx(0.01)  # bar 2 ask_h=101.0; bar 3 ask_h=98.5 excluded
    assert r1["bars_held"] == 1


def test_engine_structure_exit_overridden_by_stop_gap() -> None:
    bars = _make_bars([
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
        {"bid_o": 99.0, "bid_l": 98.5, "ask_o": 100.0, "ask_h": 100.1},
        {"bid_o": 97.5, "bid_l": 97.0, "ask_o": 97.8, "ask_h": 98.0},
    ])
    sigs = _make_signals(3, entry_long=[0], exit_long=[1])
    trades = simulate(bars, sigs, "EUR_USD", Rules())
    assert len(trades) == 1
    assert trades.iloc[0]["exit_reason"] == "stop_gap"
    assert trades.iloc[0]["exit_price"] == pytest.approx(97.5)
    assert trades.iloc[0]["bars_held"] == 1


def test_engine_entry_bar_intraday_stop_overrides_exit_signal_and_gap_stop_on_entry_bar() -> None:
    # Intraday stop on entry bar + exit_long=True -> stop_loss wins
    bars_sl = _make_bars([
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
        {"bid_o": 99.5, "bid_l": 97.9, "ask_o": 100.0, "ask_h": 100.2},
        {"bid_o": 99.0, "bid_l": 98.8, "ask_o": 99.2, "ask_h": 99.4},
    ])
    t_sl = simulate(bars_sl, _make_signals(3, entry_long=[0], exit_long=[1]), "EUR_USD", Rules())
    assert len(t_sl) == 1
    assert t_sl.iloc[0]["entry_time"] == t_sl.iloc[0]["exit_time"]
    assert t_sl.iloc[0]["exit_reason"] == "stop_loss"
    assert t_sl.iloc[0]["bars_held"] == 1

    # Wide spread on entry bar triggers open stop_gap immediately with bars_held=0
    bars_gap = _make_bars([
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
        {"bid_o": 97.5, "bid_l": 97.0, "ask_o": 100.0, "ask_h": 100.2},
    ])
    t_gap = simulate(bars_gap, _make_signals(2, entry_long=[0]), "EUR_USD", Rules())
    assert len(t_gap) == 1
    assert t_gap.iloc[0]["exit_reason"] == "stop_gap"
    assert t_gap.iloc[0]["exit_price"] == pytest.approx(97.5)
    assert t_gap.iloc[0]["bars_held"] == 0
    assert t_gap.iloc[0]["max_adverse"] == pytest.approx(0.025)


def test_engine_conflict_same_bar_skipped_and_reentry_on_exit_bar() -> None:
    bars = _make_bars([
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},  # 0: both long & short -> skip
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},  # 1: entry_long=True
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},  # 2: enter long; exit_long=True & repeated entry ignored
        {"bid_o": 101.0, "bid_l": 100.8, "ask_o": 101.2, "ask_h": 101.5},  # 3: structure_exit at 101.0; entry_short=True at close!
        {"bid_o": 102.0, "bid_l": 101.5, "ask_o": 102.2, "ask_h": 104.5},  # 4: enter short at 102.0, intraday stop at 104.04; entry_long=True at close!
        {"bid_o": 100.0, "bid_l": 99.5, "ask_o": 100.2, "ask_h": 100.5},  # 5: enter long at 100.2; exit_long=True
        {"bid_o": 101.2, "bid_l": 101.0, "ask_o": 101.4, "ask_h": 101.6},  # 6: structure_exit at 101.2; last bar entry ignored
    ])
    sigs = _make_signals(
        7,
        entry_long=[0, 1, 2, 4, 6],
        entry_short=[0, 3],
        exit_long=[2, 5],
    )
    trades = simulate(bars, sigs, "EUR_USD", Rules())
    assert len(trades) == 3
    assert list(trades["side"]) == ["long", "short", "long"]
    assert list(trades["exit_reason"]) == ["structure_exit", "stop_loss", "structure_exit"]
    assert trades.iloc[0]["entry_time"] == bars["time"].iloc[2]
    assert trades.iloc[0]["exit_time"] == bars["time"].iloc[3]
    assert trades.iloc[1]["entry_time"] == bars["time"].iloc[4]
    assert trades.iloc[1]["exit_time"] == bars["time"].iloc[4]
    assert trades.iloc[2]["entry_time"] == bars["time"].iloc[5]
    assert trades.iloc[2]["exit_time"] == bars["time"].iloc[6]


def test_engine_drops_last_bar_queued_entry_and_unclosed_trade() -> None:
    bars = _make_bars([
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
    ])
    # Open on bar 1, never closed -> dropped
    t_open = simulate(bars, _make_signals(2, entry_long=[0]), "EUR_USD", Rules())
    assert list(t_open.columns) == TRADES_COLUMNS
    assert len(t_open) == 0

    # Queued on last bar -> dropped
    t_last = simulate(bars, _make_signals(2, entry_long=[1]), "EUR_USD", Rules())
    assert list(t_last.columns) == TRADES_COLUMNS
    assert len(t_last) == 0


def test_engine_max_adverse_structure_exit_with_drawdown_then_recovery() -> None:
    bars = _make_bars([
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
        {"bid_o": 99.8, "bid_l": 99.0, "ask_o": 100.0, "ask_h": 100.2},  # entry 100.0, low 99.0 (1%)
        {"bid_o": 99.5, "bid_l": 98.5, "ask_o": 99.7, "ask_h": 101.0},  # low 98.5 (1.5%), exit signal
        {"bid_o": 102.0, "bid_l": 95.0, "ask_o": 102.2, "ask_h": 102.5},  # open exit 102.0; bid_l=95.0 excluded
    ])
    trades = simulate(bars, _make_signals(4, entry_long=[0], exit_long=[2]), "EUR_USD", Rules())
    assert len(trades) == 1
    row = trades.iloc[0]
    assert row["exit_reason"] == "structure_exit"
    assert row["net_return"] == pytest.approx(0.02)
    assert row["max_adverse"] == pytest.approx(0.015)
    assert row["bars_held"] == 2


def test_engine_does_not_box_a_timestamp_per_bar(monkeypatch: pytest.MonkeyPatch) -> None:
    """The matching loop must not index the bar clock once per bar (S1)."""
    rows = [
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
        {"bid_o": 99.9, "bid_l": 99.6, "ask_o": 100.1, "ask_h": 100.3},
    ] * 1000
    bars = _make_bars(rows)
    sigs = _make_signals(len(bars), entry_long=[0, 1000], exit_long=[10, 1010])

    original_getitem = pd.Index.__getitem__
    calls = {"n": 0}

    def _counting_getitem(self, key):
        calls["n"] += 1
        return original_getitem(self, key)

    monkeypatch.setattr(pd.Index, "__getitem__", _counting_getitem)
    trades = simulate(bars, sigs, "EUR_USD", Rules())
    monkeypatch.undo()

    assert len(trades) == 2
    # Clock boxing must scale with the number of recorded trades, not with bars.
    assert calls["n"] <= 4 * len(trades) + 50


def test_engine_timestamps_keep_source_bar_clock() -> None:
    """Trade timestamps must stay exactly on the source bar grid (S1)."""
    bars = _make_bars([
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
        {"bid_o": 100.5, "bid_l": 100.4, "ask_o": 100.7, "ask_h": 100.8},
    ])
    trades = simulate(bars, _make_signals(3, entry_long=[0], exit_long=[1]), "EUR_USD", Rules())
    row = trades.iloc[0]
    assert row["entry_time"] == bars["time"].iloc[1]
    assert row["exit_time"] == bars["time"].iloc[2]
    assert row["signal_time"] == bars["time"].iloc[1]


def test_engine_input_validation_and_determinism() -> None:
    valid_bars = _make_bars([
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
        {"bid_o": 101.0, "bid_l": 100.8, "ask_o": 101.2, "ask_h": 101.4},
    ])
    sigs = _make_signals(3, entry_long=[0], exit_long=[1])

    # Missing quote column
    with pytest.raises(MissingQuoteColumns):
        simulate(valid_bars.drop(columns=["ask_h"]), sigs, "EUR_USD", Rules())

    # Length mismatch
    with pytest.raises(LengthMismatch):
        simulate(valid_bars, _make_signals(2, entry_long=[0]), "EUR_USD", Rules())

    # Unsorted bars
    unsorted = valid_bars.iloc[[1, 0, 2]].reset_index(drop=True)
    with pytest.raises(UnsortedBars):
        simulate(unsorted, sigs, "EUR_USD", Rules())

    # Duplicate time
    dup = valid_bars.copy()
    dup.loc[1, "time"] = dup.loc[0, "time"]
    with pytest.raises(DuplicateTime):
        simulate(dup, sigs, "EUR_USD", Rules())

    # Bad price: NaN in bid_l must fail fast instead of silently skipping stop loss
    nan_bars = valid_bars.copy()
    nan_bars.loc[2, "bid_l"] = np.nan
    with pytest.raises(BadPrice):
        simulate(nan_bars, sigs, "EUR_USD", Rules())

    # Non-positive price
    zero_bars = valid_bars.copy()
    zero_bars.loc[0, "bid_o"] = 0.0
    with pytest.raises(BadPrice):
        simulate(zero_bars, sigs, "EUR_USD", Rules())

    # Determinism
    t1 = simulate(valid_bars, sigs, "EUR_USD", Rules())
    t2 = simulate(valid_bars, sigs, "EUR_USD", Rules())
    pd.testing.assert_frame_equal(t1, t2)


def test_engine_rejects_non_boolean_signal_arrays() -> None:
    """Non-boolean signals must fail fast: ``bool(NaN)`` is True (S3, R2.3)."""
    bars = _make_bars([
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
        {"bid_o": 99.8, "bid_l": 99.5, "ask_o": 100.0, "ask_h": 100.2},
    ])
    # R2.3: the rejection now happens when the Signals object is built.
    with pytest.raises(BadSignal):
        Signals(
            entry_long=np.array([1.0, np.nan]),
            entry_short=np.zeros(2, dtype=bool),
            exit_long=np.zeros(2, dtype=bool),
            exit_short=np.zeros(2, dtype=bool),
        )

    # ``simulate`` keeps its own dtype check as a second line of defence, so a
    # Signals built without running ``__post_init__`` is still rejected.
    bypassed = object.__new__(Signals)
    for name, value in (
        ("entry_long", np.array([1.0, np.nan])),
        ("entry_short", np.zeros(2, dtype=bool)),
        ("exit_long", np.zeros(2, dtype=bool)),
        ("exit_short", np.zeros(2, dtype=bool)),
        ("timeframe_minutes", 5),
    ):
        object.__setattr__(bypassed, name, value)
    with pytest.raises(BadSignal):
        simulate(bars, bypassed, "EUR_USD", Rules())
