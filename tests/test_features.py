from __future__ import annotations

import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from vega import config, data, features, schema, store
from vega.errors import BadPrice, BuildBusy, DuplicateFeature, FeaturesBuilding, UnitMismatch


def _make_bars_df(n: int = 200, *, start: str = "2024-01-02T00:00:00Z") -> pd.DataFrame:
    times = pd.date_range(start=start, periods=n, freq="5min", tz="UTC")
    # Non-monotonic wave so indicators are non-trivial
    idx = np.arange(n, dtype=np.float64)
    mid_c = 1.1000 + 0.0020 * np.sin(idx / 7.0) + 0.0001 * idx
    return pd.DataFrame({
        "time": times,
        "volume": np.full(n, 10, dtype=np.int64),
        "n_bars": np.full(n, 5, dtype=np.int16),
        "mid_o": mid_c - 0.0002,
        "mid_h": mid_c + 0.0005,
        "mid_l": mid_c - 0.0005,
        "mid_c": mid_c,
        "bid_o": mid_c - 0.0003,
        "bid_h": mid_c + 0.0004,
        "bid_l": mid_c - 0.0006,
        "bid_c": mid_c - 0.0001,
        "ask_o": mid_c - 0.0001,
        "ask_h": mid_c + 0.0006,
        "ask_l": mid_c - 0.0004,
        "ask_c": mid_c + 0.0001,
    })


def _ingest_fixture(tmp_path: Path, n_minutes: int = 300) -> None:
    times = pd.date_range("2024-01-02T00:00:00Z", periods=n_minutes, freq="1min", tz="UTC")
    idx = np.arange(n_minutes, dtype=np.float64)
    mid_c = 1.1000 + 0.0020 * np.sin(idx / 11.0) + 0.00002 * idx
    df = pd.DataFrame({
        "instrument": "EUR_USD",
        "is_complete": True,
        "time": times.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "volume": 10,
        "mid_o": mid_c - 0.0001,
        "mid_h": mid_c + 0.0003,
        "mid_l": mid_c - 0.0003,
        "mid_c": mid_c,
        "bid_o": mid_c - 0.0002,
        "bid_h": mid_c + 0.0002,
        "bid_l": mid_c - 0.0004,
        "bid_c": mid_c - 0.0001,
        "ask_o": mid_c,
        "ask_h": mid_c + 0.0004,
        "ask_l": mid_c - 0.0002,
        "ask_c": mid_c + 0.0001,
    })
    zpath = tmp_path / "eur.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("EUR_USD.csv", df.to_csv(index=False))
    data.ingest(zpath, instruments=["EUR_USD"])


def test_list_features_loads_builtin_and_rejects_duplicates(tmp_path: Path) -> None:
    reg = features.list_features()
    names = {f.name for f in reg}
    assert {"ema_12", "sma_24"}.issubset(names)

    # Duplicate feature in custom features dir raises DuplicateFeature
    cdir = config.paths().custom_features_dir
    cdir.mkdir(parents=True, exist_ok=True)
    (cdir / "custom_dup.yaml").write_text(
        "category: dup\nfeatures:\n  - name: ema_12\n    source: talib\n    timeframe: both\n    kind: value\n    unit: price\n    warmup_bars: 11\n    enabled: true\n",
        encoding="utf-8",
    )
    with pytest.raises(DuplicateFeature):
        features.list_features()


def test_compute_table_warmup_prefix_invariance_and_bad_price() -> None:
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]
    bars = _make_bars_df(200)
    feats = features.compute_table(bars, reg, tf=5)

    # Quote columns passed through
    for col in ("bid_o", "bid_l", "ask_o", "ask_h", "mid_c", "volume", "n_bars"):
        assert col in feats.columns

    # Warmup positions: ema_12 first 11 NaN (index 11 finite); sma_24 first 23 NaN (index 23 finite)
    assert np.all(np.isnan(feats["ema_12"].iloc[:11]))
    assert np.isfinite(feats["ema_12"].iloc[11])
    assert np.all(np.isnan(feats["sma_24"].iloc[:23]))
    assert np.isfinite(feats["sma_24"].iloc[23])

    # Prefix invariance across multiple cut points
    for k in (30, 60, 120, 199):
        trunc = features.compute_table(bars.iloc[:k].reset_index(drop=True), reg, tf=5)
        for fname in ("ema_12", "sma_24"):
            np.testing.assert_allclose(
                feats[fname].to_numpy()[:k],
                trunc[fname].to_numpy()[:k],
                rtol=1e-9,
                atol=1e-12,
                equal_nan=True,
            )

    # BadPrice on NaN or <= 0 in mid prices
    bad_nan = bars.copy()
    bad_nan.loc[5, "mid_c"] = np.nan
    with pytest.raises(BadPrice):
        features.compute_table(bad_nan, reg, tf=5)

    bad_neg = bars.copy()
    bad_neg.loc[5, "mid_l"] = 0.0
    with pytest.raises(BadPrice):
        features.compute_table(bad_neg, reg, tf=5)


