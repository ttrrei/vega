"""R2.5 — the encoding benchmark script runs and proves bit-identical values."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_parquet_encoding.py"


def test_bench_script_reports_bit_identical_values() -> None:
    """The script must run and show that the encoding changes no number."""
    proc = subprocess.run(
        [
            sys.executable,
            str(SCRIPT),
            "--rows",
            "2000",
            "--cols",
            "4",
            "--repeat",
            "1",
        ],
        capture_output=True,
        text=True,
        timeout=300,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "bit-identical" in proc.stdout
    assert "default" in proc.stdout and "shipped" in proc.stdout
    # The script must not claim a speed-up on the real machine.
    assert "still unmeasured under equal conditions" in proc.stdout
