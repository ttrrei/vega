"""M1 quote cleaning, UTC bar aggregation, and zip ingestion."""

from __future__ import annotations

import hashlib
import json
import os
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence
from urllib.parse import urlparse

import numpy as np
import pandas as pd

from vega import catalog, config, store
from vega.errors import CorruptRow, MissingColumns, NoData, PARExpired, VegaError

PRICE_GROUPS = ("mid", "bid", "ask")
OHLC_SUFFIXES = ("o", "h", "l", "c")
PRICE_COLUMNS = tuple(f"{g}_{s}" for g in PRICE_GROUPS for s in OHLC_SUFFIXES)
REQUIRED_1M_COLUMNS = ("instrument", "is_complete", "time", "volume", *PRICE_COLUMNS)
REQUIRED_BAR_COLUMNS = ("time", "volume", "n_bars", *PRICE_COLUMNS)

TARGET_UNIVERSE: tuple[str, ...] = (
    "AUD_USD", "EUR_USD", "GBP_USD", "NZD_USD", "USD_CAD", "USD_CHF", "USD_JPY",
    "BTC_USD", "ETH_USD",
    "CN50_USD", "DE30_EUR", "HK33_HKD", "JP225_USD", "NAS100_USD", "SPX500_USD", "UK100_GBP", "US30_USD",
    "BCO_USD", "WTICO_USD",
    "XAG_USD", "XAU_USD",
)


@dataclass(frozen=True)
class CleanStats:
    rows_in: int
    rows_out: int
    dropped: dict[str, int]


