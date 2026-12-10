from __future__ import annotations

import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from vega import catalog, config, data, store
from vega.errors import HoldoutLocked, MissingColumns, NoData, PrepLocked
from vega.evaluate import Window


def _make_m1_df(rows: list[dict[str, object]]) -> pd.DataFrame:
    return pd.DataFrame(rows)


def _m1_row(
    ts: str,
    *,
    mid: tuple[float, float, float, float] = (1.1000, 1.1010, 1.0990, 1.1005),
    bid: tuple[float, float, float, float] = (1.0999, 1.1009, 1.0989, 1.1004),
    ask: tuple[float, float, float, float] = (1.1001, 1.1011, 1.0991, 1.1006),
    volume: int = 10,
    is_complete: bool = True,
    instrument: str = "EUR_USD",
) -> dict[str, object]:
    return {
        "instrument": instrument,
        "is_complete": is_complete,
        "time": ts,
        "volume": volume,
        "mid_o": mid[0],
        "mid_h": mid[1],
        "mid_l": mid[2],
        "mid_c": mid[3],
        "bid_o": bid[0],
        "bid_h": bid[1],
        "bid_l": bid[2],
        "bid_c": bid[3],
        "ask_o": ask[0],
        "ask_h": ask[1],
        "ask_l": ask[2],
        "ask_c": ask[3],
    }


def test_clean_1m_filters_incomplete_bad_price_crossed_and_duplicates() -> None:
    df = _make_m1_df([
        _m1_row("2024-01-02T10:01:00Z", volume=15),
        _m1_row("2024-01-02T10:00:00Z", volume=10),
        _m1_row("2024-01-02T10:01:00Z", volume=999),  # duplicate -> dropped
        _m1_row("2024-01-02T10:02:00Z", is_complete=False),  # incomplete -> dropped
        _m1_row(
            "2024-01-02T10:03:00Z",
            bid=(1.1020, 1.1020, 1.1020, 1.1020),
            ask=(1.1010, 1.1025, 1.1015, 1.1025),  # crossed ask_o < bid_o -> dropped
        ),
        _m1_row("2024-01-02T10:04:00Z", mid=(np.nan, 1.1, 1.0, 1.1)),  # bad_price -> dropped
        _m1_row("2024-01-02T10:05:00Z", bid=(0.0, 1.1, 1.0, 1.1)),  # bad_price <= 0 -> dropped
    ])
    cleaned, stats = data.clean_1m(df)

    assert stats.rows_in == 7
    assert stats.rows_out == 2
    assert stats.dropped == {
        "incomplete": 1,
        "bad_price": 2,
        "crossed": 1,
        "bad_ohlc": 0,
        "duplicate": 1,
    }
    assert list(cleaned["time"]) == [
        pd.Timestamp("2024-01-02T10:00:00Z"),
        pd.Timestamp("2024-01-02T10:01:00Z"),
    ]
    assert list(cleaned["volume"]) == [10, 15]

    with pytest.raises(MissingColumns):
        data.clean_1m(df.drop(columns=["mid_c"]))


