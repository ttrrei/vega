from __future__ import annotations

import zipfile
from pathlib import Path

import pandas as pd
import pytest

from vega import config, data, features, runner, store

STRATEGY_60M_YAML = """
name: r1_60m_ema_sma
timeframe_minutes: 60
hypothesis:
  long:
    structure: "1h EMA12 above 1h SMA24 indicates upward trend"
    break_condition: "1h EMA12 crosses below 1h SMA24"
  short: null
entry:
  long:
    all:
      - {feature: ema_12, op: gt, ref: sma_24}
  short: null
exit:
  long:
    any:
      - {feature: ema_12, op: lt, ref: sma_24}
  short: null
"""

STRATEGY_5M_WITH_1H_YAML = """
name: r1_5m_with_1h_filter
timeframe_minutes: 5
hypothesis:
  long:
    structure: "5m EMA12 above SMA24 confirmed by closed 1h EMA12 > SMA24"
    break_condition: "5m EMA12 crosses below SMA24"
  short: null
entry:
  long:
    all:
      - {feature: ema_12, op: gt, ref: sma_24}
      - {feature: ema_12, tf: 60, op: gt, ref: sma_24}
  short: null
exit:
  long:
    any:
      - {feature: ema_12, op: lt, ref: sma_24}
  short: null
"""


def _m1_rows_from_points(inst: str, points: list[tuple[pd.Timestamp, float]]) -> pd.DataFrame:
    return pd.DataFrame({
        "instrument": inst,
        "is_complete": True,
        "time": [ts.strftime("%Y-%m-%dT%H:%M:%SZ") for ts, _ in points],
        "volume": 10,
        "mid_o": [p for _, p in points],
        "mid_h": [p + 0.0002 for _, p in points],
        "mid_l": [p - 0.0002 for _, p in points],
        "mid_c": [p for _, p in points],
        "bid_o": [p - 0.0001 for _, p in points],
        "bid_h": [p + 0.0001 for _, p in points],
        "bid_l": [p - 0.0003 for _, p in points],
        "bid_c": [p - 0.0001 for _, p in points],
        "ask_o": [p + 0.0001 for _, p in points],
        "ask_h": [p + 0.0003 for _, p in points],
        "ask_l": [p - 0.0001 for _, p in points],
        "ask_c": [p + 0.0001 for _, p in points],
    })


def _hourly_trend_points(*, bars_per_hour: int) -> list[tuple[pd.Timestamp, float]]:
    # 48 consecutive hours in a single non-edge UTC week [2024-01-08, 2024-01-15)
    start = pd.Timestamp("2024-01-08T00:00:00Z")
    points: list[tuple[pd.Timestamp, float]] = []
    px = 1.2000
    for h in range(48):
        if h < 26:
            delta = -0.0005
        elif h < 34:
            delta = 0.0020
        else:
            delta = -0.0015
        step = delta / bars_per_hour
        for k in range(bars_per_hour):
            px = round(px + step, 6)
            ts = start + pd.Timedelta(hours=h, minutes=5 * k)
            points.append((ts, px))
    return points


def _write_multi_zip(zip_path: Path, payload: dict[str, list[tuple[pd.Timestamp, float]]]) -> None:
    with zipfile.ZipFile(zip_path, "w") as zf:
        for inst, pts in payload.items():
            zf.writestr(f"{inst}.csv", _m1_rows_from_points(inst, pts).to_csv(index=False))


