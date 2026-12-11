from __future__ import annotations

import hashlib
import json
import os
import yaml
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import pytest
import talib

from vega import compiler, config, data, features, schema, store
from vega.errors import (
    BadPrice,
    BuildBusy,
    DuplicateFeature,
    FeatureSourceUnsupported,
    FeaturesBuilding,
    NoData,
    UnitMismatch,
    UnsupportedTimeframe,
)


def _expected_specs() -> dict[str, tuple[str, int]]:
    """Independently derived (unit, warmup) for every built-in feature."""
    exp: dict[str, tuple[str, int]] = {}
    for w in (6, 12, 24, 60, 120, 240, 288):
        exp[f"ema_{w}"] = ("price", w - 1)
        exp[f"sma_{w}"] = ("price", w - 1)
    for w in (6, 12, 24, 60, 120):
        exp[f"rsi_{w}"] = ("osc100", w)
        exp[f"atr_{w}"] = ("price_delta", w)
        exp[f"adx_{w}"] = ("osc100", 2 * w - 1)
        exp[f"natr_{w}"] = ("pct", w)
        exp[f"roc_{w}"] = ("pct", w)
    for w in (12, 20, 24, 60):
        for part in ("upper", "mid", "lower"):
            exp[f"bb_{part}_{w}"] = ("price", w - 1)
        exp[f"bb_width_{w}"] = ("band_width", w - 1)
        exp[f"bb_pctb_{w}"] = ("ratio_pos", w - 1)
    for w in (12, 24, 48, 60, 120, 288):
        exp[f"donchian_high_{w}"] = ("price", w - 1)
        exp[f"donchian_low_{w}"] = ("price", w - 1)
        exp[f"donchian_pos_{w}"] = ("ratio_pos", w - 1)
        exp[f"donchian_high_prev_{w}"] = ("price", w)
        exp[f"donchian_low_prev_{w}"] = ("price", w)
    for fast, slow, signal in ((12, 26, 9), (24, 52, 18)):
        suffix = f"{fast}_{slow}_{signal}"
        warmup = slow + signal - 2
        for part in ("line", "signal", "hist"):
            exp[f"macd_{part}_{suffix}"] = ("price_delta", warmup)
    for fast_k, slow_k, slow_d in ((14, 3, 3), (24, 6, 3)):
        suffix = f"{fast_k}_{slow_k}_{slow_d}"
        warmup = fast_k + slow_k + slow_d - 3
        exp[f"stoch_k_{suffix}"] = ("osc100", warmup)
        exp[f"stoch_d_{suffix}"] = ("osc100", warmup)
    for w in (12, 24, 60):
        exp[f"cci_{w}"] = ("osc", w - 1)
        exp[f"willr_{w}"] = ("osc100_neg", w - 1)
        exp[f"plus_di_{w}"] = ("osc100", w)
        exp[f"minus_di_{w}"] = ("osc100", w)
        exp[f"vol_ratio_{w}"] = ("vol_ratio", w - 1)
    for w in (14, 24, 60):
        exp[f"mfi_{w}"] = ("osc100", w)
    for w in (12, 24, 60, 120, 240):
        exp[f"dist_ema_{w}"] = ("atr_dist", w)
    for fast, slow in ((6, 24), (12, 60), (24, 120), (60, 240)):
        exp[f"sep_ema_{fast}_{slow}"] = ("atr_dist", slow)
        exp[f"vol_regime_{fast}_{slow}"] = ("vol_regime", slow)
    for w in (6, 12, 24):
        exp[f"roc_atr_{w}"] = ("atr_dist", w)
    return exp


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

    # A worker-side failure keeps the published pointer and bytes untouched.
    (config.paths().data_1h / "EUR_USD.parquet").unlink()
    with pytest.raises(NoData, match="No data file"):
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