def test_aggregate_5m_and_1h_preserves_gaps_and_three_quote_sets() -> None:
    rows = [
        _m1_row(
            f"2024-01-02T10:0{m}:00Z",
            mid=(10 + m, 20 + m, 5 + m, 12 + m),
            bid=(9 + m, 19 + m, 4 + m, 11 + m),
            ask=(11 + m, 21 + m, 6 + m, 13 + m),
            volume=10 + m,
        )
        for m in range(5)
    ]
    # Second 5m bucket missing 1 minute (4 rows)
    rows.extend(
        _m1_row(
            f"2024-01-02T10:0{m}:00Z",
            mid=(30 + m, 40 + m, 25 + m, 32 + m),
            bid=(29 + m, 39 + m, 24 + m, 31 + m),
            ask=(31 + m, 41 + m, 26 + m, 33 + m),
            volume=20,
        )
        for m in [5, 6, 8, 9]
    )
    # Gap across weekend -> Monday 2024-01-08 00:00
    rows.append(_m1_row("2024-01-08T00:00:00Z", volume=5))

    cleaned, _ = data.clean_1m(_make_m1_df(rows))
    bars_5m = data.aggregate(cleaned, 5)

    assert "instrument" not in bars_5m.columns
    assert len(bars_5m) == 3  # no empty gap rows filled!
    assert list(bars_5m["n_bars"]) == [5, 4, 1]
    assert bars_5m.iloc[0]["time"] == pd.Timestamp("2024-01-02T10:00:00Z")
    assert bars_5m.iloc[0]["mid_o"] == pytest.approx(10.0)
    assert bars_5m.iloc[0]["mid_h"] == pytest.approx(24.0)
    assert bars_5m.iloc[0]["mid_l"] == pytest.approx(5.0)
    assert bars_5m.iloc[0]["mid_c"] == pytest.approx(16.0)
    assert bars_5m.iloc[0]["bid_o"] == pytest.approx(9.0)
    assert bars_5m.iloc[0]["ask_c"] == pytest.approx(17.0)
    assert bars_5m.iloc[0]["volume"] == 10 + 11 + 12 + 13 + 14

    bars_1h = data.aggregate(cleaned, 60)
    assert len(bars_1h) == 2
    assert list(bars_1h["n_bars"]) == [9, 1]


def test_ingest_catalog_utc_and_store_research_isolation(tmp_path: Path) -> None:
    # Build zip containing research (2025) and holdout (2026) rows
    rows = [
        _m1_row("2025-12-31T23:55:00Z", volume=10),
        _m1_row("2025-12-31T23:56:00Z", volume=10),
        _m1_row("2026-01-01T00:00:00Z", volume=20),
        _m1_row("2026-01-01T00:01:00Z", volume=20),
    ]
    csv_text = pd.DataFrame(rows).to_csv(index=False)
    zip_path = tmp_path / "prices.zip"
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("EUR_USD.csv", csv_text)

    reports = data.ingest(zip_path, instruments=["EUR_USD"])
    assert len(reports) == 1
    assert reports[0]["instrument"] == "EUR_USD"
    assert reports[0]["rows_out"] == 4

    # Catalog enforces UTC even on read-only connections
    con = catalog.open_catalog(config.paths().catalog, read_only=True)
    try:
        tz = con.execute("SELECT current_setting('TimeZone')").fetchone()[0]
        assert tz == "UTC"
    finally:
        con.close()

    # store RESEARCH must exclude >= 2026-01-01
    bars_res = store.read_bars("EUR_USD", 5, split=store.Split.RESEARCH)
    assert len(bars_res) == 1
    assert bars_res["time"].max() < store.RESEARCH_END

    m = store.manifest(split=store.Split.RESEARCH)
    assert m["data"]["EUR_USD"]["rows"] == 1
    assert pd.Timestamp(m["data"]["EUR_USD"]["last"]) < store.RESEARCH_END
    assert store.list_instruments(split=store.Split.RESEARCH) == ["EUR_USD"]

    # HOLDOUT without token is blocked
    with pytest.raises(HoldoutLocked):
        store.read_bars("EUR_USD", 5, split=store.Split.HOLDOUT)

    # Missing instrument raises NoData
    with pytest.raises(NoData):
        store.read_bars("GBP_USD", 5, split=store.Split.RESEARCH)


