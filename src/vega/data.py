"""M1 quote cleaning, UTC bar aggregation, and zip ingestion."""

from __future__ import annotations

import hashlib
import json
import os
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

import numpy as np
import pandas as pd

from vega import catalog, config, store
from vega.errors import CorruptRow, MissingColumns

PRICE_GROUPS = ("mid", "bid", "ask")
OHLC_SUFFIXES = ("o", "h", "l", "c")
PRICE_COLUMNS = tuple(f"{g}_{s}" for g in PRICE_GROUPS for s in OHLC_SUFFIXES)
REQUIRED_1M_COLUMNS = ("instrument", "is_complete", "time", "volume", *PRICE_COLUMNS)


@dataclass(frozen=True)
class CleanStats:
    rows_in: int
    rows_out: int
    dropped: dict[str, int]


_TRUE_LITERALS = frozenset({"true", "1"})
_FALSE_LITERALS = frozenset({"false", "0"})


def _strict_complete_mask(series: pd.Series) -> pd.Series:
    """Parse `is_complete` strictly.

    Accepts bool, "true"/"false" (any case), "1"/"0" and 1/0.  NaN means
    incomplete; anything else is corrupt data and raises CorruptRow.
    """
    values: list[bool] = []
    for idx, value in enumerate(series.tolist()):
        if value is None or (pd.api.types.is_scalar(value) and pd.isna(value)):
            values.append(False)
            continue
        if isinstance(value, (bool, np.bool_)):
            values.append(bool(value))
            continue
        if isinstance(value, str):
            token = value.strip().lower()
            if token in _TRUE_LITERALS:
                values.append(True)
            elif token in _FALSE_LITERALS:
                values.append(False)
            else:
                raise CorruptRow(f"Invalid 'is_complete' value at row {idx}: {value!r}")
            continue
        if isinstance(value, (int, np.integer, float, np.floating)):
            if value == 1:
                values.append(True)
            elif value == 0:
                values.append(False)
            else:
                raise CorruptRow(f"Invalid 'is_complete' value at row {idx}: {value!r}")
            continue
        raise CorruptRow(f"Invalid 'is_complete' value at row {idx}: {value!r}")
    return pd.Series(values, index=series.index, dtype=bool)


