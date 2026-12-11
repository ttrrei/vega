"""Feature registry, pure computation, and atomic staging/publish."""

from __future__ import annotations

import hashlib
import inspect
import json
import math
import multiprocessing
import os
import re
import shutil
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Sequence

import numpy as np
import pandas as pd
import talib
import yaml
from talib import abstract

from vega import catalog, config, store
from vega.errors import (
    BadPrice,
    BuildBusy,
    DuplicateFeature,
    FeatureSourceUnsupported,
    MissingColumns,
    NoData,
    PartialBuild,
    UnsupportedTimeframe,
    VegaError,
)
from vega.schema import FeatureSpec
from vega.store import _PREP_TOKEN

_MEMINFO_PATH = Path("/proc/meminfo")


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
                    converge_bars=(
                        int(item["converge_bars"])
                        if item.get("converge_bars") is not None
                        else None
                    ),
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
    """Return a stable digest for a single feature definition.

    Pure TA-Lib features are identified by their parameters (the upstream
    library owns the implementation). Features Vega computes itself
    additionally hash their own implementation source, so that changing the
    formula changes ``feature_set_id`` instead of silently shipping different
    numbers under the same identifier (D-H2).

    Every built-in feature also hashes the private helpers it depends on and
    the versions of the libraries that compute it, so that neither a change
    in the shared helper semantics nor a different TA-Lib/numpy build can
    ship different numbers under an unchanged identifier (A5.2).  Only the
    helpers a feature actually uses are hashed: an unrelated edit elsewhere in
    this file must not change any signature.
    """
    if spec.source == "talib":
        payload = json.dumps(spec.params or {}, sort_keys=True)
        digest = hashlib.sha256(payload.encode("utf-8")).hexdigest()
        func_name = str((spec.params or {}).get("func", "")).upper()
        parts = [digest]
        impl_digest = _impl_digest(func_name)
        if impl_digest:
            parts.append(impl_digest)
        helper_digest = _helper_digest(func_name)
        if helper_digest:
            parts.append(helper_digest)
        parts.append(_dependency_versions_digest())
        digest = hashlib.sha256(":".join(parts).encode("utf-8")).hexdigest()
    elif spec.source == "python" and spec.module:
        mod_name = spec.module.split(":", 1)[0].split(".")[-1]
        py_path = config.paths().custom_alpha_dir / f"{mod_name}.py"
        text = py_path.read_text(encoding="utf-8") if py_path.is_file() else spec.module
        digest = hashlib.sha256(text.encode("utf-8")).hexdigest()
    else:
        digest = hashlib.sha256(spec.name.encode("utf-8")).hexdigest()
    return f"{spec.name}|{spec.timeframe}|{spec.kind}|{spec.unit}|{spec.warmup_bars}|{digest}"


def feature_summary(registry: Sequence[FeatureSpec]) -> list[dict[str, Any]]:
    """Per-feature metadata for the CLI and for the future ``export`` payload.

    ``converge_bars`` is the measured number of bars a recursive feature needs
    before its value has converged (R4).  It is metadata: it never enters
    ``feature_signature`` and therefore never changes ``feature_set_id``.
    """
    rows: list[dict[str, Any]] = []
    for spec in registry:
        rows.append(
            {
                "name": spec.name,
                "source": spec.source,
                "timeframe": str(spec.timeframe),
                "kind": spec.kind,
                "unit": spec.unit,
                "warmup_bars": spec.warmup_bars,
                "converge_bars": getattr(spec, "converge_bars", None),
                "enabled": spec.enabled,
                "description": spec.description,
            }
        )
    rows.sort(key=lambda row: str(row["name"]))
    return rows


def compute_feature_set_id(registry: Sequence[FeatureSpec]) -> str:
    """Compute 12-char sha256 identifier over all enabled features."""
    lines = sorted(feature_signature(s) for s in registry if s.enabled)
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()[:12]


#: Relative size below which a denominator counts as degenerate.
DEGENERATE_EPS = 1e-9

#: TA-Lib functions whose native value misleads on a flat window.
_FLAT_WINDOW_FUNCS = frozenset({"WILLR", "STOCH", "MFI", "CCI"})


