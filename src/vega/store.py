"""Single read gateway enforcing research/holdout/prep split isolation."""

from __future__ import annotations

import hashlib
import json
from enum import Enum
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from vega import catalog, config
from vega.errors import FeaturesBuilding, HoldoutLocked, NoData
from vega.evaluate import Coverage, Window

RESEARCH_END = pd.Timestamp("2026-01-01T00:00:00Z")


class Split(str, Enum):
    RESEARCH = "research"
    HOLDOUT = "holdout"
    PREP = "prep"


def _normalize_split(split: Split | str) -> Split:
    if isinstance(split, Split):
        return split
    return Split(split)


def _check_split_access(split: Split, _token: Any) -> None:
    if split == Split.HOLDOUT:
        # Holdout tokens are issued and verified by holdout.py (R5).
        raise HoldoutLocked("Holdout data access requires a valid holdout token")


def _tf_dir(layout: config.VegaPaths, tf: int, *, is_features: bool) -> Path:
    if tf == 5:
        return layout.features_5m if is_features else layout.data_5m
    if tf == 60:
        return layout.features_1h if is_features else layout.data_1h
    raise ValueError(f"Unsupported timeframe: {tf}")


def _read_layer_parquet(
    inst: str,
    tf: int,
    split: Split,
    *,
    is_features: bool,
    _token: Any = None,
) -> pd.DataFrame:
    _check_split_access(split, _token)
    layout = config.paths()

    if is_features and split == Split.RESEARCH:
        mpath = layout.features_manifest
        if mpath.is_file():
            m = json.loads(mpath.read_text(encoding="utf-8"))
            if m.get("state") == "building":
                raise FeaturesBuilding("Features are currently being rebuilt")

    fpath = _tf_dir(layout, tf, is_features=is_features) / f"{inst}.parquet"
    if not fpath.is_file():
        raise NoData(f"No data file for {inst} ({tf}m, features={is_features})")

    # Prefer read-only DuckDB catalog view for RESEARCH when catalog exists
    view_name = f"{'features' if is_features else 'ohlcv'}_{'5m' if tf == 5 else '1h'}"
    if split == Split.RESEARCH and layout.catalog.is_file():
        con = catalog.open_catalog(layout.catalog, read_only=True)
        try:
            exists = con.execute(
                "SELECT count(*) FROM information_schema.tables WHERE table_name = ?",
                [view_name],
            ).fetchone()[0]
            if exists:
                df = con.execute(
                    f"SELECT * EXCLUDE (instrument) FROM {view_name} WHERE instrument = ? ORDER BY time",
                    [inst],
                ).fetchdf()
                df["time"] = pd.to_datetime(df["time"], utc=True)
                return df
        finally:
            con.close()

    # Fallback direct parquet read via in-memory DuckDB with UTC + RESEARCH filter pushdown
    con = catalog.open_catalog(":memory:")
    try:
        escaped = str(fpath).replace("'", "''")
        where = "WHERE time < TIMESTAMPTZ '2026-01-01 00:00:00+00'" if split == Split.RESEARCH else ""
        df = con.execute(f"SELECT * FROM read_parquet('{escaped}') {where} ORDER BY time").fetchdf()
    finally:
        con.close()
    df["time"] = pd.to_datetime(df["time"], utc=True)
    return df


def read_bars(
    inst: str,
    tf: int,
    split: Split | str = Split.RESEARCH,
    *,
    _token: Any = None,
) -> pd.DataFrame:
    """Read OHLCV bars for an instrument within the allowed split."""
    return _read_layer_parquet(inst, tf, _normalize_split(split), is_features=False, _token=_token)


def read_features(
    inst: str,
    tf: int,
    split: Split | str = Split.RESEARCH,
    *,
    _token: Any = None,
) -> pd.DataFrame:
    """Read feature table for an instrument within the allowed split."""
    return _read_layer_parquet(inst, tf, _normalize_split(split), is_features=True, _token=_token)


def list_instruments(split: Split | str = Split.RESEARCH) -> list[str]:
    """List available instruments based on data/5m/*.parquet."""
    sp = _normalize_split(split)
    _check_split_access(sp, None)
    layout = config.paths()
    if not layout.data_5m.is_dir():
        return []
    out: list[str] = []
    for p in sorted(layout.data_5m.glob("*.parquet")):
        inst = p.stem
        if sp == Split.RESEARCH:
            df = read_bars(inst, 5, split=Split.RESEARCH)
            if len(df) == 0:
                continue
        out.append(inst)
    return out


