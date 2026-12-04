"""DuckDB catalog management enforcing UTC timezone and research-only views."""

from __future__ import annotations

from pathlib import Path

import duckdb

from vega import config


def open_catalog(
    path: str | Path = ":memory:",
    *,
    read_only: bool = False,
    threads: int = 12,
    memory_limit: str = "24GB",
) -> duckdb.DuckDBPyConnection:
    """Open a DuckDB connection with UTC timezone and configured resource limits."""
    target = str(path)
    if target != ":memory:" and not read_only:
        Path(target).parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(database=target, read_only=read_only)
    con.execute("SET TimeZone='UTC'")
    con.execute(f"SET threads={int(threads)}")
    escaped_mem = memory_limit.replace("'", "''")
    con.execute(f"SET memory_limit='{escaped_mem}'")
    return con


def _create_research_view(con: duckdb.DuckDBPyConnection, view_name: str, folder: Path) -> None:
    parquets = sorted(folder.glob("*.parquet"))
    if not parquets:
        con.execute(f"DROP VIEW IF EXISTS {view_name}")
        return
    glob_path = str(folder / "*.parquet").replace("'", "''")
    con.execute(
        f"""
        CREATE OR REPLACE VIEW {view_name} AS
        SELECT
            * EXCLUDE (filename),
            regexp_extract(filename, '([^/]+)\\.parquet$', 1) AS instrument
        FROM read_parquet('{glob_path}', filename=true)
        WHERE time < TIMESTAMPTZ '2026-01-01 00:00:00+00'
        """
    )


def refresh_views(con: duckdb.DuckDBPyConnection, layout: config.VegaPaths | None = None) -> None:
    """Create or refresh research-scoped DuckDB views over 5m/1h bars and features."""
    p = layout or config.paths()
    _create_research_view(con, "ohlcv_5m", p.data_5m)
    _create_research_view(con, "ohlcv_1h", p.data_1h)
    _create_research_view(con, "features_5m", p.features_5m)
    _create_research_view(con, "features_1h", p.features_1h)
