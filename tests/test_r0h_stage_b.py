"""R0-H Stage B regression tests (B1-B5).

Expected values are literals or hand-computed numbers, never derived from the
implementation under test.  Every test runs against a VEGA_HOME temp directory
(autouse fixture in tests/conftest.py).
"""

from __future__ import annotations

import hashlib
import json
import threading
import zipfile
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from vega import config, data, engine, errors, features, runner, schema, store

def _rows(n: int, *, start: str = "2024-01-02T00:00:00Z") -> list[str]:
    """n consecutive minute stamps in UTC, formatted like the M1 csv files."""
    return list(
        pd.date_range(start, periods=n, freq="1min", tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ")
    )


def _prices(n: int, *, base: float = 1.1000, step: float = 0.0001) -> list[float]:
    return [base + step * i for i in range(n)]


def _write_zip(
    zip_path: Path,
    payloads: dict[str, tuple[list[str], list[float]]],
) -> Path:
    """Write a zip of per-instrument M1 csv files."""
    with zipfile.ZipFile(zip_path, "w") as zf:
        for inst, (rows, prices) in payloads.items():
            frame = pd.DataFrame(
                {
                    "instrument": inst,
                    "is_complete": True,
                    "time": rows,
                    "volume": 10,
                    "mid_o": [p - 0.0001 for p in prices],
                    "mid_h": [p + 0.0003 for p in prices],
                    "mid_l": [p - 0.0003 for p in prices],
                    "mid_c": prices,
                    "bid_o": [p - 0.0002 for p in prices],
                    "bid_h": [p + 0.0002 for p in prices],
                    "bid_l": [p - 0.0004 for p in prices],
                    "bid_c": [p - 0.0001 for p in prices],
                    "ask_o": prices,
                    "ask_h": [p + 0.0004 for p in prices],
                    "ask_l": [p - 0.0002 for p in prices],
                    "ask_c": [p + 0.0001 for p in prices],
                }
            )
            zf.writestr(f"{inst}.csv", frame.to_csv(index=False))
    return zip_path


STRATEGY_YAML = """
name: r0h_stage_b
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


def _registry() -> list:
    return [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]


# --------------------------------------------------------------------------
# B1 - the preparation split is sealed behind a private sentinel token
# --------------------------------------------------------------------------
def test_b1_external_prep_access_is_locked(tmp_path: Path) -> None:
    research = _rows(300)
    holdout = _rows(10, start="2026-01-01T00:00:00Z")
    zpath = _write_zip(
        tmp_path / "eur.zip",
        {"EUR_USD": (research + holdout, _prices(310))},
    )
    data.ingest(zpath, instruments=["EUR_USD"])

    with pytest.raises(errors.PrepLocked):
        store.read_bars("EUR_USD", 5, "prep")
    with pytest.raises(errors.PrepLocked):
        store.read_features("EUR_USD", 5, "prep")
    with pytest.raises(errors.PrepLocked):
        store.list_instruments("prep")
    with pytest.raises(errors.PrepLocked):
        store.manifest("prep")


def test_b1_runner_rejects_prep_split(tmp_path: Path) -> None:
    zpath = _write_zip(tmp_path / "eur.zip", {"EUR_USD": (_rows(300), _prices(300))})
    data.ingest(zpath, instruments=["EUR_USD"])
    registry = _registry()
    features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=registry)

    with pytest.raises(errors.PrepLocked):
        runner.run(STRATEGY_YAML, split="prep", instruments=["EUR_USD"], registry=registry)


def test_b1_feature_build_still_works(tmp_path: Path) -> None:
    research = _rows(300)
    holdout = _rows(10, start="2026-01-01T00:00:00Z")
    zpath = _write_zip(
        tmp_path / "eur.zip",
        {"EUR_USD": (research + holdout, _prices(310))},
    )
    data.ingest(zpath, instruments=["EUR_USD"])

    report = features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=_registry())
    assert report["state"] == "ready"
    assert report["feature_set_id"]


# --------------------------------------------------------------------------
# B2 - content-digest data_id and stale feature detection
# --------------------------------------------------------------------------
def test_b2_data_id_changes_when_only_prices_change(tmp_path: Path) -> None:
    rows = _rows(300)
    data.ingest(
        _write_zip(tmp_path / "a.zip", {"EUR_USD": (rows, _prices(300))}),
        instruments=["EUR_USD"],
    )
    first_id = store.manifest("research")["data_id"]

    changed = _prices(300)
    for i in range(100):
        changed[i] += 0.01
    data.ingest(
        _write_zip(tmp_path / "b.zip", {"EUR_USD": (rows, changed)}),
        instruments=["EUR_USD"],
    )

    manifest = store.manifest("research")
    assert manifest["data_id"] != first_id
    # Same row count, same first/last: only the content digest moved.
    assert manifest["data"]["EUR_USD"]["rows"] == 60
    assert manifest["data"]["EUR_USD"]["first"] == "2024-01-02T00:00:00Z"
    assert manifest["data"]["EUR_USD"]["last"] == "2024-01-02T04:55:00Z"


def test_b2_manifest_does_not_read_market_data(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data.ingest(
        _write_zip(tmp_path / "eur.zip", {"EUR_USD": (_rows(300), _prices(300))}),
        instruments=["EUR_USD"],
    )

    def _boom(*args: object, **kwargs: object) -> None:
        raise AssertionError("store.manifest() must not read market data")

    monkeypatch.setattr(store, "read_bars", _boom)
    manifest = store.manifest("research")
    assert manifest["data"]["EUR_USD"]["rows"] == 60
    assert manifest["data_id"]


def test_b2_stale_features_are_rejected_then_recovered(tmp_path: Path) -> None:
    rows = _rows(300)
    data.ingest(
        _write_zip(tmp_path / "a.zip", {"EUR_USD": (rows, _prices(300))}),
        instruments=["EUR_USD"],
    )
    registry = _registry()
    features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=registry)

    changed = _prices(300)
    for i in range(50):
        changed[i] += 0.005
    data.ingest(
        _write_zip(tmp_path / "b.zip", {"EUR_USD": (rows, changed)}),
        instruments=["EUR_USD"],
    )

    with pytest.raises(errors.FeaturesStale):
        runner.run(
            STRATEGY_YAML,
            split=store.Split.RESEARCH,
            instruments=["EUR_USD"],
            registry=registry,
        )

    # Rebuilding the features against the new data restores the run.
    features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=registry)
    result = runner.run(
        STRATEGY_YAML,
        split=store.Split.RESEARCH,
        instruments=["EUR_USD"],
        registry=registry,
    )
    assert result.results["EUR_USD"].status == "ok"


def test_b2_manifest_never_exposes_holdout_timestamps(tmp_path: Path) -> None:
    research = _rows(300)
    holdout = _rows(10, start="2026-01-01T00:00:00Z")
    data.ingest(
        _write_zip(tmp_path / "eur.zip", {"EUR_USD": (research + holdout, _prices(310))}),
        instruments=["EUR_USD"],
    )

    manifest = store.manifest("research")
    for entry in manifest["data"].values():
        assert entry["rows"] == 60
        assert pd.Timestamp(entry["last"]) < store.RESEARCH_END
        assert pd.Timestamp(entry["first"]) < store.RESEARCH_END


# --------------------------------------------------------------------------
# B3 - generation pointer publishing
# --------------------------------------------------------------------------
def test_b3_failed_pointer_switch_keeps_the_previous_generation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data.ingest(
        _write_zip(tmp_path / "eur.zip", {"EUR_USD": (_rows(300), _prices(300))}),
        instruments=["EUR_USD"],
    )
    registry = _registry()
    first = features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=registry)

    before = store.read_features("EUR_USD", 5, split=store.Split.RESEARCH)
    before_hash = hashlib.sha256(
        pd.util.hash_pandas_object(before, index=True).values.tobytes()
    ).hexdigest()
    pointer_bytes = config.paths().features_current.read_bytes()

    def _boom(layout: object, payload: dict) -> None:
        raise OSError("boom before the pointer switch")

    monkeypatch.setattr(features, "_write_current_pointer", _boom)
    with pytest.raises(OSError, match="boom"):
        features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=registry)

    # The pointer still names the first generation, and readers are unaffected.
    assert config.paths().features_current.read_bytes() == pointer_bytes
    pointer = json.loads(config.paths().features_current.read_text(encoding="utf-8"))
    assert pointer["generation_id"] == first["generation_id"]

    after = store.read_features("EUR_USD", 5, split=store.Split.RESEARCH)
    after_hash = hashlib.sha256(
        pd.util.hash_pandas_object(after, index=True).values.tobytes()
    ).hexdigest()
    assert after_hash == before_hash


def test_b3_partial_build_is_rejected(tmp_path: Path) -> None:
    data.ingest(
        _write_zip(
            tmp_path / "eur.zip",
            {
                "EUR_USD": (_rows(300), _prices(300)),
                "GBP_USD": (_rows(300), _prices(300, base=1.2000)),
            },
        ),
        instruments=["EUR_USD", "GBP_USD"],
    )
    with pytest.raises(errors.PartialBuild):
        features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=_registry())


def test_b3_concurrent_builds_report_build_busy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data.ingest(
        _write_zip(tmp_path / "eur.zip", {"EUR_USD": (_rows(300), _prices(300))}),
        instruments=["EUR_USD"],
    )
    registry = _registry()

    started = threading.Event()
    release = threading.Event()
    original_pool = ProcessPoolExecutor

    def _slow_pool(*args: object, **kwargs: object):
        started.set()
        release.wait(30)
        return original_pool(*args, **kwargs)

    monkeypatch.setattr(features, "ProcessPoolExecutor", _slow_pool)

    failures: list[BaseException] = []

    def _worker() -> None:
        try:
            features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=registry)
        except BaseException as exc:  # noqa: BLE001 - captured for the assertion below
            failures.append(exc)

    worker = threading.Thread(target=_worker)
    worker.start()
    assert started.wait(30), "the first build never started"

    with pytest.raises(errors.BuildBusy):
        features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=registry)

    release.set()
    worker.join(timeout=60)
    assert not failures


# --------------------------------------------------------------------------
# B4 - internally inconsistent OHLC rows are dropped
# --------------------------------------------------------------------------
def _ohlc_row(ts: str, **overrides: object) -> dict[str, object]:
    row: dict[str, object] = {
        "instrument": "EUR_USD",
        "is_complete": True,
        "time": ts,
        "volume": 10,
        "mid_o": 1.1000,
        "mid_h": 1.1010,
        "mid_l": 1.0990,
        "mid_c": 1.1005,
        "bid_o": 1.0999,
        "bid_h": 1.1009,
        "bid_l": 1.0989,
        "bid_c": 1.1004,
        "ask_o": 1.1001,
        "ask_h": 1.1011,
        "ask_l": 1.0991,
        "ask_c": 1.1006,
    }
    row.update(overrides)
    return row


def test_b4_bad_ohlc_rows_are_dropped() -> None:
    frame = pd.DataFrame(
        [
            _ohlc_row("2024-01-02T10:00:00Z"),
            # high below low on all three quote groups, still positive and not crossed
            _ohlc_row("2024-01-02T10:01:00Z", mid_h=1.0000, bid_h=1.0000, ask_h=1.0000),
            _ohlc_row("2024-01-02T10:02:00Z"),
        ]
    )
    cleaned, stats = data.clean_1m(frame)

    assert stats.rows_in == 3
    assert stats.rows_out == 2
    assert stats.dropped["bad_ohlc"] == 1
    assert list(cleaned["time"]) == [
        pd.Timestamp("2024-01-02T10:00:00Z"),
        pd.Timestamp("2024-01-02T10:02:00Z"),
    ]


# --------------------------------------------------------------------------
# B5 - explicit microsecond UTC timestamps
# --------------------------------------------------------------------------
def test_b5_cleaning_casts_time_columns_to_microsecond_utc() -> None:
    # A nanosecond input must still come out as microseconds: the cast has to be
    # explicit, it cannot be inherited from whatever pandas defaults to.
    frame = pd.DataFrame(
        [
            _ohlc_row("2024-01-02T10:00:00Z"),
            _ohlc_row("2024-01-02T10:01:00Z"),
        ]
    )
    frame["time"] = pd.to_datetime(frame["time"], utc=True).astype("datetime64[ns, UTC]")

    cleaned, _ = data.clean_1m(frame)
    assert cleaned["time"].dtype == "datetime64[us, UTC]"

    aggregated = data.aggregate(cleaned, 5)
    assert aggregated["time"].dtype == "datetime64[us, UTC]"

    assert engine._empty_trades()["signal_time"].dtype == "datetime64[us, UTC]"
    assert engine._empty_trades()["entry_time"].dtype == "datetime64[us, UTC]"
    assert engine._empty_trades()["exit_time"].dtype == "datetime64[us, UTC]"


def test_b5_end_to_end_time_dtypes(tmp_path: Path) -> None:
    data.ingest(
        _write_zip(tmp_path / "eur.zip", {"EUR_USD": (_rows(300), _prices(300))}),
        instruments=["EUR_USD"],
    )
    bars = store.read_bars("EUR_USD", 5, "research")
    assert bars["time"].dtype == "datetime64[us, UTC]"

    features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=_registry())
    feats = store.read_features("EUR_USD", 5, "research")
    assert feats["time"].dtype == "datetime64[us, UTC]"

    times = pd.date_range("2024-01-02T00:00:00Z", periods=6, freq="5min", tz="UTC")
    px = np.array([1.1000 + 0.001 * i for i in range(6)], dtype=np.float64)
    engine_bars = pd.DataFrame(
        {
            "time": times,
            "bid_o": px - 0.0001,
            "bid_h": px + 0.0002,
            "bid_l": px - 0.0002,
            "ask_o": px + 0.0001,
            "ask_h": px + 0.0002,
        }
    )
    zeros = np.zeros(6, dtype=bool)
    entry_long = zeros.copy()
    entry_long[0] = True
    exit_long = zeros.copy()
    exit_long[2] = True
    trades = engine.simulate(
        engine_bars,
        engine.Signals(
            entry_long=entry_long,
            entry_short=zeros.copy(),
            exit_long=exit_long,
            exit_short=zeros.copy(),
            timeframe_minutes=5,
        ),
        "EUR_USD",
    )
    assert len(trades) == 1
    for column in ("signal_time", "entry_time", "exit_time"):
        assert trades[column].dtype == "datetime64[us, UTC]"
