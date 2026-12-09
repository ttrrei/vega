from __future__ import annotations

import json
import os
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from vega import catalog, cli, config, data, evaluate, features, runner, runs, store
from vega.errors import FeaturesStale, NoData, UnknownRun, VegaError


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


def _one_instrument_zip(tmp_path: Path) -> Path:
    zpath = tmp_path / "one.zip"
    times = pd.date_range("2020-01-06 00:00:00Z", periods=120, freq="1min")
    mid = 1.1000 + 0.00001 * np.arange(len(times))
    df = pd.DataFrame({
        "instrument": "EUR_USD",
        "is_complete": True,
        "time": times.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "volume": 10,
        "mid_o": mid - 0.0001, "mid_h": mid + 0.0003, "mid_l": mid - 0.0003, "mid_c": mid,
        "bid_o": mid - 0.0002, "bid_h": mid + 0.0002, "bid_l": mid - 0.0004, "bid_c": mid - 0.0001,
        "ask_o": mid, "ask_h": mid + 0.0004, "ask_l": mid - 0.0002, "ask_c": mid + 0.0001,
    })
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("EUR_USD.csv", df.to_csv(index=False))
    return zpath


def test_bad_yaml_vega_error_has_clean_context_and_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    secret = "https://objectstorage.example.com/p/PAR_SECRET_DO_NOT_LEAK/n/ns/b/bk/o/file.zip"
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
    err = exc_info.value
    assert err.code == "ConfigInvalid"
    assert err.__context__ is None
    assert err.__cause__ is None
    for text in (str(err), str(err.__context__), str(err.__cause__)):
        assert "PAR_SECRET_DO_NOT_LEAK" not in text


def test_config_rejects_invalid_memory_limit_and_keep_generations(tmp_path: Path) -> None:
    for extra in ("  memory_limit: 1foo\n", "  keep_generations: 0\n", "  keep_generations: 1.5\n"):
        if "keep_generations" in extra:
            body = (
                "paths:\n  home: ~/.vega\nduckdb:\n  threads: 2\n  memory_limit: 1GB\n"
                f"features:\n{extra}"
            )
        else:
            body = "paths:\n  home: ~/.vega\nduckdb:\n  threads: 2\n" + extra
        cfg = tmp_path / "config.yml"
        cfg.write_text(body, encoding="utf-8")
        with pytest.raises(VegaError) as exc_info:
            config.load(cfg)
        assert exc_info.value.code == "ConfigInvalid"


