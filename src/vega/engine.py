"""Pure deterministic Bid/Ask trade execution engine."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from vega.errors import (
    BadPrice,
    BadSignal,
    DuplicateTime,
    LengthMismatch,
    MissingQuoteColumns,
    UnsortedBars,
)

REQUIRED_QUOTE_COLUMNS = ("bid_o", "bid_l", "ask_o", "ask_h")
ENGINE_VERSION = "1"
#: Nanoseconds per unit of the bar clock (pandas DatetimeIndex resolutions).
_TIME_UNIT_NS = {"s": 1_000_000_000, "ms": 1_000_000, "us": 1_000, "ns": 1}
TRADES_COLUMNS = [
    "instrument",
    "side",
    "signal_time",
    "entry_time",
    "entry_price",
    "exit_time",
    "exit_price",
    "exit_reason",
    "net_return",
    "max_adverse",
    "bars_held",
]


@dataclass(frozen=True)
class Rules:
    """Engine execution constants."""

    stop_loss_pct: float = 0.02


def _check_bool_dtype(name: str, arr: np.ndarray) -> None:
    """Raise ``BadSignal`` unless ``arr`` holds booleans (O(1) dtype probe)."""
    values = np.asarray(arr)
    if values.dtype != np.bool_:
        # A non-boolean array would be silently coerced (``bool(NaN)`` is
        # True), turning an unknown signal into a real entry.
        raise BadSignal(
            f"Signal {name} must be a boolean array, got dtype {values.dtype}"
        )


@dataclass(frozen=True)
class Signals:
    """Compiled boolean entry/exit arrays aligned to bars."""

    entry_long: np.ndarray
    entry_short: np.ndarray
    exit_long: np.ndarray
    exit_short: np.ndarray
    timeframe_minutes: int = 5

    def __post_init__(self) -> None:
        """Reject non-boolean signal arrays at construction time (R2.3).

        A non-boolean array would be silently coerced (``bool(NaN)`` is
        True), turning an unknown signal into a real entry.  ``simulate``
        re-checks the dtypes as a second line of defence.
        """
        for name, arr in (
            ("entry_long", self.entry_long),
            ("entry_short", self.entry_short),
            ("exit_long", self.exit_long),
            ("exit_short", self.exit_short),
        ):
            _check_bool_dtype(name, arr)


def _empty_trades() -> pd.DataFrame:
    # These dtypes must match a real trade row exactly: an `object` column is
    # written to parquet as `null`, which would break schema comparability.
    return pd.DataFrame({
        "instrument": pd.Series(dtype="str"),
        "side": pd.Series(dtype="str"),
        "signal_time": pd.Series(dtype="datetime64[us, UTC]"),
        "entry_time": pd.Series(dtype="datetime64[us, UTC]"),
        "entry_price": pd.Series(dtype="float64"),
        "exit_time": pd.Series(dtype="datetime64[us, UTC]"),
        "exit_price": pd.Series(dtype="float64"),
        "exit_reason": pd.Series(dtype="str"),
        "net_return": pd.Series(dtype="float64"),
        "max_adverse": pd.Series(dtype="float64"),
        "bars_held": pd.Series(dtype="int64"),
    })


def _validate_inputs(
    bars: pd.DataFrame, signals: Signals
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, str]:
    missing = [c for c in ("time", *REQUIRED_QUOTE_COLUMNS) if c not in bars.columns]
    if missing:
        raise MissingQuoteColumns(f"Missing required quote columns: {missing}")

    n = len(bars)
    for name, arr in (
        ("entry_long", signals.entry_long),
        ("entry_short", signals.entry_short),
        ("exit_long", signals.exit_long),
        ("exit_short", signals.exit_short),
    ):
        if len(arr) != n:
            raise LengthMismatch(f"Signal {name} length {len(arr)} != bars length {n}")
        # Second line of defence: ``Signals.__post_init__`` already rejected
        # non-boolean arrays, but a Signals built without it must fail here.
        _check_bool_dtype(name, arr)

    times = pd.to_datetime(bars["time"], utc=True)
    if times.isna().any():
        raise UnsortedBars("Bars contain NaT timestamps")

    times_index = pd.DatetimeIndex(times)
    if times_index.unit not in _TIME_UNIT_NS:
        times_index = times_index.as_unit("ns")
    times_i8 = times_index.asi8
    if n > 1:
        diffs = np.diff(times_i8)
        if np.any(diffs < 0):
            raise UnsortedBars("Bars time column must be strictly ascending")
        if np.any(diffs == 0) or len(np.unique(times_i8)) != n:
            raise DuplicateTime("Bars time column contains duplicate timestamps")

    bid_o = bars["bid_o"].to_numpy(dtype=np.float64, copy=False)
    bid_l = bars["bid_l"].to_numpy(dtype=np.float64, copy=False)
    ask_o = bars["ask_o"].to_numpy(dtype=np.float64, copy=False)
    ask_h = bars["ask_h"].to_numpy(dtype=np.float64, copy=False)

    for col_name, arr in (("bid_o", bid_o), ("bid_l", bid_l), ("ask_o", ask_o), ("ask_h", ask_h)):
        if not np.isfinite(arr).all() or np.any(arr <= 0.0):
            raise BadPrice(f"Non-finite or non-positive price in {col_name}")

    return bid_o, bid_l, ask_o, ask_h, np.asarray(times_i8, dtype=np.int64), times_index.unit


def simulate(bars: pd.DataFrame, signals: Signals, instrument: str, rules: Rules = Rules()) -> pd.DataFrame:
    """Simulate Bid/Ask trade execution for a single instrument."""
    bid_o, bid_l, ask_o, ask_h, times_i8, time_unit = _validate_inputs(bars, signals)
    n = len(bars)
    if n == 0:
        return _empty_trades()

    entry_long = np.asarray(signals.entry_long, dtype=bool)
    entry_short = np.asarray(signals.entry_short, dtype=bool)
    exit_long = np.asarray(signals.exit_long, dtype=bool)
    exit_short = np.asarray(signals.exit_short, dtype=bool)
    tf_delta = int(pd.Timedelta(minutes=signals.timeframe_minutes).value) // _TIME_UNIT_NS[time_unit]

    def _ts(value_i8: int) -> pd.Timestamp:
        """Rebuild a UTC Timestamp from the raw integer clock (only on record)."""
        return pd.Timestamp(value_i8, unit=time_unit, tz="UTC")

    records: list[dict[str, object]] = []
    pending_entry: str | None = None
    pending_signal_time: int | None = None
    pending_exit = False

    in_pos = False
    side = ""
    signal_time: int | None = None
    entry_time: int | None = None
    entry_price = 0.0
    stop_price = 0.0
    worst_quote = 0.0
    bars_held = 0

    def _close_trade(exit_i8: int, exit_px: float, reason: str) -> None:
        nonlocal in_pos, pending_exit
        if side == "long":
            net_ret = exit_px / entry_price - 1.0
            final_worst = min(worst_quote, exit_px)
            mae = max(0.0, (entry_price - final_worst) / entry_price)
        else:
            net_ret = 1.0 - exit_px / entry_price
            final_worst = max(worst_quote, exit_px)
            mae = max(0.0, (final_worst - entry_price) / entry_price)

        records.append({
            "instrument": instrument,
            "side": side,
            "signal_time": _ts(signal_time),
            "entry_time": _ts(entry_time),
            "entry_price": entry_price,
            "exit_time": _ts(exit_i8),
            "exit_price": exit_px,
            "exit_reason": reason,
            "net_return": net_ret,
            "max_adverse": mae,
            "bars_held": bars_held,
        })
        in_pos = False
        pending_exit = False

    for i in range(n):
        bar_time = int(times_i8[i])

        # 1. Execute queued entry at bar open when flat
        if not in_pos and pending_entry is not None:
            in_pos = True
            side = pending_entry
            signal_time = pending_signal_time
            entry_time = bar_time
            pending_entry = None
            pending_signal_time = None
            pending_exit = False
            bars_held = 0
            if side == "long":
                entry_price = float(ask_o[i])
                stop_price = entry_price * (1.0 - rules.stop_loss_pct)
                worst_quote = entry_price
            else:
                entry_price = float(bid_o[i])
                stop_price = entry_price * (1.0 + rules.stop_loss_pct)
                worst_quote = entry_price

        # 2. Manage open position (including entry bar)
        if in_pos:
            if side == "long":
                if bid_o[i] <= stop_price:
                    _close_trade(bar_time, float(bid_o[i]), "stop_gap")
                elif pending_exit:
                    _close_trade(bar_time, float(bid_o[i]), "structure_exit")
                elif bid_l[i] <= stop_price:
                    bars_held += 1
                    _close_trade(bar_time, stop_price, "stop_loss")
                else:
                    worst_quote = min(worst_quote, float(bid_l[i]))
                    bars_held += 1
                    if exit_long[i]:
                        pending_exit = True
            else:
                if ask_o[i] >= stop_price:
                    _close_trade(bar_time, float(ask_o[i]), "stop_gap")
                elif pending_exit:
                    _close_trade(bar_time, float(ask_o[i]), "structure_exit")
                elif ask_h[i] >= stop_price:
                    bars_held += 1
                    _close_trade(bar_time, stop_price, "stop_loss")
                else:
                    worst_quote = max(worst_quote, float(ask_h[i]))
                    bars_held += 1
                    if exit_short[i]:
                        pending_exit = True

        # 3. At bar close, if flat (including closed on this bar), evaluate entry
        if not in_pos:
            el = bool(entry_long[i])
            es = bool(entry_short[i])
            if el ^ es:
                pending_entry = "long" if el else "short"
                pending_signal_time = bar_time + tf_delta

    if not records:
        return _empty_trades()
    out = pd.DataFrame.from_records(records, columns=TRADES_COLUMNS)
    for column in ("signal_time", "entry_time", "exit_time"):
        out[column] = out[column].astype("datetime64[us, UTC]")
    return out
