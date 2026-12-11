"""Minimal thin CLI shell for Vega R1 commands."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any, Sequence

import yaml

import pandas as pd

from vega import catalog, compiler, config, data, features, runner, runs, store
from vega.errors import VegaError

_SAVE_PART_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,47}\Z")

_DEFAULT_CONFIG_YAML = """oci:
  data_par_url: null

paths:
  home: "~/.vega"

duckdb:
  threads: 12
  memory_limit: "24GB"
"""


def _parse_save_target(raw: str) -> tuple[str, str]:
    parts = raw.split("/")
    if len(parts) != 2 or not all(_SAVE_PART_RE.match(p) for p in parts):
        raise ValueError(f"Invalid --save target '{raw}'; expected <direction>/<track>")
    return parts[0], parts[1]


def _cmd_init() -> int:
    layout = config.paths()
    for directory in (
        layout.root,
        layout.data,
        layout.data_1m,
        layout.data_5m,
        layout.data_1h,
        layout.data / "raw",
        layout.features_root,
        layout.features_generations,
        layout.custom_features_dir,
        layout.custom_alpha_dir,
        layout.runs,
        layout.lessons,
        layout.exports,
        layout.patches,
        layout.holdout,
    ):
        directory.mkdir(parents=True, exist_ok=True)

    cfg_path = layout.root / "config.yml"
    created_cfg = False
    if not cfg_path.exists():
        cfg_path.write_text(_DEFAULT_CONFIG_YAML, encoding="utf-8")
        created_cfg = True

    con = catalog.open_catalog(layout.catalog, read_only=False)
    con.close()

    print(f"initialized: {layout.root} (config_created={created_cfg}, catalog={layout.catalog})")
    return 0


def _find_incomplete_runs(runs_root: Path) -> list[str]:
    incomplete: list[str] = []
    if not runs_root.is_dir():
        return incomplete
    for dir_path in sorted(runs_root.iterdir()):
        if not dir_path.is_dir():
            continue
        for track_path in sorted(dir_path.iterdir()):
            if not track_path.is_dir():
                continue
            for run_dir in sorted(track_path.iterdir()):
                if run_dir.is_dir() and runs.RUN_ID_RE.match(run_dir.name):
                    if runs._load_completed_run(run_dir) is None:
                        incomplete.append(f"{dir_path.name}/{track_path.name}/{run_dir.name}")
    return incomplete


def _find_stale_locks(layout: config.VegaPaths) -> list[str]:
    locks: list[str] = []
    if layout.features_lock.exists():
        holder = features._lock_holder_is_gone(layout.features_lock)
        suffix = " (holder process is gone; the next build takes it over)" if holder else ""
        locks.append(f"{layout.features_lock}{suffix}")
    if layout.patches.is_dir():
        for lock_file in sorted(layout.patches.glob("*/*/.lock")):
            locks.append(str(lock_file))
    return locks


def _find_aborted_holdouts(holdout_root: Path) -> list[str]:
    aborted: list[str] = []
    if not holdout_root.is_dir():
        return aborted
    for child in sorted(holdout_root.iterdir()):
        if child.is_dir() and child.name.startswith("open_"):
            batch_id = child.name.removeprefix("open_")
            if not (holdout_root / f"sealed_{batch_id}.json").is_file():
                aborted.append(batch_id)
    return aborted


def _check_feature_layers(layout: config.VegaPaths) -> tuple[bool, str]:
    data_insts = {p.stem for p in layout.data_5m.glob("*.parquet")} if layout.data_5m.is_dir() else set()
    gen_dir = store.features_generation_dir(layout)
    if gen_dir is None or not gen_dir.is_dir():
        return (False, "no published feature generation")

    manifest_file = gen_dir / "_manifest.json"
    if not manifest_file.is_file():
        return (False, f"missing manifest in {gen_dir.name}")
    try:
        state = json.loads(manifest_file.read_text(encoding="utf-8")).get("state")
    except (json.JSONDecodeError, OSError):
        state = "invalid"
    if state != "ready":
        return (False, f"generation {gen_dir.name} state={state}")

    missing: list[str] = []
    for tf_label in ("5m", "1h"):
        layer_dir = gen_dir / tf_label
        have = {p.stem for p in layer_dir.glob("*.parquet")} if layer_dir.is_dir() else set()
        for inst in sorted(data_insts - have):
            missing.append(f"{tf_label}:{inst}")
    if missing:
        return (False, f"missing feature files: {missing[:5]}")
    return (True, f"generation={gen_dir.name} ({len(data_insts)} instruments per layer)")


def _check_constant_leaves(layout: config.VegaPaths) -> tuple[bool, str]:
    """Scan the published feature table for comparisons that can never fire."""
    gen_dir = store.features_generation_dir(layout)
    if gen_dir is None or not gen_dir.is_dir():
        return (True, "no published feature generation")

    try:
        registry = features.list_features()
    except Exception as exc:
        return (False, f"[{type(exc).__name__}] {exc}")

    feature_names = {spec.name for spec in registry}
    sample: pd.DataFrame | None = None
    unreadable: list[str] = []
    layer_dir = gen_dir / "5m"
    for parquet in sorted(layer_dir.glob("*.parquet")):
        try:
            # Read only what the scan needs: the price aliases and the
            # feature columns, on a strided sample of the rows.
            import pyarrow.parquet as pq

            parquet_file = pq.ParquetFile(parquet)
            schema_names = parquet_file.schema_arrow.names
            needed = [
                name for name in schema_names
                if name.startswith("mid_") or name in feature_names
            ]
            if sample is None:
                table = pq.read_table(parquet, columns=needed)
                sample = table.to_pandas()
            elif parquet_file.num_row_groups > 0:
                # Cheap readability probe: the scan needs one sample, but every
                # file must still be proven readable.
                parquet_file.read_row_group(0, columns=needed)
        except Exception as exc:
            # A file that cannot be read is a gap in the check, not a silent
            # skip: the report must say how many files were not examined.
            unreadable.append(f"{parquet.name}: {type(exc).__name__}: {exc}")
            continue

    for entry in unreadable:
        print(f"[WARN] constant_leaves: could not read {entry}")

    unreadable_note = (
        f"{len(unreadable)} file(s) could not be checked" if unreadable else ""
    )

    if sample is None or len(sample) == 0:
        detail = "no feature sample available"
        if unreadable_note:
            detail = f"{detail}; {unreadable_note}"
        return (True, detail)

    findings = compiler.scan_constant_features(registry, sample)
    dead = [f for f in findings if f["severity"] == "dead"]
    always_true = [f for f in dead if f["constant"]]
    always_false = [f for f in dead if not f["constant"]]
    # Informational: these are properties of the feature library, not a broken
    # installation.  Dead leaves inside a strategy are caught by the run's
    # per-leaf trigger statistics instead.
    detail = (
        f"{len(dead)} dead comparison group(s) in the built-in library: "
        f"{len(always_false)} always-false, {len(always_true)} always-true"
        + ((" (e.g. " + ", ".join(f"{f['left']} {f['op']} {f['right']}" for f in dead[:3]) + ")")
        if dead else "")
    )
    if unreadable_note:
        detail = f"{detail}; {unreadable_note}" if detail else unreadable_note
    return (True, detail)


def _cmd_doctor() -> int:
    layout = config.paths()
    checks: list[tuple[str, bool, str]] = []

    py_ok = sys.version_info >= (3, 12)
    checks.append(("python", py_ok, f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"))

    try:
        import talib

        talib_ok = True
        talib_msg = str(getattr(talib, "__version__", "installed"))
    except Exception as exc:
        talib_ok = False
        talib_msg = type(exc).__name__
    checks.append(("talib", talib_ok, talib_msg))

    try:
        target = layout.catalog if layout.catalog.is_file() else ":memory:"
        con = catalog.open_catalog(target, read_only=layout.catalog.is_file())
        try:
            tz = str(con.execute("SELECT current_setting('TimeZone')").fetchone()[0])
        finally:
            con.close()
        checks.append(("duckdb_timezone", tz == "UTC", tz))
    except Exception as exc:
        checks.append((
            "duckdb_timezone",
            False,
            f"[{getattr(exc, 'code', type(exc).__name__)}] {exc}",
        ))

    cfg_path = layout.root / "config.yml"
    par_ok = False
    backup_par_status = "not set"
    try:
        cfg = config.load(cfg_path)
        par_ok = bool(cfg.oci_data_par_url)
        raw_cfg = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
        if isinstance(raw_cfg, dict) and isinstance(raw_cfg.get("oci"), dict):
            if raw_cfg["oci"].get("backup_par_url"):
                backup_par_status = "configured"
        checks.append(("config", True, "loaded"))
    except Exception as exc:
        checks.append(("config", False, str(exc)))

    checks.append((
        "oci.data_par_url",
        par_ok,
        f"{'configured' if par_ok else 'missing'} (backup_par_url={backup_par_status})",
    ))

    has_manifest = layout.ingest_manifest.is_file()
    has_5m = layout.data_5m.is_dir() and bool(any(layout.data_5m.glob("*.parquet")))
    if (layout.data / "_ingest_incomplete.json").is_file() or (has_5m and not has_manifest):
        checks.append(("ingest_manifest", False, "incomplete ingest: re-run `vega data ingest`"))
    else:
        checks.append(("ingest_manifest", True, "ok" if has_manifest else "no data"))

    feat_ok, feat_msg = _check_feature_layers(layout)
    checks.append(("features", feat_ok, feat_msg))

    const_ok, const_msg = _check_constant_leaves(layout)
    checks.append(("constant_leaves", const_ok, const_msg))

    try:
        audit_rep = data.audit()
        audit_msg = "ok" if audit_rep.ok else f"failed ({len(audit_rep.reasons)} issue(s): {audit_rep.reasons[:3]})"
        checks.append(("data_audit", audit_rep.ok, audit_msg))
    except Exception as exc:
        checks.append(("data_audit", False, f"[{getattr(exc, 'code', type(exc).__name__)}] {exc}"))

    incomplete = _find_incomplete_runs(layout.runs)
    checks.append(("incomplete_runs", not incomplete, "none" if not incomplete else f"{incomplete}"))

    locks = _find_stale_locks(layout)
    checks.append(("stale_locks", not locks, "none" if not locks else f"{locks}"))

    aborted = _find_aborted_holdouts(layout.holdout)
    checks.append(("aborted_holdouts", not aborted, "none" if not aborted else f"{aborted}"))

    all_ok = all(ok for _, ok, _ in checks)
    for name, ok, detail in checks:
        tag = "OK" if ok else "FAIL"
        print(f"[{tag}] {name}: {detail}")
    return 0 if all_ok else 1


def _cmd_data_pull() -> int:
    cfg = config.load()
    dest = data.pull(cfg)
    print(f"pulled: {dest}")
    return 0


def _cmd_data_ingest(zip_path: str, instruments: Sequence[str] | None) -> int:
    reports = data.ingest(zip_path, instruments=instruments or None)
    total_in = sum(int(r["rows_in"]) for r in reports)
    total_out = sum(int(r["rows_out"]) for r in reports)
    print(f"ingested {len(reports)} instrument(s): rows_in={total_in} rows_out={total_out}")
    return 0


def _cmd_data_audit(instrument: str | None) -> int:
    rep = data.audit(instrument)
    summary: dict[str, Any] = {
        "ok": rep.ok,
        "instrument": rep.instrument,
        "rows": rep.rows,
        "reasons": rep.reasons,
    }
    print(json.dumps(summary, sort_keys=True))
    return 0 if rep.ok else 1


def _cmd_data_rehash(yes: bool) -> int:
    """Migrate the ingest summary to the current data-id recipe (A5.1)."""
    plan = data.rehash(yes=yes)
    if not plan["applied"]:
        print(f"rehash: dry run, {len(plan['instruments'])} instrument(s) would be re-hashed")
        for inst in plan["instruments"]:
            print(f"  - {inst}")
        if plan["missing"]:
            print(f"[WARN] no readable 5m/1h parquet for {plan['missing']}")
        print("[WARN] 未执行：迁移需要 --yes")
        print("[WARN] 所有现有 generation 将变为 stale，需重建（vega features build）")
        return 1
    print(
        f"rehash: {len(plan['instruments'])} instrument(s) re-hashed, "
        f"data_id {plan['data_id_before']} -> {plan['data_id_after']}"
    )
    print(f"[WARN] {plan['warning']}")
    return 0


def _cmd_features_build() -> int:
    rep = features.build_all()
    print(
        f"built: generation={rep['generation_id']} "
        f"feature_set_id={rep['feature_set_id']} state={rep['state']}"
    )
    return 0


def _cmd_features_list() -> int:
    """List the registered features with their convergence metadata (R4)."""
    registry = features.list_features()
    summary = features.feature_summary(registry)
    header = ("name", "source", "timeframe", "kind", "unit", "warmup_bars", "converge_bars")
    widths = [
        max(len(header[i]), max((len(str(row[header[i]])) for row in summary), default=0))
        for i in range(len(header))
    ]
    print("  ".join(header[i].ljust(widths[i]) for i in range(len(header))))
    for row in summary:
        print(
            "  ".join(
                str(row[header[i]]).ljust(widths[i]) for i in range(len(header))
            )
        )
    enabled = sum(1 for row in summary if row["enabled"])
    print(
        f"{len(summary)} feature(s), {enabled} enabled; "
        f"feature_set_id={features.compute_feature_set_id(registry)}"
    )
    return 0


def _cmd_run(strategy_path: str, save_target: str | None) -> int:
    save_pair: tuple[str, str] | None = None
    if save_target is not None:
        save_pair = _parse_save_target(save_target)

    path = Path(strategy_path)
    if not path.is_file():
        raise FileNotFoundError(f"Strategy file not found: {path}")

    strategy_text = path.read_text(encoding="utf-8")
    res = runner.run(strategy_text)
    pool = res.report["pool"]
    print(
        f"run: strategy={res.strategy.name} universe={pool['n_universe']} "
        f"ok={pool['n_ok']} failed={pool['n_failed']} "
        f"profitable={pool['profitable_count']} "
        f"geomean={pool['geomean_of_geomeans']} "
        f"median={pool['median_of_medians']} "
        f"goals_all_met={res.report['goals_all_met']}"
    )

    expected_universe = len(data.TARGET_UNIVERSE)
    if pool["n_universe"] != expected_universe:
        print(
            f"[WARN] n_universe={pool['n_universe']} != {expected_universe}; "
            f"the denominator is not the {expected_universe}-instrument target universe "
            "(Gate A may be misread)"
        )

    failed = sorted(
        (inst, res.error)
        for inst, res in (getattr(res, "results", None) or {}).items()
        if res.status != "ok"
    )
    if failed:
        print(f"[WARN] {len(failed)} instrument(s) failed and contributed no trades:")
        for inst, error in failed:
            print(f"  - {inst}: {error}")

    diagnostics = (getattr(res, "meta", None) or {}).get("signal_diagnostics") or {}
    never_fired = list(diagnostics.get("never_fired") or [])
    if never_fired:
        print(f"[WARN] {len(never_fired)} leaf/leaves never fired (dead conditions):")
        for path in never_fired:
            print(f"  - {path}")

    if save_pair is not None:
        direction, track = save_pair
        run_id = runs.write_run(direction, track, strategy_text, res)
        print(f"saved: {direction}/{track}/{run_id}")
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="vega", description="Vega minimal R1 CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("init", help="Initialize VEGA_HOME layout, default config, and catalog")
    sub.add_parser("doctor", help="Check runtime environment, data audit, features, and locks")

    data_parser = sub.add_parser("data", help="Data pull, ingest, and audit commands")
    data_sub = data_parser.add_subparsers(dest="data_command", required=True)
    data_sub.add_parser("pull", help="Download raw M1 zip from configured OCI PAR URL")
    ingest_parser = data_sub.add_parser("ingest", help="Ingest M1 zip into 1m/5m/1h Parquets")
    ingest_parser.add_argument("zip_path", help="Path to raw M1 zip archive")
    ingest_parser.add_argument(
        "--instrument",
        action="append",
        dest="instruments",
        default=None,
        help="Optional instrument filter (repeatable)",
    )
    audit_parser = data_sub.add_parser("audit", help="Audit 1m/5m/1h data integrity")
    audit_parser.add_argument("--instrument", default=None, help="Audit a single instrument")
    rehash_parser = data_sub.add_parser(
        "rehash",
        help="Recompute the 5m/1h digests in the ingest summary (data-id migration)",
    )
    rehash_parser.add_argument(
        "--yes",
        action="store_true",
        help="Actually write the migrated summary (without it, nothing is changed)",
    )

    feat_parser = sub.add_parser("features", help="Feature build commands")
    feat_sub = feat_parser.add_subparsers(dest="features_command", required=True)
    feat_sub.add_parser("build", help="Rebuild all feature tables atomically")
    feat_sub.add_parser("list", help="List the registered features and their metadata")

    run_parser = sub.add_parser("run", help="Run a strategy YAML across the research window")
    run_parser.add_argument("strategy", help="Path to strategy YAML file")
    run_parser.add_argument(
        "--save",
        default=None,
        metavar="DIRECTION/TRACK",
        help="Persist research run under runs/<direction>/<track>/",
    )

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entrypoint returning process exit code."""
    parser = _build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except SystemExit as exc:
        return exc.code if isinstance(exc.code, int) else 1

    try:
        if args.command == "init":
            return _cmd_init()
        if args.command == "doctor":
            return _cmd_doctor()
        if args.command == "data":
            if args.data_command == "pull":
                return _cmd_data_pull()
            if args.data_command == "ingest":
                return _cmd_data_ingest(args.zip_path, args.instruments)
            if args.data_command == "audit":
                return _cmd_data_audit(args.instrument)
            if args.data_command == "rehash":
                return _cmd_data_rehash(args.yes)
        if args.command == "features" and args.features_command == "build":
            return _cmd_features_build()
        if args.command == "features" and args.features_command == "list":
            return _cmd_features_list()
        if args.command == "run":
            return _cmd_run(args.strategy, args.save)
    except VegaError as exc:
        print(f"error: [{exc.code}] {exc}", file=sys.stderr)
        return 1
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    parser.print_help(sys.stderr)
    return 2
