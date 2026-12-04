"""Backtest orchestration over store, schema, compiler, engine, and evaluate."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Sequence

import numpy as np

from vega import compiler, config, engine, evaluate, features, schema, store
from vega.errors import FeaturesBuilding, FeaturesChanged, HoldoutLocked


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


def _collect_strategy_features(strategy: schema.Strategy) -> tuple[set[str], bool]:
    names: set[str] = set()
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
            if node.get("tf") == 60:
                uses_1h = True
            for k in ("feature", "ref"):
                val = node.get(k)
                if isinstance(val, str) and val not in schema.PRICE_ALIASES:
                    names.add(val)

    for branch in (*strategy.entry.values(), *strategy.exit.values()):
        _walk(branch)
    return names, uses_1h


def _research_window() -> evaluate.Window:
    import pandas as pd

    return evaluate.Window(
        start=pd.Timestamp("2020-01-01T00:00:00Z"),
        end=store.RESEARCH_END,
        split="research",
    )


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
    if sp == store.Split.HOLDOUT and _token is None:
        raise HoldoutLocked("Holdout split requires an authorized verification token")

    reg = list(registry) if registry is not None else features.list_features()
    strategy = schema.parse(strategy_text, reg)

    if strategy.timeframe_minutes != 5:
        raise NotImplementedError("60m primary timeframe is deferred to R1")

    m_start = store.manifest(split=sp)
    if m_start.get("state") != "ready":
        raise FeaturesBuilding(f"Features manifest state is '{m_start.get('state')}', expected 'ready'")

    window = _research_window()
    target_universe = list(instruments) if instruments is not None else store.list_instruments(split=sp)
    used_names, uses_1h = _collect_strategy_features(strategy)

    results: dict[str, evaluate.InstrumentResult] = {}
    for inst in target_universe:
        try:
            feats_main = store.read_features(inst, strategy.timeframe_minutes, split=sp, _token=_token)
            feats_1h = store.read_features(inst, 60, split=sp, _token=_token) if uses_1h else None
            signals = compiler.compile(strategy, feats_main, feats_1h)

            mask = (feats_main["time"] >= window.start) & (feats_main["time"] < window.end)
            mask_arr = mask.to_numpy(dtype=bool)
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
            "engine_version": engine.ENGINE_VERSION,
            "report_version": evaluate.REPORT_VERSION,
        },
        "feature_set_id": m_start.get("feature_set_id"),
        "data_id": m_start.get("data_id"),
        "features_used": features_used,
        "data": m_start.get("data", {}),
        "constants": {
            "stop_loss_pct": engine.Rules().stop_loss_pct,
            "costs": "zero",
        },
    }
    return RunResult(strategy=strategy, results=results, report=report, meta=meta)