def test_store_coverage_three_weeks_fixture(tmp_path: Path) -> None:
    # Construct 3 non-edge weeks inside [2024-01-01, 2024-01-22) + edge checks
    # Week 1 (Jan 1): 100 bars; Week 2 (Jan 8): 100 bars; Week 3 (Jan 15): 45 bars
    # Median = 100, 60% = 60 -> Week 3 (45 < 60) is thin_quotes!
    p5 = config.paths().data_5m
    p5.mkdir(parents=True, exist_ok=True)
    times = list(pd.date_range("2024-01-01T00:00:00Z", periods=100, freq="5min", tz="UTC"))
    times += list(pd.date_range("2024-01-08T00:00:00Z", periods=100, freq="5min", tz="UTC"))
    times += list(pd.date_range("2024-01-15T00:00:00Z", periods=45, freq="5min", tz="UTC"))
    df = pd.DataFrame({
        "time": times,
        "volume": np.ones(len(times), dtype=np.int64),
        "n_bars": np.full(len(times), 5, dtype=np.int16),
        "mid_o": 1.1, "mid_h": 1.1, "mid_l": 1.1, "mid_c": 1.1,
        "bid_o": 1.09, "bid_h": 1.09, "bid_l": 1.09, "bid_c": 1.09,
        "ask_o": 1.11, "ask_h": 1.11, "ask_l": 1.11, "ask_c": 1.11,
    })
    df.to_parquet(p5 / "EUR_USD.parquet", index=False)

    # Add edge weeks around [2023-12-31, 2024-01-23)
    win = Window(
        start=pd.Timestamp("2023-12-31T00:00:00Z"),
        end=pd.Timestamp("2024-01-23T00:00:00Z"),
        split="research",
    )
    cov = store.coverage(win)
    statuses = dict(zip(
        [pd.Timestamp(w).strftime("%Y-%m-%d") for w in cov.weeks["week_start"]],
        cov.weeks["status"],
    ))
    assert statuses["2023-12-25"] == "partial_edge"
    assert statuses["2024-01-01"] == "ok"
    assert statuses["2024-01-08"] == "ok"
    assert statuses["2024-01-15"] == "thin_quotes"
    assert statuses["2024-01-22"] == "partial_edge"
    assert cov.years == []


def _write_5m_fixture(times: list[pd.Timestamp], name: str = "EUR_USD") -> None:
    p5 = config.paths().data_5m
    p5.mkdir(parents=True, exist_ok=True)
    df = pd.DataFrame({
        "time": pd.DatetimeIndex(times, tz="UTC"),
        "volume": np.ones(len(times), dtype=np.int64),
        "n_bars": np.full(len(times), 5, dtype=np.int16),
        "mid_o": 1.1, "mid_h": 1.1, "mid_l": 1.1, "mid_c": 1.1,
        "bid_o": 1.09, "bid_h": 1.09, "bid_l": 1.09, "bid_c": 1.09,
        "ask_o": 1.11, "ask_h": 1.11, "ask_l": 1.11, "ask_c": 1.11,
    })
    df.to_parquet(p5 / f"{name}.parquet", index=False)


def test_store_coverage_rejects_non_research_splits() -> None:
    _write_5m_fixture([pd.Timestamp("2024-01-01T00:00:00Z")])

    with pytest.raises(HoldoutLocked):
        store.coverage(Window(
            start=pd.Timestamp("2026-01-01T00:00:00Z"),
            end=pd.Timestamp("2026-02-01T00:00:00Z"),
            split="holdout",
        ))

    with pytest.raises(PrepLocked):
        store.coverage(Window(
            start=pd.Timestamp("2024-01-01T00:00:00Z"),
            end=pd.Timestamp("2024-02-01T00:00:00Z"),
            split="prep",  # type: ignore[arg-type]
        ))


def test_store_coverage_clamps_window_to_research_bounds_and_full_years() -> None:
    times = [
        pd.Timestamp("2019-12-31T23:55:00Z"),  # before RESEARCH_START -> excluded
        pd.Timestamp("2020-01-01T00:00:00Z"),  # week 2019-12-30 inside research
        *list(pd.date_range("2020-01-06T00:00:00Z", periods=10, freq="5min", tz="UTC")),
        pd.Timestamp("2025-12-31T23:55:00Z"),  # week 2025-12-29 inside research
        pd.Timestamp("2026-01-01T00:00:00Z"),  # at RESEARCH_END -> excluded
    ]
    _write_5m_fixture(times)

    cov = store.coverage(Window(
        start=pd.Timestamp("2019-01-01T00:00:00Z"),
        end=pd.Timestamp("2026-06-01T00:00:00Z"),
        split="research",
    ))
    assert cov.years == [2020, 2021, 2022, 2023, 2024, 2025]

    first_week = cov.weeks.iloc[0]
    last_week = cov.weeks.iloc[-1]
    assert pd.Timestamp(first_week["week_start"]) == pd.Timestamp("2019-12-30T00:00:00Z")
    assert first_week["status"] == "partial_edge"
    assert first_week["pool_bars"] == 1  # 2019-12-31 row excluded
    assert pd.Timestamp(last_week["week_start"]) == pd.Timestamp("2025-12-29T00:00:00Z")
    assert last_week["status"] == "partial_edge"
    assert last_week["pool_bars"] == 1  # 2026-01-01 row excluded

    after_end = store.coverage(Window(
        start=pd.Timestamp("2026-01-01T00:00:00Z"),
        end=pd.Timestamp("2026-02-01T00:00:00Z"),
        split="research",
    ))
    assert len(after_end.weeks) == 0
    assert after_end.years == []

    before_start = store.coverage(Window(
        start=pd.Timestamp("2019-01-01T00:00:00Z"),
        end=pd.Timestamp("2019-12-31T00:00:00Z"),
        split="research",
    ))
    assert len(before_start.weeks) == 0
    assert before_start.years == []


