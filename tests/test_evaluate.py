from __future__ import annotations

import pandas as pd
import pytest

from vega.engine import TRADES_COLUMNS
from vega.evaluate import (
    REPORT_VERSION,
    Coverage,
    InstrumentResult,
    Window,
    evaluate,
    inspect_1h_n_bars_buckets,
    rank_runs,
)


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


def test_evaluate_g2_boundary_23_vs_24_and_failed_zero_cells() -> None:
    window = Window(
        start=pd.Timestamp("2023-01-01T00:00:00Z"),
        end=pd.Timestamp("2025-01-01T00:00:00Z"),
        split="research",
    )
    cov = _coverage([("2023-01-02T00:00:00Z", 100, "ok")], years=[2023, 2024])

    rows_a: list[dict[str, object]] = []
    # 24 entries in 2023 (meets >=24), 23 entries in 2024 (misses >=24)
    for idx in range(24):
        ts = pd.Timestamp("2023-01-02T00:00:00Z") + pd.Timedelta(hours=idx)
        rows_a.append({
            "instrument": "INST_A",
            "side": "long",
            "signal_time": ts,
            "entry_time": ts,
            "entry_price": 100.0,
            "exit_time": ts + pd.Timedelta(minutes=5),
            "exit_price": 101.0,
            "exit_reason": "structure_exit",
            "net_return": 0.01,
            "max_adverse": 0.0,
            "bars_held": 1,
        })
    for idx in range(23):
        ts = pd.Timestamp("2024-01-02T00:00:00Z") + pd.Timedelta(hours=idx)
        rows_a.append({
            "instrument": "INST_A",
            "side": "short",
            "signal_time": ts,
            "entry_time": ts,
            "entry_price": 100.0,
            "exit_time": ts + pd.Timedelta(minutes=5),
            "exit_price": 99.0,
            "exit_reason": "structure_exit",
            "net_return": 0.01,
            "max_adverse": 0.0,
            "bars_held": 1,
        })

    res = {
        "INST_A": InstrumentResult("INST_A", "ok", _trades(rows_a), 100),
        "INST_B": InstrumentResult("INST_B", "failed", None, 0, error="NoData"),
    }
    report = evaluate(res, ["INST_A", "INST_B"], cov, window)
    assert report["instruments"]["INST_A"]["entries_by_year"] == {2023: 24, 2024: 23}
    assert report["instruments"]["INST_B"]["entries_by_year"] == {2023: 0, 2024: 0}
    g2 = next(g for g in report["goals"] if g["id"] == "G2")
    assert g2 == {
        "id": "G2",
        "description": "Instrument-year coverage",
        "target": 24,
        "actual": 1,
        "met": False,
        "gap": 3,
    }


