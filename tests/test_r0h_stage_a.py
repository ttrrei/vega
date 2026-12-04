"""R0-H Stage A regression tests (A1-A5).

Expected values are literals or hand-computed numbers, never derived from the
implementation under test.  Every test runs against a VEGA_HOME temp directory
(autouse fixture in tests/conftest.py).
"""

from __future__ import annotations

import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import pytest

from vega import config, data, engine, evaluate, features, runner, runs, schema, store
from vega.errors import CorruptRow, YamlRejected

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "vega"
REPO_ROOT = Path(__file__).resolve().parents[1]


def _m1_frame(
    times: list[str],
    *,
    is_complete: object = None,
    volume: object = None,
) -> pd.DataFrame:
    """Minimal well-formed 1m quote frame with optional column overrides."""
    n = len(times)
    frame = pd.DataFrame(
        {
            "instrument": ["EUR_USD"] * n,
            "time": times,
            "volume": [10] * n if volume is None else volume,
            "mid_o": [1.1000] * n,
            "mid_h": [1.1010] * n,
            "mid_l": [1.0990] * n,
            "mid_c": [1.1005] * n,
            "bid_o": [1.0999] * n,
            "bid_h": [1.1009] * n,
            "bid_l": [1.0989] * n,
            "bid_c": [1.1004] * n,
            "ask_o": [1.1001] * n,
            "ask_h": [1.1011] * n,
            "ask_l": [1.0991] * n,
            "ask_c": [1.1006] * n,
        }
    )
    frame["is_complete"] = True if is_complete is None else is_complete
    return frame


# --------------------------------------------------------------------------
# A1 - strict cleaning validation
# --------------------------------------------------------------------------
def test_a1_is_complete_accepts_case_insensitive_string_literals() -> None:
    frame = _m1_frame(
        [
            "2024-01-02T10:00:00Z",
            "2024-01-02T10:01:00Z",
            "2024-01-02T10:02:00Z",
            "2024-01-02T10:03:00Z",
        ],
        is_complete=["True", "False", "False", "True"],
    )
    cleaned, stats = data.clean_1m(frame)

    assert stats.rows_in == 4
    assert stats.rows_out == 2
    assert stats.dropped["incomplete"] == 2
    assert list(cleaned["time"]) == [
        pd.Timestamp("2024-01-02T10:00:00Z"),
        pd.Timestamp("2024-01-02T10:03:00Z"),
    ]


def test_a1_is_complete_accepts_numeric_literals_and_nan_is_incomplete() -> None:
    frame = _m1_frame(
        [
            "2024-01-02T10:00:00Z",
            "2024-01-02T10:01:00Z",
            "2024-01-02T10:02:00Z",
            "2024-01-02T10:03:00Z",
        ],
        is_complete=[1, 0, np.nan, "TRUE"],
    )
    cleaned, stats = data.clean_1m(frame)

    assert stats.rows_out == 2
    assert stats.dropped["incomplete"] == 2


def test_a1_is_complete_rejects_unknown_literal() -> None:
    frame = _m1_frame(
        ["2024-01-02T10:00:00Z", "2024-01-02T10:01:00Z"],
        is_complete=["yes", "no"],
    )
    with pytest.raises(CorruptRow):
        data.clean_1m(frame)


def test_a1_nan_volume_raises_corrupt_row() -> None:
    frame = _m1_frame(
        ["2024-01-02T10:00:00Z", "2024-01-02T10:01:00Z"],
        volume=[10, np.nan],
    )
    with pytest.raises(CorruptRow):
        data.clean_1m(frame)


def test_a1_infinite_volume_raises_corrupt_row() -> None:
    frame = _m1_frame(
        ["2024-01-02T10:00:00Z", "2024-01-02T10:01:00Z"],
        volume=[10, np.inf],
    )
    with pytest.raises(CorruptRow):
        data.clean_1m(frame)


# --------------------------------------------------------------------------
# A2 - zero-trade run keeps the trades.parquet schema
# --------------------------------------------------------------------------
def _engine_bars(n: int = 6) -> pd.DataFrame:
    """Six synthetic 5m bars drifting gently, far away from the 2% stop."""
    times = pd.date_range("2024-01-02T00:00:00Z", periods=n, freq="5min", tz="UTC")
    px = np.array([1.1000 + 0.001 * i for i in range(n)], dtype=np.float64)
    return pd.DataFrame(
        {
            "time": times,
            "mid_o": px,
            "mid_h": px,
            "mid_l": px,
            "mid_c": px,
            "bid_o": px - 0.0001,
            "bid_h": px + 0.0002,
            "bid_l": px - 0.0002,
            "bid_c": px,
            "ask_o": px + 0.0001,
            "ask_h": px + 0.0002,
            "ask_l": px - 0.0002,
            "ask_c": px,
        }
    )


def _engine_signals(n: int, *, enter: bool) -> engine.Signals:
    zeros = np.zeros(n, dtype=bool)
    entry_long = zeros.copy()
    exit_long = zeros.copy()
    if enter:
        entry_long[0] = True
        exit_long[2] = True
    return engine.Signals(
        entry_long=entry_long,
        entry_short=zeros.copy(),
        exit_long=exit_long,
        exit_short=zeros.copy(),
        timeframe_minutes=5,
    )