def test_store_coverage_even_median_zero_baseline_and_zero_quote_weeks() -> None:
    times = [
        # Even non-edge weeks in [2024-01-01, 2024-01-29):
        # 2024-01-01: 0, 2024-01-08: 80, 2024-01-15: 200, 2024-01-22: 300
        # median = (80 + 200) / 2 = 140; 60% = 84 -> 0 and 80 are thin_quotes
        *list(pd.date_range("2024-01-08T00:00:00Z", periods=80, freq="5min", tz="UTC")),
        *list(pd.date_range("2024-01-15T00:00:00Z", periods=200, freq="5min", tz="UTC")),
        *list(pd.date_range("2024-01-22T00:00:00Z", periods=300, freq="5min", tz="UTC")),
        # Majority zero-quote weeks in [2024-02-05, 2024-02-26):
        # 2024-02-05: 0, 2024-02-12: 0, 2024-02-19: 12 -> baseline = 0
        *list(pd.date_range("2024-02-19T00:00:00Z", periods=12, freq="5min", tz="UTC")),
    ]
    _write_5m_fixture(times)

    cov_even = store.coverage(Window(
        start=pd.Timestamp("2024-01-01T00:00:00Z"),
        end=pd.Timestamp("2024-01-29T00:00:00Z"),
        split="research",
    ))
    statuses_even = dict(zip(
        [pd.Timestamp(w).strftime("%Y-%m-%d") for w in cov_even.weeks["week_start"]],
        cov_even.weeks["status"],
    ))
    assert statuses_even == {
        "2024-01-01": "thin_quotes",
        "2024-01-08": "thin_quotes",
        "2024-01-15": "ok",
        "2024-01-22": "ok",
    }

    cov_zero_base = store.coverage(Window(
        start=pd.Timestamp("2024-02-05T00:00:00Z"),
        end=pd.Timestamp("2024-02-26T00:00:00Z"),
        split="research",
    ))
    statuses_zero = dict(zip(
        [pd.Timestamp(w).strftime("%Y-%m-%d") for w in cov_zero_base.weeks["week_start"]],
        cov_zero_base.weeks["status"],
    ))
    assert statuses_zero == {
        "2024-02-05": "thin_quotes",
        "2024-02-12": "thin_quotes",
        "2024-02-19": "ok",
    }


def test_feature_view_path_must_match_exactly() -> None:
    """The catalog view must point at the published generation, exactly (S6)."""
    sql = (
        "SELECT * FROM read_parquet('/vega/data/features/generations/g0004/5m/*.parquet', "
        "filename=true)"
    )
    assert store._view_reads_exactly(sql, "/vega/data/features/generations/g0004/5m/*.parquet")
    # A longer generation id that merely contains the published one must not match.
    assert not store._view_reads_exactly(sql, "/vega/data/features/generations/g00040/5m/*.parquet")
    # Nor may the other timeframe.
    assert not store._view_reads_exactly(sql, "/vega/data/features/generations/g0004/1h/*.parquet")
    assert not store._view_reads_exactly("SELECT 1", "/vega/x/*.parquet")
