"""R2.2 — the doctor must report the feature files it could not check.

A parquet that cannot be read used to be skipped silently, so the
``constant_leaves`` check quietly covered fewer files than it claimed.
"""

from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from vega import cli, config


def _publish_generation(layout: config.VegaPaths, broken: bool = True) -> Path:
    """Publish a generation with one readable and (optionally) one broken file."""
    gen_dir = layout.features_generations / "g0001"
    (gen_dir / "5m").mkdir(parents=True, exist_ok=True)

    n = 300
    rng = np.random.default_rng(3)
    mid = 1.1 * np.exp(np.cumsum(rng.normal(0.0, 3e-4, n)))
    df = pd.DataFrame({
        "time": pd.date_range("2024-01-02T00:00:00Z", periods=n, freq="5min", tz="UTC"),
        "mid_o": mid,
        "mid_h": mid * 1.0005,
        "mid_l": mid * 0.9995,
        "mid_c": mid,
    })
    df.to_parquet(gen_dir / "5m" / "EUR_USD.parquet", index=False)

    if broken:
        # Not a parquet at all: the scan must notice, not skip it.
        (gen_dir / "5m" / "BROKEN.parquet").write_bytes(b"not a parquet file")

    layout.features_current.parent.mkdir(parents=True, exist_ok=True)
    layout.features_current.write_text(
        json.dumps({"state": "ready", "generation_id": "g0001"}), encoding="utf-8"
    )
    return gen_dir


def test_constant_leaves_check_reports_files_it_could_not_read(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """R2.2: an unreadable parquet must show up in the check result."""
    layout = config.paths()
    _publish_generation(layout, broken=True)

    ok, detail = cli._check_constant_leaves(layout)
    captured = capsys.readouterr()

    assert ok is True
    assert "1 file(s) could not be checked" in detail, detail
    assert "BROKEN.parquet" in captured.out, captured.out


def test_constant_leaves_check_is_quiet_when_every_file_is_readable(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """R2.2: a healthy generation must not report unreadable files."""
    layout = config.paths()
    _publish_generation(layout, broken=False)

    ok, detail = cli._check_constant_leaves(layout)
    captured = capsys.readouterr()

    assert ok is True
    assert "could not be checked" not in detail, detail
    assert "could not read" not in captured.out, captured.out