def test_evaluate_weeks_ge5_ge10_ge15_and_zero_ok_weeks() -> None:
    window = Window(
        start=pd.Timestamp("2024-01-01T00:00:00Z"),
        end=pd.Timestamp("2024-02-05T00:00:00Z"),
        split="research",
    )
    cov = _coverage(
        [
            ("2024-01-01T00:00:00Z", 100, "ok"),          # 7 entries (5 INST_A, 2 INST_B)
            ("2024-01-08T00:00:00Z", 100, "ok"),          # 2 entries -> shortfall=3
            ("2024-01-15T00:00:00Z", 100, "ok"),          # 15 entries -> meets ge5/ge10/ge15
            ("2024-01-22T00:00:00Z", 100, "ok"),          # 0 entries -> shortfall=5, share=None
            ("2024-01-29T00:00:00Z", 10, "thin_quotes"),  # 1 entry, excluded from ok stats
        ],
        years=[],
    )

    def _mk(inst: str, week_start: str, count: int, side: str = "long") -> list[dict[str, object]]:
        base = pd.Timestamp(week_start, tz="UTC")
        return [
            {
                "instrument": inst,
                "side": side,
                "signal_time": base + pd.Timedelta(minutes=10 * i),
                "entry_time": base + pd.Timedelta(minutes=10 * i),
                "entry_price": 100.0,
                "exit_time": base + pd.Timedelta(minutes=10 * i + 5),
                "exit_price": 101.0,
                "exit_reason": "structure_exit",
                "net_return": 0.01,
                "max_adverse": 0.0,
                "bars_held": 1,
            }
            for i in range(count)
        ]

    trades_a = _trades(
        _mk("INST_A", "2024-01-01T00:00:00Z", 5, "long")
        + _mk("INST_A", "2024-01-08T00:00:00Z", 2, "short")
        + _mk("INST_A", "2024-01-15T00:00:00Z", 15, "long")
        + _mk("INST_A", "2024-01-29T00:00:00Z", 1, "long")
    )
    trades_b = _trades(_mk("INST_B", "2024-01-01T00:00:00Z", 2, "short"))

    report = evaluate(
        {
            "INST_A": InstrumentResult("INST_A", "ok", trades_a, 200),
            "INST_B": InstrumentResult("INST_B", "ok", trades_b, 200),
        },
        ["INST_A", "INST_B"],
        cov,
        window,
    )

    assert report["weeks"]["coverage"] == {
        "ge5": {"met": 2, "of": 4},
        "ge10": {"met": 1, "of": 4},
        "ge15": {"met": 1, "of": 4},
    }
    assert report["weeks"]["unmet_ge5"] == [
        "2024-01-08T00:00:00Z",
        "2024-01-22T00:00:00Z",
    ]
    rows_by_wk = {r["week_start"]: r for r in report["weeks"]["rows"]}
    assert rows_by_wk["2024-01-01T00:00:00Z"]["active_instruments"] == 2
    assert rows_by_wk["2024-01-01T00:00:00Z"]["top_instrument_share"] == pytest.approx(5 / 7)
    assert rows_by_wk["2024-01-08T00:00:00Z"]["shortfall"] == 3
    assert rows_by_wk["2024-01-22T00:00:00Z"]["entries"] == 0
    assert rows_by_wk["2024-01-22T00:00:00Z"]["shortfall"] == 5
    assert rows_by_wk["2024-01-22T00:00:00Z"]["top_instrument_share"] is None

    g3 = next(g for g in report["goals"] if g["id"] == "G3")
    assert g3 == {
        "id": "G3",
        "description": "Weekly entries",
        "target": 5,
        "actual": 2,
        "met": False,
        "gap": 2,
    }

    # No ok weeks -> G3 met=None, actual=None, gap=None
    cov_no_ok = _coverage([("2024-01-29T00:00:00Z", 10, "thin_quotes")], years=[])
    rep_no_ok = evaluate(
        {"INST_A": InstrumentResult("INST_A", "ok", trades_a, 200)},
        ["INST_A"],
        cov_no_ok,
        window,
    )
    g3_no_ok = next(g for g in rep_no_ok["goals"] if g["id"] == "G3")
    assert g3_no_ok == {
        "id": "G3",
        "description": "Weekly entries",
        "target": 5,
        "actual": None,
        "met": None,
        "gap": None,
    }
    assert rep_no_ok["goals_all_met"] is False


