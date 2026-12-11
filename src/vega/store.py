"""Single read gateway enforcing research/holdout/prep split isolation."""

from __future__ import annotations

import hashlib
import json
import re
from enum import Enum
from pathlib import Path
from typing import Any, Sequence

import numpy as np
import pandas as pd

from vega import catalog, config
from vega.errors import FeaturesBuilding, HoldoutLocked, MissingColumns, NoData, PrepLocked
from vega.evaluate import Coverage, Window

# Version of the data_id digest recipe; bump it when the recipe changes.
# v2 covers the 5m *and* the 1h layer: a rewritten 1h file must change the
# identity, not only the 5m one (A5.1).
DATA_ID_VERSION = 2

# Private sentinel for the preparation split: only `features` holds it, so no
# other module can pull full-period rows through store (D-H3).
_PREP_TOKEN = object()

RESEARCH_START = pd.Timestamp("2020-01-01T00:00:00Z")
RESEARCH_END = pd.Timestamp("2026-01-01T00:00:00Z")

_REQUIRED_BASE_COLUMNS: tuple[str, ...] = (
    "time",
    "volume",
    "n_bars",
    "mid_o",
    "mid_h",
    "mid_l",
    "mid_c",
    "bid_o",
    "bid_h",
    "bid_l",
    "bid_c",
    "ask_o",
    "ask_h",
    "ask_l",
    "ask_c",
)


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
    if split == Split.PREP and _token is not _PREP_TOKEN:
        # Only the feature builder holds the preparation token (D-H3).
        raise PrepLocked("PREP data access requires the internal preparation token")


def _tf_dir(layout: config.VegaPaths, tf: int) -> Path:
    if tf == 5:
        return layout.data_5m
    if tf == 60:
        return layout.data_1h
    raise ValueError(f"Unsupported timeframe: {tf}")


def _quote_ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _view_reads_exactly(view_sql: str, expected_glob: str) -> bool:
    """True when a view reads exactly the expected parquet glob path.

    A substring test would accept a view over a neighbouring generation
    (``g0004`` vs ``g00040``); the path must match token for token.
    """
    match = re.search(r"read_parquet\(\s*'([^']*)'", view_sql)
    if match is None:
        return False
    return match.group(1) == expected_glob


def _resolve_projection_columns(columns: Sequence[str] | None) -> list[str] | None:
    if columns is None:
        return None
    selected: list[str] = list(_REQUIRED_BASE_COLUMNS)
    seen = set(selected)
    for col in columns:
        name = str(col)
        if name not in seen:
            seen.add(name)
            selected.append(name)
    return selected


def _build_select_clause(
    con: Any,
    describe_target: str,
    projected: list[str] | None,
    *,
    exclude_instrument: bool = False,
) -> str:
    if projected is None:
        return "* EXCLUDE (instrument)" if exclude_instrument else "*"
    available = {str(row[0]) for row in con.execute(f"DESCRIBE {describe_target}").fetchall()}
    if exclude_instrument:
        available.discard("instrument")
    missing = [col for col in projected if col not in available]
    if missing:
        raise MissingColumns(f"Feature table missing columns: {missing}")
    return ", ".join(_quote_ident(col) for col in projected)


def _read_layer_parquet(
    inst: str,
    tf: int,
    split: Split,
    *,
    is_features: bool,
    columns: Sequence[str] | None = None,
    _token: Any = None,
    threads: int | None = None,
    memory_limit: str | None = None,
    generation_dir: Path | None = None,
) -> pd.DataFrame:
    _check_split_access(split, _token)
    layout = config.paths()

    if is_features:
        # Feature tables are read straight from the published generation, so a
        # pointer switch can never be observed half-way by a reader (D-H1).
        # A caller may pin a generation explicitly (the runner does) so that a
        # rebuild during the run cannot mix two generations.
        if generation_dir is None:
            generation_dir = features_generation_dir(layout)
        if generation_dir is None or not generation_dir.is_dir():
            raise FeaturesBuilding("No published feature generation")
        generation_manifest = generation_dir / "_manifest.json"
        if not generation_manifest.is_file():
            raise FeaturesBuilding("Published feature generation has no manifest")
        try:
            state = json.loads(generation_manifest.read_text(encoding="utf-8")).get("state", "missing")
        except json.JSONDecodeError:
            state = "missing"
        if state != "ready":
            raise FeaturesBuilding("Published feature generation is not ready")
        fpath = generation_dir / ("5m" if tf == 5 else "1h") / f"{inst}.parquet"
    else:
        fpath = _tf_dir(layout, tf) / f"{inst}.parquet"

    if not fpath.is_file():
        raise NoData(f"No data file for {inst} ({tf}m, features={is_features})")

    projected = _resolve_projection_columns(columns)

    # Prefer read-only DuckDB catalog view for RESEARCH when catalog exists
    view_name = f"{'features' if is_features else 'ohlcv'}_{'5m' if tf == 5 else '1h'}"
    if split == Split.RESEARCH and layout.catalog.is_file():
        con = catalog.open_catalog(
            layout.catalog, read_only=True, threads=threads, memory_limit=memory_limit
        )
        try:
            view_row = con.execute(
                "SELECT sql FROM duckdb_views() WHERE view_name = ?",
                [view_name],
            ).fetchone()
            use_view = view_row is not None
            if use_view and is_features:
                assert generation_dir is not None
                expected_glob = str(
                    generation_dir / ("5m" if tf == 5 else "1h") / "*.parquet"
                )
                use_view = _view_reads_exactly(str(view_row[0] or ""), expected_glob)
            if use_view:
                select_clause = _build_select_clause(
                    con, view_name, projected, exclude_instrument=True
                )
                df = con.execute(
                    f"SELECT {select_clause} FROM {view_name} WHERE instrument = ? ORDER BY time",
                    [inst],
                ).fetchdf()
                df["time"] = pd.to_datetime(df["time"], utc=True).astype("datetime64[us, UTC]")
                return df
        finally:
            con.close()

    # Fallback direct parquet read via in-memory DuckDB with UTC + RESEARCH filter pushdown
    con = catalog.open_catalog(":memory:", threads=threads, memory_limit=memory_limit)
    try:
        escaped = str(fpath).replace("'", "''")
        select_clause = _build_select_clause(con, f"SELECT * FROM read_parquet('{escaped}')", projected)
        params: list[Any] = []
        if split == Split.RESEARCH:
            where = "WHERE time < ?"
            params = [RESEARCH_END.to_pydatetime()]
        else:
            where = ""
        df = con.execute(
            f"SELECT {select_clause} FROM read_parquet('{escaped}') {where} ORDER BY time",
            params,
        ).fetchdf()
    finally:
        con.close()
    df["time"] = pd.to_datetime(df["time"], utc=True).astype("datetime64[us, UTC]")
    return df