def _safe_ratio(
    num: np.ndarray,
    den: np.ndarray,
    *,
    scale: np.ndarray | float | None = None,
    eps: float = DEGENERATE_EPS,
) -> np.ndarray:
    """Divide elementwise; a degenerate denominator yields NaN (unknown).

    A denominator that is zero, non-finite, or negligible against the price
    scale carries no meaning: the quotient would be a numerical artefact (a
    flat stretch produced ratios of 1e101 because ATR decays towards zero but
    never reaches it), so the cell is reported as unknown rather than as a
    number.  ``scale`` is the reference magnitude (the price, normally).
    """
    out = np.full(np.shape(den), np.nan, dtype=np.float64)
    valid = np.isfinite(den) & (den != 0.0)
    if scale is not None:
        reference = np.abs(np.asarray(scale, dtype=np.float64))
        valid = valid & (np.abs(den) > eps * reference)
    np.divide(num, den, out=out, where=valid)
    return out


def _eval_donchian(
    output: str,
    params: dict[str, Any],
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
) -> np.ndarray:
    """Donchian channel high/low and the normalized position inside it."""
    period = int(params["timeperiod"])
    high = np.asarray(talib.MAX(h, timeperiod=period), dtype=np.float64)
    low = np.asarray(talib.MIN(l, timeperiod=period), dtype=np.float64)
    if output == "high":
        return high
    if output == "low":
        return low
    if output == "pos":
        return _safe_ratio(c - low, high - low, scale=c)
    raise ValueError(f"Unsupported Donchian output '{output}'")


def _eval_donchian_prev(
    output: str,
    params: dict[str, Any],
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
) -> np.ndarray:
    """Donchian channel bound over the previous N bars, excluding the current bar.

    The published ``donchian_high/low_*`` bounds include the current bar, so
    ``close > donchian_high_N`` can never hold.  A breakout must be compared
    against a bound that was already in place before the current bar.
    """
    period = int(params["timeperiod"])
    n = len(h)
    high = np.asarray(talib.MAX(h, timeperiod=period), dtype=np.float64)
    low = np.asarray(talib.MIN(l, timeperiod=period), dtype=np.float64)
    prev_high = np.full(n, np.nan, dtype=np.float64)
    prev_low = np.full(n, np.nan, dtype=np.float64)
    if period < n:
        prev_high[period:] = high[period - 1 : n - 1]
        prev_low[period:] = low[period - 1 : n - 1]
    if output == "high":
        return prev_high
    if output == "low":
        return prev_low
    raise ValueError(f"Unsupported Donchian-prev output '{output}'")


def _eval_vol_ratio(
    output: str,
    params: dict[str, Any],
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
) -> np.ndarray:
    """Current volume relative to its own moving average."""
    period = int(params["timeperiod"])
    return _safe_ratio(v, talib.SMA(v, timeperiod=period))


def _eval_dist_ema(
    output: str,
    params: dict[str, Any],
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
) -> np.ndarray:
    """Distance from the moving average, expressed in ATR units."""
    period = int(params["timeperiod"])
    return _safe_ratio(
        c - talib.EMA(c, timeperiod=period),
        talib.ATR(h, l, c, timeperiod=period),
        scale=c,
    )


def _eval_sep_ema(
    output: str,
    params: dict[str, Any],
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
) -> np.ndarray:
    """Fast/slow moving-average separation, expressed in ATR units."""
    fast = int(params["fastperiod"])
    slow = int(params["slowperiod"])
    separation = talib.EMA(c, timeperiod=fast) - talib.EMA(c, timeperiod=slow)
    return _safe_ratio(separation, talib.ATR(h, l, c, timeperiod=slow), scale=c)


def _eval_vol_regime(
    output: str,
    params: dict[str, Any],
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
) -> np.ndarray:
    """Short/long ATR ratio; 1.0 means the two volatility regimes match."""
    short = int(params["shortperiod"])
    long = int(params["longperiod"])
    return _safe_ratio(
        talib.ATR(h, l, c, timeperiod=short),
        talib.ATR(h, l, c, timeperiod=long),
        scale=c,
    )


def _eval_roc_atr(
    output: str,
    params: dict[str, Any],
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
) -> np.ndarray:
    """N-bar return, expressed in ATR units."""
    period = int(params["timeperiod"])
    previous = np.full(len(c), np.nan, dtype=np.float64)
    previous[period:] = c[:-period]
    return _safe_ratio(c - previous, talib.ATR(h, l, c, timeperiod=period), scale=c)


