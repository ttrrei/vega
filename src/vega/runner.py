"""Backtest orchestration over store, schema, compiler, engine, and evaluate."""

from __future__ import annotations

import importlib
import platform
import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Sequence

import numpy as np

from vega import compiler, config, engine, evaluate, features, schema, store
from vega.errors import (
    DataIdOutdated,
    FeaturesBuilding,
    FeaturesChanged,
    FeaturesStale,
    HoldoutLocked,
    PrepLocked,
)


@dataclass(frozen=True)
class RunResult:
    strategy: schema.Strategy
    results: dict[str, evaluate.InstrumentResult]
    report: dict[str, Any]
    meta: dict[str, Any]


def _git_commit() -> str | None:
    try:
        out = subprocess.check_output(
            ["git", "rev-parse", "HEAD"],
            cwd=str(config.repo_root()),
            stderr=subprocess.DEVNULL,
            text=True,
        ).strip()
        return out or None
    except Exception:
        return None


def _git_dirty() -> bool | None:
    """True/False when the working-tree state is known, None when git is unavailable."""
    try:
        out = subprocess.check_output(
            ["git", "status", "--porcelain"],
            cwd=str(config.repo_root()),
            stderr=subprocess.DEVNULL,
            text=True,
        )
    except Exception:
        return None
    return bool(out.strip())


def _env_versions() -> dict[str, str]:
    """Snapshot the dependency versions that can move numeric results."""
    versions: dict[str, str] = {"python": platform.python_version()}
    for module_name in ("pandas", "numpy", "duckdb", "pyarrow", "talib"):
        try:
            module = importlib.import_module(module_name)
        except Exception:
            versions[module_name] = "unavailable"
            continue
        versions[module_name] = str(getattr(module, "__version__", "unknown"))
    return versions


def _collect_strategy_features(strategy: schema.Strategy) -> tuple[list[str], list[str], bool]:
    main_names: set[str] = set()
    aux_1h_names: set[str] = set()
    uses_1h = False

    def _walk(node: dict[str, Any] | None) -> None:
        nonlocal uses_1h
        if node is None:
            return
        if "all" in node:
            for c in node["all"]:
                _walk(c)
        elif "any" in node:
            for c in node["any"]:
                _walk(c)
        elif "not" in node:
            _walk(node["not"])
        else:
            is_aux_1h = node.get("tf") == 60
            if is_aux_1h:
                uses_1h = True
            target = aux_1h_names if is_aux_1h else main_names
            for k in ("feature", "ref"):
                val = node.get(k)
                if isinstance(val, str) and val not in schema.PRICE_ALIASES:
                    target.add(val)

    for branch in (*strategy.entry.values(), *strategy.exit.values()):
        _walk(branch)
    return sorted(main_names), sorted(aux_1h_names), uses_1h


def _research_window() -> evaluate.Window:
    return evaluate.Window(
        start=store.RESEARCH_START,
        end=store.RESEARCH_END,
        split="research",
    )


def _d4_bucket_summary(bucket: dict[str, Any]) -> dict[str, Any]:
    """The D4 bucket fields an AI needs to judge partial-bar contamination."""
    return {
        "n_trades": bucket["n_trades"],
        "share": bucket["share"],
        "geomean": bucket["geomean"],
        "win_rate": bucket["win_rate"],
        "hard_stop_rate": bucket["hard_stop_rate"],
    }