def manifest(split: Split | str = Split.RESEARCH) -> dict[str, Any]:
    """Return feature_set_id, state, data_id, and per-instrument row/time summary."""
    sp = _normalize_split(split)
    _check_split_access(sp, None)
    layout = config.paths()

    feat_state = "missing"
    feature_set_id = None
    if layout.features_manifest.is_file():
        m = json.loads(layout.features_manifest.read_text(encoding="utf-8"))
        feat_state = m.get("state", "missing")
        feature_set_id = m.get("feature_set_id")

    data_summary: dict[str, dict[str, Any]] = {}
    parts: list[str] = []
    for inst in list_instruments(split=sp):
        df = read_bars(inst, 5, split=sp)
        rows = int(len(df))
        first = df["time"].iloc[0].strftime("%Y-%m-%dT%H:%M:%SZ") if rows > 0 else ""
        last = df["time"].iloc[-1].strftime("%Y-%m-%dT%H:%M:%SZ") if rows > 0 else ""
        data_summary[inst] = {"rows": rows, "first": first, "last": last}
        parts.append(f"{inst}|{rows}|{first}|{last}")

    data_id = hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:12]
    return {
        "feature_set_id": feature_set_id,
        "data_id": data_id,
        "state": feat_state,
        "data": data_summary,
    }


def _enumerate_utc_weeks(start: pd.Timestamp, end: pd.Timestamp) -> list[pd.Timestamp]:
    s = pd.Timestamp(start)
    e = pd.Timestamp(end)
    s = s.tz_localize("UTC") if s.tzinfo is None else s.tz_convert("UTC")
    e = e.tz_localize("UTC") if e.tzinfo is None else e.tz_convert("UTC")
    if e <= s:
        return []
    first_monday = s.floor("D") - pd.Timedelta(days=s.day_of_week)
    weeks: list[pd.Timestamp] = []
    cur = first_monday
    while cur < e:
        weeks.append(cur)
        cur = cur + pd.Timedelta(days=7)
    return weeks


def _complete_years(start: pd.Timestamp, end: pd.Timestamp) -> list[int]:
    s = pd.Timestamp(start)
    e = pd.Timestamp(end)
    s = s.tz_localize("UTC") if s.tzinfo is None else s.tz_convert("UTC")
    e = e.tz_localize("UTC") if e.tzinfo is None else e.tz_convert("UTC")
    years: list[int] = []
    for y in range(s.year, e.year + 1):
        y_start = pd.Timestamp(f"{y}-01-01T00:00:00Z")
        y_end = pd.Timestamp(f"{y + 1}-01-01T00:00:00Z")
        if y_start >= s and y_end <= e:
            years.append(y)
    return years


def coverage(window: Window) -> Coverage:
    """Compute weekly 5m quote coverage and complete calendar years for window."""
    layout = config.paths()
    s = pd.Timestamp(window.start)
    e = pd.Timestamp(window.end)
    s = s.tz_localize("UTC") if s.tzinfo is None else s.tz_convert("UTC")
    e = e.tz_localize("UTC") if e.tzinfo is None else e.tz_convert("UTC")
    if window.split == "research" and e > RESEARCH_END:
        e = RESEARCH_END

    week_starts = _enumerate_utc_weeks(s, e)
    years = _complete_years(s, e)
    if not week_starts:
        empty = pd.DataFrame(columns=["week_start", "pool_bars", "status"])
        return Coverage(weeks=empty, years=years)

    week_counts: dict[pd.Timestamp, int] = {w: 0 for w in week_starts}
    parquets = sorted(layout.data_5m.glob("*.parquet")) if layout.data_5m.is_dir() else []
    if parquets:
        con = catalog.open_catalog(":memory:")
        try:
            glob_path = str(layout.data_5m / "*.parquet").replace("'", "''")
            rows = con.execute(
                f"""
                SELECT
                    date_trunc('week', time) AS wk,
                    count(*)::BIGINT AS cnt
                FROM read_parquet('{glob_path}')
                WHERE time >= ? AND time < ?
                GROUP BY wk
                """,
                [s.to_pydatetime(), e.to_pydatetime()],
            ).fetchall()
            for wk_val, cnt in rows:
                wk_ts = pd.Timestamp(wk_val)
                wk_ts = wk_ts.tz_localize("UTC") if wk_ts.tzinfo is None else wk_ts.tz_convert("UTC")
                if wk_ts in week_counts:
                    week_counts[wk_ts] = int(cnt)
        finally:
            con.close()

    non_edge_counts: list[int] = []
    is_edge: dict[pd.Timestamp, bool] = {}
    for w in week_starts:
        w_end = w + pd.Timedelta(days=7)
        edge = (w < s) or (w_end > e)
        is_edge[w] = edge
        if not edge:
            non_edge_counts.append(week_counts[w])

    baseline = float(np.median(non_edge_counts)) if non_edge_counts else 0.0
    threshold = 0.6 * baseline

    records: list[dict[str, Any]] = []
    for w in week_starts:
        cnt = week_counts[w]
        if is_edge[w]:
            status = "partial_edge"
        elif cnt == 0 or cnt < threshold:
            status = "thin_quotes"
        else:
            status = "ok"
        records.append({
            "week_start": w,
            "pool_bars": cnt,
            "status": status,
        })

    return Coverage(weeks=pd.DataFrame.from_records(records), years=years)