def read_bars(
    inst: str,
    tf: int,
    split: Split | str = Split.RESEARCH,
    *,
    _token: Any = None,
    threads: int | None = None,
    memory_limit: str | None = None,
) -> pd.DataFrame:
    """Read OHLCV bars for an instrument within the allowed split.

    ``threads``/``memory_limit`` override DuckDB connection limits; callers
    running many readers concurrently should pass small explicit values.
    """
    return _read_layer_parquet(
        inst,
        tf,
        _normalize_split(split),
        is_features=False,
        _token=_token,
        threads=threads,
        memory_limit=memory_limit,
    )


def read_features(
    inst: str,
    tf: int,
    split: Split | str = Split.RESEARCH,
    *,
    columns: Sequence[str] | None = None,
    _token: Any = None,
    generation_dir: Path | None = None,
) -> pd.DataFrame:
    """Read feature table for an instrument within the allowed split.

    ``generation_dir`` pins the generation to read from; without it the
    published pointer is resolved on every call.
    """
    return _read_layer_parquet(
        inst,
        tf,
        _normalize_split(split),
        is_features=True,
        columns=columns,
        _token=_token,
        generation_dir=generation_dir,
    )


def list_instruments(split: Split | str = Split.RESEARCH, *, _token: Any = None) -> list[str]:
    """List available instruments based on data/5m/*.parquet."""
    sp = _normalize_split(split)
    _check_split_access(sp, _token)
    layout = config.paths()
    if not layout.data_5m.is_dir():
        return []
    parquets = sorted(layout.data_5m.glob("*.parquet"))
    if not parquets:
        return []
    if sp != Split.RESEARCH:
        return [p.stem for p in parquets]

    manifest_insts = ingest_manifest(layout).get("instruments", {})
    out: list[str] = []
    missing_from_manifest: list[Path] = []
    for p in parquets:
        inst = p.stem
        record = manifest_insts.get(inst)
        if isinstance(record, dict) and "rows" in record:
            if int(record.get("rows", 0) or 0) > 0:
                out.append(inst)
        else:
            missing_from_manifest.append(p)

    if missing_from_manifest:
        con = catalog.open_catalog(":memory:")
        try:
            cutoff = RESEARCH_END.to_pydatetime()
            for p in missing_from_manifest:
                escaped = str(p).replace("'", "''")
                row = con.execute(
                    f"SELECT 1 FROM read_parquet('{escaped}') WHERE time < ? LIMIT 1",
                    [cutoff],
                ).fetchone()
                if row is not None:
                    out.append(p.stem)
        finally:
            con.close()
        out.sort()
    return out


def ingest_manifest(layout: config.VegaPaths | None = None) -> dict[str, Any]:
    """Read the published ingest summary.  No market data is loaded."""
    # The version is reported as it is stored: an older summary must stay
    # recognisable as outdated instead of being silently upgraded here (A5.1).
    empty = {"data_id_version": 0, "instruments": {}}
    path = (layout or config.paths()).ingest_manifest
    if not path.is_file():
        return empty
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return empty
    if not isinstance(payload, dict):
        return empty
    instruments = payload.get("instruments")
    payload["instruments"] = instruments if isinstance(instruments, dict) else {}
    return payload


