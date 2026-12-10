from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from vega import config, data, features, runner, runs, store
from vega.errors import MissingColumns

STRATEGY_5M_PROJ_YAML = """
name: r1_5m_proj_test
timeframe_minutes: 5
hypothesis:
  long:
    structure: "5m EMA12 above SMA24 with 1h RSI12 and ADX24 confirmation"
    break_condition: "5m EMA12 crosses below SMA24"
  short: null
entry:
  long:
    all:
      - {feature: ema_12, op: gt, ref: sma_24}
      - {feature: rsi_12, tf: 60, op: gt, value: 40}
      - {feature: adx_24, tf: 60, op: gte, value: 10}
  short: null
exit:
  long:
    any:
      - {feature: ema_12, op: lt, ref: sma_24}
  short: null
"""

STRATEGY_60M_PROJ_YAML = """
name: r1_60m_proj_test
timeframe_minutes: 60
hypothesis:
  long:
    structure: "1h EMA12 above SMA24"
    break_condition: "1h EMA12 crosses below SMA24"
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

BASE_COLUMNS = (
    "time",
    "volume",
    "n_bars",
    "mid_o", "mid_h", "mid_l", "mid_c",
    "bid_o", "bid_h", "bid_l", "bid_c",
    "ask_o", "ask_h", "ask_l", "ask_c",
)


def _build_48h_m1_zip(zip_path: Path) -> None:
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
        step = delta / 12
        for k in range(12):
            px = round(px + step, 6)
            ts = start + pd.Timedelta(hours=h, minutes=5 * k)
            points.append((ts, px))

    df = pd.DataFrame({
        "instrument": "EUR_USD",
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
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("EUR_USD.csv", df.to_csv(index=False))


def test_read_features_column_projection_view_and_direct_paths(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zpath = tmp_path / "proj.zip"
    _build_48h_m1_zip(zpath)
    data.ingest(zpath, instruments=["EUR_USD"])
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24", "rsi_12", "atr_12", "adx_24"}]
    features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)

    opened_targets: list[str] = []
    orig_open_catalog = store.catalog.open_catalog

    def _spy_open_catalog(path=":memory:", **kwargs):
        opened_targets.append(str(path))
        return orig_open_catalog(path, **kwargs)

    monkeypatch.setattr(store.catalog, "open_catalog", _spy_open_catalog)

    # 1) Catalog view path (catalog.duckdb present)
    assert config.paths().catalog.is_file()
    df_full = store.read_features("EUR_USD", 5, split=store.Split.RESEARCH)
    assert len(df_full.columns) == len(BASE_COLUMNS) + 5
    assert opened_targets[-1] == str(config.paths().catalog)

    df_proj = store.read_features(
        "EUR_USD",
        5,
        split=store.Split.RESEARCH,
        columns=["ema_12", "rsi_12", "ema_12", "time"],
    )
    assert opened_targets[-1] == str(config.paths().catalog)
    assert list(df_proj.columns) == [*BASE_COLUMNS, "ema_12", "rsi_12"]
    pd.testing.assert_frame_equal(df_proj, df_full[list(df_proj.columns)])

    df_base_only = store.read_features("EUR_USD", 5, split=store.Split.RESEARCH, columns=[])
    assert opened_targets[-1] == str(config.paths().catalog)
    assert list(df_base_only.columns) == list(BASE_COLUMNS)
    pd.testing.assert_frame_equal(df_base_only, df_full[list(BASE_COLUMNS)])

    with pytest.raises(MissingColumns):
        store.read_features("EUR_USD", 5, split=store.Split.RESEARCH, columns=["no_such_col"])

    # 2) Direct parquet path (catalog.duckdb absent)
    config.paths().catalog.unlink()
    df_direct_full = store.read_features("EUR_USD", 5, split=store.Split.RESEARCH)
    assert opened_targets[-1] == ":memory:"
    pd.testing.assert_frame_equal(df_direct_full, df_full)

    df_direct_proj = store.read_features(
        "EUR_USD",
        5,
        split=store.Split.RESEARCH,
        columns=["ema_12", "rsi_12"],
    )
    assert opened_targets[-1] == ":memory:"
    pd.testing.assert_frame_equal(df_direct_proj, df_proj)

    with pytest.raises(MissingColumns):
        store.read_features("EUR_USD", 5, split=store.Split.RESEARCH, columns=["no_such_col"])


def test_runner_projection_per_tf_and_byte_for_byte_equivalence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    zpath = tmp_path / "proj_runner.zip"
    _build_48h_m1_zip(zpath)
    data.ingest(zpath, instruments=["EUR_USD"])
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24", "rsi_12", "atr_12", "adx_24"}]
    features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)

    orig_read = store.read_features
    recorded_calls: list[tuple[int, list[str] | None]] = []

    def _spy_read(
        inst: str, tf: int, split=store.Split.RESEARCH, *, columns=None, _token=None,
        generation_dir=None,
    ):
        recorded_calls.append((tf, list(columns) if columns is not None else None))
        return orig_read(
            inst, tf, split=split, columns=columns, _token=_token,
            generation_dir=generation_dir,
        )

    def _full_read(
        inst: str, tf: int, split=store.Split.RESEARCH, *, columns=None, _token=None,
        generation_dir=None,
    ):
        return orig_read(
            inst, tf, split=split, columns=None, _token=_token,
            generation_dir=generation_dir,
        )

    # Case A: 5m primary + tf:60 auxiliary features
    with monkeypatch.context() as m:
        m.setattr(store, "read_features", _spy_read)
        res_proj = runner.run(STRATEGY_5M_PROJ_YAML, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=reg)

    assert recorded_calls == [
        (5, ["ema_12", "sma_24"]),
        (60, ["adx_24", "rsi_12"]),
    ]

    with monkeypatch.context() as m:
        m.setattr(store, "read_features", _full_read)
        res_full = runner.run(STRATEGY_5M_PROJ_YAML, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=reg)

    rid_proj = runs.write_run("proj_test", "t1", STRATEGY_5M_PROJ_YAML, res_proj)
    rid_full = runs.write_run("proj_test", "t2", STRATEGY_5M_PROJ_YAML, res_full)
    dir_proj = config.paths().runs / "proj_test" / "t1" / rid_proj
    dir_full = config.paths().runs / "proj_test" / "t2" / rid_full

    assert (dir_proj / "trades.parquet").read_bytes() == (dir_full / "trades.parquet").read_bytes()
    m_proj = json.loads((dir_proj / "metrics.json").read_text(encoding="utf-8"))
    m_full = json.loads((dir_full / "metrics.json").read_text(encoding="utf-8"))
    assert json.dumps(m_proj["report"], sort_keys=True) == json.dumps(m_full["report"], sort_keys=True)
    assert m_proj["meta"]["features_used"] == m_full["meta"]["features_used"]

    # Case B: 60m primary strategy
    recorded_calls.clear()
    with monkeypatch.context() as m:
        m.setattr(store, "read_features", _spy_read)
        res_60_proj = runner.run(STRATEGY_60M_PROJ_YAML, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=reg)

    assert recorded_calls == [(60, ["ema_12", "sma_24"])]

    with monkeypatch.context() as m:
        m.setattr(store, "read_features", _full_read)
        res_60_full = runner.run(STRATEGY_60M_PROJ_YAML, split=store.Split.RESEARCH, instruments=["EUR_USD"], registry=reg)

    rid_60_proj = runs.write_run("proj_test", "t1", STRATEGY_60M_PROJ_YAML, res_60_proj)
    rid_60_full = runs.write_run("proj_test", "t2", STRATEGY_60M_PROJ_YAML, res_60_full)
    dir_60_proj = config.paths().runs / "proj_test" / "t1" / rid_60_proj
    dir_60_full = config.paths().runs / "proj_test" / "t2" / rid_60_full

    assert (dir_60_proj / "trades.parquet").read_bytes() == (dir_60_full / "trades.parquet").read_bytes()
    m60_proj = json.loads((dir_60_proj / "metrics.json").read_text(encoding="utf-8"))
    m60_full = json.loads((dir_60_full / "metrics.json").read_text(encoding="utf-8"))
    assert json.dumps(m60_proj["report"], sort_keys=True) == json.dumps(m60_full["report"], sort_keys=True)