def test_builtin_registry_matches_yaml_units_and_schema_linkage() -> None:
    reg = features.list_features()
    expected = _expected_specs()
    by_name = {s.name: s for s in reg}
    assert set(by_name) == set(expected)
    assert len(by_name) == len(expected)

    yaml_path = config.builtin_features_dir() / "builtin_talib.yaml"
    raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    yaml_names = [str(item["name"]) for item in raw["features"]]
    assert len(yaml_names) == len(set(yaml_names))
    assert set(yaml_names) == set(by_name)
    yaml_by_name = {str(item["name"]): item for item in raw["features"]}

    allowed_units = {
        "price", "price_delta", "osc100", "osc100_neg", "osc", "pct",
        "band_width", "vol_ratio", "ratio_pos", "atr_dist", "vol_regime", "bool",
    }
    assert "ratio" not in allowed_units
    assert schema.SCALE_DEPENDENT_UNITS == {"price", "price_delta"}
    for name, (exp_unit, exp_warmup) in expected.items():
        spec = by_name[name]
        item = yaml_by_name[name]
        assert spec.source == item["source"] == "talib"
        assert spec.timeframe == item["timeframe"] == "both"
        assert spec.kind == item["kind"] == "value"
        assert spec.unit == item["unit"] == exp_unit
        assert spec.unit in allowed_units
        assert spec.warmup_bars == item["warmup_bars"] == exp_warmup
        assert spec.enabled is True and item.get("enabled", True) is True
        assert spec.description.strip() != ""

    # The original 25 core features keep their exact definitions.
    for w in (6, 12, 24, 60, 120):
        assert (by_name[f"ema_{w}"].unit, by_name[f"ema_{w}"].warmup_bars) == ("price", w - 1)
        assert (by_name[f"sma_{w}"].unit, by_name[f"sma_{w}"].warmup_bars) == ("price", w - 1)
        assert (by_name[f"rsi_{w}"].unit, by_name[f"rsi_{w}"].warmup_bars) == ("osc100", w)
        assert (by_name[f"atr_{w}"].unit, by_name[f"atr_{w}"].warmup_bars) == ("price_delta", w)
        assert (by_name[f"adx_{w}"].unit, by_name[f"adx_{w}"].warmup_bars) == ("osc100", 2 * w - 1)

    valid_yaml = """
name: r2_wide_table_unit_check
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
      - {feature: bb_pctb_20, op: gt, ref: donchian_pos_48}
      - {feature: natr_12, op: lt, ref: roc_60}
  short: null
exit:
  long:
    any:
      - {feature: ema_12, op: lt, ref: sma_24}
  short: null
"""
    parsed = schema.parse(valid_yaml, reg)
    assert parsed.name == "r2_wide_table_unit_check"

    # Cross-unit and constant-vs-scale-dependent comparisons must fail with UnitMismatch
    for bad_leaf in (
        "{feature: ema_12, op: gt, value: 1.1}",
        "{feature: atr_12, op: gt, value: 0.001}",
        "{feature: macd_line_12_26_9, op: gt, value: 0.01}",
        "{feature: close, op: gt, ref: atr_12}",
        "{feature: rsi_12, op: gt, ref: atr_12}",
        "{feature: bb_width_20, op: gt, ref: natr_12}",
        "{feature: rsi_12, op: gt, ref: willr_12}",
        "{feature: bb_width_20, op: gt, ref: donchian_pos_48}",
        "{feature: vol_ratio_12, op: gt, ref: bb_width_20}",
    ):
        bad_yaml = valid_yaml.replace("{feature: close, op: gt, ref: ema_12}", bad_leaf)
        with pytest.raises(UnitMismatch):
            schema.parse(bad_yaml, reg)


def test_builtin_all_features_warmup_prefix_invariance_and_mid_only() -> None:
    reg = features.list_features()
    yaml_path = config.builtin_features_dir() / "builtin_talib.yaml"
    raw = yaml.safe_load(yaml_path.read_text(encoding="utf-8"))
    assert set(s.name for s in reg) == set(item["name"] for item in raw["features"])
    for required in ("ema_12", "sma_24", "rsi_12", "atr_6", "adx_60"):
        assert required in {s.name for s in reg}
    bars = _make_bars_df(400)
    feats = features.compute_table(bars, reg, tf=5)

    for spec in reg:
        arr = feats[spec.name].to_numpy(dtype=np.float64)
        assert np.all(np.isnan(arr[: spec.warmup_bars])), f"{spec.name} warmup NaN mismatch"
        assert np.all(np.isfinite(arr[spec.warmup_bars :])), f"{spec.name} non-finite after warmup"

    for k in (100, 250, 350, 399):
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


