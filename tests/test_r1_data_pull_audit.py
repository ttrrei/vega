"""R1-1 TDD tests for data.pull, data.audit, and 21-instrument ingest."""

from __future__ import annotations

import functools
import http.server
import threading
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from vega import config, data, store
from vega.errors import PARExpired, VegaError


def _make_m1_df(inst: str, timestamps: list[str], base: float = 1.1000) -> pd.DataFrame:
    n = len(timestamps)
    px = np.array([base + 0.0001 * i for i in range(n)], dtype=np.float64)
    return pd.DataFrame({
        "instrument": inst,
        "is_complete": True,
        "time": timestamps,
        "volume": [10 if i % 2 == 0 else 0 for i in range(n)],
        "mid_o": px,
        "mid_h": px + 0.0002,
        "mid_l": px - 0.0002,
        "mid_c": px + 0.0001,
        "bid_o": px - 0.0001,
        "bid_h": px + 0.0001,
        "bid_l": px - 0.0003,
        "bid_c": px,
        "ask_o": px + 0.0001,
        "ask_h": px + 0.0003,
        "ask_l": px - 0.0001,
        "ask_c": px + 0.0002,
    })


def _make_21_zip(zip_path: Path, *, include_holdout: bool = True) -> None:
    start_ts = list(pd.date_range("2020-01-01T22:00:00Z", periods=10, freq="1min", tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ"))
    end_ts = list(pd.date_range("2025-12-31T23:50:00Z", periods=10, freq="1min", tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ"))
    timestamps = start_ts + end_ts
    if include_holdout:
        timestamps += ["2026-01-01T00:00:00Z", "2026-01-01T00:01:00Z"]

    with zipfile.ZipFile(zip_path, "w") as zf:
        for idx, inst in enumerate(data.TARGET_UNIVERSE):
            df = _make_m1_df(inst, timestamps, base=1.0 + 0.1 * idx)
            zf.writestr(f"{inst}.csv", df.to_csv(index=False))


class _CountingHandler(http.server.SimpleHTTPRequestHandler):
    get_count = 0
    head_count = 0
    force_status: int | None = None

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        return

    def do_HEAD(self) -> None:  # noqa: N802
        type(self).head_count += 1
        if type(self).force_status is not None:
            self.send_response(type(self).force_status)
            self.end_headers()
            return
        super().do_HEAD()

    def do_GET(self) -> None:  # noqa: N802
        type(self).get_count += 1
        if type(self).force_status is not None:
            self.send_response(type(self).force_status)
            self.end_headers()
            return
        super().do_GET()


def _serve_dir(directory: Path):
    _CountingHandler.get_count = 0
    _CountingHandler.head_count = 0
    _CountingHandler.force_status = None
    handler = functools.partial(_CountingHandler, directory=str(directory))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def test_pull_downloads_verifies_and_skips_idempotently(tmp_path: Path) -> None:
    srv_dir = tmp_path / "remote"
    srv_dir.mkdir()
    src_zip = srv_dir / "moneta_prices_m1.zip"
    with zipfile.ZipFile(src_zip, "w") as zf:
        zf.writestr("EUR_USD.csv", _make_m1_df("EUR_USD", ["2024-01-02T00:00:00Z"]).to_csv(index=False))

    dest_dir = tmp_path / "dest"
    server, thread = _serve_dir(srv_dir)
    try:
        port = server.server_address[1]
        par_url = f"http://127.0.0.1:{port}/p/SECRET_PAR_TOKEN/moneta_prices_m1.zip"
        # Serve the zip at the exact path under srv_dir
        (srv_dir / "p" / "SECRET_PAR_TOKEN").mkdir(parents=True)
        src_zip.replace(srv_dir / "p" / "SECRET_PAR_TOKEN" / "moneta_prices_m1.zip")

        cfg = config.Config(home_dir=config.home(), oci_data_par_url=par_url)
        out_path = data.pull(cfg, dest_dir)
        assert out_path == dest_dir / "moneta_prices_m1.zip"
        assert out_path.is_file()
        assert _CountingHandler.get_count == 1

        # Second call with matching size and readable zip skips GET
        out_path_2 = data.pull(cfg, dest_dir)
        assert out_path_2 == out_path
        assert _CountingHandler.get_count == 1

        # Corrupt zip on server fails integrity check and leaves no dest file
        corrupt_path = srv_dir / "p" / "SECRET_PAR_TOKEN" / "bad.zip"
        corrupt_path.write_bytes(b"not a valid zip file")
        cfg_bad = config.Config(
            home_dir=config.home(),
            oci_data_par_url=f"http://127.0.0.1:{port}/p/SECRET_BAD_TOKEN/bad.zip",
        )
        # Put bad.zip under matching path
        (srv_dir / "p" / "SECRET_BAD_TOKEN").mkdir(parents=True)
        corrupt_path.replace(srv_dir / "p" / "SECRET_BAD_TOKEN" / "bad.zip")
        with pytest.raises(VegaError) as exc_bad:
            data.pull(cfg_bad, dest_dir)
        assert "SECRET_BAD_TOKEN" not in str(exc_bad.value)
        assert not (dest_dir / "bad.zip").exists()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_pull_missing_url_and_expired_403_404_redact_secret(tmp_path: Path) -> None:
    cfg_none = config.Config(home_dir=config.home(), oci_data_par_url=None)
    with pytest.raises(VegaError) as exc_none:
        data.pull(cfg_none, tmp_path)
    assert exc_none.value.code == "ConfigMissing"

    srv_dir = tmp_path / "remote"
    srv_dir.mkdir()
    server, thread = _serve_dir(srv_dir)
    try:
        port = server.server_address[1]
        secret_url = f"http://127.0.0.1:{port}/p/TOP_SECRET_999/moneta_prices_m1.zip"
        cfg = config.Config(home_dir=config.home(), oci_data_par_url=secret_url)

        for status in (403, 404):
            _CountingHandler.force_status = status
            with pytest.raises(PARExpired) as exc_exp:
                data.pull(cfg, tmp_path / "dl")
            assert exc_exp.value.code == "PARExpired"
            assert "TOP_SECRET_999" not in str(exc_exp.value)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_ingest_21_instruments_and_audit_passes_and_catches_hard_failures(tmp_path: Path) -> None:
    zpath = tmp_path / "all21.zip"
    _make_21_zip(zpath)

    reports = data.ingest(zpath)
    assert len(reports) == 21
    assert set(store.list_instruments()) == set(data.TARGET_UNIVERSE)

    pool_audit = data.audit()
    assert pool_audit.ok is True
    assert pool_audit.reasons == []
    assert len(pool_audit.instruments or {}) == 21

    eur_audit = data.audit("EUR_USD")
    assert eur_audit.ok is True
    assert eur_audit.rows == {"1m": 22, "5m": 5, "1h": 3}
    assert eur_audit.gaps["count"] >= 1
    assert eur_audit.spread_quantiles["p50"] > 0.0
    assert eur_audit.zero_volume_share == pytest.approx(0.5)
    assert eur_audit.dropped == {"incomplete": 0, "bad_price": 0, "crossed": 0, "bad_ohlc": 0, "duplicate": 0}

    # 1) Missing layer -> ok=False
    p_1h = config.paths().data_1h / "EUR_USD.parquet"
    saved_1h = p_1h.read_bytes()
    p_1h.unlink()
    assert data.audit("EUR_USD").ok is False
    assert data.audit().ok is False
    p_1h.write_bytes(saved_1h)

    # 2) Crossed bid/ask in 5m -> ok=False
    p_5m = config.paths().data_5m / "EUR_USD.parquet"
    df_5m = pd.read_parquet(p_5m)
    bad_5m = df_5m.copy()
    bad_5m.loc[0, "ask_c"] = bad_5m.loc[0, "bid_c"] - 0.01
    bad_5m.to_parquet(p_5m, index=False)
    res_crossed = data.audit("EUR_USD")
    assert res_crossed.ok is False
    assert any("crossed" in r for r in res_crossed.reasons)

    # 3) Non-positive / NaN price -> ok=False
    bad_price_5m = df_5m.copy()
    bad_price_5m.loc[0, "mid_o"] = np.nan
    bad_price_5m.to_parquet(p_5m, index=False)
    res_bp = data.audit("EUR_USD")
    assert res_bp.ok is False
    assert any("bad_price" in r for r in res_bp.reasons)

    # 4) Duplicate timestamp -> ok=False
    dup_5m = pd.concat([df_5m.iloc[[0]], df_5m], ignore_index=True)
    dup_5m.to_parquet(p_5m, index=False)
    res_dup = data.audit("EUR_USD")
    assert res_dup.ok is False
    assert any("duplicate_time" in r for r in res_dup.reasons)

    # 5) Window uncovered (missing 2025 end) -> ok=False
    uncovered_5m = df_5m[df_5m["time"] < pd.Timestamp("2021-01-01T00:00:00Z")].copy()
    uncovered_5m.to_parquet(p_5m, index=False)
    res_win = data.audit("EUR_USD")
    assert res_win.ok is False
    assert any("window" in r for r in res_win.reasons)
