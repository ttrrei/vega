"""DuckDB catalog management enforcing UTC timezone and research-only views."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import duckdb

from vega import config
from vega.errors import VegaError


def _resolve_limits(threads: int | None, memory_limit: str | None) -> tuple[int, str]:
    if threads is None or memory_limit is None:
        try:
            cfg = config.load()
        except VegaError as exc:
            if exc.code != "ConfigMissing":
                raise
            cfg = None
        if threads is None:
            threads = cfg.duckdb_threads if cfg is not None else 12
        if memory_limit is None:
            memory_limit = cfg.duckdb_memory_limit if cfg is not None else "24GB"
    return threads, memory_limit


def open_catalog(
    path: str | Path = ":memory:",
    *,
    read_only: bool = False,
    threads: int | None = None,
    memory_limit: str | None = None,
) -> duckdb.DuckDBPyConnection:
    """Open a DuckDB connection with UTC timezone and configured resource limits."""
    threads, memory_limit = _resolve_limits(threads, memory_limit)
    target = str(path)
    if target != ":memory:" and not read_only:
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(database=target, read_only=read_only)
    con.execute("SET TimeZone='UTC'")
    con.execute(f"SET threads={int(threads)}")
    escaped_mem = memory_limit.replace("'", "''")
    con.execute(f"SET memory_limit='{escaped_mem}'")
    return con


def _sql_utc_literal(moment: datetime) -> str:
    """Render a UTC timestamp as a SQL TIMESTAMPTZ literal."""
    value = moment.to_pydatetime() if hasattr(moment, "to_pydatetime") else moment
    return value.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M:%S+00")


def _create_research_view(
    con: duckdb.DuckDBPyConnection,
    view_name: str,
    folder: Path,
    research_end: datetime,
) -> None:
    parquets = sorted(folder.glob("*.parquet"))
    if not parquets:
        con.execute(f"DROP VIEW IF EXISTS {view_name}")
        return
    glob_path = str(folder / "*.parquet").replace("'", "''")
    cutoff = _sql_utc_literal(research_end)
    con.execute(
        f"""
        CREATE OR REPLACE VIEW {view_name} AS
        SELECT
            * EXCLUDE (filename),
            regexp_extract(filename, '([^/]+)\\.parquet$', 1) AS instrument
        FROM read_parquet('{glob_path}', filename=true)
        WHERE time < TIMESTAMPTZ '{cutoff}'
        """
    )


def refresh_views(
    con: duckdb.DuckDBPyConnection,
    layout: config.VegaPaths,
    research_end: datetime,
    features_dir: Path | None = None,
) -> None:
    """Create or refresh research-scoped DuckDB views over 5m/1h bars and features.

    The research boundary is supplied by the caller: store owns the constant and
    catalog must not import store (that would invert the dependency direction).
    """
    _create_research_view(con, "ohlcv_5m", layout.data_5m, research_end)
    _create_research_view(con, "ohlcv_1h", layout.data_1h, research_end)
    if features_dir is None:
        con.execute("DROP VIEW IF EXISTS features_5m")
        con.execute("DROP VIEW IF EXISTS features_1h")
        return
    generation = Path(features_dir)
    _create_research_view(con, "features_5m", generation / "5m", research_end)
    _create_research_view(con, "features_1h", generation / "1h", research_end)