def test_ratio_features_report_degenerate_denominators_as_unknown() -> None:
    """A degenerate denominator is unknown, not a neutral number (A7)."""
    bars = _make_bars_df(80)
    bars["mid_o"] = 1.2
    bars["mid_h"] = 1.2
    bars["mid_l"] = 1.2
    bars["mid_c"] = 1.2
    bars["volume"] = 0
    reg = features.list_features()
    feats = features.compute_table(bars, reg, tf=5)
    warmups = {s.name: s.warmup_bars for s in reg}

    # Zero denominator -> unknown.
    for name in ("bb_pctb_12", "donchian_pos_12", "vol_ratio_12"):
        arr = feats[name].to_numpy(dtype=np.float64)
        warmup = warmups[name]
        assert np.all(np.isnan(arr[:warmup]))
        assert np.all(np.isnan(arr[warmup:])), name

    # The band width is well defined on a flat band: zero bandwidth.
    width = feats["bb_width_12"].to_numpy(dtype=np.float64)
    assert np.all(np.isnan(width[:warmups["bb_width_12"]]))
    assert np.all(np.isfinite(width[warmups["bb_width_12"]:]))


def test_degenerate_position_ratios_are_unknown_not_neutral() -> None:
    """A zero-width channel has no position: report it as unknown (A7)."""
    bars = _make_bars_df(80)
    flat = 1.2
    for col in ("mid_o", "mid_h", "mid_l", "mid_c"):
        bars[col] = flat
    bars["volume"] = 0
    reg = features.list_features()
    feats = features.compute_table(bars, reg, tf=5)
    warmups = {s.name: s.warmup_bars for s in reg}

    # Zero-width channel/band: the position is unknown, not a neutral 0.5.
    for name in ("bb_pctb_20", "donchian_pos_48"):
        arr = feats[name].to_numpy(dtype=np.float64)
        warmup = warmups[name]
        assert np.all(np.isnan(arr[:warmup]))
        assert np.all(np.isnan(arr[warmup:])), name

    # The band width is well defined on a flat band: zero bandwidth.
    width = feats["bb_width_20"].to_numpy(dtype=np.float64)
    np.testing.assert_array_equal(
        width[warmups["bb_width_20"]:], np.zeros(len(bars) - warmups["bb_width_20"])
    )


def test_abstract_dispatcher_matches_direct_talib_calls() -> None:
    bars = _make_bars_df(400)
    o = bars["mid_o"].to_numpy(dtype=np.float64)
    h = bars["mid_h"].to_numpy(dtype=np.float64)
    l = bars["mid_l"].to_numpy(dtype=np.float64)
    c = bars["mid_c"].to_numpy(dtype=np.float64)
    v = bars["volume"].to_numpy(dtype=np.float64)
    upper, mid, lower = talib.BBANDS(c, timeperiod=20, nbdevup=2.0, nbdevdn=2.0, matype=0)
    macd_line, macd_signal, macd_hist = talib.MACD(c, fastperiod=12, slowperiod=26, signalperiod=9)
    slow_k, slow_d = talib.STOCH(
        h, l, c, fastk_period=14, slowk_period=3, slowk_matype=0,
        slowd_period=3, slowd_matype=0,
    )
    expected = {
        "ema_12": talib.EMA(c, timeperiod=12),
        "sma_12": talib.SMA(c, timeperiod=12),
        "rsi_12": talib.RSI(c, timeperiod=12),
        "atr_12": talib.ATR(h, l, c, timeperiod=12),
        "adx_12": talib.ADX(h, l, c, timeperiod=12),
        "bb_upper_20": upper,
        "bb_mid_20": mid,
        "bb_lower_20": lower,
        "bb_width_20": (upper - lower) / mid,
        "bb_pctb_20": (c - lower) / (upper - lower),
        "natr_12": talib.NATR(h, l, c, timeperiod=12),
        "macd_line_12_26_9": macd_line,
        "macd_signal_12_26_9": macd_signal,
        "macd_hist_12_26_9": macd_hist,
        "stoch_k_14_3_3": slow_k,
        "stoch_d_14_3_3": slow_d,
        "cci_12": talib.CCI(h, l, c, timeperiod=12),
        "willr_12": talib.WILLR(h, l, c, timeperiod=12),
        "roc_12": talib.ROC(c, timeperiod=12),
        "plus_di_12": talib.PLUS_DI(h, l, c, timeperiod=12),
        "minus_di_12": talib.MINUS_DI(h, l, c, timeperiod=12),
        "mfi_14": talib.MFI(h, l, c, v, timeperiod=14),
    }
    by_name = {s.name: s for s in features.list_features()}
    subset = [by_name[name] for name in expected]
    computed = features.compute_table(bars, subset, tf=5)
    for name, arr in expected.items():
        np.testing.assert_array_equal(
            computed[name].to_numpy(dtype=np.float64),
            np.asarray(arr, dtype=np.float64),
            err_msg=name,
        )