@dataclass(frozen=True)
class AuditReport:
    ok: bool
    reasons: list[str]
    instrument: str | None
    first: str | None
    last: str | None
    rows: dict[str, int]
    dropped: dict[str, int] | None
    gaps: dict[str, Any]
    spread_quantiles: dict[str, float]
    zero_volume_share: float | None
    instruments: dict[str, AuditReport] | None = None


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

    import os
    import shutil
    import tempfile

    target_set = set(instruments) if instruments is not None else None
    reports: list[dict[str, Any]] = []
    ingest_summary: dict[str, Any] = {}

    layout.data.mkdir(parents=True, exist_ok=True)
    for stale_stage in layout.data.glob(".ingest_stage_*"):
        if stale_stage.is_dir():
            shutil.rmtree(stale_stage, ignore_errors=True)
        else:
            stale_stage.unlink(missing_ok=True)
    stage_root = Path(tempfile.mkdtemp(prefix=".ingest_stage_", dir=layout.data))
    staged_files: list[tuple[Path, Path]] = []
    try:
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

                s_1m = stage_root / "1m" / f"{inst}.parquet"
                s_5m = stage_root / "5m" / f"{inst}.parquet"
                s_1h = stage_root / "1h" / f"{inst}.parquet"
                _atomic_write_parquet(cleaned, s_1m)
                _atomic_write_parquet(bars_5m, s_5m)
                _atomic_write_parquet(bars_1h, s_1h)
                staged_files.extend([
                    (s_1m, layout.data_1m / f"{inst}.parquet"),
                    (s_5m, layout.data_5m / f"{inst}.parquet"),
                    (s_1h, layout.data_1h / f"{inst}.parquet"),
                ])

                rows_research, first_research, last_research = _research_bar_summary(bars_5m)
                digest_5m = hashlib.sha256(s_5m.read_bytes()).hexdigest()
                digest_1h = hashlib.sha256(s_1h.read_bytes()).hexdigest()
                ingest_summary[inst] = {
                    "rows": rows_research,
                    "first": first_research,
                    "last": last_research,
                    "sha256_5m": digest_5m,
                    "sha256_1h": digest_1h,
                    "dropped": stats.dropped,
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

        if target_set is not None and not staged_files:
            raise NoData(f"No matching instruments in zip: {sorted(target_set)}")

        try:
            for src_p, dst_p in staged_files:
                dst_p.parent.mkdir(parents=True, exist_ok=True)
                os.replace(src_p, dst_p)

            _publish_ingest_manifest(layout, ingest_summary)
        except BaseException:
            layout.ingest_manifest.unlink(missing_ok=True)
            (layout.data / "_ingest_incomplete.json").write_text(
                json.dumps(
                    {"reason": "publish_failed", "instruments": sorted(ingest_summary)},
                    indent=2,
                    sort_keys=True,
                ),
                encoding="utf-8",
            )
            raise
        else:
            (layout.data / "_ingest_incomplete.json").unlink(missing_ok=True)
    finally:
        shutil.rmtree(stage_root, ignore_errors=True)

    con = catalog.open_catalog(layout.catalog, read_only=False)
    try:
        catalog.refresh_views(con, layout, store.RESEARCH_END, store.features_generation_dir(layout))
    finally:
        con.close()

    return reports


def _inject_ssl_truststore() -> None:
    try:
        import truststore  # type: ignore[import-not-found]
    except ImportError:
        return
    truststore.inject_into_ssl()


def _is_readable_zip(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path, "r") as zf:
            zf.namelist()
        return True
    except (zipfile.BadZipFile, OSError):
        return False


def _parse_content_length(headers: Any) -> int | None:
    raw = headers.get("Content-Length") if headers is not None else None
    if raw is None:
        return None
    try:
        val = int(raw)
        return val if val >= 0 else None
    except ValueError:
        return None


def pull(cfg: config.Config, dest_dir: Path | str | None = None) -> Path:
    """Download raw M1 zip from OCI PAR URL idempotently with integrity verification."""
    url = cfg.oci_data_par_url
    if not url or not url.strip():
        raise VegaError("Missing oci.data_par_url in config", code="ConfigMissing")

    _inject_ssl_truststore()
    redacted = config.redact_url(url)
    parsed = urlparse(url)
    filename = Path(parsed.path).name or "moneta_prices_m1.zip"
    target_dir = Path(dest_dir) if dest_dir is not None else config.paths(cfg.home_dir).data / "raw"
    target_dir.mkdir(parents=True, exist_ok=True)
    dest_file = target_dir / filename

    # Idempotent HEAD check
    expected_size: int | None = None
    head_req = urllib.request.Request(url, method="HEAD")
    try:
        with urllib.request.urlopen(head_req, timeout=30) as resp:
            expected_size = _parse_content_length(resp.headers)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 404):
            raise PARExpired(f"PAR URL may be expired (HTTP {exc.code}): {redacted}") from exc
        if exc.code != 405:
            raise VegaError(f"HEAD failed for {redacted} (HTTP {exc.code})", code="DownloadFailed") from exc
    except (urllib.error.URLError, OSError) as exc:
        raise VegaError(f"Network error accessing {redacted}: {type(exc).__name__}", code="DownloadFailed") from exc

    if (
        dest_file.is_file()
        and expected_size is not None
        and dest_file.stat().st_size == expected_size
        and _is_readable_zip(dest_file)
    ):
        return dest_file

    tmp_file = target_dir / f".{filename}.tmp.{os.getpid()}"
    downloaded = 0
    get_expected: int | None = expected_size
    try:
        with urllib.request.urlopen(urllib.request.Request(url, method="GET"), timeout=300) as resp:
            hdr_len = _parse_content_length(resp.headers)
            if hdr_len is not None:
                get_expected = hdr_len
            with open(tmp_file, "wb") as out:
                while True:
                    chunk = resp.read(1024 * 1024)
                    if not chunk:
                        break
                    out.write(chunk)
                    downloaded += len(chunk)

        if get_expected is not None and downloaded != get_expected:
            raise VegaError(
                f"Downloaded size {downloaded} != expected {get_expected} from {redacted}",
                code="CorruptDownload",
            )

        try:
            with zipfile.ZipFile(tmp_file, "r") as zf:
                bad_member = zf.testzip()
                if bad_member is not None or len(zf.namelist()) == 0:
                    raise VegaError(f"Corrupt zip archive from {redacted}", code="CorruptDownload")
        except zipfile.BadZipFile as exc:
            raise VegaError(f"Invalid zip archive from {redacted}", code="CorruptDownload") from exc

        os.replace(tmp_file, dest_file)
        return dest_file
    except urllib.error.HTTPError as exc:
        if tmp_file.exists():
            tmp_file.unlink()
        if exc.code in (403, 404):
            raise PARExpired(f"PAR URL may be expired (HTTP {exc.code}): {redacted}") from exc
        raise VegaError(f"Download failed from {redacted} (HTTP {exc.code})", code="DownloadFailed") from exc
    except VegaError:
        if tmp_file.exists():
            tmp_file.unlink()
        raise
    except (urllib.error.URLError, OSError) as exc:
        if tmp_file.exists():
            tmp_file.unlink()
        raise VegaError(f"Download failed from {redacted}: {type(exc).__name__}", code="DownloadFailed") from exc


