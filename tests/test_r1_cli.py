from __future__ import annotations

import functools
import http.server
import os
import subprocess
import sys
import threading
import tomllib
import zipfile
from pathlib import Path

import pandas as pd
import pytest

from vega import config, data

STRATEGY_YAML = """
name: r1_cli_smoke_01
timeframe_minutes: 5
hypothesis:
  long:
    structure: "EMA12 above SMA24 indicates upward momentum"
    break_condition: "EMA12 drops below SMA24"
  short: null
entry:
  long:
    all:
      - {feature: ema_12, op: gt, ref: sma_24}
  short: null
exit:
  long:
    any:
      - {feature: ema_12, op: lt, ref: sma_24}
  short: null
"""


def _make_21_full_window_zip(zip_path: Path) -> None:
    # Minimal M1 bars per instrument covering RESEARCH_START..RESEARCH_END plus a rising/falling tail
    stamps = [
        "2020-01-01T00:00:00Z",
        "2020-01-01T00:01:00Z",
        *list(pd.date_range("2024-01-08T00:00:00Z", periods=200, freq="1min", tz="UTC").strftime("%Y-%m-%dT%H:%M:%SZ")),
        "2025-12-31T23:55:00Z",
        "2025-12-31T23:56:00Z",
    ]
    n = len(stamps)
    prices: list[float] = []
    px = 1.1000
    for i in range(n):
        if i < 100:
            px -= 0.0001
        elif i < 160:
            px += 0.0003
        else:
            px -= 0.0004
        prices.append(round(px, 6))

    with zipfile.ZipFile(zip_path, "w") as zf:
        for inst in data.TARGET_UNIVERSE:
            df = pd.DataFrame({
                "instrument": inst,
                "is_complete": True,
                "time": stamps,
                "volume": 10,
                "mid_o": prices,
                "mid_h": [p + 0.0002 for p in prices],
                "mid_l": [p - 0.0002 for p in prices],
                "mid_c": prices,
                "bid_o": [p - 0.0001 for p in prices],
                "bid_h": [p + 0.0001 for p in prices],
                "bid_l": [p - 0.0003 for p in prices],
                "bid_c": [p - 0.0001 for p in prices],
                "ask_o": [p + 0.0001 for p in prices],
                "ask_h": [p + 0.0003 for p in prices],
                "ask_l": [p - 0.0001 for p in prices],
                "ask_c": [p + 0.0001 for p in prices],
            })
            zf.writestr(f"{inst}.csv", df.to_csv(index=False))


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:
        return


def _serve_dir(directory: Path) -> tuple[http.server.ThreadingHTTPServer, threading.Thread]:
    handler = functools.partial(_QuietHandler, directory=str(directory))
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, thread