def test_feature_set_id_covers_vega_side_implementations() -> None:
    """Changing a Vega-side formula must change feature_set_id (D-H2, A5.2).

    Pure TA-Lib features are identified by their parameters plus the
    dependency versions; features Vega computes itself additionally hash
    their implementation source and the private helpers they depend on, so a
    code change cannot ship different numbers under an unchanged identifier.
    """
    reg = features.list_features()
    by_name = {s.name: s for s in reg}
    versions_digest = features._dependency_versions_digest()

    # Pure TA-Lib features: the params digest plus the dependency versions.
    pure = by_name["ema_12"]
    params_digest = hashlib.sha256(
        json.dumps(pure.params or {}, sort_keys=True).encode("utf-8")
    ).hexdigest()
    expected_pure = hashlib.sha256(
        f"{params_digest}:{versions_digest}".encode("utf-8")
    ).hexdigest()
    assert features.feature_signature(pure).endswith(expected_pure)
    assert not features.feature_signature(pure).endswith(params_digest)

    # Vega-side features mix their implementation digest and the digest of the
    # private helpers they depend on in.
    for name in ("dist_ema_12", "sep_ema_6_24", "vol_regime_6_24", "roc_atr_6"):
        spec = by_name[name]
        func_name = str((spec.params or {})["func"]).upper()
        impl_digest = features._impl_digest(func_name)
        helper_digest = features._helper_digest(func_name)
        assert impl_digest, func_name
        params_digest = hashlib.sha256(
            json.dumps(spec.params or {}, sort_keys=True).encode("utf-8")
        ).hexdigest()
        expected = hashlib.sha256(
            f"{params_digest}:{impl_digest}:{helper_digest}:{versions_digest}".encode("utf-8")
        ).hexdigest()
        assert features.feature_signature(spec).endswith(expected)
        assert not features.feature_signature(spec).endswith(params_digest)

    # The implementation digest is stable across calls and unique per function.
    assert features._impl_digest("DIST_EMA") == features._impl_digest("DIST_EMA")
    assert features._impl_digest("DIST_EMA") != features._impl_digest("SEP_EMA")
    assert features._impl_digest("EMA") == ""


def test_atr_normalized_features_are_unknown_on_flat_bars_and_unit_isolation() -> None:
    """ATR-normalized ratios are unknown when the market does not move (A7)."""
    bars = _make_bars_df(80)
    for col in ("mid_o", "mid_h", "mid_l", "mid_c"):
        bars[col] = 1.2
    bars["volume"] = 0
    reg = features.list_features()
    feats = features.compute_table(bars, reg, tf=5)
    warmups = {s.name: s.warmup_bars for s in reg}

    for name in ("dist_ema_12", "sep_ema_6_24", "vol_regime_6_24", "roc_atr_6"):
        arr = feats[name].to_numpy(dtype=np.float64)
        warmup = warmups[name]
        assert np.all(np.isnan(arr[:warmup])), name
        assert np.all(np.isnan(arr[warmup:])), name
        assert not np.isinf(arr).any(), name

    valid_yaml = """
name: r2_atr_dist_probe
timeframe_minutes: 5
hypothesis:
  long: {structure: "ATR-normalized distance", break_condition: "distance compresses"}
  short: null
entry:
  long:
    all:
      - {feature: dist_ema_12, op: lt, value: 0.5}
      - {feature: vol_regime_6_24, op: gt, value: 1.0}
  short: null
exit:
  long: {any: [{feature: dist_ema_12, op: gt, value: 2.0}]}
  short: null
"""
    assert schema.parse(valid_yaml, reg).name == "r2_atr_dist_probe"
    for leaf in (
        "{feature: dist_ema_12, op: gt, ref: vol_regime_6_24}",
        "{feature: vol_regime_6_24, op: gt, ref: dist_ema_12}",
        "{feature: vol_regime_6_24, op: gt, ref: roc_6}",
    ):
        bad_yaml = valid_yaml.replace(
            "{feature: dist_ema_12, op: lt, value: 0.5}", leaf
        )
        with pytest.raises(UnitMismatch):
            schema.parse(bad_yaml, reg)


