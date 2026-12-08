from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from vega import compiler, engine, features, schema

FIXTURE_PATH = Path(__file__).resolve().parent / "fixtures" / "p1_golden_slices.json"

BAR_COLUMNS = (
    "time",
    "volume",
    "n_bars",
    "mid_o",
    "mid_h",
    "mid_l",
    "mid_c",
    "bid_o",
    "bid_h",
    "bid_l",
    "bid_c",
    "ask_o",
    "ask_h",
    "ask_l",
    "ask_c",
)

S1_5M_MA_YAML = """
name: p1_s1_5m_ma_cross
timeframe_minutes: 5
hypothesis:
  long: {structure: "5m EMA12 > SMA24", break_condition: "5m EMA12 < SMA24"}
  short: {structure: "5m EMA12 < SMA24", break_condition: "5m EMA12 > SMA24"}
entry:
  long: {feature: ema_12, op: gt, ref: sma_24}
  short: {feature: ema_12, op: lt, ref: sma_24}
exit:
  long: {feature: ema_12, op: lt, ref: sma_24}
  short: {feature: ema_12, op: gt, ref: sma_24}
"""

S2_5M_1H_YAML = """
name: p1_s2_5m_1h_filter
timeframe_minutes: 5
hypothesis:
  long: {structure: "5m RSI12 < 30 with 1h EMA12 > SMA24", break_condition: "5m RSI12 > 55"}
  short: {structure: "5m RSI12 > 70 with 1h EMA12 < SMA24", break_condition: "5m RSI12 < 45"}
entry:
  long:
    all:
      - {feature: rsi_12, op: lt, value: 30}
      - {feature: ema_12, tf: 60, op: gt, ref: sma_24}
  short:
    all:
      - {feature: rsi_12, op: gt, value: 70}
      - {feature: ema_12, tf: 60, op: lt, ref: sma_24}
exit:
  long: {feature: rsi_12, op: gt, value: 55}
  short: {feature: rsi_12, op: lt, value: 45}
"""

S3_60M_MR_YAML = """
name: p1_s3_60m_mr
timeframe_minutes: 60
hypothesis:
  long: {structure: "1h RSI12 < 35 oversold", break_condition: "1h RSI12 > 70 overbought"}
  short: {structure: "1h RSI12 > 65 overbought", break_condition: "1h RSI12 < 30 oversold"}
entry:
  long: {feature: rsi_12, op: lt, value: 35}
  short: {feature: rsi_12, op: gt, value: 65}
exit:
  long: {feature: rsi_12, op: gt, value: 70}
  short: {feature: rsi_12, op: lt, value: 30}
"""


def _load_slice(key: str) -> pd.DataFrame:
    payload = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    df = pd.DataFrame(payload[key], columns=BAR_COLUMNS)
    df["time"] = pd.to_datetime(df["time"], utc=True).astype("datetime64[us, UTC]")
    df["volume"] = df["volume"].astype(np.int64)
    df["n_bars"] = df["n_bars"].astype(np.int16)
    for col in BAR_COLUMNS[3:]:
        df[col] = df[col].astype(np.float64)
    return df


def _assert_trades_match_golden(trades: pd.DataFrame, expected: list[dict[str, object]]) -> None:
    assert len(trades) == len(expected)
    for idx, exp in enumerate(expected):
        row = trades.iloc[idx]
        assert row["instrument"] == "FX_SAMPLE"
        assert row["side"] == exp["side"]
        assert row["signal_time"] == pd.Timestamp(exp["signal_time"])
        assert row["entry_time"] == pd.Timestamp(exp["entry_time"])
        assert row["entry_price"] == pytest.approx(exp["entry_price"], abs=1e-12)
        assert row["exit_time"] == pd.Timestamp(exp["exit_time"])
        assert row["exit_price"] == pytest.approx(exp["exit_price"], abs=1e-12)
        assert row["exit_reason"] == exp["exit_reason"]
        assert row["net_return"] == pytest.approx(exp["net_return"], abs=1e-12)
        assert row["max_adverse"] == pytest.approx(exp["max_adverse"], abs=1e-12)
        assert int(row["bars_held"]) == exp["bars_held"]


def test_p1_golden_5m_ma_cross_bid_ask_and_reentry() -> None:
    reg = features.list_features()
    bars = _load_slice("s1_5m")
    feats = features.compute_table(bars, [f for f in reg if f.name in {"ema_12", "sma_24"}], tf=5)
    sigs = compiler.compile(schema.parse(S1_5M_MA_YAML, reg), feats, None)
    trades = engine.simulate(feats, sigs, "FX_SAMPLE", engine.Rules())

    _assert_trades_match_golden(
        trades,
        [
            {
                "side": "long",
                "signal_time": "2020-03-02T00:00:00Z",
                "entry_time": "2020-03-02T00:00:00Z",
                "entry_price": 1.10527,  # ask_o at 00:00
                "exit_time": "2020-03-02T00:10:00Z",
                "exit_price": 1.10359,   # bid_o at 00:10
                "exit_reason": "structure_exit",
                "net_return": 1.10359 / 1.10527 - 1.0,
                "max_adverse": (1.10527 - 1.10359) / 1.10527,
                "bars_held": 2,
            },
            {
                # Immediate short re-entry signal on 00:10 exit bar close -> 00:15 bid_o
                "side": "short",
                "signal_time": "2020-03-02T00:15:00Z",
                "entry_time": "2020-03-02T00:15:00Z",
                "entry_price": 1.10409,  # bid_o at 00:15
                "exit_time": "2020-03-02T01:10:00Z",
                "exit_price": 1.10592,   # ask_o at 01:10
                "exit_reason": "structure_exit",
                "net_return": 1.0 - 1.10592 / 1.10409,
                "max_adverse": (1.10659 - 1.10409) / 1.10409,
                "bars_held": 11,
            },
        ],
    )


