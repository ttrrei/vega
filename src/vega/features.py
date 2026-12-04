"""Feature registry, pure computation, and atomic staging/publish."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import numpy as np
import pandas as pd
import talib
import yaml

from vega import catalog, config, store
from vega.errors import BadPrice, BuildBusy, DuplicateFeature, MissingColumns
from vega.schema import FeatureSpec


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


def build_all(
    tfs: Sequence[int] = (5, 60),
    instruments: Sequence[str] | None = None,
    registry: Sequence[FeatureSpec] | None = None,
) -> dict[str, Any]:
    """Rebuild feature tables atomically across instruments via staging -> publish."""
    layout = config.paths()
    reg = list(registry) if registry is not None else list_features()
    fset_id = compute_feature_set_id(reg)
    target_insts = list(instruments) if instruments is not None else store.list_instruments(split=store.Split.PREP)

    lock_path = layout.features_lock
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        os.write(fd, f"{os.getpid()}\n".encode("utf-8"))
        os.close(fd)
    except FileExistsError as exc:
        raise BuildBusy("Feature build lock already held") from exc

    manifest_path = layout.features_manifest
    prev_manifest_text = manifest_path.read_text(encoding="utf-8") if manifest_path.is_file() else None
    staging_root = layout.features_staging

    try:
        if staging_root.exists():
            shutil.rmtree(staging_root)
        staging_root.mkdir(parents=True, exist_ok=True)

        # Mark manifest as building before any publish action
        _atomic_write_json(
            manifest_path,
            {
                "state": "building",
                "feature_set_id": fset_id,
                "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        )

        # Stage all instruments & timeframes
        try:
            for tf in tfs:
                tf_label = "5m" if tf == 5 else "1h"
                stage_tf_dir = staging_root / tf_label
                stage_tf_dir.mkdir(parents=True, exist_ok=True)
                for inst in target_insts:
                    bars = store.read_bars(inst, tf, split=store.Split.PREP)
                    feats = compute_table(bars, reg, tf)
                    feats.to_parquet(stage_tf_dir / f"{inst}.parquet", index=False)
        except Exception:
            # Staging failure: restore previous manifest and leave published files untouched
            if prev_manifest_text is not None:
                tmp = manifest_path.parent / f".{manifest_path.name}.tmp.{os.getpid()}"
                tmp.write_text(prev_manifest_text, encoding="utf-8")
                os.replace(tmp, manifest_path)
            elif manifest_path.is_file():
                manifest_path.unlink()
            if staging_root.exists():
                shutil.rmtree(staging_root, ignore_errors=True)
            raise

        # Publish staged files while state remains 'building'
        for tf in tfs:
            tf_label = "5m" if tf == 5 else "1h"
            dest_dir = layout.features_5m if tf == 5 else layout.features_1h
            dest_dir.mkdir(parents=True, exist_ok=True)
            stage_tf_dir = staging_root / tf_label
            for staged_file in sorted(stage_tf_dir.glob("*.parquet")):
                os.replace(staged_file, dest_dir / staged_file.name)

        if staging_root.exists():
            shutil.rmtree(staging_root, ignore_errors=True)

        con = catalog.open_catalog(layout.catalog, read_only=False)
        try:
            catalog.refresh_views(con, layout)
        finally:
            con.close()

        final_manifest = {
            "state": "ready",
            "feature_set_id": fset_id,
            "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        _atomic_write_json(manifest_path, final_manifest)
        return final_manifest
    finally:
        if lock_path.is_file():
            lock_path.unlink()
