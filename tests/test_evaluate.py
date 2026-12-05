from __future__ import annotations

import pandas as pd
import pytest

from vega.engine import TRADES_COLUMNS
from vega.evaluate import REPORT_VERSION, Coverage, InstrumentResult, Window, evaluate, rank_runs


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

    # G1 target=15, G2 is null when years=[]
    goals_by_id = {g["id"]: g for g in report["goals"]}
    assert REPORT_VERSION == "2"
    assert goals_by_id["G1"] == {
        "id": "G1",
        "description": "Profitable instruments",
        "target": 15,
        "actual": 0,
        "met": False,
        "gap": 15,
    }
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


def _single_trade_result(inst: str, net_return: float, side: str = "long") -> InstrumentResult:
    trades = _trades([
        {
            "instrument": inst,
            "side": side,
            "signal_time": "2024-01-02T10:00:00Z",
            "entry_time": "2024-01-02T10:00:00Z",
            "entry_price": 100.0,
            "exit_time": "2024-01-02T10:05:00Z",
            "exit_price": 100.0 * (1.0 + net_return) if side == "long" else 100.0 * (1.0 - net_return),
            "exit_reason": "structure_exit",
            "net_return": net_return,
            "max_adverse": 0.0,
            "bars_held": 1,
        }
    ])
    return InstrumentResult(instrument=inst, status="ok", trades=trades, n_bars=10)


def test_evaluate_g1_boundary_14_vs_15_instruments() -> None:
    universe = [f"INST_{i:02d}" for i in range(1, 22)]
    window = Window(
        start=pd.Timestamp("2024-01-01T00:00:00Z"),
        end=pd.Timestamp("2024-01-08T00:00:00Z"),
        split="research",
    )
    cov = _coverage([("2024-01-01T00:00:00Z", 100, "ok")], years=[])

    # 14 profitable / 7 losing -> met=False, gap=1
    res_14 = {
        inst: _single_trade_result(inst, 0.01 if idx < 14 else -0.01, side="long" if idx % 2 == 0 else "short")
        for idx, inst in enumerate(universe)
    }
    rep_14 = evaluate(res_14, universe, cov, window)
    g1_14 = next(g for g in rep_14["goals"] if g["id"] == "G1")
    assert rep_14["pool"]["profitable_count"] == 14
    assert g1_14 == {
        "id": "G1",
        "description": "Profitable instruments",
        "target": 15,
        "actual": 14,
        "met": False,
        "gap": 1,
    }
    assert rep_14["goals_all_met"] is False

    # 15 profitable / 6 losing -> met=True, gap=0
    res_15 = {
        inst: _single_trade_result(inst, 0.01 if idx < 15 else -0.01, side="long" if idx % 2 == 0 else "short")
        for idx, inst in enumerate(universe)
    }
    rep_15 = evaluate(res_15, universe, cov, window)
    g1_15 = next(g for g in rep_15["goals"] if g["id"] == "G1")
    assert rep_15["pool"]["profitable_count"] == 15
    assert g1_15 == {
        "id": "G1",
        "description": "Profitable instruments",
        "target": 15,
        "actual": 15,
        "met": True,
        "gap": 0,
    }


def test_evaluate_g1_15_and_g5_strip_best_evaluated_separately() -> None:
    universe = [f"INST_{i:02d}" for i in range(1, 22)]
    window = Window(
        start=pd.Timestamp("2024-01-01T00:00:00Z"),
        end=pd.Timestamp("2024-01-08T00:00:00Z"),
        split="research",
    )
    cov = _coverage([("2024-01-01T00:00:00Z", 100, "ok")], years=[])

    # INST_01: +0.05; INST_02..15 (14 instruments): +0.01; INST_16..21 (6 instruments): -0.002
    results: dict[str, InstrumentResult] = {}
    for idx, inst in enumerate(universe):
        if idx == 0:
            ret = 0.05
        elif idx < 15:
            ret = 0.01
        else:
            ret = -0.002
        results[inst] = _single_trade_result(inst, ret, side="long" if idx % 2 == 0 else "short")

    report = evaluate(results, universe, cov, window)
    goals_by_id = {g["id"]: g for g in report["goals"]}

    # G1 evaluated on original 21 instruments
    assert goals_by_id["G1"] == {
        "id": "G1",
        "description": "Profitable instruments",
        "target": 15,
        "actual": 15,
        "met": True,
        "gap": 0,
    }
    # G5 evaluated on remaining 20 instruments after removing INST_01 (14 profitable, 6 losing)
    assert report["strip_best"] is not None
    assert report["strip_best"]["removed"] == "INST_01"
    assert report["strip_best"]["median_of_medians"] > 0.0
    assert report["strip_best"]["geomean_of_geomeans"] > 0.0
    assert goals_by_id["G5"]["met"] is True