#: Feature functions Vega computes itself rather than delegating to TA-Lib.
#: Each implementation is a standalone function so that its source text can be
#: hashed into ``feature_set_id`` (see :func:`_impl_digest`).
_SPECIAL_IMPLS: dict[str, Any] = {
    "DONCHIAN": _eval_donchian,
    "DONCHIAN_PREV": _eval_donchian_prev,
    "VOL_RATIO": _eval_vol_ratio,
    "DIST_EMA": _eval_dist_ema,
    "SEP_EMA": _eval_sep_ema,
    "VOL_REGIME": _eval_vol_regime,
    "ROC_ATR": _eval_roc_atr,
}

_SPECIAL_FUNCS = frozenset(_SPECIAL_IMPLS)

_IMPL_DIGEST_CACHE: dict[str, str] = {}

#: Explicit version of the shared feature calculation logic.  Bump it by hand
#: whenever a public calculation rule changes (for example the semantics of
#: ``_safe_ratio``); it is mixed into every built-in feature signature.
FEATURE_CALC_VERSION = "1"

#: Private helpers each Vega-side implementation depends on.  Only these are
#: hashed into the signature, so an unrelated edit elsewhere in this file
#: cannot invalidate the whole feature set (A5.2).
_SPECIAL_HELPERS: dict[str, tuple[str, ...]] = {
    "DONCHIAN": ("_safe_ratio",),
    "DONCHIAN_PREV": (),
    "VOL_RATIO": ("_safe_ratio",),
    "DIST_EMA": ("_safe_ratio",),
    "SEP_EMA": ("_safe_ratio",),
    "VOL_REGIME": ("_safe_ratio",),
    "ROC_ATR": ("_safe_ratio",),
}


def _helper_names_for(func_name: str) -> tuple[str, ...]:
    """Private helpers the computation of ``func_name`` depends on."""
    if func_name in _SPECIAL_IMPLS:
        return _SPECIAL_HELPERS.get(func_name, ())
    if func_name in _FLAT_WINDOW_FUNCS:
        # The flat-window rule is Vega-side logic on top of TA-Lib.
        return ("_flat_window_mask",)
    return ()


def _helper_digest(func_name: str) -> str:
    """Digest of the private helpers a feature depends on ("" when there are none).

    Deliberately not cached: the digest must follow the helper that is
    actually in effect, even when it is swapped at runtime.
    """
    names = _helper_names_for(func_name)
    if not names:
        return ""
    chunks: list[str] = []
    for name in names:
        helper = globals().get(name)
        if helper is None:
            continue
        try:
            source = inspect.getsource(helper)
        except (OSError, TypeError):
            source = getattr(helper, "__qualname__", name)
        chunks.append(f"{name}:{source}")
    if not chunks:
        return ""
    return hashlib.sha256("\n".join(chunks).encode("utf-8")).hexdigest()


