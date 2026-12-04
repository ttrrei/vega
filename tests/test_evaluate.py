from __future__ import annotations

import pandas as pd
import pytest

from vega.engine import TRADES_COLUMNS
from vega.evaluate import Coverage, InstrumentResult, Window, evaluate, rank_runs


def _trades(rows: list[dict[str, object]]) -> pd.DataFrame:
    if not rows:
        return pd.DataFrame(columns=TRADES_COLUMNS)
    df = pd.DataFrame(rows)
    for col in ("signal_time", "entry_time", "exit_time"):
        df[col] = pd.to_datetime(df[col], utc=True)
    return df[TRADES_COLUMNS]


def _coverage(week_specs: list[tuple[str, int, str]], years: list[int]) -> Coverage:
    df = pd.DataFrame([
        {
            "week_start": pd.Timestamp(ws, tz="UTC"),
            "pool_bars": pb,
            "status": st,
        }
        for ws, pb, st in week_specs
    ])
    return Coverage(weeks=df, years=years)


def test_evaluate_single_instrument_r0_geomean_risk_and_goals() -> None:
    window = Window(
        start=pd.Timestamp("2024-01-01T00:00:00Z"),
        end=pd.Timestamp("2024-01-22T00:00:00Z"),
        split="research",
    )
    cov = _coverage(
        [
            ("2024-01-01T00:00:00Z", 100, "ok"),
            ("2024-01-08T00:00:00Z", 100, "ok"),
            ("2024-01-15T00:00:00Z", 30, "thin_quotes"),
        ],
        years=[],
    )
    trades = _trades([
        {
            "instrument": "EUR_USD",
            "side": "long",
            "signal_time": "2024-01-02T10:00:00Z",
            "entry_time": "2024-01-02T10:00:00Z",
            "entry_price": 100.0,
            "exit_time": "2024-01-02T10:10:00Z",
            "exit_price": 102.0,
            "exit_reason": "structure_exit",
            "net_return": 0.02,
            "max_adverse": 0.005,  # exact 0.5% -> NOT strictly > 0.5%
            "bars_held": 2,
        },
        {
            "instrument": "EUR_USD",
            "side": "short",
            "signal_time": "2024-01-09T10:00:00Z",
            "entry_time": "2024-01-09T10:00:00Z",
            "entry_price": 100.0,
            "exit_time": "2024-01-09T10:05:00Z",
            "exit_price": 102.0,
            "exit_reason": "stop_loss",
            "net_return": -0.02,
            "max_adverse": 0.02,  # > 0.5%
            "bars_held": 1,
        },
    ])
    res = {"EUR_USD": InstrumentResult(instrument="EUR_USD", status="ok", trades=trades, n_bars=230)}
    report = evaluate(res, ["EUR_USD"], cov, window)

    inst = report["instruments"]["EUR_USD"]
    assert inst["n_trades"] == 2
    assert inst["n_long"] == 1
    assert inst["n_short"] == 1
    assert inst["median"] == pytest.approx(0.0)
    # geomean of (+0.02, -0.02): sqrt(1.02 * 0.98) - 1 = sqrt(0.9996) - 1
    expected_gm = (1.02 * 0.98) ** 0.5 - 1.0
    assert inst["geomean"] == pytest.approx(expected_gm)
    assert inst["geomean_note"] is None
    assert inst["profitable"] is False
    assert inst["mae_gt_0_5pct"] == 1
    assert inst["exits"] == {"structure_exit": 1, "stop_loss": 1, "stop_gap": 0}

    assert report["pool"]["complete"] is True
    assert report["pool"]["n_zero_trade"] == 0
    assert report["strip_best"] is None  # < 2 instruments
    assert report["risk"]["hard_stops"] == 1
    assert report["risk"]["mae_gt_0_5pct"] == 1
    assert report["risk"]["by_reason"]["stop_gap"]["n"] == 0
    assert report["risk"]["by_reason"]["stop_gap"]["share"] == pytest.approx(0.0)
    assert report["risk"]["by_reason"]["stop_gap"]["median"] is None
    assert report["direction"] == {"long_entries": 1, "short_entries": 1, "both": True}

    # G2 is null when years=[]
    goals_by_id = {g["id"]: g for g in report["goals"]}
    assert goals_by_id["G2"]["description"] == "Instrument-year coverage"
    assert goals_by_id["G2"]["met"] is None
    assert goals_by_id["G2"]["actual"] is None
    assert goals_by_id["G2"]["gap"] is None
    assert goals_by_id["G3"]["actual"] == 0
    assert goals_by_id["G3"]["gap"] == 2  # 2 ok weeks both < 5
    assert goals_by_id["G5"]["met"] is None
    assert report["goals_all_met"] is False


