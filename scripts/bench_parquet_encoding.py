#!/usr/bin/env python
"""Compare the default Parquet encoding with the one Vega ships (R2.5 / B3.1).

The feature tables are written with ``zstd`` + ``BYTE_STREAM_SPLIT`` and the
dictionary disabled (see ``features._build_instrument``).  This script measures
what that buys on **synthetic** data of the shape of a feature table:

* the file size of both encodings,
* the wall-clock write time of both encodings,
* that the two files hold **bit-identical** values (the encoding must not
  change a single number).

The numbers printed here are produced on this machine with synthetic data.
They are **not** the real-machine figures: the real generation was rebuilt
after the encoding change and the two runs were not timed under the same
conditions, so the write time is still an open question - run this script on
the real machine to answer it.

Usage::

    .venv/bin/python scripts/bench_parquet_encoding.py [--rows 200000] [--cols 48]
"""

from __future__ import annotations

import argparse
import shutil
import tempfile
import time
from pathlib import Path

import numpy as np
import pandas as pd

#: The encoding Vega ships (B3.1).
SHIPPED = {
    "compression": "zstd",
    "use_byte_stream_split": True,
    "use_dictionary": False,
}

#: pyarrow's defaults, i.e. what the tables looked like before B3.1.
DEFAULT: dict[str, object] = {}


def _synthetic_table(rows: int, cols: int, seed: int = 20261211) -> pd.DataFrame:
    """A feature-table-shaped frame: time, volume, quotes and float features."""
    rng = np.random.default_rng(seed)
    mid = 1.1 * np.exp(np.cumsum(rng.normal(0.0, 3e-4, rows)))
    frame = pd.DataFrame({
        "time": pd.date_range("2020-01-01T00:00:00Z", periods=rows, freq="5min", tz="UTC"),
        "volume": rng.integers(0, 500, rows).astype(np.int64),
        "n_bars": np.full(rows, 12, dtype=np.int64),
    })
    for name, base in (("mid_o", mid), ("mid_h", mid * 1.0005), ("mid_l", mid * 0.9995), ("mid_c", mid)):
        frame[name] = base
    for name in ("bid_o", "bid_h", "bid_l", "bid_c", "ask_o", "ask_h", "ask_l", "ask_c"):
        frame[name] = mid * (1.0 if name.startswith("bid") else 1.0002)
    # Feature columns: float64 with NaN warm-up, like the real tables.
    for i in range(cols):
        values = rng.normal(0.0, 1.0, rows)
        values[: i + 1] = np.nan
        frame[f"feature_{i:03d}"] = values
    return frame


def _write(df: pd.DataFrame, path: Path, options: dict[str, object]) -> float:
    started = time.perf_counter()
    df.to_parquet(path, index=False, engine="pyarrow", **options)
    return time.perf_counter() - started


def _read(path: Path) -> pd.DataFrame:
    return pd.read_parquet(path)


def _identical(a: pd.DataFrame, b: pd.DataFrame) -> bool:
    if list(a.columns) != list(b.columns) or len(a) != len(b):
        return False
    for column in a.columns:
        left = a[column].to_numpy()
        right = b[column].to_numpy()
        if left.dtype.kind == "f":
            # Bit-identical floats: NaN positions and every mantissa bit.
            same = np.array_equal(left, right, equal_nan=True)
            if not same:
                return False
            # np.array_equal compares values, not the raw bits: check the bytes.
            if left.tobytes() != right.tobytes():
                return False
        elif not np.array_equal(left, right):
            return False
    return True


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rows", type=int, default=200_000, help="rows of the synthetic table")
    parser.add_argument("--cols", type=int, default=48, help="number of synthetic feature columns")
    parser.add_argument("--repeat", type=int, default=3, help="write runs per encoding")
    args = parser.parse_args()

    frame = _synthetic_table(args.rows, args.cols)
    workdir = Path(tempfile.mkdtemp(prefix="vega_bench_enc_"))
    try:
        results: dict[str, dict[str, object]] = {}
        for label, options in (("default", DEFAULT), ("shipped", SHIPPED)):
            target = workdir / f"{label}.parquet"
            times = [_write(frame, target, options) for _ in range(max(1, args.repeat))]
            results[label] = {
                "bytes": target.stat().st_size,
                "seconds": min(times),
                "path": target,
            }

        default_frame = _read(results["default"]["path"])
        shipped_frame = _read(results["shipped"]["path"])
        identical = _identical(default_frame, shipped_frame)

        default_bytes = int(results["default"]["bytes"])
        shipped_bytes = int(results["shipped"]["bytes"])
        default_seconds = float(results["default"]["seconds"])
        shipped_seconds = float(results["shipped"]["seconds"])

        rows = [
            ("encoding", "size (MiB)", "write (s)"),
            ("-" * 12, "-" * 11, "-" * 9),
            (
                "default",
                f"{default_bytes / 1024 ** 2:.1f}",
                f"{default_seconds:.2f}",
            ),
            (
                "shipped",
                f"{shipped_bytes / 1024 ** 2:.1f}",
                f"{shipped_seconds:.2f}",
            ),
        ]
        for label, size, seconds in rows:
            print(f"{label:<12} {size:>11} {seconds:>9}")

        size_delta = (shipped_bytes - default_bytes) / default_bytes * 100.0
        time_delta = (shipped_seconds - default_seconds) / default_seconds * 100.0
        print()
        print(f"size   : {size_delta:+.1f}% ({default_bytes} -> {shipped_bytes} bytes)")
        print(f"write  : {time_delta:+.1f}% ({default_seconds:.3f}s -> {shipped_seconds:.3f}s)")
        print(f"values : {'bit-identical' if identical else 'DIFFERENT'}")
        print()
        print(
            "These numbers come from synthetic data on this machine. The real-machine "
            "write time is still unmeasured under equal conditions: run this script "
            "on the real box next to a full `vega features build` before quoting a "
            "speed-up."
        )
        return 0 if identical else 1
    finally:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