def test_p1_golden_5m_plus_1h_filter_alignment() -> None:
    reg = features.list_features()
    bars_5m = _load_slice("s2_5m")
    bars_1h = _load_slice("s2_1h")
    feats_5m = features.compute_table(bars_5m, [f for f in reg if f.name == "rsi_12"], tf=5)
    feats_1h = features.compute_table(bars_1h, [f for f in reg if f.name in {"ema_12", "sma_24"}], tf=60)
    sigs = compiler.compile(schema.parse(S2_5M_1H_YAML, reg), feats_5m, feats_1h)
    trades = engine.simulate(feats_5m, sigs, "FX_SAMPLE", engine.Rules())

    _assert_trades_match_golden(
        trades,
        [
            {
                "side": "long",
                "signal_time": "2020-03-03T01:05:00Z",
                "entry_time": "2020-03-03T01:05:00Z",
                "entry_price": 1.11316,  # ask_o at 01:05
                "exit_time": "2020-03-03T02:20:00Z",
                "exit_price": 1.11351,   # bid_o at 02:20
                "exit_reason": "structure_exit",
                "net_return": 1.11351 / 1.11316 - 1.0,
                "max_adverse": (1.11316 - 1.11196) / 1.11316,
                "bars_held": 15,
            },
            {
                "side": "long",
                "signal_time": "2020-03-03T07:10:00Z",
                "entry_time": "2020-03-03T07:10:00Z",
                "entry_price": 1.11338,  # ask_o at 07:10
                "exit_time": "2020-03-03T09:55:00Z",
                "exit_price": 1.11234,   # bid_o at 09:55
                "exit_reason": "structure_exit",
                "net_return": 1.11234 / 1.11338 - 1.0,
                "max_adverse": (1.11338 - 1.10995) / 1.11338,
                "bars_held": 33,
            },
        ],
    )


def test_p1_golden_60m_mean_reversion_2pct_stop_loss_and_reentry() -> None:
    reg = features.list_features()
    bars_1h = _load_slice("s3_1h")
    feats_1h = features.compute_table(bars_1h, [f for f in reg if f.name == "rsi_12"], tf=60)
    sigs = compiler.compile(schema.parse(S3_60M_MR_YAML, reg), feats_1h, None)
    trades = engine.simulate(feats_1h, sigs, "FX_SAMPLE", engine.Rules())

    _assert_trades_match_golden(
        trades,
        [
            {
                "side": "short",
                "signal_time": "2020-03-02T11:00:00Z",
                "entry_time": "2020-03-02T11:00:00Z",
                "entry_price": 1.10843,          # bid_o at 2020-03-02 11:00
                "exit_time": "2020-03-06T10:00:00Z",
                "exit_price": 1.10843 * 1.02,    # 2% intraday stop_loss
                "exit_reason": "stop_loss",
                "net_return": -0.02,
                "max_adverse": 0.02,
                "bars_held": 96,
            },
            {
                # Immediate re-entry after intraday stop_loss at 10:00 close -> 11:00 bid_o
                "side": "short",
                "signal_time": "2020-03-06T11:00:00Z",
                "entry_time": "2020-03-06T11:00:00Z",
                "entry_price": 1.13159,          # bid_o at 2020-03-06 11:00
                "exit_time": "2020-03-12T15:00:00Z",
                "exit_price": 1.11456,           # ask_o at 2020-03-12 15:00
                "exit_reason": "structure_exit",
                "net_return": 1.0 - 1.11456 / 1.13159,
                "max_adverse": (1.15013 - 1.13159) / 1.13159,
                "bars_held": 101,
            },
        ],
    )


def test_p1_golden_real_slices_prefix_invariance() -> None:
    reg = features.list_features()
    for key, tf, cuts in (
        ("s2_5m", 5, (40, 100, 170)),
        ("s3_1h", 60, (50, 130, 210)),
    ):
        bars = _load_slice(key)
        full = features.compute_table(bars, reg, tf=tf)
        for cut in cuts:
            part = features.compute_table(bars.iloc[:cut].reset_index(drop=True), reg, tf=tf)
            for spec in reg:
                np.testing.assert_allclose(
                    full[spec.name].to_numpy()[:cut],
                    part[spec.name].to_numpy()[:cut],
                    rtol=1e-9,
                    atol=1e-12,
                    equal_nan=True,
                )