def data_id_outdated_reason(summary: dict[str, Any]) -> str | None:
    """Why the published summary cannot produce a current data id (None when fine).

    A summary written before the 1h layer joined the digest recipe has no
    ``sha256_1h``; it must be migrated (``vega data rehash --yes``) before it
    can be trusted again (A5.1).
    """
    instruments = summary.get("instruments") or {}
    if not instruments:
        # Nothing published yet: the absence of data is a different problem.
        return None
    version = summary.get("data_id_version")
    if version != DATA_ID_VERSION:
        return f"data_id_version={version} (expected {DATA_ID_VERSION})"
    for inst in sorted(instruments):
        record = instruments[inst]
        if not isinstance(record, dict):
            return f"{inst}: malformed ingest record"
        if not record.get("sha256_5m") and not record.get("sha256"):
            return f"{inst}: missing sha256_5m"
        if not record.get("sha256_1h"):
            return f"{inst}: missing sha256_1h"
    return None


def compute_data_id(summary: dict[str, Any]) -> str:
    """Content digest over the per-instrument ingest summary (12 hex chars).

    Both published layers take part: the 5m table and the 1h table.  A 1h file
    that is rewritten (but still structurally valid) must change the identity
    of the dataset, otherwise the features built from it stay "valid" while the
    data under them silently changed (A5.1).
    """
    parts: list[str] = []
    for inst in sorted(summary.get("instruments", {})):
        record = summary["instruments"][inst]
        parts.append(
            "|".join(
                [
                    str(inst),
                    str(record.get("rows", 0) or 0),
                    str(record.get("first") or ""),
                    str(record.get("last") or ""),
                    str(record.get("sha256_5m") or record.get("sha256") or ""),
                    str(record.get("sha256_1h") or ""),
                ]
            )
        )
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()[:12]


def current_data_id(layout: config.VegaPaths | None = None) -> str:
    """Content digest of the currently published research data."""
    return compute_data_id(ingest_manifest(layout))


def published_generation_id(layout: config.VegaPaths | None = None) -> str | None:
    """Generation id currently published by the pointer, if any."""
    path = (layout or config.paths()).features_current
    if not path.is_file():
        return None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    if not isinstance(payload, dict):
        return None
    generation_id = payload.get("generation_id")
    return generation_id if isinstance(generation_id, str) and generation_id else None


def features_generation_dir(layout: config.VegaPaths | None = None) -> Path | None:
    """Directory of the published generation, or None when nothing is published."""
    p = layout or config.paths()
    generation_id = published_generation_id(p)
    if generation_id is None:
        return None
    return p.features_generations / generation_id


def _published_features(layout: config.VegaPaths) -> dict[str, Any]:
    """State / feature_set_id / source_data_id of the published generation."""
    missing = {"state": "missing", "feature_set_id": None, "source_data_id": None}
    path = layout.features_current
    if not path.is_file():
        return missing
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return missing
    if not isinstance(payload, dict):
        return missing
    return {
        "state": payload.get("state", "missing"),
        "feature_set_id": payload.get("feature_set_id"),
        "source_data_id": payload.get("source_data_id"),
    }


def manifest(split: Split | str = Split.RESEARCH) -> dict[str, Any]:
    """Return feature_set_id, state, data_id, and per-instrument row/time summary.

    Only the published ingest summary is read: no market data is loaded, and the
    rows/first/last it exposes cover the research window exclusively.
    """
    sp = _normalize_split(split)
    _check_split_access(sp, None)
    layout = config.paths()

    features_info = _published_features(layout)
    summary = ingest_manifest(layout)

    data_summary: dict[str, dict[str, Any]] = {}
    for inst in sorted(summary.get("instruments", {})):
        record = summary["instruments"][inst]
        data_summary[inst] = {
            "rows": int(record.get("rows", 0) or 0),
            "first": record.get("first") or "",
            "last": record.get("last") or "",
        }

    return {
        "feature_set_id": features_info["feature_set_id"],
        "data_id": compute_data_id(summary),
        "state": features_info["state"],
        "source_data_id": features_info["source_data_id"],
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
    if e <= s:
        return []
    years: list[int] = []
    for y in range(s.year, e.year + 1):
        y_start = pd.Timestamp(f"{y}-01-01T00:00:00Z")
        y_end = pd.Timestamp(f"{y + 1}-01-01T00:00:00Z")
        if y_start >= s and y_end <= e:
            years.append(y)
    return years


def coverage(window: Window, *, _token: Any = None) -> Coverage:
    """Compute weekly 5m quote coverage and complete calendar years for window."""
    sp = _normalize_split(window.split)
    _check_split_access(sp, _token)
    layout = config.paths()
    s = pd.Timestamp(window.start)
    e = pd.Timestamp(window.end)
    s = s.tz_localize("UTC") if s.tzinfo is None else s.tz_convert("UTC")
    e = e.tz_localize("UTC") if e.tzinfo is None else e.tz_convert("UTC")
    if sp == Split.RESEARCH:
        if s < RESEARCH_START:
            s = RESEARCH_START
        if e > RESEARCH_END:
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