def _check_layer_frame(df: pd.DataFrame, tf_label: str, *, require_n_bars: bool) -> list[str]:
    reasons: list[str] = []
    req_cols = REQUIRED_BAR_COLUMNS if require_n_bars else ("time", "volume", *PRICE_COLUMNS)
    missing = [c for c in req_cols if c not in df.columns]
    if missing:
        reasons.append(f"missing_columns:{tf_label}")
        return reasons

    if len(df) == 0:
        reasons.append(f"empty:{tf_label}")
        return reasons

    for col in PRICE_COLUMNS:
        vals = pd.to_numeric(df[col], errors="coerce").to_numpy(dtype=np.float64, copy=False)
        if not np.isfinite(vals).all() or np.any(vals <= 0.0):
            reasons.append(f"bad_price:{tf_label}")
            break

    for s in OHLC_SUFFIXES:
        ask = pd.to_numeric(df[f"ask_{s}"], errors="coerce").to_numpy(dtype=np.float64, copy=False)
        bid = pd.to_numeric(df[f"bid_{s}"], errors="coerce").to_numpy(dtype=np.float64, copy=False)
        if np.any(ask < bid):
            reasons.append(f"crossed:{tf_label}")
            break

    for g in PRICE_GROUPS:
        o = pd.to_numeric(df[f"{g}_o"], errors="coerce").to_numpy(dtype=np.float64, copy=False)
        h = pd.to_numeric(df[f"{g}_h"], errors="coerce").to_numpy(dtype=np.float64, copy=False)
        l = pd.to_numeric(df[f"{g}_l"], errors="coerce").to_numpy(dtype=np.float64, copy=False)
        c = pd.to_numeric(df[f"{g}_c"], errors="coerce").to_numpy(dtype=np.float64, copy=False)
        if np.any((h < np.maximum(o, c)) | (l > np.minimum(o, c)) | (h < l)):
            reasons.append(f"bad_ohlc:{tf_label}")
            break

    times = pd.to_datetime(df["time"], utc=True, errors="coerce")
    if times.isna().any():
        reasons.append(f"corrupt_time:{tf_label}")
    elif len(times) > 1:
        ns = pd.DatetimeIndex(times).asi8
        if len(np.unique(ns)) != len(ns):
            reasons.append(f"duplicate_time:{tf_label}")
        elif np.any(np.diff(ns) < 0):
            reasons.append(f"unsorted_time:{tf_label}")

    return reasons