def test_a2_zero_trade_run_parquet_schema_matches_non_zero_run() -> None:
    bars = _engine_bars(6)
    trades_one = engine.simulate(bars, _engine_signals(6, enter=True), "EUR_USD")
    trades_zero = engine.simulate(bars, _engine_signals(6, enter=False), "EUR_USD")
    assert len(trades_one) == 1
    assert len(trades_zero) == 0

    def _result(trades: pd.DataFrame) -> runner.RunResult:
        return runner.RunResult(
            strategy=None,
            results={
                "EUR_USD": evaluate.InstrumentResult(
                    instrument="EUR_USD", status="ok", trades=trades, n_bars=len(bars)
                )
            },
            report={},
            meta={"split": "research", "created_at": "2026-01-02T00:00:00Z"},
        )

    rid_zero = runs.write_run("long", "schema", "name: schema_probe\n", _result(trades_zero))
    rid_one = runs.write_run("long", "schema", "name: schema_probe\n", _result(trades_one))

    root = config.paths().runs / "long" / "schema"
    schema_zero = pq.read_schema(root / rid_zero / "trades.parquet")
    schema_one = pq.read_schema(root / rid_one / "trades.parquet")

    assert schema_zero.names == list(engine.TRADES_COLUMNS)
    assert [(f.name, str(f.type)) for f in schema_zero] == [
        (f.name, str(f.type)) for f in schema_one
    ]


# --------------------------------------------------------------------------
# A3 - the research window boundaries live in exactly one module
# --------------------------------------------------------------------------
def test_a3_research_boundary_literals_are_confined_to_store_module() -> None:
    for path in sorted(SRC_ROOT.glob("*.py")):
        text = path.read_text(encoding="utf-8")
        for literal in ("2026-01-01", "2020-01-01"):
            if literal in text:
                assert path.stem == "store", (
                    f"'{literal}' may only appear in store.py, found it in {path.name}"
                )

    store_text = (SRC_ROOT / "store.py").read_text(encoding="utf-8")
    for line in store_text.splitlines():
        if "2026-01-01" in line:
            assert line.startswith("RESEARCH_END ="), f"unexpected research-end literal: {line!r}"
        if "2020-01-01" in line:
            assert line.startswith("RESEARCH_START ="), f"unexpected research-start literal: {line!r}"

    assert store.RESEARCH_START == pd.Timestamp("2020-01-01T00:00:00Z")
    assert store.RESEARCH_END == pd.Timestamp("2026-01-01T00:00:00Z")


# --------------------------------------------------------------------------
# A4 - minimal CI exists and runs pytest on python 3.12
# --------------------------------------------------------------------------
def test_a4_ci_workflow_runs_pytest_on_python_312() -> None:
    workflow = REPO_ROOT / ".github" / "workflows" / "test.yml"
    assert workflow.is_file(), "missing GitHub Actions workflow: .github/workflows/test.yml"
    text = workflow.read_text(encoding="utf-8")
    assert 'python-version: "3.12"' in text
    assert "pip install" in text
    assert "pytest" in text


# --------------------------------------------------------------------------
# A5 - environment metadata and strict integer timeframe
# --------------------------------------------------------------------------
STRATEGY_YAML = """
name: r0h_env_probe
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


def _build_pipeline(tmp_path: Path) -> list:
    """Ingest synthetic EUR_USD M1 bars and build the two built-in features."""
    times = pd.date_range("2024-01-02T00:00:00Z", periods=300, freq="1min", tz="UTC")
    idx = np.arange(300, dtype=np.float64)
    mid_c = 1.1000 + 0.0020 * np.sin(idx / 11.0) + 0.00002 * idx
    frame = pd.DataFrame(
        {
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
        }
    )
    zpath = tmp_path / "eur.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("EUR_USD.csv", frame.to_csv(index=False))
    data.ingest(zpath, instruments=["EUR_USD"])
    registry = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]
    features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=registry)
    return registry


def test_a5_run_meta_records_environment_versions_and_git_state(tmp_path: Path) -> None:
    registry = _build_pipeline(tmp_path)
    result = runner.run(
        STRATEGY_YAML,
        split=store.Split.RESEARCH,
        instruments=["EUR_USD"],
        registry=registry,
    )

    env = result.meta["env"]
    assert set(env) == {"python", "pandas", "numpy", "duckdb", "pyarrow", "talib"}
    for key, value in env.items():
        assert isinstance(value, str) and value, f"env[{key}] must be a non-empty string"

    git_dirty = result.meta["vega"]["git_dirty"]
    assert git_dirty is None or isinstance(git_dirty, bool)


def test_a5_schema_rejects_non_integer_timeframe_minutes() -> None:
    registry = features.list_features()
    template = STRATEGY_YAML.replace("timeframe_minutes: 5", "timeframe_minutes: __TF__")

    for bad in ("5.0", "true", "5.5"):
        with pytest.raises(YamlRejected):
            schema.parse(template.replace("__TF__", bad), registry)

    parsed = schema.parse(template.replace("__TF__", "5"), registry)
    assert parsed.timeframe_minutes == 5
    assert isinstance(parsed.timeframe_minutes, int)