def test_evaluate_log1p_precision_zero_factor_and_negative_factor() -> None:
    window = Window(
        start=pd.Timestamp("2024-01-01T00:00:00Z"),
        end=pd.Timestamp("2024-01-08T00:00:00Z"),
        split="research",
    )
    cov = _coverage([], years=[])

    # Tiny positive return ~1e-16 must stay positive, not round to 0
    tiny_trades = _trades([
        {
            "instrument": "A",
            "side": "long",
            "signal_time": "2024-01-02T00:00:00Z",
            "entry_time": "2024-01-02T00:00:00Z",
            "entry_price": 1.0,
            "exit_time": "2024-01-02T00:05:00Z",
            "exit_price": 1.0,
            "exit_reason": "structure_exit",
            "net_return": 1e-16,
            "max_adverse": 0.0,
            "bars_held": 1,
        }
    ])
    r_tiny = evaluate({"A": InstrumentResult("A", "ok", tiny_trades, 10)}, ["A"], cov, window)
    assert r_tiny["instruments"]["A"]["geomean"] > 0.0
    assert r_tiny["instruments"]["A"]["profitable"] is True

    # Factor == 0 (r = -1.0) -> geomean = -1.0
    zero_factor = _trades([
        {
            "instrument": "A",
            "side": "short",
            "signal_time": "2024-01-02T00:00:00Z",
            "entry_time": "2024-01-02T00:00:00Z",
            "entry_price": 1.0,
            "exit_time": "2024-01-02T00:05:00Z",
            "exit_price": 2.0,
            "exit_reason": "stop_gap",
            "net_return": -1.0,
            "max_adverse": 1.0,
            "bars_held": 0,
        }
    ])
    r_zf = evaluate({"A": InstrumentResult("A", "ok", zero_factor, 10)}, ["A"], cov, window)
    assert r_zf["instruments"]["A"]["geomean"] == pytest.approx(-1.0)
    assert r_zf["instruments"]["A"]["geomean_note"] is None
    assert r_zf["pool"]["complete"] is True

    # Factor < 0 (r = -1.1) -> negative_factor propagates to pool and strip_best=None
    neg_factor = _trades([
        {
            "instrument": "A",
            "side": "short",
            "signal_time": "2024-01-02T00:00:00Z",
            "entry_time": "2024-01-02T00:00:00Z",
            "entry_price": 1.0,
            "exit_time": "2024-01-02T00:05:00Z",
            "exit_price": 2.1,
            "exit_reason": "stop_gap",
            "net_return": -1.1,
            "max_adverse": 1.1,
            "bars_held": 0,
        }
    ])
    r_nf = evaluate(
        {
            "A": InstrumentResult("A", "ok", neg_factor, 10),
            "B": InstrumentResult("B", "ok", _trades([]), 10),
        },
        ["A", "B"],
        cov,
        window,
    )
    assert r_nf["instruments"]["A"]["geomean"] is None
    assert r_nf["instruments"]["A"]["geomean_note"] == "negative_factor"
    assert r_nf["pool"]["n_invalid"] == 1
    assert r_nf["pool"]["geomean_of_geomeans"] is None
    assert r_nf["pool"]["complete"] is False
    assert r_nf["strip_best"] is None


def test_evaluate_failed_zero_trade_strip_best_tiebreak_and_rank_runs() -> None:
    window = Window(
        start=pd.Timestamp("2024-01-01T00:00:00Z"),
        end=pd.Timestamp("2024-01-08T00:00:00Z"),
        split="research",
    )
    cov = _coverage([], years=[])
    win_trade_b = _trades([
        {
            "instrument": "B_INST",
            "side": "long",
            "signal_time": "2024-01-02T00:00:00Z",
            "entry_time": "2024-01-02T00:00:00Z",
            "entry_price": 100.0,
            "exit_time": "2024-01-02T00:05:00Z",
            "exit_price": 101.0,
            "exit_reason": "structure_exit",
            "net_return": 0.01,
            "max_adverse": 0.0,
            "bars_held": 1,
        }
    ])
    win_trade_a = _trades([
        {
            "instrument": "A_INST",
            "side": "long",
            "signal_time": "2024-01-02T00:00:00Z",
            "entry_time": "2024-01-02T00:00:00Z",
            "entry_price": 100.0,
            "exit_time": "2024-01-02T00:05:00Z",
            "exit_price": 101.0,
            "exit_reason": "structure_exit",
            "net_return": 0.01,
            "max_adverse": 0.0,
            "bars_held": 1,
        }
    ])
    res = {
        "B_INST": InstrumentResult("B_INST", "ok", win_trade_b, 10),
        "A_INST": InstrumentResult("A_INST", "ok", win_trade_a, 10),
        "C_ZERO": InstrumentResult("C_ZERO", "ok", _trades([]), 10),
        "D_FAIL": InstrumentResult("D_FAIL", "failed", None, 0, error="NoData"),
    }
    report = evaluate(res, ["B_INST", "A_INST", "C_ZERO", "D_FAIL"], cov, window)

    assert report["instruments"]["C_ZERO"]["geomean_note"] == "no_trades"
    assert report["instruments"]["D_FAIL"]["geomean_note"] is None
    assert report["pool"]["n_zero_trade"] == 1
    assert report["pool"]["n_failed"] == 1
    assert report["pool"]["complete"] is False
    # Tie between A_INST and B_INST -> lexicographically smallest removed ("A_INST")
    assert report["strip_best"]["removed"] == "A_INST"

    ranked = rank_runs([
        {
            "ref": ("d", "t1", "r0002"),
            "pool": {"complete": True, "geomean_of_geomeans": 0.01, "median_of_medians": 0.01},
            "risk": {"hard_stops": 2, "mae_gt_0_5pct": 3},
            "frozen": False,
            "retired": False,
        },
        {
            "ref": ("d", "t1", "r0001"),
            "pool": {"complete": False, "geomean_of_geomeans": 0.05, "median_of_medians": 0.05},
            "risk": {"hard_stops": 0, "mae_gt_0_5pct": 0},
            "frozen": True,
            "retired": False,
        },
        {
            "ref": ("d", "t1", "r0003"),
            "pool": {"complete": True, "geomean_of_geomeans": 0.02, "median_of_medians": 0.01},
            "risk": {"hard_stops": 5, "mae_gt_0_5pct": 5},
            "frozen": False,
            "retired": False,
        },
    ])
    assert [r["ref"] for r in ranked["ordered"]] == [("d", "t1", "r0003"), ("d", "t1", "r0002")]
    assert ranked["excluded"] == [{"ref": ("d", "t1", "r0001"), "reasons": ["incomplete", "frozen"]}]
