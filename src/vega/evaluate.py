"""Pure evaluation and ranking logic for Vega backtest results."""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass
from typing import Any, Callable, Literal, Mapping, Sequence

import numpy as np
import pandas as pd

REPORT_VERSION = "2"
G1_MIN_PROFITABLE = 15
EXIT_REASONS = ("structure_exit", "stop_loss", "stop_gap")
N_BARS_BUCKET_ORDER = ("1-15", "16-30", "31-45", "46-59", "60", "unknown")

# Comparability key components, in key order (A6).
COMPARABILITY_FIELDS = ("data_id", "engine_version", "report_version", "constants")
# Length of the truncated sha256 hex digest of the constants block.
CONSTANTS_DIGEST_CHARS = 16
# A run whose zero-trade share exceeds this fraction is flagged `thin` (display only).
THIN_ZERO_TRADE_SHARE = 0.20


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

    complete = (n_universe > 0) and (n_failed == 0) and (n_invalid == 0)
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
    if not years or n_universe == 0:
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


def _canonical_scalar(value: Any) -> str:
    """Canonical text for one constants value (floats normalised, strings quoted)."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(float(value))
    if value is None:
        return "null"
    if isinstance(value, str):
        return json.dumps(value)
    try:
        return json.dumps(value, sort_keys=True, default=repr)
    except (TypeError, ValueError):
        return repr(value)


def constants_digest(constants: Mapping[str, Any] | None) -> str | None:
    """Stable digest of a run's `constants` block (sorted keys, canonical floats).

    Returns None when the block is absent or not a mapping, so that a run written
    before the constants existed cannot be mistaken for a matching one.
    """
    if not isinstance(constants, Mapping):
        return None
    lines = [f"{key}={_canonical_scalar(constants[key])}" for key in sorted(constants, key=str)]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:CONSTANTS_DIGEST_CHARS]


def comparability_key(
    meta: Mapping[str, Any] | None,
) -> tuple[str | None, str | None, str | None, str | None]:
    """Comparability key of a run: (data_id, engine_version, report_version, constants_digest).

    Pure function of the run metadata.  Missing fields degrade to None instead of
    raising, so an old run simply fails to match a reference key.
    """
    if not isinstance(meta, Mapping):
        meta = {}
    vega = meta.get("vega")
    if not isinstance(vega, Mapping):
        vega = {}

    def _text(value: Any) -> str | None:
        return None if value is None else str(value)

    return (
        _text(meta.get("data_id")),
        _text(vega.get("engine_version")),
        _text(vega.get("report_version")),
        constants_digest(meta.get("constants")),
    )


def current_constants() -> dict[str, Any]:
    """The constants the current engine trades with (mirrors `runner.run`'s meta block)."""
    from vega import engine  # lazy import: keeps this module free of import cycles

    return {"stop_loss_pct": engine.Rules().stop_loss_pct, "costs": "zero"}


#: Provider of the reference key ("the current environment").  ``evaluate`` is a
#: pure core module: it must not read the published data itself, so the I/O
#: layer installs the provider (see ``runs.current_reference_key``).
_REFERENCE_KEY_PROVIDER: Callable[[], tuple[Any, ...]] | None = None


def set_reference_key_provider(provider: Callable[[], tuple[Any, ...]] | None) -> None:
    """Install the provider of the current-environment reference key (A6)."""
    global _REFERENCE_KEY_PROVIDER
    _REFERENCE_KEY_PROVIDER = provider


def current_comparability_key() -> tuple[Any, ...] | None:
    """The reference key of the current environment (None when unknown).

    The key is ``(data_id, engine_version, report_version, constants_digest)``.
    The data id comes from the published ingest summary, which only the I/O
    layer may read, so the provider is installed by that layer; without a
    provider no comparability filtering happens.
    """
    provider = _REFERENCE_KEY_PROVIDER
    if provider is None:
        return None
    try:
        return tuple(provider())
    except Exception:  # pragma: no cover - the environment cannot be read
        return None


def thin_flag(pool: Mapping[str, Any] | None) -> bool:
    """True when more than 20% of the universe traded nothing (A6, display only).

    Reusable by the leaderboard/export layers: the flag never reorders and never
    excludes a run.
    """
    if not isinstance(pool, Mapping):
        return False
    n_zero = pool.get("n_zero_trade")
    n_universe = pool.get("n_universe")
    if not isinstance(n_zero, (int, float)) or not isinstance(n_universe, (int, float)):
        return False
    if n_universe <= 0:
        return False
    return (float(n_zero) / float(n_universe)) > THIN_ZERO_TRADE_SHARE


def _normalise_key(key: Sequence[Any]) -> tuple[Any, ...]:
    parts = tuple(key)
    if len(parts) < len(COMPARABILITY_FIELDS):
        parts = parts + (None,) * (len(COMPARABILITY_FIELDS) - len(parts))
    return parts


def _differing_fields(
    run_key: Sequence[Any], ref_key: Sequence[Any]
) -> list[str]:
    return [
        name
        for name, got, ref in zip(COMPARABILITY_FIELDS, run_key, ref_key)
        if got != ref
    ]


def rank_runs(
    runs: Sequence[Mapping[str, Any]],
    *,
    key: Sequence[Any] | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Order eligible complete runs by rank_key descending, tie-broken by RunRef ascending.

    Comparability (A6): a run is comparable when its key
    ``(data_id, engine_version, report_version, constants_digest)`` equals the
    reference key.  The reference key is the current environment
    (`current_comparability_key()`: current manifest `data_id`, current
    `ENGINE_VERSION`, current `REPORT_VERSION`, current constants digest) unless the
    caller passes ``key=``.  A run whose key differs is excluded with the reason
    ``incomparable``; the entry then carries ``differs`` naming the fields that
    differ.  A run carrying no ``meta`` mapping at all holds no comparability
    information and is left on the board (unless an explicit ``key=`` demands an
    exact match).

    The zero-trade ``thin`` flag (``pool.n_zero_trade / pool.n_universe > 0.20``) is
    display only: it is added to the entry when true and never changes the order
    or the exclusion set.  Excluded entries keep their ``{"ref", "reasons"}`` shape.
    """
    if key is None:
        ref_key: tuple[Any, ...] | None = current_comparability_key()
        strict = False
    else:
        ref_key = _normalise_key(key)
        strict = True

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

        differs: list[str] = []
        if ref_key is not None and (strict or isinstance(run.get("meta"), Mapping)):
            differs = _differing_fields(comparability_key(run.get("meta")), ref_key)
            if differs:
                reasons.append("incomparable")

        thin = thin_flag(pool)
        if reasons:
            entry: dict[str, Any] = {"ref": run["ref"], "reasons": reasons}
            if differs:
                entry["differs"] = differs
            if thin:
                entry["thin"] = True
            excluded.append(entry)
        else:
            entry = dict(run)
            if thin:
                entry["thin"] = True
            eligible.append(entry)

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


def _n_bars_bucket_label(val: float) -> str:
    if not np.isfinite(val):
        return "unknown"
    n = int(round(float(val)))
    if n == 60:
        return "60"
    if 1 <= n <= 15:
        return "1-15"
    if 16 <= n <= 30:
        return "16-30"
    if 31 <= n <= 45:
        return "31-45"
    if 46 <= n <= 59:
        return "46-59"
    return "unknown"


def _map_trades_to_1h_n_bars(
    trades: pd.DataFrame,
    df_1h: pd.DataFrame | None,
    timeframe_minutes: int,
) -> np.ndarray:
    n = len(trades)
    if (
        n == 0
        or df_1h is None
        or len(df_1h) == 0
        or "time" not in df_1h.columns
        or "n_bars" not in df_1h.columns
    ):
        return np.full(n, np.nan, dtype=np.float64)

    h = df_1h[["time", "n_bars"]].copy()
    h["time"] = pd.to_datetime(h["time"], utc=True)
    h = h.sort_values("time").reset_index(drop=True)
    h["n_bars_eff"] = (
        h["n_bars"].shift(1).astype(np.float64)
        if timeframe_minutes == 5
        else h["n_bars"].astype(np.float64)
    )

    sig_bars = pd.DataFrame({
        "bar_time": pd.to_datetime(trades["signal_time"], utc=True) - pd.Timedelta(minutes=timeframe_minutes),
        "_orig_idx": np.arange(n, dtype=np.int64),
    }).sort_values("bar_time")

    asof_kwargs: dict[str, Any] = {"direction": "backward"}
    if timeframe_minutes == 60:
        asof_kwargs["tolerance"] = pd.Timedelta(0)

    merged = pd.merge_asof(
        sig_bars,
        h[["time", "n_bars_eff"]],
        left_on="bar_time",
        right_on="time",
        **asof_kwargs,
    )
    out = np.full(n, np.nan, dtype=np.float64)
    out[merged["_orig_idx"].to_numpy(dtype=np.int64)] = merged["n_bars_eff"].to_numpy(dtype=np.float64)
    return out


def _n_bars_bucket_stats(sub: pd.DataFrame, total_trades: int) -> dict[str, Any]:
    n = int(len(sub))
    share = float(n / total_trades) if total_trades > 0 else None
    if n == 0:
        return {
            "n_trades": 0,
            "share": share,
            "median": None,
            "geomean": None,
            "win_rate": None,
            "hard_stops": 0,
            "hard_stop_rate": None,
        }
    rets = sub["net_return"].to_numpy(dtype=np.float64, copy=False)
    gm, _ = _geomean(rets)
    hard_stops = int(sub["exit_reason"].isin(("stop_loss", "stop_gap")).sum())
    return {
        "n_trades": n,
        "share": share,
        "median": float(np.median(rets)),
        "geomean": gm,
        "win_rate": float(np.mean(rets > 0.0)),
        "hard_stops": hard_stops,
        "hard_stop_rate": float(hard_stops / n),
    }


def inspect_1h_n_bars_buckets(
    results: Mapping[str, InstrumentResult],
    bars_1h: Mapping[str, pd.DataFrame],
    *,
    timeframe_minutes: int = 5,
) -> dict[str, Any]:
    """Bucket trades by the 1h bar `n_bars` seen at entry signal time (D4 diagnostic).

    For 5m strategies (`timeframe_minutes=5`), aligns each trade's signal bar
    (`signal_time - 5m`) to the previous closed 1h bar, matching `compiler`.
    For 60m strategies (`timeframe_minutes=60`), matches the 1h signal bar itself.
    """
    if timeframe_minutes not in (5, 60):
        raise ValueError(f"Unsupported timeframe_minutes: {timeframe_minutes}")

    frames: list[pd.DataFrame] = []
    for inst, res in results.items():
        if res.status != "ok" or res.trades is None or len(res.trades) == 0:
            continue
        df = res.trades[["signal_time", "net_return", "exit_reason"]].copy()
        n_bars_arr = _map_trades_to_1h_n_bars(df, bars_1h.get(inst), timeframe_minutes)
        df["_bucket"] = [_n_bars_bucket_label(v) for v in n_bars_arr]
        frames.append(df)

    all_df = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(
        columns=["signal_time", "net_return", "exit_reason", "_bucket"]
    )
    total_trades = int(len(all_df))

    buckets = {
        label: _n_bars_bucket_stats(all_df[all_df["_bucket"] == label], total_trades)
        for label in N_BARS_BUCKET_ORDER
    }
    partial_labels = ("1-15", "16-30", "31-45", "46-59")
    summary = {
        "full": buckets["60"],
        "partial": _n_bars_bucket_stats(all_df[all_df["_bucket"].isin(partial_labels)], total_trades),
        "unknown": buckets["unknown"],
    }
    return {
        "timeframe_minutes": timeframe_minutes,
        "total_trades": total_trades,
        "partial_share": summary["partial"]["share"],
        "summary": summary,
        "buckets": buckets,
    }