def test_read_bars_forwards_connection_resource_limits(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _ingest_fixture(tmp_path)
    calls: list[dict[str, object]] = []
    original = store.catalog.open_catalog

    def _spy(*args, **kwargs):
        calls.append(dict(kwargs))
        return original(*args, **kwargs)

    monkeypatch.setattr(store.catalog, "open_catalog", _spy)

    store.read_bars(
        "EUR_USD", 5, split=store.Split.PREP, _token=store._PREP_TOKEN,
        threads=1, memory_limit="1GB",
    )
    assert calls[0] == {"threads": 1, "memory_limit": "1GB"}

    calls.clear()
    store.read_bars("EUR_USD", 5, split=store.Split.PREP, _token=store._PREP_TOKEN)
    assert calls[0] == {"threads": None, "memory_limit": None}


def _write_test_config(threads: int) -> None:
    cfg_path = config.paths().root / "config.yml"
    cfg_path.parent.mkdir(parents=True, exist_ok=True)
    cfg_path.write_text(
        f"paths:\n  home: .\nduckdb:\n  threads: {threads}\n  memory_limit: 1GB\n",
        encoding="utf-8",
    )


def test_build_all_worker_count_prefers_cpu_affinity(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(features.os, "cpu_count", lambda: 999)
    monkeypatch.setattr(features.os, "sched_getaffinity", lambda pid: {0, 1, 2}, raising=False)
    monkeypatch.setattr(features, "_MEMINFO_PATH", tmp_path / "no_meminfo")
    assert features._worker_count() == 3
    _write_test_config(2)
    assert features._worker_count() == 2


def test_worker_count_caps_by_available_memory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(features.os, "sched_getaffinity", lambda pid: set(range(16)), raising=False)
    meminfo = tmp_path / "meminfo"
    monkeypatch.setattr(features, "_MEMINFO_PATH", meminfo)
    _write_test_config(12)

    # Each worker reserves ~2 GiB: 6 GiB available -> 3 workers.
    meminfo.write_text("MemTotal: 20000000 kB\nMemAvailable: 6291456 kB\n", encoding="utf-8")
    assert features._worker_count() == 3
    # 3 GiB -> 1 worker; unparsable MemAvailable -> no memory cap.
    meminfo.write_text("MemAvailable: 3145728 kB\n", encoding="utf-8")
    assert features._worker_count() == 1
    meminfo.write_text("MemAvailable: bogus kB\n", encoding="utf-8")
    assert features._worker_count() == 12


def test_build_all_worker_failure_rolls_back_in_multiprocess(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    _ingest_fixture(tmp_path)
    monkeypatch.setattr(features.os, "sched_getaffinity", lambda pid: {0, 1}, raising=False)
    monkeypatch.setattr(features, "_MEMINFO_PATH", tmp_path / "no_meminfo")
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]

    pools: list[int] = []
    real_pool = ProcessPoolExecutor

    def _pool(max_workers=None, **kwargs):
        pools.append(int(max_workers))
        return real_pool(max_workers=max_workers, **kwargs)

    monkeypatch.setattr(features, "ProcessPoolExecutor", _pool)

    rep = features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)
    assert pools == [2]
    pointer_bytes = config.paths().features_current.read_bytes()
    old_bytes = (config.paths().features_generations / rep["generation_id"] / "5m" / "EUR_USD.parquet").read_bytes()

    # A genuine worker-side failure: the 1h parquet vanishes after the manifest was published.
    (config.paths().data_1h / "EUR_USD.parquet").unlink()
    with pytest.raises(NoData, match="No data file"):
        features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)

    assert config.paths().features_current.read_bytes() == pointer_bytes
    assert (config.paths().features_generations / rep["generation_id"] / "5m" / "EUR_USD.parquet").read_bytes() == old_bytes
    assert not (config.paths().features_generations / "g0002").exists()
    assert not config.paths().features_lock.exists()