def test_config_duckdb_settings_reach_open_catalog(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    cfg = tmp_path / "config.yml"
    cfg.write_text(
        f"paths:\n  home: {tmp_path}\nduckdb:\n  threads: 3\n  memory_limit: 128MiB\n"
        "features:\n  keep_generations: 2\n",
        encoding="utf-8",
    )
    con = catalog.open_catalog()
    try:
        assert str(con.execute("SELECT current_setting('threads')").fetchone()[0]) == "3"
        assert str(con.execute("SELECT current_setting('memory_limit')").fetchone()[0]) == "128.0 MiB"
    finally:
        con.close()


def test_keep_generations_one_keeps_only_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    _write_minimal_config(tmp_path, "features:\n  keep_generations: 1\n")
    layout = config.paths(tmp_path)
    _ensure_dirs(layout)
    data.ingest(_one_instrument_zip(tmp_path), data_dir=tmp_path)

    reg = [f for f in features.list_features() if f.name == "ema_12"]
    first = features.build_all(instruments=["EUR_USD"], registry=reg)
    second = features.build_all(instruments=["EUR_USD"], registry=reg)
    assert first["generation_id"] != second["generation_id"]
    kept = [p.name for p in layout.features_generations.iterdir() if p.is_dir()]
    assert kept == [second["generation_id"]]


def test_ingest_cleans_stale_stages_and_no_match_raises_no_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    _write_minimal_config(tmp_path)
    layout = config.paths(tmp_path)
    _ensure_dirs(layout)
    stale_a = layout.data / ".ingest_stage_old_a"
    stale_b = layout.data / ".ingest_stage_old_b"
    stale_a.mkdir()
    stale_b.mkdir()
    (stale_a / "junk.txt").write_text("stale", encoding="utf-8")

    zpath = _one_instrument_zip(tmp_path)
    assert data.ingest(zpath, data_dir=tmp_path)
    assert not stale_a.exists()
    assert not stale_b.exists()
    assert list(layout.data.glob(".ingest_stage_*")) == []

    with pytest.raises(NoData):
        data.ingest(zpath, data_dir=tmp_path, instruments=["NO_SUCH_INSTRUMENT"])


def test_ingest_publish_failure_invalidates_manifest(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    _write_minimal_config(tmp_path)
    layout = config.paths(tmp_path)
    _ensure_dirs(layout)
    zpath = _one_instrument_zip(tmp_path)
    data.ingest(zpath, data_dir=tmp_path)
    assert layout.ingest_manifest.is_file()

    real_replace = os.replace

    def _flaky_replace(src: Path | str, dst: Path | str) -> None:
        if Path(dst) == layout.data_5m / "EUR_USD.parquet":
            raise OSError("injected replace failure")
        real_replace(src, dst)

    monkeypatch.setattr(data.os, "replace", _flaky_replace)
    with pytest.raises(OSError, match="injected replace failure"):
        data.ingest(zpath, data_dir=tmp_path)
    assert not layout.ingest_manifest.exists()

    marker_path = layout.data / "_ingest_incomplete.json"
    marker = json.loads(marker_path.read_text(encoding="utf-8"))
    assert marker["reason"] == "publish_failed"
    assert marker["instruments"] == ["EUR_USD"]

    reg = [f for f in features.list_features() if f.name == "ema_12"]
    with pytest.raises(NoData):
        features.build_all(instruments=["EUR_USD"], registry=reg)

    capsys.readouterr()
    assert cli.main(["doctor"]) != 0
    assert "[FAIL] ingest_manifest:" in capsys.readouterr().out

    monkeypatch.setattr(data.os, "replace", real_replace)
    data.ingest(zpath, data_dir=tmp_path)
    assert layout.ingest_manifest.is_file()
    assert not marker_path.exists()
    assert features.build_all(instruments=["EUR_USD"], registry=reg)["state"] == "ready"


def test_audit_detects_manifest_sha256_mismatch_on_5m(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    _write_minimal_config(tmp_path)
    layout = config.paths(tmp_path)
    _ensure_dirs(layout)
    data.ingest(_one_instrument_zip(tmp_path), data_dir=tmp_path)

    p_5m = layout.data_5m / "EUR_USD.parquet"
    df_5m = pd.read_parquet(p_5m)
    df_5m.loc[0, "n_bars"] = 99
    df_5m.to_parquet(p_5m, index=False)

    rep = data.audit("EUR_USD", data_dir=tmp_path)
    assert rep.ok is False
    assert "manifest_mismatch:5m" in rep.reasons


def test_corrupt_utf8_and_meta_shapes_do_not_crash_runs_or_doctor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    _write_minimal_config(tmp_path)
    layout = config.paths(tmp_path)
    _ensure_dirs(layout)

    base = layout.runs / "long" / "t1"
    bad_metrics = {
        "r0001": b'{"meta": {}, "report": "\xff\xfe"}',
        "r0002": b'{"meta": "not-a-dict", "report": {}}',
        "r0003": b'{"meta": null, "report": {}}',
    }
    for run_id, payload in bad_metrics.items():
        run_dir = base / run_id
        run_dir.mkdir(parents=True, exist_ok=True)
        (run_dir / "metrics.json").write_bytes(payload)

    assert runs.list_runs("long", "t1") == []
    assert runs.count_runs("long", "t1") == 0
    incomplete = cli._find_incomplete_runs(layout.runs)
    assert sorted(incomplete) == [f"long/t1/{rid}" for rid in bad_metrics]

    assert cli.main(["doctor"]) != 0


def test_cli_run_warns_when_universe_is_not_21(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    _write_minimal_config(tmp_path)
    strat = tmp_path / "strategy.yaml"
    strat.write_text("name: s\n", encoding="utf-8")

    report = {
        "pool": {
            "n_universe": 3,
            "n_ok": 3,
            "n_failed": 0,
            "profitable_count": 1,
            "geomean_of_geomeans": 0.01,
            "median_of_medians": 0.01,
        },
        "goals_all_met": False,
    }
    fake_res = SimpleNamespace(strategy=SimpleNamespace(name="s"), report=report)
    monkeypatch.setattr(runner, "run", lambda text: fake_res)

    assert cli.main(["run", str(strat)]) == 0
    out = capsys.readouterr().out
    assert "[WARN]" in out
    assert "21" in out


def test_doctor_prints_full_table_when_config_is_invalid(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    _write_minimal_config(tmp_path)
    layout = config.paths(tmp_path)
    _ensure_dirs(layout)
    data.ingest(_one_instrument_zip(tmp_path), data_dir=tmp_path)

    cfg = tmp_path / "config.yml"
    cfg.write_text(
        f"paths:\n  home: {tmp_path}\nduckdb:\n  threads: 2\n  memory_limit: 1GB\n"
        "features:\n  keep_generations: 3\n",
        encoding="utf-8",
    )

    assert cli.main(["doctor"]) != 0
    out = capsys.readouterr().out
    assert "[FAIL] config:" in out
    assert "[FAIL] data_audit:" in out
    for name in (
        "python", "talib", "duckdb_timezone", "config", "oci.data_par_url",
        "ingest_manifest", "features", "data_audit", "incomplete_runs",
        "stale_locks", "aborted_holdouts",
    ):
        assert name in out


def test_ingest_empty_instrument_filter_raises_no_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path))
    _write_minimal_config(tmp_path)
    with pytest.raises(NoData):
        data.ingest(_one_instrument_zip(tmp_path), data_dir=tmp_path, instruments=[])


def test_config_rejects_keep_generations_three(tmp_path: Path) -> None:
    cfg = tmp_path / "config.yml"
    cfg.write_text(
        "paths:\n  home: ~/.vega\nduckdb:\n  threads: 2\n  memory_limit: 1GB\n"
        "features:\n  keep_generations: 3\n",
        encoding="utf-8",
    )
    with pytest.raises(VegaError) as exc_info:
        config.load(cfg)
    assert exc_info.value.code == "ConfigInvalid"