def _audit_single(inst: str, layout: config.VegaPaths, *, use_store_prep: bool) -> AuditReport:
    reasons: list[str] = []
    rows_by_layer: dict[str, int] = {"1m": 0, "5m": 0, "1h": 0}
    frames: dict[str, pd.DataFrame] = {}

    p_1m = layout.data_1m / f"{inst}.parquet"
    if not p_1m.is_file():
        reasons.append("missing_layer:1m")
    else:
        df_1m = pd.read_parquet(p_1m)
        rows_by_layer["1m"] = int(len(df_1m))
        frames["1m"] = df_1m
        reasons.extend(_check_layer_frame(df_1m, "1m", require_n_bars=False))

    for tf, label in ((5, "5m"), (60, "1h")):
        if use_store_prep:
            try:
                df_tf = store.read_bars(inst, tf, split=store.Split.PREP, _token=store._PREP_TOKEN)
            except NoData:
                reasons.append(f"missing_layer:{label}")
                continue
        else:
            p_tf = (layout.data_5m if tf == 5 else layout.data_1h) / f"{inst}.parquet"
            if not p_tf.is_file():
                reasons.append(f"missing_layer:{label}")
                continue
            df_tf = pd.read_parquet(p_tf)

        rows_by_layer[label] = int(len(df_tf))
        frames[label] = df_tf
        reasons.extend(_check_layer_frame(df_tf, label, require_n_bars=True))

    first_iso: str | None = None
    last_iso: str | None = None
    gaps: dict[str, Any] = {"count": 0, "max_minutes": 0.0, "p50_minutes": 0.0, "p95_minutes": 0.0}
    df_5m = frames.get("5m")
    if df_5m is not None and len(df_5m) > 0 and "time" in df_5m.columns:
        t5 = pd.to_datetime(df_5m["time"], utc=True, errors="coerce").dropna().sort_values()
        if len(t5) > 0:
            first_iso = t5.iloc[0].strftime("%Y-%m-%dT%H:%M:%SZ")
            last_iso = t5.iloc[-1].strftime("%Y-%m-%dT%H:%M:%SZ")

        t_res = t5[(t5 >= store.RESEARCH_START) & (t5 < store.RESEARCH_END)]
        if len(t_res) == 0:
            reasons.append("window_uncovered:no_research_rows")
        else:
            if t_res.iloc[0] > store.RESEARCH_START + pd.Timedelta(days=7):
                reasons.append("window_uncovered:start")
            if t_res.iloc[-1] < store.RESEARCH_END - pd.Timedelta(days=7):
                reasons.append("window_uncovered:end")
            if len(t_res) > 1:
                diffs_min = t_res.diff().dropna().dt.total_seconds().to_numpy(dtype=np.float64) / 60.0
                gap_vals = diffs_min[diffs_min > 5.0] - 5.0
                if gap_vals.size > 0:
                    gaps = {
                        "count": int(gap_vals.size),
                        "max_minutes": float(np.max(gap_vals)),
                        "p50_minutes": float(np.percentile(gap_vals, 50)),
                        "p95_minutes": float(np.percentile(gap_vals, 95)),
                    }
    else:
        reasons.append("window_uncovered:no_5m_bars")

    spread_quantiles: dict[str, float] = {}
    zero_volume_share: float | None = None
    stat_frame = frames.get("1m") if "1m" in frames else frames.get("5m")
    if stat_frame is not None and len(stat_frame) > 0:
        if "ask_c" in stat_frame.columns and "bid_c" in stat_frame.columns:
            spread = (
                pd.to_numeric(stat_frame["ask_c"], errors="coerce")
                - pd.to_numeric(stat_frame["bid_c"], errors="coerce")
            ).dropna().to_numpy(dtype=np.float64)
            if spread.size > 0:
                spread_quantiles = {
                    "p05": float(np.percentile(spread, 5)),
                    "p50": float(np.percentile(spread, 50)),
                    "p95": float(np.percentile(spread, 95)),
                    "max": float(np.max(spread)),
                }
        if "volume" in stat_frame.columns:
            vols = pd.to_numeric(stat_frame["volume"], errors="coerce").dropna().to_numpy(dtype=np.float64)
            if vols.size > 0:
                zero_volume_share = float(np.mean(vols == 0.0))

    dropped: dict[str, int] | None = None
    manifest_summary = store.ingest_manifest(layout)
    inst_entry = manifest_summary.get("instruments", {}).get(inst)
    if isinstance(inst_entry, dict) and isinstance(inst_entry.get("dropped"), dict):
        dropped = {str(k): int(v) for k, v in inst_entry["dropped"].items()}
    if isinstance(inst_entry, dict):
        # Both published layers are part of the data identity (A5.1): a 1h file
        # that changed on disk must be reported, not silently accepted.
        for layer, key in (("5m", "sha256_5m"), ("1h", "sha256_1h")):
            expected_sha256 = inst_entry.get(key)
            if key == "sha256_5m" and not expected_sha256:
                # Pre-A5.1 summaries stored the 5m digest under "sha256".
                expected_sha256 = inst_entry.get("sha256")
            disk_file = (layout.data_5m if layer == "5m" else layout.data_1h) / f"{inst}.parquet"
            if isinstance(expected_sha256, str) and expected_sha256 and disk_file.is_file():
                actual_sha256 = hashlib.sha256(disk_file.read_bytes()).hexdigest()
                if actual_sha256 != expected_sha256:
                    reasons.append(f"manifest_mismatch:{layer}")

    return AuditReport(
        ok=(len(reasons) == 0),
        reasons=reasons,
        instrument=inst,
        first=first_iso,
        last=last_iso,
        rows=rows_by_layer,
        dropped=dropped,
        gaps=gaps,
        spread_quantiles=spread_quantiles,
        zero_volume_share=zero_volume_share,
    )