def test_abstract_dispatcher_rejects_unknown_output_alias() -> None:
    """A wrong `output` alias must fail loudly, not silently take output 0 (S2)."""
    bars = _make_bars_df(200)

    single = schema.FeatureSpec(
        name="rsi_alias_bad",
        source="talib",
        timeframe="both",
        kind="value",
        unit="osc100",
        warmup_bars=0,
        params={"func": "RSI", "timeperiod": 6, "output": "upper"},
    )
    with pytest.raises(ValueError):
        features.compute_table(bars, [single], tf=5)

    multi = schema.FeatureSpec(
        name="bb_alias_bad",
        source="talib",
        timeframe="both",
        kind="value",
        unit="price",
        warmup_bars=0,
        params={"func": "BBANDS", "timeperiod": 20, "output": "widht"},
    )
    with pytest.raises(ValueError):
        features.compute_table(bars, [multi], tf=5)

    # A multi-output function must name its output explicitly.
    unnamed = schema.FeatureSpec(
        name="macd_alias_missing",
        source="talib",
        timeframe="both",
        kind="value",
        unit="price_delta",
        warmup_bars=0,
        params={"func": "MACD", "fastperiod": 12, "slowperiod": 26, "signalperiod": 9},
    )
    with pytest.raises(ValueError):
        features.compute_table(bars, [unnamed], tf=5)

    # The documented aliases keep working.
    good = schema.FeatureSpec(
        name="macd_alias_ok",
        source="talib",
        timeframe="both",
        kind="value",
        unit="price_delta",
        warmup_bars=0,
        params={"func": "MACD", "fastperiod": 12, "slowperiod": 26, "signalperiod": 9, "output": "hist"},
    )
    out = features.compute_table(bars, [good], tf=5)
    assert "macd_alias_ok" in out.columns


def test_build_all_rejects_unsupported_timeframes(tmp_path: Path) -> None:
    """A generation must cover both supported timeframes (A5.3)."""
    _ingest_fixture(tmp_path, n_minutes=300)
    reg = [f for f in features.list_features() if f.name in {"ema_12"}]

    with pytest.raises(UnsupportedTimeframe):
        features.build_all(tfs=(5,), instruments=["EUR_USD"], registry=reg)
    with pytest.raises(UnsupportedTimeframe):
        features.build_all(tfs=(15,), instruments=["EUR_USD"], registry=reg)
    with pytest.raises(UnsupportedTimeframe):
        features.build_all(tfs=(5, 60, 15), instruments=["EUR_USD"], registry=reg)


def test_build_all_rejects_unimplemented_sources_before_taking_the_lock(tmp_path: Path) -> None:
    """`source: python` must fail before the build starts, not mid-generation (B1)."""
    _ingest_fixture(tmp_path, n_minutes=300)
    reg = [
        schema.FeatureSpec(
            name="alpha_demo",
            source="python",
            timeframe="both",
            kind="value",
            unit="atr_dist",
            warmup_bars=0,
            module="alpha_demo:compute",
        )
    ]

    with pytest.raises(FeatureSourceUnsupported):
        features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)

    # No lock and no generation were created.
    assert not config.paths().features_lock.exists()
    assert not config.paths().features_generations.exists()


def test_build_clears_a_dead_lock_and_removes_orphan_generations(tmp_path: Path) -> None:
    """A lock left by a dead build is taken over; orphan generations are dropped (B6)."""
    _ingest_fixture(tmp_path, n_minutes=300)
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]

    lock = config.paths().features_lock
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text("999999999\n", encoding="utf-8")  # PID that cannot be alive

    orphan = config.paths().features_generations / "g0099"
    (orphan / "5m").mkdir(parents=True)
    (orphan / "5m" / "EUR_USD.parquet").write_bytes(b"stale")

    rep = features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)
    assert rep["state"] == "ready"
    assert not orphan.exists()
    assert not lock.exists()


def test_build_keeps_the_lock_when_the_holder_is_alive(tmp_path: Path) -> None:
    """A lock held by a live process must not be stolen (B6)."""
    _ingest_fixture(tmp_path, n_minutes=300)
    reg = [f for f in features.list_features() if f.name in {"ema_12"}]

    lock = config.paths().features_lock
    lock.parent.mkdir(parents=True, exist_ok=True)
    lock.write_text(f"{os.getpid()}\n", encoding="utf-8")

    with pytest.raises(BuildBusy):
        features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)


def _bars_from_quotes(
    mid_c: np.ndarray,
    *,
    mid_h: np.ndarray | None = None,
    mid_l: np.ndarray | None = None,
) -> pd.DataFrame:
    n = len(mid_c)
    high = mid_c if mid_h is None else mid_h
    low = mid_c if mid_l is None else mid_l
    return pd.DataFrame({
        "time": pd.date_range("2024-01-02T00:00:00Z", periods=n, freq="5min", tz="UTC"),
        "volume": np.full(n, 10, dtype=np.int64),
        "n_bars": np.full(n, 5, dtype=np.int16),
        "mid_o": mid_c,
        "mid_h": high,
        "mid_l": low,
        "mid_c": mid_c,
        "bid_o": mid_c, "bid_h": high, "bid_l": low, "bid_c": mid_c,
        "ask_o": mid_c, "ask_h": high, "ask_l": low, "ask_c": mid_c,
    })


