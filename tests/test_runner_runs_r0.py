from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from dataclasses import replace

from vega import config, data, features, runner, runs, schema, store
from vega.errors import FeaturesBuilding, FeaturesChanged, FeaturesStale, WrongSplit

R0_STRATEGY_YAML = """
name: r0_ema_sma_01
timeframe_minutes: 5
hypothesis:
  long:
    structure: "Short EMA above medium SMA indicates upward trend"
    break_condition: "Short EMA crosses below medium SMA"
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


def _build_r0_m1_zip(zip_path: Path) -> None:
    # Construct synthetic EUR_USD M1 bars where:
    # - First 150 minutes fall smoothly (ema_12 < sma_24)
    # - Next 100 minutes rise strongly (ema_12 > sma_24 -> triggers entry)
    # - Next 100 minutes fall strongly (ema_12 < sma_24 -> triggers structure_exit)
    n_mins = 350
    times = pd.date_range("2024-01-02T00:00:00Z", periods=n_mins, freq="1min", tz="UTC")
    prices: list[float] = []
    px = 1.1000
    for i in range(n_mins):
        if i < 150:
            px -= 0.0001
        elif i < 250:
            px += 0.0003
        else:
            px -= 0.0004
        prices.append(round(px, 6))

    df = pd.DataFrame({
        "instrument": "EUR_USD",
        "is_complete": True,
        "time": times.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "volume": 10,
        "mid_o": prices,
        "mid_h": [p + 0.0002 for p in prices],
        "mid_l": [p - 0.0002 for p in prices],
        "mid_c": prices,
        "bid_o": [p - 0.0001 for p in prices],
        "bid_h": [p + 0.0001 for p in prices],
        "bid_l": [p - 0.0003 for p in prices],
        "bid_c": [p - 0.0001 for p in prices],
        "ask_o": [p + 0.0001 for p in prices],
        "ask_h": [p + 0.0003 for p in prices],
        "ask_l": [p - 0.0001 for p in prices],
        "ask_c": [p + 0.0001 for p in prices],
    })
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("EUR_USD.csv", df.to_csv(index=False))


def test_r0_end_to_end_pipeline_determinism_and_runs_write(tmp_path: Path) -> None:
    zpath = tmp_path / "r0_eur.zip"
    _build_r0_m1_zip(zpath)

    data.ingest(zpath, instruments=["EUR_USD"])
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]
    features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)

    res1 = runner.run(R0_STRATEGY_YAML, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=reg)
    res2 = runner.run(R0_STRATEGY_YAML, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=reg)

    assert res1.results["EUR_USD"].status == "ok"
    trades1 = res1.results["EUR_USD"].trades
    assert trades1 is not None and len(trades1) >= 1
    assert set(trades1["exit_reason"]).issubset({"structure_exit", "stop_loss", "stop_gap"})

    # Determinism: identical report and trades on repeated run
    assert res1.report == res2.report
    pd.testing.assert_frame_equal(trades1, res2.results["EUR_USD"].trades)

    # Write run artifacts and verify atomic completion contract
    rid1 = runs.write_run("trend_breakout", "t1", R0_STRATEGY_YAML, res1)
    rid2 = runs.write_run("trend_breakout", "t1", R0_STRATEGY_YAML, res2)
    assert rid1 == "r0001"
    assert rid2 == "r0002"

    run_dir = config.paths().runs / "trend_breakout" / "t1" / rid1
    assert (run_dir / "strategy.yaml").is_file()
    assert (run_dir / "trades.parquet").is_file()
    assert (run_dir / "metrics.json").is_file()

    saved_metrics = json.loads((run_dir / "metrics.json").read_text(encoding="utf-8"))
    assert saved_metrics["meta"]["run_id"] == "r0001"
    assert saved_metrics["meta"]["constants"] == {"stop_loss_pct": 0.02, "costs": "zero"}
    assert "ema_12" in saved_metrics["meta"]["features_used"]
    assert "sma_24" in saved_metrics["meta"]["features_used"]
    assert saved_metrics["report"] == json.loads(json.dumps(res1.report))
    assert saved_metrics["report"]["instruments"]["EUR_USD"]["entries_by_year"]["2024"] == 1

    # Incomplete run dir (missing metrics.json) is ignored by list_runs / count_runs
    incomplete_dir = config.paths().runs / "trend_breakout" / "t1" / "r0003"
    incomplete_dir.mkdir(parents=True)
    (incomplete_dir / "metrics.json.tmp").write_text("{}", encoding="utf-8")

    assert runs.count_runs("trend_breakout", "t1") == 2
    assert runs.count_runs("trend_breakout") == 2
    assert runs.count_runs() == 2
    assert [r["run_id"] for r in runs.list_runs("trend_breakout", "t1")] == ["r0001", "r0002"]


def test_runner_instrument_isolation_and_60m_primary_allowed(tmp_path: Path) -> None:
    zpath = tmp_path / "r0_eur.zip"
    _build_r0_m1_zip(zpath)
    data.ingest(zpath, instruments=["EUR_USD"])
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]
    features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)

    # One valid + one missing instrument -> missing recorded as failed without aborting run
    res = runner.run(
        R0_STRATEGY_YAML,
        split=store.Split.RESEARCH,
        instruments=["EUR_USD", "MISSING_INST"],
        registry=reg,
    )
    assert res.results["EUR_USD"].status == "ok"
    assert res.results["MISSING_INST"].status == "failed"
    assert res.report["pool"]["n_failed"] == 1
    assert res.report["pool"]["complete"] is False

    # 60m main timeframe is open in R1-2 (no longer raises NotImplementedError)
    yaml_60 = R0_STRATEGY_YAML.replace("timeframe_minutes: 5", "timeframe_minutes: 60")
    res_60 = runner.run(yaml_60, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=reg)
    assert res_60.results["EUR_USD"].status == "ok"


def test_runner_manifest_checks_and_runs_rejects_holdout_split(tmp_path: Path) -> None:
    zpath = tmp_path / "r0_eur.zip"
    _build_r0_m1_zip(zpath)
    data.ingest(zpath, instruments=["EUR_USD"])
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]
    features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)

    res = runner.run(R0_STRATEGY_YAML, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=reg)
    res.meta["split"] = "holdout"
    with pytest.raises(WrongSplit):
        runs.write_run("trend_breakout", "t1", R0_STRATEGY_YAML, res)

    # A published pointer that is not "ready" aborts the runner
    mpath = config.paths().features_current
    orig_manifest = mpath.read_text(encoding="utf-8")
    mpath.write_text(
        '{"state": "building", "generation_id": "g0001", "feature_set_id": "abc"}',
        encoding="utf-8",
    )
    with pytest.raises(FeaturesBuilding):
        runner.run(R0_STRATEGY_YAML, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=reg)

    # FeaturesChanged during run aborts without returning a result
    mpath.write_text(orig_manifest, encoding="utf-8")
    orig_cov = store.coverage

    def _mutate_manifest_during_cov(win):
        mpath.write_text(
            '{"state": "ready", "generation_id": "g0001", "feature_set_id": "changed_id"}',
            encoding="utf-8",
        )
        return orig_cov(win)

    import unittest.mock
    with unittest.mock.patch.object(store, "coverage", side_effect=_mutate_manifest_during_cov):
        with pytest.raises(FeaturesChanged):
            runner.run(R0_STRATEGY_YAML, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=reg)


def test_runner_refuses_a_registry_that_differs_from_the_published_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run must not mix two feature sets (A4)."""
    zpath = tmp_path / "r0_eur.zip"
    _build_r0_m1_zip(zpath)
    data.ingest(zpath, instruments=["EUR_USD"])
    reg = [
        f for f in features.list_features()
        if f.name in {"ema_12", "sma_24", "dist_ema_12"}
    ]
    features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)

    # The published registry runs.
    runner.run(R0_STRATEGY_YAML, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=reg)

    # 1) A changed feature parameter changes the feature set id.
    tweaked = [
        replace(f, params={**(f.params or {}), "timeperiod": 13}) if f.name == "ema_12" else f
        for f in reg
    ]
    with pytest.raises(FeaturesStale):
        runner.run(
            R0_STRATEGY_YAML, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=tweaked
        )

    # 2) A newly added feature changes the feature set id.
    extended = reg + [
        schema.FeatureSpec(
            name="extra_probe",
            source="talib",
            timeframe="both",
            kind="value",
            unit="osc100",
            warmup_bars=5,
            params={"func": "RSI", "timeperiod": 6},
        )
    ]
    with pytest.raises(FeaturesStale):
        runner.run(
            R0_STRATEGY_YAML, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=extended
        )

    # 3) A changed Vega-side implementation changes the feature set id.
    def _altered_dist_ema(*args: object, **kwargs: object) -> None:
        return None

    monkeypatch.setitem(features._SPECIAL_IMPLS, "DIST_EMA", _altered_dist_ema)
    features._IMPL_DIGEST_CACHE.clear()
    with pytest.raises(FeaturesStale):
        runner.run(
            R0_STRATEGY_YAML, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=reg
        )


def test_run_meta_exposes_the_d4_partial_bar_audit(tmp_path: Path) -> None:
    """The D4 residual-bar diagnostic must reach the run meta (A10)."""
    zpath = tmp_path / "r0_eur.zip"
    _build_r0_m1_zip(zpath)
    data.ingest(zpath, instruments=["EUR_USD"])
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]
    features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)

    yaml_60 = R0_STRATEGY_YAML.replace("timeframe_minutes: 5", "timeframe_minutes: 60")
    res = runner.run(yaml_60, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=reg)

    d4 = res.meta["d4_n_bars_buckets"]
    assert d4["total_trades"] == (
        res.report["direction"]["long_entries"] + res.report["direction"]["short_entries"]
    )
    assert d4["partial_share"] is None or 0.0 <= d4["partial_share"] <= 1.0
    for bucket in ("full", "partial"):
        assert set(d4[bucket]) == {"n_trades", "share", "geomean", "win_rate", "hard_stop_rate"}