def test_evaluate_all_goals_met_g4_single_dir_g5_invalid_and_rank_retired() -> None:
    universe = [f"INST_{i:02d}" for i in range(1, 22)]
    window = Window(
        start=pd.Timestamp("2024-01-01T00:00:00Z"),
        end=pd.Timestamp("2025-01-01T00:00:00Z"),
        split="research",
    )
    cov = _coverage([("2024-01-01T00:00:00Z", 100, "ok")], years=[2024])

    results: dict[str, InstrumentResult] = {}
    base = pd.Timestamp("2024-01-02T00:00:00Z")
    for idx, inst in enumerate(universe):
        side = "long" if idx % 2 == 0 else "short"
        rows = [
            {
                "instrument": inst,
                "side": side,
                "signal_time": base + pd.Timedelta(minutes=10 * j),
                "entry_time": base + pd.Timedelta(minutes=10 * j),
                "entry_price": 100.0,
                "exit_time": base + pd.Timedelta(minutes=10 * j + 5),
                "exit_price": 101.0 if side == "long" else 99.0,
                "exit_reason": "structure_exit",
                "net_return": 0.01,
                "max_adverse": 0.0,
                "bars_held": 1,
            }
            for j in range(24)
        ]
        results[inst] = InstrumentResult(inst, "ok", _trades(rows), 200)

    rep_ok = evaluate(results, universe, cov, window)
    assert rep_ok["goals_all_met"] is True
    assert all(g["met"] is True for g in rep_ok["goals"])

    # Single-direction -> G4 met=False, gap=1
    rep_long_only = evaluate(
        {"INST_01": results["INST_01"]},
        ["INST_01"],
        cov,
        window,
    )
    g4 = next(g for g in rep_long_only["goals"] if g["id"] == "G4")
    assert g4 == {
        "id": "G4",
        "description": "Both directions",
        "target": "long+short",
        "actual": {"long": 24, "short": 0},
        "met": False,
        "gap": 1,
    }

    # negative_factor -> strip_best=None AND G5 actual/met/gap all None
    neg_trade = _trades([{
        "instrument": "INST_02",
        "side": "short",
        "signal_time": base,
        "entry_time": base,
        "entry_price": 1.0,
        "exit_time": base + pd.Timedelta(minutes=5),
        "exit_price": 2.2,
        "exit_reason": "stop_gap",
        "net_return": -1.2,
        "max_adverse": 1.2,
        "bars_held": 0,
    }])
    rep_neg = evaluate(
        {
            "INST_01": results["INST_01"],
            "INST_02": InstrumentResult("INST_02", "ok", neg_trade, 10),
        },
        ["INST_01", "INST_02"],
        cov,
        window,
    )
    g5_neg = next(g for g in rep_neg["goals"] if g["id"] == "G5")
    assert rep_neg["strip_best"] is None
    assert g5_neg == {
        "id": "G5",
        "description": "After removing strongest",
        "target": "median>0 and geomean>0",
        "actual": None,
        "met": None,
        "gap": None,
    }

    # rank_runs preserves input order for excluded and reason order [incomplete, frozen, retired]
    ranked = rank_runs([
        {
            "ref": ("d", "t1", "r0009"),
            "pool": {"complete": False, "geomean_of_geomeans": None, "median_of_medians": 0.01},
            "risk": {"hard_stops": 0, "mae_gt_0_5pct": 0},
            "frozen": True,
            "retired": True,
        },
        {
            "ref": ("d", "t1", "r0008"),
            "pool": {"complete": True, "geomean_of_geomeans": 0.01, "median_of_medians": 0.01},
            "risk": {"hard_stops": 0, "mae_gt_0_5pct": 0},
            "frozen": False,
            "retired": True,
        },
    ])
    assert ranked["ordered"] == []
    assert ranked["excluded"] == [
        {"ref": ("d", "t1", "r0009"), "reasons": ["incomplete", "frozen", "retired"]},
        {"ref": ("d", "t1", "r0008"), "reasons": ["retired"]},
    ]