def _aggregate_leaf_diagnostics(
    diagnostics: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Pool per-leaf trigger statistics across instruments."""
    merged: dict[tuple[Any, ...], dict[str, Any]] = {}
    for item in diagnostics:
        key = (item["path"], item["feature"], item["op"], item["ref"], item["value"])
        entry = merged.setdefault(
            key,
            {
                "path": item["path"],
                "feature": item["feature"],
                "op": item["op"],
                "ref": item["ref"],
                "value": item["value"],
                "n_valid": 0,
                "n_true": 0,
            },
        )
        entry["n_valid"] += int(item["n_valid"])
        entry["n_true"] += int(item["n_true"])

    leaves: list[dict[str, Any]] = []
    for entry in merged.values():
        n_valid = int(entry["n_valid"])
        n_true = int(entry["n_true"])
        leaves.append(
            {
                **entry,
                "trigger_rate": (n_true / n_valid) if n_valid else None,
            }
        )
    leaves.sort(key=lambda item: (item["path"], item["feature"]))
    return leaves


def run(
    strategy_text: str,
    *,
    split: store.Split | str = store.Split.RESEARCH,
    instruments: Sequence[str] | None = None,
    registry: Sequence[schema.FeatureSpec] | None = None,
    _token: Any = None,
) -> RunResult:
    """Parse, compile, simulate, and evaluate a strategy across target instruments."""
    sp = store.Split(split) if not isinstance(split, store.Split) else split
    if sp not in (store.Split.RESEARCH, store.Split.HOLDOUT):
        # The preparation split is sealed behind store's internal token (D-H3).
        raise PrepLocked(f"Split '{sp.value}' is not available to research runs")
    if sp == store.Split.HOLDOUT and _token is None:
        raise HoldoutLocked("Holdout split requires an authorized verification token")

    reg = list(registry) if registry is not None else features.list_features()
    strategy = schema.parse(strategy_text, reg)

    m_start = store.manifest(split=sp)
    outdated = store.data_id_outdated_reason(store.ingest_manifest())
    if outdated is not None:
        # The published summary predates the current data-id recipe: the 1h
        # layer is not part of the identity yet, so a run would silently mix
        # two data snapshots (A5.1).
        raise DataIdOutdated(
            f"Published data summary is outdated ({outdated}); "
            "migrate it with `vega data rehash --yes`, then rebuild the "
            "features with `vega features build`"
        )
    if m_start.get("state") != "ready":
        raise FeaturesBuilding(f"Features manifest state is '{m_start.get('state')}', expected 'ready'")
    if m_start.get("source_data_id") != m_start.get("data_id"):
        raise FeaturesStale(
            "Features were built from a different data snapshot "
            f"({m_start.get('source_data_id')} != {m_start.get('data_id')})"
        )
    # The published generation must have been built from the registry this run
    # compiles against; otherwise the run silently mixes two feature sets.
    expected_feature_set_id = features.compute_feature_set_id(reg)
    if m_start.get("feature_set_id") != expected_feature_set_id:
        raise FeaturesStale(
            "Published features were built from a different feature registry "
            f"({m_start.get('feature_set_id')} != {expected_feature_set_id}); "
            "rebuild the feature generation before running"
        )

    window = _research_window()
    # Pin the published generation for the whole run: a rebuild that happens
    # meanwhile must not make some instruments read from a different feature set.
    generation_dir = store.features_generation_dir()
    if generation_dir is None or not generation_dir.is_dir():
        raise FeaturesBuilding("No published feature generation")

    target_universe = list(instruments) if instruments is not None else store.list_instruments(split=sp)
    main_cols, aux_1h_cols, uses_1h = _collect_strategy_features(strategy)
    used_names = set(main_cols) | set(aux_1h_cols)

    results: dict[str, evaluate.InstrumentResult] = {}
    leaf_diagnostics: list[dict[str, Any]] = []
    # The 1h frames carry the `n_bars` column used by the D4 partial-bar audit.
    bars_1h_for_audit: dict[str, Any] = {}
    for inst in target_universe:
        try:
            feats_main = store.read_features(
                inst,
                strategy.timeframe_minutes,
                split=sp,
                columns=main_cols,
                _token=_token,
                generation_dir=generation_dir,
            )
            feats_1h = (
                store.read_features(
                    inst, 60, split=sp, columns=aux_1h_cols, _token=_token,
                    generation_dir=generation_dir,
                )
                if uses_1h
                else None
            )
            mask = (feats_main["time"] >= window.start) & (feats_main["time"] < window.end)
            mask_arr = mask.to_numpy(dtype=bool)
            inst_diagnostics: list[dict[str, Any]] = []
            signals = compiler.compile(
                strategy, feats_main, feats_1h, diagnostics=inst_diagnostics, row_filter=mask_arr
            )
            leaf_diagnostics.extend(inst_diagnostics)

            if strategy.timeframe_minutes == 60:
                bars_1h_for_audit[inst] = feats_main
            elif uses_1h and feats_1h is not None:
                bars_1h_for_audit[inst] = feats_1h

            bars_win = feats_main.loc[mask].reset_index(drop=True)
            sigs_win = engine.Signals(
                entry_long=signals.entry_long[mask_arr],
                entry_short=signals.entry_short[mask_arr],
                exit_long=signals.exit_long[mask_arr],
                exit_short=signals.exit_short[mask_arr],
                timeframe_minutes=signals.timeframe_minutes,
            )
            trades = engine.simulate(bars_win, sigs_win, inst, engine.Rules())
            results[inst] = evaluate.InstrumentResult(
                instrument=inst,
                status="ok",
                trades=trades,
                n_bars=int(len(bars_win)),
            )
        except (FeaturesBuilding, HoldoutLocked):
            raise
        except Exception as exc:
            results[inst] = evaluate.InstrumentResult(
                instrument=inst,
                status="failed",
                trades=None,
                n_bars=0,
                error=f"{type(exc).__name__}: {exc}",
            )

    cov = store.coverage(window)
    report = evaluate.evaluate(results, target_universe, cov, window)

    m_end = store.manifest(split=sp)
    if m_end.get("state") != "ready" or m_end.get("feature_set_id") != m_start.get("feature_set_id"):
        raise FeaturesChanged("Features changed or started rebuilding during run")
    if m_end.get("source_data_id") != m_end.get("data_id") or m_end.get("data_id") != m_start.get("data_id"):
        raise FeaturesStale("Data changed during run: features no longer match the data snapshot")

    reg_map = {s.name: s for s in reg}
    features_used = {
        name: features.feature_signature(reg_map[name])
        for name in sorted(used_names)
        if name in reg_map
    }

    meta: dict[str, Any] = {
        "created_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "split": sp.value,
        "window": report["window"],
        "parent_run": None,
        "patch_id": None,
        "vega": {
            "git_commit": _git_commit(),
            "git_dirty": _git_dirty(),
            "data_id_version": store.DATA_ID_VERSION,
            "engine_version": engine.ENGINE_VERSION,
            "report_version": evaluate.REPORT_VERSION,
        },
        "env": _env_versions(),
        "feature_set_id": m_start.get("feature_set_id"),
        "data_id": m_start.get("data_id"),
        "features_used": features_used,
        "data": m_start.get("data", {}),
        "constants": {
            "stop_loss_pct": engine.Rules().stop_loss_pct,
            "costs": "zero",
        },
    }

    if bars_1h_for_audit:
        d4 = evaluate.inspect_1h_n_bars_buckets(
            results, bars_1h_for_audit, timeframe_minutes=strategy.timeframe_minutes
        )
        meta["d4_n_bars_buckets"] = {
            "total_trades": d4["total_trades"],
            "partial_share": d4["partial_share"],
            "full": _d4_bucket_summary(d4["summary"]["full"]),
            "partial": _d4_bucket_summary(d4["summary"]["partial"]),
        }

    leaves = _aggregate_leaf_diagnostics(leaf_diagnostics)
    meta["signal_diagnostics"] = {
        "leaves": leaves,
        "never_fired": [
            leaf["path"] for leaf in leaves if leaf["n_valid"] > 0 and leaf["n_true"] == 0
        ],
        "always_true": [
            leaf["path"]
            for leaf in leaves
            if leaf["n_valid"] > 0 and leaf["n_true"] == leaf["n_valid"]
        ],
    }
    return RunResult(strategy=strategy, results=results, report=report, meta=meta)