def _atomic_write_parquet(df: pd.DataFrame, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.parent / f".{dest.name}.tmp.{os.getpid()}"
    df.to_parquet(tmp, index=False)
    os.replace(tmp, dest)


def clean_1m(df: pd.DataFrame) -> tuple[pd.DataFrame, CleanStats]:
    """Clean raw 1m quotes: complete only, finite positive prices, ask >= bid, unique ascending time."""
    missing = [c for c in REQUIRED_1M_COLUMNS if c not in df.columns]
    if missing:
        raise MissingColumns(f"Missing required 1m columns: {missing}")

    rows_in = int(len(df))
    if rows_in == 0:
        empty = df.copy()
        empty["time"] = pd.to_datetime(empty["time"], utc=True).astype("datetime64[us, UTC]")
        return empty, CleanStats(
            rows_in=0,
            rows_out=0,
            dropped={"incomplete": 0, "bad_price": 0, "crossed": 0, "bad_ohlc": 0, "duplicate": 0},
        )

    work = df.copy()
    complete_mask = _strict_complete_mask(work["is_complete"])
    n_incomplete = int((~complete_mask).sum())
    work = work.loc[complete_mask].copy()

    # Volume is required and numeric: NaN/inf is corrupt data, not a droppable quote.
    volume_values = pd.to_numeric(work["volume"], errors="coerce").to_numpy(dtype=np.float64, copy=False)
    if volume_values.size and not np.isfinite(volume_values).all():
        bad_at = int(np.argmax(~np.isfinite(volume_values)))
        raise CorruptRow(f"Non-finite volume at row {bad_at} of 1m data")
    work["volume"] = volume_values.astype(np.int64)

    # Check finite and positive across all 12 price columns
    bad_price_mask = np.zeros(len(work), dtype=bool)
    for col in PRICE_COLUMNS:
        vals = pd.to_numeric(work[col], errors="coerce").to_numpy(dtype=np.float64, copy=False)
        work[col] = vals
        bad_price_mask |= (~np.isfinite(vals)) | (vals <= 0.0)
    n_bad_price = int(bad_price_mask.sum())
    work = work.loc[~bad_price_mask].copy()

    # Check ask >= bid on o/h/l/c
    crossed_mask = np.zeros(len(work), dtype=bool)
    for s in OHLC_SUFFIXES:
        crossed_mask |= work[f"ask_{s}"].to_numpy(dtype=np.float64) < work[f"bid_{s}"].to_numpy(dtype=np.float64)
    n_crossed = int(crossed_mask.sum())
    work = work.loc[~crossed_mask].copy()

    # Check each quote group for an internally inconsistent OHLC (D-H5)
    bad_ohlc_mask = np.zeros(len(work), dtype=bool)
    for g in PRICE_GROUPS:
        o = work[f"{g}_o"].to_numpy(dtype=np.float64)
        h = work[f"{g}_h"].to_numpy(dtype=np.float64)
        l = work[f"{g}_l"].to_numpy(dtype=np.float64)
        c = work[f"{g}_c"].to_numpy(dtype=np.float64)
        bad_ohlc_mask |= (h < np.maximum(o, c)) | (l > np.minimum(o, c)) | (h < l)
    n_bad_ohlc = int(bad_ohlc_mask.sum())
    work = work.loc[~bad_ohlc_mask].copy()

    # Parse time and deduplicate keeping first occurrence, then sort ascending
    try:
        work["time"] = pd.to_datetime(work["time"], utc=True).astype("datetime64[us, UTC]")
    except Exception as exc:
        raise CorruptRow(f"Invalid timestamp in 1m data: {exc}") from exc
    if work["time"].isna().any():
        raise CorruptRow("NaT timestamp in 1m data")

    before_dedup = len(work)
    work = work.drop_duplicates(subset=["time"], keep="first")
    n_duplicate = before_dedup - len(work)

    work = work.sort_values("time", kind="mergesort").reset_index(drop=True)

    stats = CleanStats(
        rows_in=rows_in,
        rows_out=int(len(work)),
        dropped={
            "incomplete": n_incomplete,
            "bad_price": n_bad_price,
            "crossed": n_crossed,
            "bad_ohlc": n_bad_ohlc,
            "duplicate": n_duplicate,
        },
    )
    return work, stats


def aggregate(df_1m: pd.DataFrame, tf_minutes: int) -> pd.DataFrame:
    """Aggregate cleaned 1m quotes into UTC-aligned bars without filling gaps."""
    if tf_minutes <= 0:
        raise ValueError("tf_minutes must be positive")

    cols_out = ["time", "volume", "n_bars", *PRICE_COLUMNS]
    if len(df_1m) == 0:
        empty = pd.DataFrame(columns=cols_out)
        empty["time"] = pd.to_datetime(empty["time"], utc=True).astype("datetime64[us, UTC]")
        empty["volume"] = empty["volume"].astype(np.int64)
        empty["n_bars"] = empty["n_bars"].astype(np.int16)
        for col in PRICE_COLUMNS:
            empty[col] = empty[col].astype(np.float64)
        return empty

    work = df_1m.copy()
    work["time"] = pd.to_datetime(work["time"], utc=True).astype("datetime64[us, UTC]")
    work = work.sort_values("time", kind="mergesort")
    work["_bucket"] = work["time"].dt.floor(f"{tf_minutes}min")

    agg_spec: dict[str, tuple[str, str]] = {
        "volume": ("volume", "sum"),
        "n_bars": ("time", "count"),
    }
    for g in PRICE_GROUPS:
        agg_spec[f"{g}_o"] = (f"{g}_o", "first")
        agg_spec[f"{g}_h"] = (f"{g}_h", "max")
        agg_spec[f"{g}_l"] = (f"{g}_l", "min")
        agg_spec[f"{g}_c"] = (f"{g}_c", "last")

    grouped = work.groupby("_bucket", sort=True).agg(**agg_spec).reset_index()
    grouped = grouped.rename(columns={"_bucket": "time"})
    grouped["time"] = pd.to_datetime(grouped["time"], utc=True).astype("datetime64[us, UTC]")
    grouped["volume"] = grouped["volume"].astype(np.int64)
    grouped["n_bars"] = grouped["n_bars"].astype(np.int16)
    for col in PRICE_COLUMNS:
        grouped[col] = grouped[col].astype(np.float64)
    return grouped[cols_out]


def _research_bar_summary(bars_5m: pd.DataFrame) -> tuple[int, str | None, str | None]:
    """Row count and first/last timestamp inside the research window only."""
    if len(bars_5m) == 0:
        return 0, None, None
    research = bars_5m[bars_5m["time"] < store.RESEARCH_END]
    if len(research) == 0:
        return 0, None, None
    first = research["time"].iloc[0].strftime("%Y-%m-%dT%H:%M:%SZ")
    last = research["time"].iloc[-1].strftime("%Y-%m-%dT%H:%M:%SZ")
    return int(len(research)), first, last


def _publish_ingest_manifest(layout: config.VegaPaths, updates: dict[str, Any]) -> None:
    """Atomically publish the ingest summary that store.manifest() reads."""
    path = layout.ingest_manifest
    instruments: dict[str, Any] = {}
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            existing = {}
        if isinstance(existing, dict) and isinstance(existing.get("instruments"), dict):
            instruments = dict(existing["instruments"])
    instruments.update(updates)

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    tmp.write_text(
        json.dumps(
            {"data_id_version": store.DATA_ID_VERSION, "instruments": instruments},
            indent=2,
            sort_keys=True,
        ),
        encoding="utf-8",
    )
    os.replace(tmp, path)


def ingest(
    zip_path: Path | str,
    data_dir: Path | str | None = None,
    instruments: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """Stream CSVs from zip, clean 1m, write 1m/5m/1h Parquets, and refresh DuckDB views."""
    zpath = Path(zip_path)
    if data_dir is None:
        layout = config.paths()
    else:
        layout = config.VegaPaths(root=Path(data_dir))

    target_set = set(instruments) if instruments is not None else None
    reports: list[dict[str, Any]] = []
    ingest_summary: dict[str, Any] = {}

    with zipfile.ZipFile(zpath, "r") as zf:
        csv_members = sorted(
            name for name in zf.namelist() if name.lower().endswith(".csv") and not name.endswith("/")
        )
        for member in csv_members:
            inst = Path(member).stem
            if target_set is not None and inst not in target_set:
                continue

            with zf.open(member, "r") as f:
                raw_df = pd.read_csv(f)

            cleaned, stats = clean_1m(raw_df)
            bars_5m = aggregate(cleaned, 5)
            bars_1h = aggregate(cleaned, 60)

            _atomic_write_parquet(cleaned, layout.data_1m / f"{inst}.parquet")
            _atomic_write_parquet(bars_5m, layout.data_5m / f"{inst}.parquet")
            _atomic_write_parquet(bars_1h, layout.data_1h / f"{inst}.parquet")

            rows_research, first_research, last_research = _research_bar_summary(bars_5m)
            digest = hashlib.sha256((layout.data_5m / f"{inst}.parquet").read_bytes()).hexdigest()
            ingest_summary[inst] = {
                "rows": rows_research,
                "first": first_research,
                "last": last_research,
                "sha256": digest,
            }

            first_ts = cleaned["time"].iloc[0].strftime("%Y-%m-%dT%H:%M:%SZ") if len(cleaned) > 0 else None
            last_ts = cleaned["time"].iloc[-1].strftime("%Y-%m-%dT%H:%M:%SZ") if len(cleaned) > 0 else None
            reports.append({
                "instrument": inst,
                "rows_in": stats.rows_in,
                "rows_out": stats.rows_out,
                "dropped": stats.dropped,
                "first": first_ts,
                "last": last_ts,
            })

    _publish_ingest_manifest(layout, ingest_summary)

    con = catalog.open_catalog(layout.catalog, read_only=False)
    try:
        catalog.refresh_views(con, layout, store.RESEARCH_END, store.features_generation_dir(layout))
    finally:
        con.close()

    return reports