def _donchian_spec(name: str, func: str, period: int, warmup: int) -> schema.FeatureSpec:
    return schema.FeatureSpec(
        name=name,
        source="talib",
        timeframe="both",
        kind="value",
        unit="price",
        warmup_bars=warmup,
        params={"func": func, "timeperiod": period, "output": "high"},
    )


def test_donchian_prev_bounds_exclude_the_current_bar() -> None:
    """Hand-computed: the previous-N bound is the channel shifted by one bar (A1)."""
    mid = np.array([1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 7.0, 8.0])
    bars = _bars_from_quotes(mid)
    reg = [
        _donchian_spec("ch", "DONCHIAN", 3, 2),
        _donchian_spec("ch_prev", "DONCHIAN_PREV", 3, 3),
    ]
    out = features.compute_table(bars, reg, tf=5)
    channel = out["ch"].to_numpy()
    prev = out["ch_prev"].to_numpy()

    assert np.isnan(channel[:2]).all()
    assert np.allclose(channel[2:], [3.0, 4.0, 5.0, 6.0, 7.0, 8.0])
    assert np.isnan(prev[:3]).all()
    assert np.allclose(prev[3:], [3.0, 4.0, 5.0, 6.0, 7.0])


def test_donchian_breakout_requires_the_previous_bar_bound() -> None:
    """`close > donchian_high_N` is dead; the previous-bar bound is not (A1)."""
    rng = np.random.default_rng(1)
    n = 50_000
    close = 1.1 * np.exp(np.cumsum(rng.normal(0, 4e-4, n)))
    open_ = np.r_[1.1, close[:-1]]
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 2e-4, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 2e-4, n)))
    bars = _bars_from_quotes(close, mid_h=high, mid_l=low)

    reg = [
        _donchian_spec("ch", "DONCHIAN", 24, 23),
        _donchian_spec("ch_prev", "DONCHIAN_PREV", 24, 24),
    ]
    out = features.compute_table(bars, reg, tf=5)
    channel = out["ch"].to_numpy()
    prev = out["ch_prev"].to_numpy()
    valid = np.isfinite(channel) & np.isfinite(prev)

    assert int((close[valid] > channel[valid]).sum()) == 0
    assert int((close[valid] > prev[valid]).sum()) > 0


def test_donchian_prev_columns_are_the_published_channel_shifted() -> None:
    """The new columns must not change the published ones (A1)."""
    bars = _make_bars_df(300)
    reg = [
        f for f in features.list_features()
        if f.name in {
            "donchian_high_48", "donchian_high_prev_48",
            "donchian_low_48", "donchian_low_prev_48",
        }
    ]
    out = features.compute_table(bars, reg, tf=5)
    for published, previous in (
        ("donchian_high_48", "donchian_high_prev_48"),
        ("donchian_low_48", "donchian_low_prev_48"),
    ):
        np.testing.assert_array_equal(
            out[previous].to_numpy()[1:], out[published].to_numpy()[:-1]
        )


def test_donchian_prev_implementation_is_covered_by_the_feature_set_id() -> None:
    """The new self-computed function must be hashed into feature_set_id (A1)."""
    assert "DONCHIAN_PREV" in features._SPECIAL_IMPLS
    digest = features._impl_digest("DONCHIAN_PREV")
    assert digest
    assert digest != features._impl_digest("DONCHIAN")


def test_constant_scanner_flags_dead_breakout_comparisons() -> None:
    """`close > donchian_high_N` can never fire; the scanner must say so (A2)."""
    rng = np.random.default_rng(11)
    n = 600
    close = 1.1 * np.exp(np.cumsum(rng.normal(0, 4e-4, n)))
    open_ = np.r_[1.1, close[:-1]]
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 2e-4, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 2e-4, n)))
    bars = _bars_from_quotes(close, mid_h=high, mid_l=low)
    reg = features.list_features()
    table = features.compute_table(bars, reg, tf=5)

    findings = compiler.scan_constant_features(reg, table)
    # The scan aggregates by (family, operator, alias); the raw per-comparison
    # findings live in ``members`` (R2.1).
    dead = {
        (m["left"], m["op"], m["right"])
        for f in findings
        if f["severity"] == "dead"
        for m in f["members"]
    }
    assert ("close", "gt", "donchian_high_48") in dead
    assert ("donchian_high_48", "gt", "close") in dead
    assert ("close", "lt", "donchian_low_48") in dead
    # The previous-bar bound is not dead: a breakout can fire on it.
    assert ("close", "gt", "donchian_high_prev_48") not in dead
    assert ("close", "gt", "ema_12") not in dead