def test_inspect_1h_n_bars_buckets_5m_lag_and_60m_primary() -> None:
    bars_1h = pd.DataFrame({
        "time": pd.to_datetime([
            "2024-01-08T08:00:00Z",
            "2024-01-08T09:00:00Z",
            "2024-01-08T10:00:00Z",
            "2024-01-08T11:00:00Z",
            # gap at 12:00
            "2024-01-08T13:00:00Z",
        ], utc=True),
        "n_bars": [60, 20, 60, 50, 60],
    })

    # 5m primary strategy with 1h filter:
    # signal_bar_time = signal_time - 5m -> aligned to previous closed 1h bar
    trades_5m = _trades([
        {
            "instrument": "EUR_USD",
            "side": "long",
            "signal_time": "2024-01-08T10:05:00Z",  # bar 10:00 -> prev 1h 09:00 (n_bars=20 -> 16-30)
            "entry_time": "2024-01-08T10:05:00Z",
            "entry_price": 100.0,
            "exit_time": "2024-01-08T10:15:00Z",
            "exit_price": 98.0,
            "exit_reason": "stop_loss",
            "net_return": -0.02,
            "max_adverse": 0.02,
            "bars_held": 2,
        },
        {
            "instrument": "EUR_USD",
            "side": "long",
            "signal_time": "2024-01-08T11:05:00Z",  # bar 11:00 -> prev 1h 10:00 (n_bars=60 -> 60)
            "entry_time": "2024-01-08T11:05:00Z",
            "entry_price": 100.0,
            "exit_time": "2024-01-08T11:15:00Z",
            "exit_price": 103.0,
            "exit_reason": "structure_exit",
            "net_return": 0.03,
            "max_adverse": 0.0,
            "bars_held": 2,
        },
        {
            "instrument": "EUR_USD",
            "side": "short",
            "signal_time": "2024-01-08T13:05:00Z",  # bar 13:00 -> after 12:00 gap, prev 1h 11:00 (n_bars=50 -> 46-59)
            "entry_time": "2024-01-08T13:05:00Z",
            "entry_price": 100.0,
            "exit_time": "2024-01-08T13:15:00Z",
            "exit_price": 101.0,
            "exit_reason": "structure_exit",
            "net_return": -0.01,
            "max_adverse": 0.01,
            "bars_held": 2,
        },
        {
            "instrument": "EUR_USD",
            "side": "long",
            "signal_time": "2024-01-08T08:10:00Z",  # bar 08:05 -> first 1h hour, no prior closed 1h -> unknown
            "entry_time": "2024-01-08T08:10:00Z",
            "entry_price": 100.0,
            "exit_time": "2024-01-08T08:15:00Z",
            "exit_price": 101.0,
            "exit_reason": "structure_exit",
            "net_return": 0.01,
            "max_adverse": 0.0,
            "bars_held": 1,
        },
    ])

    diag_5m = inspect_1h_n_bars_buckets(
        {"EUR_USD": InstrumentResult("EUR_USD", "ok", trades_5m, 100)},
        {"EUR_USD": bars_1h},
        timeframe_minutes=5,
    )
    assert diag_5m["total_trades"] == 4
    assert diag_5m["timeframe_minutes"] == 5
    assert diag_5m["partial_share"] == pytest.approx(0.5)

    assert diag_5m["summary"]["full"] == {
        "n_trades": 1,
        "share": pytest.approx(0.25),
        "median": pytest.approx(0.03),
        "geomean": pytest.approx(0.03),
        "win_rate": pytest.approx(1.0),
        "hard_stops": 0,
        "hard_stop_rate": pytest.approx(0.0),
    }
    assert diag_5m["summary"]["partial"]["n_trades"] == 2
    assert diag_5m["summary"]["partial"]["share"] == pytest.approx(0.5)
    assert diag_5m["summary"]["partial"]["median"] == pytest.approx(-0.015)
    assert diag_5m["summary"]["partial"]["geomean"] == pytest.approx((0.98 * 0.99) ** 0.5 - 1.0)
    assert diag_5m["summary"]["partial"]["win_rate"] == pytest.approx(0.0)
    assert diag_5m["summary"]["partial"]["hard_stops"] == 1
    assert diag_5m["summary"]["partial"]["hard_stop_rate"] == pytest.approx(0.5)

    assert diag_5m["buckets"]["16-30"]["n_trades"] == 1
    assert diag_5m["buckets"]["46-59"]["n_trades"] == 1
    assert diag_5m["buckets"]["60"]["n_trades"] == 1
    assert diag_5m["buckets"]["unknown"]["n_trades"] == 1
    assert diag_5m["buckets"]["1-15"]["n_trades"] == 0
    assert diag_5m["buckets"]["1-15"]["geomean"] is None

    # 60m primary strategy: signal_bar_time = signal_time - 60m matches that 1h bar directly
    trades_60m = _trades([
        {
            "instrument": "EUR_USD",
            "side": "long",
            "signal_time": "2024-01-08T10:00:00Z",  # bar 09:00 -> n_bars=20 -> 16-30
            "entry_time": "2024-01-08T10:00:00Z",
            "entry_price": 100.0,
            "exit_time": "2024-01-08T11:00:00Z",
            "exit_price": 99.0,
            "exit_reason": "structure_exit",
            "net_return": -0.01,
            "max_adverse": 0.01,
            "bars_held": 1,
        },
        {
            "instrument": "EUR_USD",
            "side": "long",
            "signal_time": "2024-01-08T11:00:00Z",  # bar 10:00 -> n_bars=60 -> 60
            "entry_time": "2024-01-08T11:00:00Z",
            "entry_price": 100.0,
            "exit_time": "2024-01-08T12:00:00Z",
            "exit_price": 102.0,
            "exit_reason": "structure_exit",
            "net_return": 0.02,
            "max_adverse": 0.0,
            "bars_held": 1,
        },
    ])
    diag_60m = inspect_1h_n_bars_buckets(
        {"EUR_USD": InstrumentResult("EUR_USD", "ok", trades_60m, 5)},
        {"EUR_USD": bars_1h},
        timeframe_minutes=60,
    )
    assert diag_60m["buckets"]["16-30"]["n_trades"] == 1
    assert diag_60m["buckets"]["60"]["n_trades"] == 1
    assert diag_60m["summary"]["full"]["geomean"] == pytest.approx(0.02)
    assert diag_60m["summary"]["partial"]["geomean"] == pytest.approx(-0.01)

    # Empty trades -> all shares and rates None
    diag_empty = inspect_1h_n_bars_buckets(
        {"EUR_USD": InstrumentResult("EUR_USD", "ok", _trades([]), 5)},
        {"EUR_USD": bars_1h},
        timeframe_minutes=5,
    )
    assert diag_empty["total_trades"] == 0
    assert diag_empty["partial_share"] is None
    assert diag_empty["summary"]["full"]["share"] is None
    assert diag_empty["summary"]["full"]["geomean"] is None
