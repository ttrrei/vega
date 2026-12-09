"""Feature registry, pure computation, and atomic staging/publish."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import numpy as np
import pandas as pd
import talib
import yaml

from vega import catalog, config, store
from vega.errors import (
    BadPrice,
    BuildBusy,
    DuplicateFeature,
    MissingColumns,
    NoData,
    PartialBuild,
    VegaError,
)
from vega.schema import FeatureSpec
from vega.store import _PREP_TOKEN


def _load_yaml_specs(folder: Path) -> list[FeatureSpec]:
    if not folder.is_dir():
        return []
    specs: list[FeatureSpec] = []
    for yml in sorted(folder.glob("*.yaml")):
        raw = yaml.safe_load(yml.read_text(encoding="utf-8")) or {}
        for item in raw.get("features", []):
            specs.append(
                FeatureSpec(
                    name=str(item["name"]),
                    source=str(item["source"]),
                    timeframe=item["timeframe"],
                    kind=str(item["kind"]),
                    unit=str(item["unit"]),
                    warmup_bars=int(item["warmup_bars"]),
                    enabled=bool(item.get("enabled", True)),
                    description=str(item.get("description", "")),
                    module=item.get("module"),
                    params=item.get("params"),
                )
            )
    return specs


def list_features() -> list[FeatureSpec]:
    """Load built-in features from repo and custom features from VEGA_HOME."""
    specs = _load_yaml_specs(config.builtin_features_dir())
    specs.extend(_load_yaml_specs(config.paths().custom_features_dir))

    seen: set[str] = set()
    for spec in specs:
        if spec.name in seen:
            raise DuplicateFeature(f"Duplicate feature name '{spec.name}'")
        seen.add(spec.name)
    return specs


def feature_signature(spec: FeatureSpec) -> str:
    """Return a stable digest for a single feature definition."""
    if spec.source == "talib":
        payload = json.dumps(spec.params or {}, sort_keys=True)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
    elif spec.source == "python" and spec.module:
        mod_name = spec.module.split(":", 1)[0].split(".")[-1]
        py_path = config.paths().custom_alpha_dir / f"{mod_name}.py"
        text = py_path.read_text(encoding="utf-8") if py_path.is_file() else spec.module
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    else:
        digest = hashlib.sha256(spec.name.encode("utf-8")).hexdigest()
    return f"{spec.name}|{spec.timeframe}|{spec.kind}|{spec.unit}|{spec.warmup_bars}|{digest}"


def compute_feature_set_id(registry: Sequence[FeatureSpec]) -> str:
    """Compute 12-char sha256 identifier over all enabled features."""
    lines = sorted(feature_signature(s) for s in registry if s.enabled)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:12]


def _eval_talib_feature(
    spec: FeatureSpec,
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
) -> np.ndarray:
    params = dict(spec.params or {})
    func_name = str(params.pop("func", "")).upper()
    if func_name == "EMA":
        return np.asarray(talib.EMA(c, **params), dtype=np.float64)
    if func_name == "SMA":
        return np.asarray(talib.SMA(c, **params), dtype=np.float64)
    if func_name == "RSI":
        return np.asarray(talib.RSI(c, **params), dtype=np.float64)
    if func_name == "ATR":
        return np.asarray(talib.ATR(h, l, c, **params), dtype=np.float64)
    if func_name == "ADX":
        return np.asarray(talib.ADX(h, l, c, **params), dtype=np.float64)
    raise ValueError(f"Unsupported talib feature function '{func_name}' for {spec.name}")


def compute_table(
    bars: pd.DataFrame,
    registry: Sequence[FeatureSpec],
    tf: int,
) -> pd.DataFrame:
    """Pure computation of enabled features for timeframe tf, passing through quote columns."""
    req_mid = ("mid_o", "mid_h", "mid_l", "mid_c")
    missing = [col for col in req_mid if col not in bars.columns]
    if missing:
        raise MissingColumns(f"Bars missing mid columns: {missing}")

    o = bars["mid_o"].to_numpy(dtype=np.float64, copy=False)
    h = bars["mid_h"].to_numpy(dtype=np.float64, copy=False)
    l = bars["mid_l"].to_numpy(dtype=np.float64, copy=False)
    c = bars["mid_c"].to_numpy(dtype=np.float64, copy=False)
    v = bars["volume"].to_numpy(dtype=np.float64, copy=False) if "volume" in bars.columns else np.zeros(len(bars), dtype=np.float64)

    for col_name, arr in (("mid_o", o), ("mid_h", h), ("mid_l", l), ("mid_c", c)):
        if not np.isfinite(arr).all() or np.any(arr <= 0.0):
            raise BadPrice(f"Non-finite or non-positive price in {col_name}")

    out = bars.copy()
    tf_str = str(tf)
    for spec in registry:
        if not spec.enabled:
            continue
        spec_tf = str(spec.timeframe)
        if spec_tf != "both" and spec_tf != tf_str:
            continue

        if len(bars) == 0:
            out[spec.name] = np.empty(0, dtype=np.float64)
            continue

        if spec.source == "talib":
            vals = _eval_talib_feature(spec, o, h, l, c, v)
        else:
            raise NotImplementedError(f"Feature source '{spec.source}' is not implemented in R0")

        out[spec.name] = np.asarray(vals, dtype=np.float64)

    return out


def _atomic_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _next_generation_id(layout: config.VegaPaths) -> str:
    """Monotonic generation id: g0001, g0002, ..."""
    highest = 0
    if layout.features_generations.is_dir():
        for child in layout.features_generations.iterdir():
            match = re.match(r"^g(\d+)$", child.name)
            if match:
                highest = max(highest, int(match.group(1)))
    return f"g{highest + 1:04d}"


def _write_current_pointer(layout: config.VegaPaths, payload: dict[str, Any]) -> None:
    """Atomically switch the published generation pointer."""
    path = layout.features_current
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.parent / f".{path.name}.tmp.{os.getpid()}"
    tmp.write_text(json.dumps(payload, indent=2, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def _cleanup_generations(layout: config.VegaPaths, keep: set[str]) -> None:
    """Delete every generation except the published one and its predecessor."""
    if not layout.features_generations.is_dir():
        return
    for child in sorted(layout.features_generations.iterdir()):
        if child.is_dir() and child.name not in keep:
            shutil.rmtree(child, ignore_errors=True)


def _keep_generations() -> int:
    try:
        return config.load().features_keep_generations
    except VegaError as exc:
        if exc.code == "ConfigMissing":
            return 2
        raise


def build_all(
    tfs: Sequence[int] = (5, 60),
    instruments: Sequence[str] | None = None,
    registry: Sequence[FeatureSpec] | None = None,
) -> dict[str, Any]:
    """Rebuild every instrument into a fresh generation, then publish it atomically.

    Publishing is a full build only: a subset would leave the published set
    inconsistent with the data (D-H1).
    """
    layout = config.paths()
    reg = list(registry) if registry is not None else list_features()
    fset_id = compute_feature_set_id(reg)

    all_insts = sorted(set(store.list_instruments(split=store.Split.PREP, _token=_PREP_TOKEN)))
    if (layout.data / "_ingest_incomplete.json").is_file():
        raise NoData("Ingest is incomplete; re-run `vega data ingest` with the complete zip")
    unmanifested = sorted(set(all_insts) - set(store.ingest_manifest(layout).get("instruments", {})))
    if unmanifested:
        raise NoData(
            f"Instruments without an ingest manifest: {unmanifested}; "
            "re-run `vega data ingest` with the complete zip"
        )
    if instruments is None:
        target_insts = all_insts
    else:
        target_insts = sorted(set(instruments))
        if target_insts != all_insts:
            raise PartialBuild(
                "Feature publishing is full-build only: requested "
                f"{target_insts} but the data holds {all_insts}"
            )

    lock_path = layout.features_lock
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, f"{os.getpid()}\n".encode("utf-8"))
        os.close(fd)
    except FileExistsError as exc:
        raise BuildBusy("Feature build lock already held") from exc

    generation_id = _next_generation_id(layout)
    generation_dir = layout.features_generations / generation_id
    previous_generation_id = store.published_generation_id(layout)

    try:
        if generation_dir.exists():
            shutil.rmtree(generation_dir)
        for tf in tfs:
            (generation_dir / ("5m" if tf == 5 else "1h")).mkdir(parents=True, exist_ok=True)

        for tf in tfs:
            tf_label = "5m" if tf == 5 else "1h"
            for inst in target_insts:
                bars = store.read_bars(inst, tf, split=store.Split.PREP, _token=_PREP_TOKEN)
                feats = compute_table(bars, reg, tf)
                feats.to_parquet(generation_dir / tf_label / f"{inst}.parquet", index=False)

        source_data_id = store.current_data_id()
        updated_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        generation_manifest = {
            "state": "ready",
            "generation_id": generation_id,
            "feature_set_id": fset_id,
            "source_data_id": source_data_id,
            "updated_at": updated_at,
        }
        _atomic_write_json(generation_dir / "_manifest.json", generation_manifest)

        # Publish: flip the pointer first, then move the views, and only then
        # drop the generations older than the predecessor - the previous
        # generation must stay readable until the views have moved (D-H1).
        _write_current_pointer(layout, dict(generation_manifest))

        con = catalog.open_catalog(layout.catalog, read_only=False)
        try:
            catalog.refresh_views(con, layout, store.RESEARCH_END, generation_dir)
        finally:
            con.close()

        keep = {generation_id}
        if _keep_generations() >= 2 and previous_generation_id:
            keep.add(previous_generation_id)
        _cleanup_generations(layout, keep)

        return dict(generation_manifest)
    except Exception:
        # A failed build must not leave a half-written generation behind, and
        # it must never delete the generation the pointer still refers to.
        if store.published_generation_id(layout) != generation_id and generation_dir.exists():
            shutil.rmtree(generation_dir, ignore_errors=True)
        raise
    finally:
        if lock_path.is_file():
            lock_path.unlink()