def rehash(
    *,
    yes: bool = False,
    data_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Recompute the 5m/1h digests in the published ingest summary (A5.1 migration).

    Summaries written before the 1h layer joined the digest recipe carry no
    ``sha256_1h``; until they are migrated the data identity cannot be trusted
    and ``run``/``audit`` refuse to proceed.  The migration rewrites the
    summary only; the market data itself is untouched.

    Without ``yes`` nothing is written and the returned plan describes what
    would change.
    """
    layout = config.paths() if data_dir is None else config.VegaPaths(root=Path(data_dir))
    summary = store.ingest_manifest(layout)
    instruments = summary.get("instruments") or {}

    updates: dict[str, dict[str, Any]] = {}
    missing: list[str] = []
    for inst in sorted(instruments):
        record = instruments[inst]
        if not isinstance(record, dict):
            missing.append(inst)
            continue
        digest_5m = hashlib.sha256((layout.data_5m / f"{inst}.parquet").read_bytes()).hexdigest() \
            if (layout.data_5m / f"{inst}.parquet").is_file() else None
        digest_1h = hashlib.sha256((layout.data_1h / f"{inst}.parquet").read_bytes()).hexdigest() \
            if (layout.data_1h / f"{inst}.parquet").is_file() else None
        if digest_5m is None or digest_1h is None:
            missing.append(inst)
            continue
        updates[inst] = {
            "rows": record.get("rows", 0),
            "first": record.get("first"),
            "last": record.get("last"),
            "sha256_5m": digest_5m,
            "sha256_1h": digest_1h,
            "dropped": record.get("dropped", {}),
        }

    before = store.compute_data_id(summary)
    plan = {
        "instruments": sorted(updates),
        "missing": sorted(missing),
        "data_id_before": before,
        "data_id_after": store.compute_data_id({"instruments": updates}),
        "applied": False,
        "data_id_version": store.DATA_ID_VERSION,
    }
    if not yes:
        plan["warning"] = "dry run: nothing was written (pass --yes to migrate)"
        return plan

    if missing:
        raise NoData(
            "Cannot migrate: no readable 5m/1h parquet for "
            f"{sorted(missing)}; re-run `vega data ingest` instead"
        )

    _publish_ingest_manifest(layout, updates)
    after = store.current_data_id(layout)
    plan["applied"] = True
    plan["data_id_before"] = before
    plan["data_id_after"] = after
    plan["warning"] = (
        "所有现有 generation 将变为 stale，需重建（vega features build）"
    )
    return plan


def audit(
    inst: str | None = None,
    *,
    data_dir: Path | str | None = None,
    universe: Sequence[str] = TARGET_UNIVERSE,
) -> AuditReport:
    """Audit a single instrument or the full 21-instrument pool across 1m/5m/1h layers."""
    use_store_prep = data_dir is None
    layout = config.paths() if data_dir is None else config.VegaPaths(root=Path(data_dir))

    if inst is not None:
        rep = _audit_single(inst, layout, use_store_prep=use_store_prep)
        outdated = store.data_id_outdated_reason(store.ingest_manifest(layout))
        if outdated is not None:
            rep = AuditReport(
                ok=False,
                reasons=[*rep.reasons, f"data_id_outdated:{outdated}"],
                instrument=rep.instrument,
                first=rep.first,
                last=rep.last,
                rows=rep.rows,
                dropped=rep.dropped,
                gaps=rep.gaps,
                spread_quantiles=rep.spread_quantiles,
                zero_volume_share=rep.zero_volume_share,
            )
        return rep

    per_inst: dict[str, AuditReport] = {}
    all_reasons: list[str] = []
    for symbol in universe:
        rep = _audit_single(symbol, layout, use_store_prep=use_store_prep)
        per_inst[symbol] = rep
        for r in rep.reasons:
            all_reasons.append(f"{symbol}:{r}")

    outdated = store.data_id_outdated_reason(store.ingest_manifest(layout))
    if outdated is not None:
        all_reasons.append(f"data_id_outdated:{outdated}")

    return AuditReport(
        ok=(len(all_reasons) == 0),
        reasons=all_reasons,
        instrument=None,
        first=None,
        last=None,
        rows={
            "1m": sum(r.rows["1m"] for r in per_inst.values()),
            "5m": sum(r.rows["5m"] for r in per_inst.values()),
            "1h": sum(r.rows["1h"] for r in per_inst.values()),
        },
        dropped=None,
        gaps={},
        spread_quantiles={},
        zero_volume_share=None,
        instruments=per_inst,
    )
