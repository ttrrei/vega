"""Immutable run persistence and completed-run queries."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Sequence

import pandas as pd

from vega import config, engine, evaluate
from vega.errors import UnknownRun, WrongSplit
from vega.runner import RunResult

RUN_ID_RE = re.compile(r"^r(\d{4,})\Z")


def _reserve_run_dir(track_dir: Path) -> tuple[str, Path]:
    track_dir.mkdir(parents=True, exist_ok=True)
    existing_nums = [0]
    for child in track_dir.iterdir():
        if child.is_dir():
            m = RUN_ID_RE.match(child.name)
            if m:
                existing_nums.append(int(m.group(1)))
    next_num = max(existing_nums) + 1
    while True:
        run_id = f"r{next_num:04d}"
        run_dir = track_dir / run_id
        try:
            os.mkdir(run_dir)
            return run_id, run_dir
        except FileExistsError:
            next_num += 1


def write_run(
    direction: str,
    track: str,
    strategy_text: str,
    result: RunResult,
    *,
    parent_run: Any = None,
    patch_id: str | None = None,
) -> str:
    """Persist a completed research run atomically; metrics.json is the commit marker."""
    if result.meta.get("split") != "research":
        raise WrongSplit(f"Only research runs can be saved to runs/, got '{result.meta.get('split')}'")

    track_dir = config.paths().runs / direction / track
    run_id, run_dir = _reserve_run_dir(track_dir)

    (run_dir / "strategy.yaml").write_text(strategy_text, encoding="utf-8")

    trade_frames = [
        res.trades
        for res in result.results.values()
        if res.status == "ok" and res.trades is not None and len(res.trades) > 0
    ]
    if trade_frames:
        all_trades = pd.concat(trade_frames, ignore_index=True)
    else:
        # Fixed dtypes: a bare column list would make every column null-typed,
        # so a zero-trade run would not share the schema of a non-zero-trade run.
        all_trades = engine._empty_trades()
    all_trades.to_parquet(run_dir / "trades.parquet", index=False)

    meta = dict(result.meta)
    meta["run_id"] = run_id
    meta["parent_run"] = parent_run
    meta["patch_id"] = patch_id

    payload = {"meta": meta, "report": result.report}
    metrics_tmp = run_dir / f"metrics.json.tmp.{os.getpid()}"
    metrics_tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    os.replace(metrics_tmp, run_dir / "metrics.json")
    return run_id


def _load_completed_run(run_dir: Path) -> dict[str, Any] | None:
    metrics_file = run_dir / "metrics.json"
    if not metrics_file.is_file():
        return None
    try:
        data = json.loads(metrics_file.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return None
        if not isinstance(data.get("meta"), dict) or not isinstance(data.get("report"), dict):
            return None
        return {
            "run_id": run_dir.name,
            "path": run_dir,
            "meta": data["meta"],
            "report": data["report"],
            "frozen": (run_dir / "FROZEN").is_file(),
            "retired": (run_dir / "RETIRED").is_file(),
        }
    except (ValueError, KeyError, TypeError, OSError, RecursionError):
        return None


def read_run(direction: str, track: str, run_id: str) -> dict[str, Any]:
    """Read a completed run by (direction, track, run_id)."""
    run_dir = config.paths().runs / direction / track / run_id
    loaded = _load_completed_run(run_dir) if run_dir.is_dir() else None
    if loaded is None:
        raise UnknownRun(f"Run not found or incomplete: {direction}/{track}/{run_id}")
    return loaded


def list_runs(
    direction: str,
    track: str,
    *,
    include_retired: bool = False,
    include_frozen: bool = False,
) -> list[dict[str, Any]]:
    """List completed runs in a track."""
    track_dir = config.paths().runs / direction / track
    if not track_dir.is_dir():
        return []
    out: list[dict[str, Any]] = []
    for child in sorted(track_dir.iterdir()):
        if not child.is_dir() or not RUN_ID_RE.match(child.name):
            continue
        loaded = _load_completed_run(child)
        if loaded is None:
            continue
        if not include_frozen and loaded["frozen"]:
            continue
        if not include_retired and loaded["retired"]:
            continue
        out.append(loaded)
    return out


def current_reference_key() -> tuple[Any, ...]:
    """The comparability key of the current environment (A6).

    The data id of the published data, the current engine and report versions
    and the digest of the current constants.  This is the I/O-side counterpart
    of ``evaluate.comparability_key``: only this layer may read the published
    ingest summary, so it is also the layer that installs the provider.
    """
    from vega import store

    return (
        store.current_data_id(),
        engine.ENGINE_VERSION,
        evaluate.REPORT_VERSION,
        evaluate.constants_digest(evaluate.current_constants()),
    )


# The pure core cannot read the published data itself, so the I/O layer
# installs the provider of the current-environment reference key.
evaluate.set_reference_key_provider(current_reference_key)


def ranking_inputs(
    direction: str,
    track: str,
    *,
    include_retired: bool = False,
    include_frozen: bool = False,
) -> list[dict[str, Any]]:
    """Map persisted runs to the input shape of `evaluate.rank_runs`.

    Each entry carries `ref` (direction, track, run_id), the report's `pool` and
    `risk`, the run `meta` (which the comparability key is computed from) and the
    `frozen`/`retired` flags.  The reference key itself comes from
    `evaluate.current_comparability_key()`.
    """
    out: list[dict[str, Any]] = []
    for run in list_runs(
        direction,
        track,
        include_retired=include_retired,
        include_frozen=include_frozen,
    ):
        report = run.get("report") or {}
        out.append(
            {
                "ref": (direction, track, run["run_id"]),
                "meta": run.get("meta") or {},
                "pool": report.get("pool") or {},
                "risk": report.get("risk") or {},
                "frozen": bool(run.get("frozen")),
                "retired": bool(run.get("retired")),
            }
        )
    return out


def rank_track(
    direction: str,
    track: str,
    *,
    key: Sequence[Any] | None = None,
    include_retired: bool = False,
    include_frozen: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Rank the runs of a track against the current environment (A6).

    Runs whose comparability key differs from the reference key are excluded
    with the reason ``incomparable``; runs with more than 20% zero-trade
    instruments carry the display-only ``thin`` flag.
    """
    if key is None:
        key = evaluate.current_comparability_key()
    return evaluate.rank_runs(
        ranking_inputs(
            direction,
            track,
            include_retired=include_retired,
            include_frozen=include_frozen,
        ),
        key=key,
    )


def count_runs(direction: str | None = None, track: str | None = None) -> int:
    """Count completed runs (including frozen/retired; excluding incomplete dirs)."""
    runs_root = config.paths().runs
    if not runs_root.is_dir():
        return 0

    if direction is not None and track is not None:
        return len(list_runs(direction, track, include_retired=True, include_frozen=True))

    if direction is not None:
        dir_path = runs_root / direction
        if not dir_path.is_dir():
            return 0
        return sum(
            count_runs(direction, t.name)
            for t in sorted(dir_path.iterdir())
            if t.is_dir()
        )

    return sum(
        count_runs(d.name, track)
        for d in sorted(runs_root.iterdir())
        if d.is_dir()
    )