def test_flat_stretch_cannot_explode_the_atr_normalized_features() -> None:
    """A long flat stretch must not produce numerical artefacts (A7)."""
    n = 4000
    rng = np.random.default_rng(7)
    pre = 100.0 * np.exp(np.cumsum(rng.normal(0, 2e-3, 1000)))
    flat = np.full(3000, pre[-1])
    close = np.r_[pre, flat]
    bars = _bars_from_quotes(close)

    reg = [
        f for f in features.list_features()
        if f.name in {"dist_ema_12", "sep_ema_6_24", "roc_atr_6", "vol_regime_6_24"}
    ]
    feats = features.compute_table(bars, reg, tf=5)

    for name in ("dist_ema_12", "sep_ema_6_24", "roc_atr_6", "vol_regime_6_24"):
        arr = feats[name].to_numpy(dtype=np.float64)
        finite = arr[np.isfinite(arr)]
        assert finite.size > 0, name
        assert np.max(np.abs(finite)) < 1e3, (name, float(np.max(np.abs(finite))))
        assert not np.isinf(arr).any(), name


def test_flat_window_indicators_do_not_flip_polarity() -> None:
    """On a flat window WILLR/STOCH/MFI/CCI must not claim opposite extremes (A7)."""
    n = 300
    flat = np.full(n, 1.2)
    bars = _bars_from_quotes(flat)

    reg = [
        f for f in features.list_features()
        if f.name in {"willr_12", "stoch_k_14_3_3", "mfi_14", "cci_12"}
    ]
    feats = features.compute_table(bars, reg, tf=5)
    warmups = {s.name: s.warmup_bars for s in reg}

    for name in ("willr_12", "stoch_k_14_3_3", "mfi_14", "cci_12"):
        arr = feats[name].to_numpy(dtype=np.float64)
        warmup = warmups[name]
        assert np.all(np.isnan(arr[:warmup])), name
        assert np.all(np.isnan(arr[warmup:])), name


def test_read_features_can_pin_a_generation(tmp_path: Path) -> None:
    """A run must read one generation even if the pointer moves (A8)."""
    _ingest_fixture(tmp_path, n_minutes=300)
    narrow = [f for f in features.list_features() if f.name == "ema_12"]
    wide = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]

    first = features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=narrow)
    second = features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=wide)
    assert first["generation_id"] != second["generation_id"]

    generations = config.paths().features_generations
    pinned = generations / first["generation_id"]
    assert pinned.is_dir()

    # The published pointer now serves the wider table.
    published = store.read_features("EUR_USD", 5, split=store.Split.RESEARCH)
    assert "sma_24" in published.columns

    # A pinned read keeps serving the generation the run started with.
    pinned_read = store.read_features(
        "EUR_USD", 5, split=store.Split.RESEARCH, generation_dir=pinned
    )
    assert "sma_24" not in pinned_read.columns
    assert "ema_12" in pinned_read.columns


def test_feature_parquet_uses_the_compact_encoding(tmp_path: Path) -> None:
    """Feature tables are written zstd + byte-stream-split, values unchanged (B3.1)."""
    import pyarrow.parquet as pq

    _ingest_fixture(tmp_path, n_minutes=300)
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]
    rep = features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)

    path = config.paths().features_generations / rep["generation_id"] / "5m" / "EUR_USD.parquet"
    metadata = pq.ParquetFile(path).metadata
    compressions = {
        metadata.row_group(rg).column(c).compression
        for rg in range(metadata.num_row_groups)
        for c in range(metadata.num_columns)
    }
    assert compressions == {"ZSTD"}

    table = pq.read_table(path)
    stored = table.to_pandas()
    plain = pd.read_parquet(path)
    assert list(stored.columns) == list(plain.columns)
    for col in stored.columns:
        left = stored[col].to_numpy()
        right = plain[col].to_numpy()
        if left.dtype.kind in "fc":
            both_nan = np.isnan(left) & np.isnan(right)
            np.testing.assert_array_equal(
                np.where(both_nan, 0.0, left), np.where(both_nan, 0.0, right)
            )
        else:
            np.testing.assert_array_equal(left, right)
