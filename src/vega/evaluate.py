"""Pure evaluation and ranking logic for Vega backtest results."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Literal, Mapping, Sequence

import numpy as np
import pandas as pd

REPORT_VERSION = "2"
G1_MIN_PROFITABLE = 15
EXIT_REASONS = ("structure_exit", "stop_loss", "stop_gap")


@dataclass(frozen=True)
class InstrumentResult:
    """Single-instrument execution output passed from runner to evaluate."""

    instrument: str
    status: Literal["ok", "failed"]
    trades: pd.DataFrame | None
    n_bars: int
    error: str | None = None


@dataclass(frozen=True)
class Window:
    """Half-open UTC evaluation interval [start, end)."""

    start: pd.Timestamp
    end: pd.Timestamp
    split: Literal["research", "holdout"]


@dataclass(frozen=True)
class Coverage:
    """Quote coverage metadata derived from 5m bars."""

    weeks: pd.DataFrame
    years: list[int]


def _iso_utc(ts: pd.Timestamp) -> str:
    t = pd.Timestamp(ts)
    if t.tzinfo is None:
        t = t.tz_localize("UTC")
    else:
        t = t.tz_convert("UTC")
    return t.strftime("%Y-%m-%dT%H:%M:%SZ")


def _geomean(returns: Sequence[float] | np.ndarray) -> tuple[float | None, str | None]:
    arr = np.asarray(returns, dtype=np.float64)
    if len(arr) == 0:
        return None, "no_trades"
    if np.any(arr < -1.0):
        return None, "negative_factor"
    if np.any(arr == -1.0):
        return -1.0, None
    return float(math.expm1(float(np.mean(np.log1p(arr))))), None


def _week_monday_utc(ts: pd.Series) -> pd.Series:
    utc = pd.to_datetime(ts, utc=True)
    return utc.dt.floor("D") - pd.to_timedelta(utc.dt.day_of_week, unit="D")


def _eval_instrument(res: InstrumentResult | None, years: list[int]) -> dict[str, Any]:
    zero_years = {int(y): 0 for y in years}
    if res is None or res.status == "failed":
        return {
            "status": "failed",
            "error": res.error if res is not None else "MissingResult",
            "n_trades": 0,
            "n_long": 0,
            "n_short": 0,
            "median": None,
            "geomean": None,
            "geomean_note": None,
            "profitable": False,
            "exits": {r: 0 for r in EXIT_REASONS},
            "mae_gt_0_5pct": 0,
            "entries_by_year": zero_years,
        }

    trades = res.trades
    if trades is None or len(trades) == 0:
        return {
            "status": "ok",
            "error": None,
            "n_trades": 0,
            "n_long": 0,
            "n_short": 0,
            "median": None,
            "geomean": None,
            "geomean_note": "no_trades",
            "profitable": False,
            "exits": {r: 0 for r in EXIT_REASONS},
            "mae_gt_0_5pct": 0,
            "entries_by_year": zero_years,
        }

    rets = trades["net_return"].to_numpy(dtype=np.float64, copy=False)
    gm, gm_note = _geomean(rets)
    median_val = float(np.median(rets))
    exits = {r: int((trades["exit_reason"] == r).sum()) for r in EXIT_REASONS}
    entry_years = pd.to_datetime(trades["entry_time"], utc=True).dt.year
    year_counts = entry_years.value_counts().to_dict()
    entries_by_year = {int(y): int(year_counts.get(y, 0)) for y in years}

    return {
        "status": "ok",
        "error": None,
        "n_trades": int(len(trades)),
        "n_long": int((trades["side"] == "long").sum()),
        "n_short": int((trades["side"] == "short").sum()),
        "median": median_val,
        "geomean": gm,
        "geomean_note": gm_note,
        "profitable": bool(gm is not None and gm > 0.0),
        "exits": exits,
        "mae_gt_0_5pct": int((trades["max_adverse"] > 0.005).sum()),
        "entries_by_year": entries_by_year,
    }


def _build_risk(all_trades: pd.DataFrame) -> dict[str, Any]:
    total = int(len(all_trades))
    by_reason: dict[str, dict[str, Any]] = {}
    counts: dict[str, int] = {}

    for reason in EXIT_REASONS:
        if total == 0:
            counts[reason] = 0
            by_reason[reason] = {
                "n": 0,
                "share": None,
                "median": None,
                "geomean": None,
                "median_bars_held": None,
            }
            continue
        sub = all_trades[all_trades["exit_reason"] == reason]
        n_r = int(len(sub))
        counts[reason] = n_r
        if n_r == 0:
            by_reason[reason] = {
                "n": 0,
                "share": 0.0,
                "median": None,
                "geomean": None,
                "median_bars_held": None,
            }
        else:
            rets = sub["net_return"].to_numpy(dtype=np.float64, copy=False)
            gm, _ = _geomean(rets)
            by_reason[reason] = {
                "n": n_r,
                "share": float(n_r / total),
                "median": float(np.median(rets)),
                "geomean": gm,
                "median_bars_held": float(np.median(sub["bars_held"].to_numpy(dtype=np.float64))),
            }

    mae_gt = int((all_trades["max_adverse"] > 0.005).sum()) if total > 0 else 0
    return {
        "hard_stops": counts["stop_loss"] + counts["stop_gap"],
        "stop_loss": counts["stop_loss"],
        "stop_gap": counts["stop_gap"],
        "structure_exit": counts["structure_exit"],
        "mae_gt_0_5pct": mae_gt,
        "by_reason": by_reason,
    }


def _build_weeks(all_trades: pd.DataFrame, cov_weeks: pd.DataFrame) -> dict[str, Any]:
    if len(cov_weeks) == 0:
        return {
            "rows": [],
            "coverage": {
                "ge5": {"met": 0, "of": 0},
                "ge10": {"met": 0, "of": 0},
                "ge15": {"met": 0, "of": 0},
            },
            "unmet_ge5": [],
        }

    wk_df = cov_weeks.copy()
    wk_df["week_start"] = pd.to_datetime(wk_df["week_start"], utc=True)
    wk_df = wk_df.sort_values("week_start")

    if len(all_trades) > 0:
        t_wk = all_trades[["instrument", "side", "entry_time"]].copy()
        t_wk["week_start"] = _week_monday_utc(t_wk["entry_time"])
        grouped = {wk: grp for wk, grp in t_wk.groupby("week_start", sort=False)}
    else:
        grouped = {}

    rows: list[dict[str, Any]] = []
    for _, wrow in wk_df.iterrows():
        wk_ts = pd.Timestamp(wrow["week_start"])
        wk_iso = _iso_utc(wk_ts)
        grp = grouped.get(wk_ts)
        if grp is None or len(grp) == 0:
            rows.append({
                "week_start": wk_iso,
                "status": str(wrow["status"]),
                "entries": 0,
                "shortfall": 5,
                "long": 0,
                "short": 0,
                "active_instruments": 0,
                "top_instrument_share": None,
            })
        else:
            entries = int(len(grp))
            inst_counts = grp["instrument"].value_counts()
            rows.append({
                "week_start": wk_iso,
                "status": str(wrow["status"]),
                "entries": entries,
                "shortfall": max(0, 5 - entries),
                "long": int((grp["side"] == "long").sum()),
                "short": int((grp["side"] == "short").sum()),
                "active_instruments": int(len(inst_counts)),
                "top_instrument_share": float(inst_counts.iloc[0] / entries),
            })

    ok_rows = [r for r in rows if r["status"] == "ok"]
    of = len(ok_rows)
    ge5 = sum(1 for r in ok_rows if r["entries"] >= 5)
    ge10 = sum(1 for r in ok_rows if r["entries"] >= 10)
    ge15 = sum(1 for r in ok_rows if r["entries"] >= 15)

    return {
        "rows": rows,
        "coverage": {
            "ge5": {"met": ge5, "of": of},
            "ge10": {"met": ge10, "of": of},
            "ge15": {"met": ge15, "of": of},
        },
        "unmet_ge5": [r["week_start"] for r in ok_rows if r["entries"] < 5],
    }


def evaluate(
    results: Mapping[str, InstrumentResult],
    universe: Sequence[str],
    coverage: Coverage,
    window: Window,
) -> dict[str, Any]:
    """Compute full evaluation Report from per-instrument execution results."""
    ordered_universe = list(universe)
    years = [int(y) for y in coverage.years]
    instruments: dict[str, dict[str, Any]] = {}
    ok_trades_frames: list[pd.DataFrame] = []

    for inst in ordered_universe:
        res = results.get(inst)
        inst_eval = _eval_instrument(res, years)
        instruments[inst] = inst_eval
        if res is not None and res.status == "ok" and res.trades is not None and len(res.trades) > 0:
            ok_trades_frames.append(res.trades)

    n_universe = len(ordered_universe)
    n_ok = sum(1 for i in ordered_universe if instruments[i]["status"] == "ok")
    n_failed = sum(1 for i in ordered_universe if instruments[i]["status"] == "failed")
    n_zero_trade = sum(
        1 for i in ordered_universe if instruments[i]["status"] == "ok" and instruments[i]["n_trades"] == 0
    )
    n_invalid = sum(1 for i in ordered_universe if instruments[i]["geomean_note"] == "negative_factor")
    profitable_count = sum(1 for i in ordered_universe if instruments[i]["profitable"])

    pool_medians = [0.0 if instruments[i]["median"] is None else float(instruments[i]["median"]) for i in ordered_universe]
    pool_geomeans = [0.0 if instruments[i]["geomean"] is None else float(instruments[i]["geomean"]) for i in ordered_universe]

    if n_universe == 0:
        median_of_medians = None
        geomean_of_geomeans = None
    else:
        median_of_medians = float(np.median(pool_medians))
        if n_invalid > 0:
            geomean_of_geomeans = None
        else:
            geomean_of_geomeans, _ = _geomean(pool_geomeans)

    complete = (n_failed == 0) and (n_invalid == 0)
    pool = {
        "n_universe": n_universe,
        "n_ok": n_ok,
        "n_failed": n_failed,
        "n_zero_trade": n_zero_trade,
        "n_invalid": n_invalid,
        "median_of_medians": median_of_medians,
        "geomean_of_geomeans": geomean_of_geomeans,
        "profitable_count": profitable_count,
        "complete": complete,
    }

    if n_invalid > 0 or n_universe < 2:
        strip_best = None
    else:
        strongest = min(
            ordered_universe,
            key=lambda i: (
                -(0.0 if instruments[i]["geomean"] is None else float(instruments[i]["geomean"])),
                -(0.0 if instruments[i]["median"] is None else float(instruments[i]["median"])),
                i,
            ),
        )
        rem = [i for i in ordered_universe if i != strongest]
        rem_med = float(np.median([0.0 if instruments[i]["median"] is None else float(instruments[i]["median"]) for i in rem]))
        rem_gm, _ = _geomean([0.0 if instruments[i]["geomean"] is None else float(instruments[i]["geomean"]) for i in rem])
        strip_best = {
            "removed": strongest,
            "median_of_medians": rem_med,
            "geomean_of_geomeans": rem_gm,
            "positive": {
                "median": bool(rem_med > 0.0),
                "geomean": bool(rem_gm is not None and rem_gm > 0.0),
            },
        }

    all_trades = pd.concat(ok_trades_frames, ignore_index=True) if ok_trades_frames else pd.DataFrame()
    risk = _build_risk(all_trades)
    long_entries = int((all_trades["side"] == "long").sum()) if len(all_trades) > 0 else 0
    short_entries = int((all_trades["side"] == "short").sum()) if len(all_trades) > 0 else 0
    both_dirs = (long_entries > 0) and (short_entries > 0)
    direction = {
        "long_entries": long_entries,
        "short_entries": short_entries,
        "both": both_dirs,
    }
    weeks = _build_weeks(all_trades, coverage.weeks)

    # Goals G1..G5 with exact descriptions from interfaces.md §2.8
    g1 = {
        "id": "G1",
        "description": "Profitable instruments",
        "target": G1_MIN_PROFITABLE,
        "actual": profitable_count,
        "met": profitable_count >= G1_MIN_PROFITABLE,
        "gap": max(0, G1_MIN_PROFITABLE - profitable_count),
    }
    if not years:
        g2 = {
            "id": "G2",
            "description": "Instrument-year coverage",
            "target": 24,
            "actual": None,
            "met": None,
            "gap": None,
        }
    else:
        total_cells = n_universe * len(years)
        met_cells = sum(
            1 for i in ordered_universe for y in years if instruments[i]["entries_by_year"][y] >= 24
        )
        gap_cells = total_cells - met_cells
        g2 = {
            "id": "G2",
            "description": "Instrument-year coverage",
            "target": 24,
            "actual": met_cells,
            "met": gap_cells == 0,
            "gap": gap_cells,
        }

    ok_weeks_of = weeks["coverage"]["ge5"]["of"]
    if ok_weeks_of == 0:
        g3 = {
            "id": "G3",
            "description": "Weekly entries",
            "target": 5,
            "actual": None,
            "met": None,
            "gap": None,
        }
    else:
        ge5_met = weeks["coverage"]["ge5"]["met"]
        g3 = {
            "id": "G3",
            "description": "Weekly entries",
            "target": 5,
            "actual": ge5_met,
            "met": ge5_met == ok_weeks_of,
            "gap": ok_weeks_of - ge5_met,
        }

    g4 = {
        "id": "G4",
        "description": "Both directions",
        "target": "long+short",
        "actual": {"long": long_entries, "short": short_entries},
        "met": both_dirs,
        "gap": 0 if both_dirs else 1,
    }

    if strip_best is None:
        g5 = {
            "id": "G5",
            "description": "After removing strongest",
            "target": "median>0 and geomean>0",
            "actual": None,
            "met": None,
            "gap": None,
        }
    else:
        g5_met = bool(strip_best["positive"]["median"] and strip_best["positive"]["geomean"])
        g5 = {
            "id": "G5",
            "description": "After removing strongest",
            "target": "median>0 and geomean>0",
            "actual": {
                "median": strip_best["median_of_medians"],
                "geomean": strip_best["geomean_of_geomeans"],
            },
            "met": g5_met,
            "gap": None,
        }

    goals = [g1, g2, g3, g4, g5]
    goals_all_met = all(g["met"] is True for g in goals)
    rank_key = [
        geomean_of_geomeans,
        median_of_medians,
        -risk["hard_stops"],
        -risk["mae_gt_0_5pct"],
    ]

    return {
        "window": {
            "start": _iso_utc(window.start),
            "end": _iso_utc(window.end),
            "split": window.split,
        },
        "universe": ordered_universe,
        "instruments": instruments,
        "pool": pool,
        "strip_best": strip_best,
        "risk": risk,
        "direction": direction,
        "weeks": weeks,
        "goals": goals,
        "goals_all_met": goals_all_met,
        "rank_key": rank_key,
    }


def rank_runs(runs: Sequence[Mapping[str, Any]]) -> dict[str, list[dict[str, Any]]]:
    """Order eligible complete runs by rank_key descending, tie-broken by RunRef ascending."""
    eligible: list[dict[str, Any]] = []
    excluded: list[dict[str, Any]] = []

    for run in runs:
        reasons: list[str] = []
        pool = run.get("pool") or {}
        if not pool.get("complete", False) or pool.get("geomean_of_geomeans") is None or pool.get("median_of_medians") is None:
            reasons.append("incomplete")
        if run.get("frozen", False):
            reasons.append("frozen")
        if run.get("retired", False):
            reasons.append("retired")

        if reasons:
            excluded.append({"ref": run["ref"], "reasons": reasons})
        else:
            eligible.append(dict(run))

    def _sort_key(item: Mapping[str, Any]) -> tuple[float, float, int, int, tuple[str, str, str]]:
        pool = item["pool"]
        risk = item["risk"]
        ref = tuple(item["ref"])
        return (
            -float(pool["geomean_of_geomeans"]),
            -float(pool["median_of_medians"]),
            int(risk["hard_stops"]),
            int(risk["mae_gt_0_5pct"]),
            (str(ref[0]), str(ref[1]), str(ref[2])),
        )

    ordered = sorted(eligible, key=_sort_key)
    return {"ordered": ordered, "excluded": excluded}