def test_build_all_atomic_publish_lock_and_rollback(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ingest_fixture(tmp_path, n_minutes=300)
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]

    rep = features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)
    assert rep["state"] == "ready"
    assert rep["feature_set_id"]
    assert rep["generation_id"]

    df_5m = store.read_features("EUR_USD", 5, split=store.Split.RESEARCH)
    assert "ema_12" in df_5m.columns
    assert "sma_24" in df_5m.columns

    generation_dir = config.paths().features_generations / rep["generation_id"]
    old_bytes = (generation_dir / "5m" / "EUR_USD.parquet").read_bytes()
    old_id = rep["feature_set_id"]
    pointer_bytes = config.paths().features_current.read_bytes()

    # BuildBusy if lock file exists
    lock = config.paths().features_lock
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("locked", encoding="utf-8")
    with pytest.raises(BuildBusy):
        features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)
    lock.unlink()

    # Build failure keeps the published pointer and the published bytes untouched
    def _boom(*args, **kwargs):
        raise RuntimeError("boom during build")

    monkeypatch.setattr(features, "compute_table", _boom)
    with pytest.raises(RuntimeError, match="boom"):
        features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)

    m = store.manifest(split=store.Split.RESEARCH)
    assert m["state"] == "ready"
    assert m["feature_set_id"] == old_id
    assert config.paths().features_current.read_bytes() == pointer_bytes
    assert (generation_dir / "5m" / "EUR_USD.parquet").read_bytes() == old_bytes

    # A pointer that does not resolve to a published generation blocks readers
    config.paths().features_current.write_text(
        '{"state": "ready", "generation_id": "g9999", "feature_set_id": "x"}',
        encoding="utf-8",
    )
    with pytest.raises(FeaturesBuilding):
        store.read_features("EUR_USD", 5, split=store.Split.RESEARCH)


def test_builtin_25_indicators_inventory_units_and_schema_linkage() -> None:
    reg = features.list_features()
    windows = (6, 12, 24, 60, 120)
    expected_specs: dict[str, tuple[str, int]] = {}
    for w in windows:
        expected_specs[f"ema_{w}"] = ("price", w - 1)
        expected_specs[f"sma_{w}"] = ("price", w - 1)
        expected_specs[f"rsi_{w}"] = ("osc100", w)
        expected_specs[f"atr_{w}"] = ("price_delta", w)
        expected_specs[f"adx_{w}"] = ("osc100", 2 * w - 1)

    by_name = {s.name: s for s in reg}
    assert set(by_name) == set(expected_specs)
    assert len(reg) == 25

    allowed_units = {"price", "price_delta", "osc100", "bool"}
    for name, (exp_unit, exp_warmup) in expected_specs.items():
        spec = by_name[name]
        assert spec.source == "talib"
        assert spec.timeframe == "both"
        assert spec.kind == "value"
        assert spec.unit in allowed_units
        assert spec.unit == exp_unit
        assert spec.warmup_bars == exp_warmup
        assert spec.enabled is True
        assert spec.description.strip() != ""

    valid_yaml = """
name: r1_4_unit_check
timeframe_minutes: 5
hypothesis:
  long:
    structure: "Trend + volatility expansion + RSI/ADX filter"
    break_condition: "EMA crosses below SMA"
  short: null
entry:
  long:
    all:
      - {feature: close, op: gt, ref: ema_12}
      - {feature: rsi_12, op: lt, value: 30}
      - {feature: adx_24, op: gte, value: 25}
      - {feature: atr_6, op: lt, ref: atr_24}
  short: null
exit:
  long:
    any:
      - {feature: ema_12, op: lt, ref: sma_24}
  short: null
"""
    parsed = schema.parse(valid_yaml, reg)
    assert parsed.name == "r1_4_unit_check"

    # Cross-unit and constant-vs-scale-dependent comparisons must fail with UnitMismatch
    for bad_leaf in (
        "{feature: ema_12, op: gt, value: 1.1}",
        "{feature: atr_12, op: gt, value: 0.001}",
        "{feature: close, op: gt, ref: atr_12}",
        "{feature: rsi_12, op: gt, ref: atr_12}",
        "{feature: ema_12, op: gt, ref: rsi_12}",
    ):
        bad_yaml = valid_yaml.replace("{feature: close, op: gt, ref: ema_12}", bad_leaf)
        with pytest.raises(UnitMismatch):
            schema.parse(bad_yaml, reg)


def test_builtin_all_25_indicators_warmup_prefix_invariance_and_mid_only() -> None:
    reg = features.list_features()
    assert len(reg) == 25
    bars = _make_bars_df(300)
    feats = features.compute_table(bars, reg, tf=5)

    for spec in reg:
        arr = feats[spec.name].to_numpy(dtype=np.float64)
        assert np.all(np.isnan(arr[: spec.warmup_bars])), f"{spec.name} warmup NaN mismatch"
        assert np.all(np.isfinite(arr[spec.warmup_bars :])), f"{spec.name} non-finite after warmup"

    for k in (50, 150, 260, 299):
        trunc = features.compute_table(bars.iloc[:k].reset_index(drop=True), reg, tf=5)
        for spec in reg:
            np.testing.assert_allclose(
                feats[spec.name].to_numpy()[:k],
                trunc[spec.name].to_numpy()[:k],
                rtol=1e-9,
                atol=1e-12,
                equal_nan=True,
            )

    # Mutating bid/ask quotes must not alter any indicator value (mid/volume only)
    bars_diff_quotes = bars.copy()
    for col in ("bid_o", "bid_h", "bid_l", "bid_c", "ask_o", "ask_h", "ask_l", "ask_c"):
        bars_diff_quotes[col] = bars_diff_quotes[col] * 1.5
    feats_diff_quotes = features.compute_table(bars_diff_quotes, reg, tf=5)
    for spec in reg:
        np.testing.assert_array_equal(
            feats[spec.name].to_numpy(),
            feats_diff_quotes[spec.name].to_numpy(),
        )

    # Pure mid+volume input without bid/ask columns succeeds identically
    mid_only = bars[["time", "volume", "n_bars", "mid_o", "mid_h", "mid_l", "mid_c"]].copy()
    feats_mid_only = features.compute_table(mid_only, reg, tf=5)
    for spec in reg:
        np.testing.assert_array_equal(
            feats[spec.name].to_numpy(),
            feats_mid_only[spec.name].to_numpy(),
        )