def test_runner_60m_primary_e2e_and_missing_1h_isolation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zpath = tmp_path / "r1_60m.zip"
    pts = _hourly_trend_points(bars_per_hour=2)  # 96 5m bars, 48 1h bars per instrument
    _write_multi_zip(zpath, {"EUR_USD": pts, "GBP_USD": pts})

    data.ingest(zpath, instruments=["EUR_USD", "GBP_USD"])
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]
    features.build_all(tfs=(5, 60), instruments=["EUR_USD", "GBP_USD"], registry=reg)

    read_calls: list[tuple[str, int]] = []
    orig_read_features = store.read_features

    def _spy_read_features(
        inst: str, tf: int, split=store.Split.RESEARCH, *, columns=None, _token=None,
        generation_dir=None,
    ):
        read_calls.append((inst, tf))
        return orig_read_features(
            inst, tf, split=split, columns=columns, _token=_token,
            generation_dir=generation_dir,
        )

    cov_calls: list[int] = []
    orig_coverage = store.coverage

    def _spy_coverage(win):
        cov = orig_coverage(win)
        cov_calls.append(int(cov.weeks["pool_bars"].sum()))
        return cov

    monkeypatch.setattr(store, "read_features", _spy_read_features)
    monkeypatch.setattr(store, "coverage", _spy_coverage)

    res = runner.run(
        STRATEGY_60M_YAML,
        split=store.Split.RESEARCH,
        instruments=["EUR_USD"],
        registry=reg,
    )

    assert read_calls == [("EUR_USD", 60)]
    assert res.results["EUR_USD"].status == "ok"
    assert res.results["EUR_USD"].n_bars == 48
    # Coverage must still count the 5m layer (96 * 2 instruments = 192), not 1h (96).
    assert cov_calls == [192]

    trades = res.results["EUR_USD"].trades
    assert trades is not None and len(trades) >= 1
    first_trade = trades.iloc[0]
    assert first_trade["exit_reason"] == "structure_exit"

    # Hand-verify signal_time = signal_bar_time + 60m on the 1h table
    feats_1h = orig_read_features("EUR_USD", 60, split=store.Split.RESEARCH)
    first_true_idx = int((feats_1h["ema_12"] > feats_1h["sma_24"]).idxmax())
    expected_signal_bar_time = feats_1h.loc[first_true_idx, "time"]
    assert first_trade["signal_time"] == expected_signal_bar_time + pd.Timedelta(minutes=60)
    assert first_trade["entry_time"] == feats_1h.loc[first_true_idx + 1, "time"]

    # Missing 1h feature table isolates failure to that instrument only
    gen_dir = store.features_generation_dir()
    assert gen_dir is not None
    (gen_dir / "1h" / "GBP_USD.parquet").unlink()

    res_isolated = runner.run(
        STRATEGY_60M_YAML,
        split=store.Split.RESEARCH,
        instruments=["EUR_USD", "GBP_USD"],
        registry=reg,
    )
    assert res_isolated.results["EUR_USD"].status == "ok"
    assert res_isolated.results["GBP_USD"].status == "failed"
    assert "NoData" in (res_isolated.results["GBP_USD"].error or "")
    assert res_isolated.report["pool"]["n_failed"] == 1
    assert res_isolated.report["pool"]["complete"] is False


def test_runner_5m_primary_with_tf60_auxiliary_condition_e2e(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zpath = tmp_path / "r1_5m_1h.zip"
    pts = _hourly_trend_points(bars_per_hour=12)  # 576 5m bars, 48 1h bars
    _write_multi_zip(zpath, {"EUR_USD": pts})

    data.ingest(zpath, instruments=["EUR_USD"])
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]
    features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)

    read_calls: list[tuple[str, int]] = []
    orig_read_features = store.read_features

    def _spy_read_features(
        inst: str, tf: int, split=store.Split.RESEARCH, *, columns=None, _token=None,
        generation_dir=None,
    ):
        read_calls.append((inst, tf))
        return orig_read_features(
            inst, tf, split=split, columns=columns, _token=_token,
            generation_dir=generation_dir,
        )

    monkeypatch.setattr(store, "read_features", _spy_read_features)

    res = runner.run(
        STRATEGY_5M_WITH_1H_YAML,
        split=store.Split.RESEARCH,
        instruments=["EUR_USD"],
        registry=reg,
    )

    assert read_calls == [("EUR_USD", 5), ("EUR_USD", 60)]
    assert res.results["EUR_USD"].status == "ok"
    assert res.results["EUR_USD"].n_bars == 576

    trades = res.results["EUR_USD"].trades
    assert trades is not None and len(trades) >= 1
    first_trade = trades.iloc[0]

    # 1h condition becomes true on hour H; 5m cannot see it until (H + 1h):00 bar close.
    feats_1h = orig_read_features("EUR_USD", 60, split=store.Split.RESEARCH)
    first_1h_true_idx = int((feats_1h["ema_12"] > feats_1h["sma_24"]).idxmax())
    first_1h_true_time = feats_1h.loc[first_1h_true_idx, "time"]
    assert first_trade["signal_time"] >= first_1h_true_time + pd.Timedelta(hours=1, minutes=5)
    assert first_trade["entry_time"] - first_trade["signal_time"] == pd.Timedelta(minutes=0)


def test_list_instruments_research_skips_full_parquet_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zpath = tmp_path / "insts.zip"
    research_pts = [(pd.Timestamp("2024-01-08T00:00:00Z"), 1.1000)]
    holdout_pts = [(pd.Timestamp("2026-01-02T00:00:00Z"), 1.2000)]
    _write_multi_zip(zpath, {"EUR_USD": research_pts, "HOLD_ONLY": holdout_pts})

    data.ingest(zpath, instruments=["EUR_USD", "HOLD_ONLY"])

    def _boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("list_instruments(RESEARCH) must not call store.read_bars")

    monkeypatch.setattr(store, "read_bars", _boom)

    # 1) Manifest-backed path: excludes holdout-only instrument without reading parquet
    assert store.list_instruments(store.Split.RESEARCH) == ["EUR_USD"]

    # 2) Fallback LIMIT 1 path when _ingest_manifest.json is absent
    config.paths().ingest_manifest.unlink()
    assert store.list_instruments(store.Split.RESEARCH) == ["EUR_USD"]