def _dependency_versions_digest() -> str:
    """Digest of the calculation version and the dependency versions.

    A different TA-Lib or numpy build can produce different numbers for the
    same inputs, so the dependency versions belong to the identity of the
    feature set (A5.2).
    """
    payload = "|".join(
        [
            FEATURE_CALC_VERSION,
            str(getattr(talib, "__version__", "unknown")),
            str(np.__version__),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _impl_digest(func_name: str) -> str:
    """Content digest of a Vega-side feature implementation ("" when not applicable)."""
    if func_name not in _SPECIAL_IMPLS:
        return ""
    cached = _IMPL_DIGEST_CACHE.get(func_name)
    if cached is not None:
        return cached
    impl = _SPECIAL_IMPLS[func_name]
    try:
        source = inspect.getsource(impl)
    except (OSError, TypeError):
        source = getattr(impl, "__qualname__", func_name)
    digest = hashlib.sha256(source.encode("utf-8")).hexdigest()
    _IMPL_DIGEST_CACHE[func_name] = digest
    return digest


def _eval_special_feature(
    func_name: str,
    feature_name: str,
    output: str,
    params: dict[str, Any],
    o: np.ndarray,
    h: np.ndarray,
    l: np.ndarray,
    c: np.ndarray,
    v: np.ndarray,
) -> np.ndarray:
    impl = _SPECIAL_IMPLS.get(func_name)
    if impl is None:
        raise ValueError(f"Unsupported talib feature function '{func_name}' for {feature_name}")
    return impl(output, params, o, h, l, c, v)


#: Exact TA-Lib output names behind the aliases used by the built-in YAML.
#: Aliases are resolved, never guessed: an unknown alias must fail loudly.
OUTPUT_ALIASES: dict[str, dict[str, str]] = {
    "BBANDS": {"upper": "upperband", "mid": "middleband", "lower": "lowerband"},
    "MACD": {"line": "macd", "signal": "macdsignal", "hist": "macdhist"},
    "STOCH": {"k": "slowk", "d": "slowd"},
}


def _select_abstract_output(
    func: abstract.Function,
    outputs: Sequence[np.ndarray],
    alias: str,
    spec_name: str,
    func_name: str,
) -> np.ndarray:
    """Pick one TA-Lib output by exact name."""
    names = [str(name).lower() for name in func.output_names]
    requested = alias.strip().lower()
    if requested:
        canonical = OUTPUT_ALIASES.get(func_name, {}).get(requested, requested)
        if canonical in names:
            return np.asarray(outputs[names.index(canonical)], dtype=np.float64)
        raise ValueError(
            f"Unsupported talib output '{alias}' for {spec_name} "
            f"(available: {', '.join(names)})"
        )
    if len(outputs) == 1:
        return np.asarray(outputs[0], dtype=np.float64)
    raise ValueError(
        f"talib function '{func_name}' has multiple outputs; an explicit output alias is "
        f"required for {spec_name} (available: {', '.join(names)})"
    )


def _flat_window_mask(func_name: str, params: dict[str, Any], h: np.ndarray, l: np.ndarray) -> np.ndarray:
    """True where the indicator window has no price range at all."""
    if func_name == "STOCH":
        period = int(params.get("fastk_period", params.get("slowk_period", 14)))
    else:
        period = int(params["timeperiod"])
    high = np.asarray(talib.MAX(h, timeperiod=period), dtype=np.float64)
    low = np.asarray(talib.MIN(l, timeperiod=period), dtype=np.float64)
    return high == low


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
    output = str(params.pop("output", ""))
    if func_name in _SPECIAL_FUNCS:
        return _eval_special_feature(func_name, spec.name, output, params, o, h, l, c, v)

    if func_name == "BBANDS":
        nbdev = float(params.pop("nbdev", 2.0))
        params["nbdevup"] = nbdev
        params["nbdevdn"] = nbdev
    elif func_name == "STOCH":
        params.setdefault("slowk_matype", 0)
        params.setdefault("slowd_matype", 0)

    func = abstract.Function(func_name)
    func.set_parameters(**params)
    input_names: list[str] = []
    for value in func.input_names.values():
        input_names.extend([value] if isinstance(value, str) else list(value))
    quotes = {"open": o, "high": h, "low": l, "close": c, "volume": v}
    raw = func({name: quotes[name] for name in input_names})
    outputs = raw if isinstance(raw, (tuple, list)) else (raw,)

    if func_name == "BBANDS" and output in ("width", "pctb"):
        upper = _select_abstract_output(func, outputs, "upper", spec.name, func_name)
        mid = _select_abstract_output(func, outputs, "mid", spec.name, func_name)
        lower = _select_abstract_output(func, outputs, "lower", spec.name, func_name)
        if output == "width":
            return _safe_ratio(upper - lower, mid, scale=mid)
        return _safe_ratio(c - lower, upper - lower, scale=c)
    value = _select_abstract_output(func, outputs, output, spec.name, func_name)
    if func_name in _FLAT_WINDOW_FUNCS:
        # On a window without any price range the native value is a polarity
        # trap: WILLR reads 0 (most overbought), STOCH and MFI read 0 (most
        # oversold).  Report the cell as unknown instead.
        value = np.where(_flat_window_mask(func_name, params, h, l), np.nan, value)
    return value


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

    tf_str = str(tf)
    columns: dict[str, np.ndarray] = {}
    for spec in registry:
        if not spec.enabled:
            continue
        spec_tf = str(spec.timeframe)
        if spec_tf != "both" and spec_tf != tf_str:
            continue

        if len(bars) == 0:
            columns[spec.name] = np.empty(0, dtype=np.float64)
            continue

        if spec.source == "talib":
            vals = _eval_talib_feature(spec, o, h, l, c, v)
        else:
            raise NotImplementedError(f"Feature source '{spec.source}' is not implemented in R0")

        columns[spec.name] = np.asarray(vals, dtype=np.float64)

    return pd.concat([bars, pd.DataFrame(columns, index=bars.index)], axis=1)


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


def _memory_worker_cap() -> int:
    """Reserve ~2 GiB per worker from MemAvailable; no cap when unavailable."""
    try:
        text = _MEMINFO_PATH.read_text(encoding="utf-8")
    except OSError:
        return 2**31
    for line in text.splitlines():
        if not line.startswith("MemAvailable:"):
            continue
        parts = line.split()
        if len(parts) >= 2:
            try:
                kb = float(parts[1])
            except ValueError:
                break
            if math.isfinite(kb) and kb >= 0.0:
                return max(1, int((kb / 1024.0 / 1024.0) // 2))
        break
    return 2**31


def _worker_count() -> int:
    """Adaptive pool size bounded by CPU affinity, config, and available memory."""
    try:
        cfg_threads = config.load().duckdb_threads
    except VegaError as exc:
        if exc.code == "ConfigMissing":
            cfg_threads = 12
        else:
            raise
    cpu = (
        len(os.sched_getaffinity(0))
        if hasattr(os, "sched_getaffinity")
        else (os.cpu_count() or 4)
    )
    return max(1, min(cpu, cfg_threads, _memory_worker_cap()))


def _build_instrument(task: tuple[int, str, Path], registry: Sequence[FeatureSpec]) -> None:
    """Build one (timeframe, instrument) parquet inside a worker process."""
    tf, inst, generation_dir = task
    if tf not in (5, 60):
        raise ValueError(f"Unsupported timeframe: {tf}")
    bars = store.read_bars(
        inst,
        tf,
        split=store.Split.PREP,
        _token=_PREP_TOKEN,
        threads=1,
        memory_limit="1GB",
    )
    feats = compute_table(bars, registry, tf)
    tf_label = "5m" if tf == 5 else "1h"
    feats.to_parquet(
        generation_dir / tf_label / f"{inst}.parquet",
        index=False,
        engine="pyarrow",
        compression="zstd",
        use_byte_stream_split=True,
        use_dictionary=False,
    )


def _lock_holder_is_gone(lock_path: Path) -> bool:
    """True when the lock file names a process that no longer exists.

    An unreadable or malformed lock is treated as *held*: only a lock whose
    owner is provably gone may be taken over.
    """
    try:
        pid = int(lock_path.read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return False
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        # Alive, but owned by another user: never steal its lock.
        return False
    except OSError:
        return False
    return False


def _acquire_build_lock(lock_path: Path) -> None:
    """Take the exclusive build lock, clearing a lock left by a dead process."""
    for attempt in (0, 1):
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            if attempt == 1 or not _lock_holder_is_gone(lock_path):
                raise BuildBusy("Feature build lock already held") from exc
            lock_path.unlink(missing_ok=True)
            continue
        os.write(fd, f"{os.getpid()}\n".encode("utf-8"))
        os.close(fd)
        return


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

    normalized_tfs = tuple(sorted({int(tf) for tf in tfs}))
    if normalized_tfs != (5, 60):
        raise UnsupportedTimeframe(
            f"Feature build covers the (5, 60) timeframe pair, got {normalized_tfs}"
        )

    unsupported_sources = sorted(
        {spec.source for spec in reg if spec.enabled and spec.source != "talib"}
    )
    if unsupported_sources:
        # Fail before the lock is taken: a half-built generation would cost a
        # full rebuild cycle before it failed.
        raise FeatureSourceUnsupported(
            f"Feature source(s) {', '.join(unsupported_sources)} are not implemented yet "
            "(R3); the feature build was aborted before any work started"
        )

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
    _acquire_build_lock(lock_path)

    generation_id = _next_generation_id(layout)
    generation_dir = layout.features_generations / generation_id
    previous_generation_id = store.published_generation_id(layout)

    try:
        if generation_dir.exists():
            shutil.rmtree(generation_dir)
        # Drop generations left behind by a killed build: the lock is held, so
        # no other build can own them.
        keep_orphans = {generation_id}
        if previous_generation_id:
            keep_orphans.add(previous_generation_id)
        _cleanup_generations(layout, keep_orphans)
        for tf in normalized_tfs:
            (generation_dir / ("5m" if tf == 5 else "1h")).mkdir(parents=True, exist_ok=True)

        tasks = [(tf, inst, generation_dir) for tf in normalized_tfs for inst in target_insts]
        pool_context = multiprocessing.get_context("spawn")
        with ProcessPoolExecutor(max_workers=_worker_count(), mp_context=pool_context) as pool:
            futures = [pool.submit(_build_instrument, task, reg) for task in tasks]
            for future in futures:
                future.result()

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
