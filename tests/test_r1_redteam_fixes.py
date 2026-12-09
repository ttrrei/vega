from __future__ import annotations

import json
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from vega import cli, config, data, evaluate, runner, runs, store
from vega.errors import FeaturesStale, UnknownRun, VegaError


def _write_minimal_config(home: Path, extra: str = "") -> Path:
    cfg = home / "config.yml"
    cfg.write_text(
        f"""paths:
  home: {home}
duckdb:
  threads: 2
  memory_limit: 1GB
{extra}""",
        encoding="utf-8",
    )
    return cfg


def _ensure_dirs(layout: config.VegaPaths) -> None:
    for p in (
        layout.data_1m,
        layout.data_5m,
        layout.data_1h,
        layout.features_generations,
        layout.runs,
        layout.lessons,
        layout.patches,
    ):
        p.mkdir(parents=True, exist_ok=True)


def test_config_invalid_yaml_does_not_leak_secret(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    secret = "https://objectstorage.example.com/p/SUPER_SECRET_PAR_TOKEN_XYZ/n/ns/b/bk/o/file.zip"
    cfg = tmp_path / "config.yml"
    cfg.write_text(
        f"""paths:
  home: {tmp_path}
duckdb:
  threads: 2
  memory_limit: 1GB
oci:
  data_par_url: "{secret}
""",
        encoding="utf-8",
    )
    with pytest.raises(VegaError) as exc_info:
        config.load(cfg)
    assert exc_info.value.code == "ConfigInvalid"
    assert secret not in str(exc_info.value)
    assert "SUPER_SECRET_PAR_TOKEN_XYZ" not in str(exc_info.value)


def test_ingest_failure_midway_preserves_existing_parquet_and_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    _write_minimal_config(tmp_path)
    layout = config.paths(tmp_path)
    _ensure_dirs(layout)

    z1 = tmp_path / "good.zip"
    times = pd.date_range("2021-01-04 00:00:00Z", periods=10, freq="1min")
    df_good = pd.DataFrame({
        "instrument": "AAA_USD",
        "time": times.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "is_complete": True,
        "mid_o": 1.1005, "mid_h": 1.1105, "mid_l": 1.0905, "mid_c": 1.1005,
        "bid_o": 1.10, "bid_h": 1.11, "bid_l": 1.09, "bid_c": 1.10,
        "ask_o": 1.101, "ask_h": 1.111, "ask_l": 1.091, "ask_c": 1.101,
        "volume": 100,
    })
    with zipfile.ZipFile(z1, "w") as zf:
        zf.writestr("AAA_USD.csv", df_good.to_csv(index=False))
    data.ingest(z1, data_dir=tmp_path)

    manifest_before = (layout.data / "_ingest_manifest.json").read_text(encoding="utf-8")
    p5_before = (layout.data_5m / "AAA_USD.parquet").read_bytes()

    z2 = tmp_path / "partial_bad.zip"
    df_changed = df_good.copy()
    df_changed["bid_c"] = 1.25
    with zipfile.ZipFile(z2, "w") as zf:
        zf.writestr("AAA_USD.csv", df_changed.to_csv(index=False))
        zf.writestr("ZZZ_BAD.csv", "not,a,valid,ohlcv\n1,2\n")

    with pytest.raises(Exception):
        data.ingest(z2, data_dir=tmp_path)

    assert (layout.data / "_ingest_manifest.json").read_text(encoding="utf-8") == manifest_before
    assert (layout.data_5m / "AAA_USD.parquet").read_bytes() == p5_before
    assert not (layout.data_5m / "ZZZ_BAD.parquet").exists()


def test_store_direct_parquet_fallback_enforces_research_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    _write_minimal_config(tmp_path)
    layout = config.paths(tmp_path)
    _ensure_dirs(layout)

    if layout.catalog.exists():
        layout.catalog.unlink()

    t_res = pd.Timestamp("2025-12-31 23:55:00Z")
    t_hold = pd.Timestamp("2026-01-01 00:00:00Z")
    df_bars = pd.DataFrame({
        "time": pd.to_datetime([t_res, t_hold], utc=True).astype("datetime64[us, UTC]"),
        "mid_o": [1.0, 2.0], "mid_h": [1.0, 2.0], "mid_l": [1.0, 2.0], "mid_c": [1.0, 2.0],
        "bid_o": [1.0, 2.0], "bid_h": [1.0, 2.0], "bid_l": [1.0, 2.0], "bid_c": [1.0, 2.0],
        "ask_o": [1.0, 2.0], "ask_h": [1.0, 2.0], "ask_l": [1.0, 2.0], "ask_c": [1.0, 2.0],
        "volume": [10.0, 10.0],
        "n_bars": [5, 5],
    })
    df_bars.to_parquet(layout.data_5m / "EUR_USD.parquet", index=False)

    gen_root = layout.features_generations / "g0001"
    gen_5m = gen_root / "5m"
    gen_5m.mkdir(parents=True, exist_ok=True)
    df_feat = df_bars.copy()
    df_feat["ema_6"] = [1.0, 2.0]
    df_feat.to_parquet(gen_5m / "EUR_USD.parquet", index=False)
    manifest_payload = {"state": "ready", "generation_id": "g0001"}
    (gen_root / "_manifest.json").write_text(json.dumps(manifest_payload), encoding="utf-8")
    layout.features_current.write_text(json.dumps(manifest_payload), encoding="utf-8")

    bars = store.read_bars("EUR_USD", 5, split=store.Split.RESEARCH)
    feats = store.read_features("EUR_USD", 5, split=store.Split.RESEARCH, columns=["ema_6"])
    assert list(bars["time"]) == [t_res]
    assert list(feats["time"]) == [t_res]
    assert list(feats["ema_6"]) == [1.0]


def test_count_runs_respects_track_when_direction_is_none(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    _write_minimal_config(tmp_path)
    layout = config.paths(tmp_path)
    _ensure_dirs(layout)

    for d, t, rid in [
        ("long", "t1", "r0001"),
        ("short", "t1", "r0001"),
        ("long", "t2", "r0001"),
        ("long", "t2", "r0002"),
    ]:
        rdir = layout.runs / d / t / rid
        rdir.mkdir(parents=True, exist_ok=True)
        (rdir / "metrics.json").write_text(json.dumps({"meta": {}, "report": {}}), encoding="utf-8")

    assert runs.count_runs(direction=None, track="t1") == 2
    assert runs.count_runs(direction=None, track="t2") == 2
    assert runs.count_runs() == 4


def test_corrupt_metrics_json_is_handled_safely_and_flagged_by_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    _write_minimal_config(tmp_path)
    layout = config.paths(tmp_path)
    _ensure_dirs(layout)

    good_dir = layout.runs / "long" / "t1" / "r0001"
    bad_dir = layout.runs / "long" / "t1" / "r0002"
    good_dir.mkdir(parents=True, exist_ok=True)
    bad_dir.mkdir(parents=True, exist_ok=True)
    (good_dir / "metrics.json").write_text(json.dumps({"meta": {}, "report": {}}), encoding="utf-8")
    (bad_dir / "metrics.json").write_text("{corrupt", encoding="utf-8")

    listed = runs.list_runs("long", "t1")
    assert [r["run_id"] for r in listed] == ["r0001"]
    assert runs.count_runs("long", "t1") == 1
    with pytest.raises(UnknownRun):
        runs.read_run("long", "t1", "r0002")

    incomplete = cli._find_incomplete_runs(layout.runs)
    assert "long/t1/r0002" in incomplete


def test_runner_detects_data_id_change_even_if_features_rebuilt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    _write_minimal_config(tmp_path)
    layout = config.paths(tmp_path)
    _ensure_dirs(layout)

    manifests = iter([
        {"state": "ready", "feature_set_id": "fs1", "data_id": "d1", "source_data_id": "d1"},
        {"state": "ready", "feature_set_id": "fs1", "data_id": "d2", "source_data_id": "d2"},
    ])
    monkeypatch.setattr(store, "manifest", lambda split=store.Split.RESEARCH: next(manifests))
    monkeypatch.setattr(store, "list_instruments", lambda split=store.Split.RESEARCH: ["EUR_USD"])
    monkeypatch.setattr(store, "read_bars", lambda *a, **kw: pd.DataFrame({"time": []}))
    monkeypatch.setattr(store, "read_features", lambda *a, **kw: pd.DataFrame({"time": [], "rsi_6": []}))
    monkeypatch.setattr(
        store,
        "coverage",
        lambda w: evaluate.Coverage(years=["2021"], weeks=pd.DataFrame()),
    )

    strat = """
name: test_stale
timeframe_minutes: 5
hypothesis:
  long:
    structure: test
    break_condition: test
entry:
  long:
    all:
      - feature: rsi_6
        op: "gt"
        value: 50
exit:
  long:
    all:
      - feature: rsi_6
        op: "lt"
        value: 50
"""
    win = evaluate.Window(
        start=pd.Timestamp("2021-01-01T00:00:00Z"),
        end=pd.Timestamp("2021-02-01T00:00:00Z"),
        split="research",
    )
    with pytest.raises(FeaturesStale):
        runner.run(strat, instruments=["EUR_USD"])


def test_evaluate_empty_universe_is_not_complete_and_g2_not_met() -> None:
    cov = evaluate.Coverage(years=["2021"], weeks=pd.DataFrame())
    win = evaluate.Window(
        start=pd.Timestamp("2021-01-01T00:00:00Z"),
        end=pd.Timestamp("2021-12-31T00:00:00Z"),
        split="research",
    )
    rep = evaluate.evaluate({}, [], cov, win)
    assert rep["pool"]["complete"] is False
    g2 = next(g for g in rep["goals"] if g["id"] == "G2")
    assert g2["met"] is None
    assert g2["actual"] is None


def test_runs_concurrent_write_and_frozen_retired_filtering(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    _write_minimal_config(tmp_path)
    layout = config.paths(tmp_path)
    _ensure_dirs(layout)

    dummy = SimpleNamespace(meta={"split": "research", "strategy": {"name": "s"}}, report={"pool": {}}, results={})

    def _worker(_: int) -> str:
        return runs.write_run("long", "conc", "name: s\n", dummy)

    with ThreadPoolExecutor(max_workers=8) as ex:
        ids = list(ex.map(_worker, range(8)))

    assert len(set(ids)) == 8
    assert sorted(ids) == [f"r{i:04d}" for i in range(1, 9)]

    (layout.runs / "long" / "conc" / "r0001" / "FROZEN").write_text("", encoding="utf-8")
    (layout.runs / "long" / "conc" / "r0002" / "RETIRED").write_text("", encoding="utf-8")

    default_ids = [r["run_id"] for r in runs.list_runs("long", "conc")]
    assert "r0001" not in default_ids
    assert "r0002" not in default_ids
    assert len(default_ids) == 6
    assert runs.count_runs("long", "conc") == 8


def test_evaluate_median_vs_mean_and_cross_year_entry_time_attribution() -> None:
    trades = pd.DataFrame({
        "side": ["long", "long", "long"],
        "entry_time": pd.to_datetime([
            "2021-12-31T10:00:00Z",
            "2022-02-01T10:00:00Z",
            "2022-03-01T10:00:00Z",
        ], utc=True),
        "exit_time": pd.to_datetime([
            "2022-01-02T10:00:00Z",
            "2022-02-02T10:00:00Z",
            "2022-03-02T10:00:00Z",
        ], utc=True),
        "net_return": [0.01, 0.01, -0.10],
        "max_adverse": [0.0, -0.02, -0.005],
        "bars_held": [5, 3, 4],
        "exit_reason": ["structure_exit", "stop_loss", "structure_exit"],
    })
    res = {"EUR_USD": evaluate.InstrumentResult("EUR_USD", "ok", trades, n_bars=100)}
    cov = evaluate.Coverage(years=["2021", "2022"], weeks=pd.DataFrame())
    win = evaluate.Window(
        start=pd.Timestamp("2021-01-01T00:00:00Z"),
        end=pd.Timestamp("2023-01-01T00:00:00Z"),
        split="research",
    )
    rep = evaluate.evaluate(res, ["EUR_USD"], cov, win)
    inst = rep["instruments"]["EUR_USD"]
    assert inst["entries_by_year"] == {2021: 1, 2022: 2}
    assert np.isclose(inst["median"], 0.01)
    assert inst["geomean"] < 0
    assert inst["profitable"] is False