def test_pyproject_scripts_and_python_m_vega_entrypoint(tmp_path: Path) -> None:
    pyproject = tomllib.loads((config.repo_root() / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["project"]["scripts"]["vega"] == "vega.cli:main"

    env = dict(os.environ)
    env["VEGA_HOME"] = str(tmp_path)
    env["PYTHONPATH"] = str(config.repo_root() / "src")

    res_help = subprocess.run(
        [sys.executable, "-m", "vega", "--help"],
        cwd=str(config.repo_root()),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_help.returncode == 0
    for cmd in ("init", "doctor", "data", "features", "run"):
        assert cmd in res_help.stdout
    for forbidden in ("patch", "loop", "holdout"):
        assert forbidden not in res_help.stdout

    res_bad = subprocess.run(
        [sys.executable, "-m", "vega", "patch"],
        cwd=str(config.repo_root()),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert res_bad.returncode != 0


def test_cli_init_and_doctor_redacts_secrets_and_flags_issues(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from vega import cli

    assert cli.main(["init"]) == 0
    layout = config.paths()
    for d in (
        layout.data_1m,
        layout.data_5m,
        layout.data_1h,
        layout.features_generations,
        layout.custom_features_dir,
        layout.custom_alpha_dir,
        layout.runs,
        layout.lessons,
        layout.exports,
        layout.patches,
        layout.holdout,
    ):
        assert d.is_dir()
    assert (layout.root / "config.yml").is_file()
    assert layout.catalog.is_file()

    # Existing config.yml must not be overwritten by a second init
    secret_par = "https://objectstorage.example.com/p/SUPER_SECRET_PAR_999/n/ns/b/b/o/m.zip"
    backup_par = "https://objectstorage.example.com/p/BACKUP_SECRET_888/n/ns/b/b/o/bak"
    cfg_text = (
        "oci:\n"
        f'  data_par_url: "{secret_par}"\n'
        f'  backup_par_url: "{backup_par}"\n'
        "paths:\n"
        '  home: "~/.vega"\n'
        "duckdb:\n"
        "  threads: 4\n"
        '  memory_limit: "4GB"\n'
    )
    (layout.root / "config.yml").write_text(cfg_text, encoding="utf-8")
    assert cli.main(["init"]) == 0
    assert (layout.root / "config.yml").read_text(encoding="utf-8") == cfg_text

    # Add an incomplete run dir and stale lock to verify doctor catches them
    incomplete_run = layout.runs / "dir_a" / "t1" / "r0001"
    incomplete_run.mkdir(parents=True)
    layout.features_lock.parent.mkdir(parents=True, exist_ok=True)
    layout.features_lock.write_text("999", encoding="utf-8")

    capsys.readouterr()
    rc = cli.main(["doctor"])
    captured = capsys.readouterr()
    combined = captured.out + captured.err
    assert rc != 0
    assert "SUPER_SECRET_PAR_999" not in combined
    assert "BACKUP_SECRET_888" not in combined
    assert "incomplete" in combined.lower() or "r0001" in combined
    assert "lock" in combined.lower()
    assert "data_par_url" in combined


def test_cli_data_pull_ingest_audit_features_build_and_run_save(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from vega import cli

    assert cli.main(["init"]) == 0

    srv_dir = tmp_path / "remote"
    srv_dir.mkdir()
    remote_zip = srv_dir / "moneta_prices_m1.zip"
    _make_21_full_window_zip(remote_zip)

    server, thread = _serve_dir(srv_dir)
    try:
        port = server.server_address[1]
        secret_url = f"http://127.0.0.1:{port}/p/LOCAL_PAR_SECRET_777/moneta_prices_m1.zip"
        # Serve the zip under /p/LOCAL_PAR_SECRET_777/moneta_prices_m1.zip
        par_dir = srv_dir / "p" / "LOCAL_PAR_SECRET_777"
        par_dir.mkdir(parents=True)
        remote_zip.replace(par_dir / "moneta_prices_m1.zip")

        (config.home() / "config.yml").write_text(
            "oci:\n"
            f'  data_par_url: "{secret_url}"\n'
            "paths:\n"
            '  home: "~/.vega"\n'
            "duckdb:\n"
            "  threads: 4\n"
            '  memory_limit: "4GB"\n',
            encoding="utf-8",
        )

        capsys.readouterr()
        assert cli.main(["data", "pull"]) == 0
        out_pull = capsys.readouterr()
        assert "LOCAL_PAR_SECRET_777" not in (out_pull.out + out_pull.err)
        pulled_zip = config.paths().data / "raw" / "moneta_prices_m1.zip"
        assert pulled_zip.is_file()

        assert cli.main(["data", "ingest", str(pulled_zip)]) == 0
        assert cli.main(["data", "audit"]) == 0
        assert cli.main(["data", "audit", "--instrument", "EUR_USD"]) == 0
        assert cli.main(["features", "build"]) == 0

        capsys.readouterr()
        assert cli.main(["doctor"]) == 0
        out_doc = capsys.readouterr()
        assert "LOCAL_PAR_SECRET_777" not in (out_doc.out + out_doc.err)

        strat_file = tmp_path / "strat.yaml"
        strat_file.write_text(STRATEGY_YAML, encoding="utf-8")

        # Without --save: runs cleanly and does not write runs/
        assert cli.main(["run", str(strat_file)]) == 0
        assert list(config.paths().runs.iterdir()) == []

        # With --save: persists run and prints run_id
        capsys.readouterr()
        assert cli.main(["run", str(strat_file), "--save", "trend_breakout/t1"]) == 0
        out_run = capsys.readouterr().out
        assert "r0001" in out_run
        assert (config.paths().runs / "trend_breakout" / "t1" / "r0001" / "metrics.json").is_file()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=2)


def test_cli_error_exit_codes_for_bad_args_and_domain_errors(tmp_path: Path) -> None:
    from vega import cli

    assert cli.main(["init"]) == 0

    # Missing strategy file
    assert cli.main(["run", str(tmp_path / "does_not_exist.yaml")]) != 0

    # Invalid --save formats
    strat_file = tmp_path / "strat.yaml"
    strat_file.write_text(STRATEGY_YAML, encoding="utf-8")
    assert cli.main(["run", str(strat_file), "--save", "no_slash"]) != 0
    assert cli.main(["run", str(strat_file), "--save", "../escape/t1"]) != 0

    # Invalid strategy YAML
    bad_strat = tmp_path / "bad.yaml"
    bad_strat.write_text("name: BAD NAME\ntimeframe_minutes: 5\n", encoding="utf-8")
    assert cli.main(["run", str(bad_strat)]) != 0

    # Pull without configured data_par_url
    assert cli.main(["data", "pull"]) != 0

    # Audit missing instrument
    assert cli.main(["data", "audit", "--instrument", "MISSING_INST"]) != 0


def test_cli_reports_failed_instruments_as_warnings(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """Per-instrument failures must surface as CLI warnings, not vanish (S4)."""
    from vega import cli, evaluate, features, runner, schema

    strat_file = tmp_path / "strat.yaml"
    strat_file.write_text(STRATEGY_YAML, encoding="utf-8")

    parsed = schema.parse(STRATEGY_YAML, features.list_features())
    fake_result = runner.RunResult(
        strategy=parsed,
        results={
            "EUR_USD": evaluate.InstrumentResult(
                instrument="EUR_USD", status="ok", trades=None, n_bars=10
            ),
            "BTC_USD": evaluate.InstrumentResult(
                instrument="BTC_USD", status="failed", trades=None, n_bars=0,
                error="ValueError: boom",
            ),
        },
        report={
            "pool": {
                "n_universe": 2,
                "n_ok": 1,
                "n_failed": 1,
                "profitable_count": 0,
                "geomean_of_geomeans": None,
                "median_of_medians": None,
            },
            "goals_all_met": False,
        },
        meta={"split": "research"},
    )
    monkeypatch.setattr(cli.runner, "run", lambda *a, **k: fake_result)

    assert cli.main(["run", str(strat_file)]) == 0
    out = capsys.readouterr().out
    assert "[WARN]" in out
    assert "BTC_USD" in out
    assert "boom" in out
