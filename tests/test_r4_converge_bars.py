"""R4 (ruling A9): ``converge_bars`` is recorded metadata, never an identifier.

The user's ruling (2026-12-11, ``docs/spec_diffs/2026-12-11-audit-remediation-3.md``)
downgrades the convergence work to metadata only: every feature records how many
bars it needs before its value has converged, the value is written into
``features/builtin_talib.yaml``, and a prompt warning is added.  No data-layer
warm-up, no evaluation-window change.

Two properties are pinned here:

1. ``converge_bars`` is carried by :class:`vega.schema.FeatureSpec` and read
   from the YAML by ``features._load_yaml_specs``.
2. ``converge_bars`` is *metadata only*: it must never reach
   ``features.feature_signature`` and therefore must never change
   ``features.compute_feature_set_id``.  The parent agent is concurrently
   changing the signature format, so no test here may hard-code a
   ``feature_set_id`` literal - only relative invariance is asserted.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest
import yaml

from vega import features
from vega.schema import FeatureSpec

REPO_ROOT = Path(__file__).resolve().parents[1]
BUILTIN_YAML = REPO_ROOT / "features" / "builtin_talib.yaml"
SCRIPT_PATH = REPO_ROOT / "scripts" / "measure_converge_bars.py"

#: Measured convergence lengths (bars) the R4 procedure has to reproduce.
#: The tolerance is +-20% of the target; the procedure itself is documented in
#: ``scripts/measure_converge_bars.py``.
SANITY_TARGETS: dict[str, int] = {
    "ema_24": 265,
    "ema_288": 3300,
    "rsi_6": 150,
    "rsi_120": 2900,
    "atr_120": 2900,
    "adx_120": 3300,
    "macd_hist_24_52_18": 760,
    "dist_ema_240": 5700,
}
TOLERANCE = 0.20


def _spec(**overrides: object) -> FeatureSpec:
    """A built-in-shaped spec; ``overrides`` replaces single fields."""
    base: dict[str, object] = {
        "name": "ema_24",
        "source": "talib",
        "timeframe": "both",
        "kind": "value",
        "unit": "price",
        "warmup_bars": 23,
        "enabled": True,
        "description": "24-period exponential moving average of mid close",
        "params": {"func": "EMA", "timeperiod": 24},
    }
    base.update(overrides)
    return FeatureSpec(**base)  # type: ignore[arg-type]


def _builtin_specs() -> list[FeatureSpec]:
    return features._load_yaml_specs(BUILTIN_YAML.parent)


def _load_measure_module() -> object:
    """Import ``scripts/measure_converge_bars.py`` as a module."""
    spec = importlib.util.spec_from_file_location("vega_measure_converge_bars", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# --------------------------------------------------------------------------
# 1. FeatureSpec carries the field, _load_yaml_specs reads it
# --------------------------------------------------------------------------


def test_feature_spec_converge_bars_defaults_to_none() -> None:
    """The new field is optional and defaults to ``None``."""
    spec = _spec()
    assert spec.converge_bars is None


def test_load_yaml_specs_reads_converge_bars(tmp_path: Path) -> None:
    """``converge_bars`` is read from the YAML entry."""
    folder = tmp_path / "features"
    folder.mkdir()
    (folder / "demo.yaml").write_text(
        "category: demo\n"
        "features:\n"
        "  - name: ema_24\n"
        "    source: talib\n"
        "    timeframe: both\n"
        "    kind: value\n"
        "    unit: price\n"
        "    warmup_bars: 23\n"
        "    converge_bars: 265\n"
        "    enabled: true\n"
        "    params: {func: EMA, timeperiod: 24}\n",
        encoding="utf-8",
    )
    specs = features._load_yaml_specs(folder)
    assert len(specs) == 1
    assert specs[0].converge_bars == 265


def test_load_yaml_specs_without_converge_bars_is_none(tmp_path: Path) -> None:
    """A YAML entry without the key keeps ``converge_bars`` at ``None``."""
    folder = tmp_path / "features"
    folder.mkdir()
    (folder / "demo.yaml").write_text(
        "category: demo\n"
        "features:\n"
        "  - name: ema_24\n"
        "    source: talib\n"
        "    timeframe: both\n"
        "    kind: value\n"
        "    unit: price\n"
        "    warmup_bars: 23\n"
        "    enabled: true\n"
        "    params: {func: EMA, timeperiod: 24}\n",
        encoding="utf-8",
    )
    specs = features._load_yaml_specs(folder)
    assert specs[0].converge_bars is None


# --------------------------------------------------------------------------
# 2. converge_bars is metadata only: it never reaches the identifiers
# --------------------------------------------------------------------------


def test_feature_signature_ignores_converge_bars() -> None:
    """Two specs differing only in ``converge_bars`` sign identically."""
    without = _spec()
    with_meta = _spec(converge_bars=9999)

    assert with_meta.converge_bars != without.converge_bars
    signature_without = features.feature_signature(without)
    signature_with = features.feature_signature(with_meta)
    assert signature_without == signature_with
    # Byte-identical, not merely equal after some normalisation.
    assert signature_without.encode("utf-8") == signature_with.encode("utf-8")


def test_feature_set_id_ignores_converge_bars() -> None:
    """The 12-char feature set id is unchanged by the metadata field."""
    without = _spec()
    with_meta = _spec(converge_bars=9999)

    id_without = features.compute_feature_set_id([without])
    id_with = features.compute_feature_set_id([with_meta])

    assert id_without == id_with
    assert len(id_without) == 12


def test_builtin_registry_id_is_unchanged_by_converge_bars() -> None:
    """Stripping the recorded metadata leaves the built-in id untouched."""
    specs = _builtin_specs()
    assert specs, "built-in feature registry must not be empty"

    stripped = [
        FeatureSpec(
            name=s.name,
            source=s.source,
            timeframe=s.timeframe,
            kind=s.kind,
            unit=s.unit,
            warmup_bars=s.warmup_bars,
            enabled=s.enabled,
            description=s.description,
            module=s.module,
            params=s.params,
        )
        for s in specs
    ]
    assert features.compute_feature_set_id(specs) == features.compute_feature_set_id(stripped)


# --------------------------------------------------------------------------
# 3. The built-in YAML records the measured convergence lengths
# --------------------------------------------------------------------------


def test_builtin_yaml_records_converge_bars_for_every_feature() -> None:
    """Every built-in feature carries a positive integer ``converge_bars``."""
    raw = yaml.safe_load(BUILTIN_YAML.read_text(encoding="utf-8")) or {}
    entries = raw.get("features", [])
    assert entries

    for item in entries:
        assert "converge_bars" in item, f"{item['name']} has no converge_bars"
        value = item["converge_bars"]
        assert isinstance(value, int) and not isinstance(value, bool), item["name"]
        assert value > 0, item["name"]


def test_builtin_yaml_converge_bars_matches_sanity_targets() -> None:
    """The measured values reproduce the sanity targets within +-20%."""
    by_name = {spec.name: spec for spec in _builtin_specs()}

    for name, target in SANITY_TARGETS.items():
        spec = by_name.get(name)
        assert spec is not None, f"missing built-in feature {name}"
        assert spec.converge_bars is not None, f"{name} has no converge_bars"
        low = target * (1.0 - TOLERANCE)
        high = target * (1.0 + TOLERANCE)
        assert low <= spec.converge_bars <= high, (
            f"{name}: converge_bars={spec.converge_bars} outside "
            f"[{low:.0f}, {high:.0f}] (target {target})"
        )


def test_builtin_yaml_converge_bars_is_not_a_runtime_input() -> None:
    """The metadata must not change what the engine computes."""
    specs = _builtin_specs()
    stripped = [
        FeatureSpec(
            name=s.name,
            source=s.source,
            timeframe=s.timeframe,
            kind=s.kind,
            unit=s.unit,
            warmup_bars=s.warmup_bars,
            enabled=s.enabled,
            description=s.description,
            module=s.module,
            params=s.params,
        )
        for s in specs
    ]
    assert [s.converge_bars for s in specs] != [s.converge_bars for s in stripped]
    assert features.compute_feature_set_id(specs) == features.compute_feature_set_id(stripped)


# --------------------------------------------------------------------------
# 4. The measurement script exists and is usable
# --------------------------------------------------------------------------


def test_measure_script_exists() -> None:
    assert SCRIPT_PATH.is_file(), "scripts/measure_converge_bars.py is missing"


def test_measure_script_measures_a_feature_end_to_end() -> None:
    """The script's own machinery produces a finite convergence length."""
    module = _load_measure_module()
    assert hasattr(module, "measure_feature")
    assert hasattr(module, "synthetic_bars")

    bars = module.synthetic_bars(n=6000, seed=7)
    spec = _spec()
    result = module.measure_feature(spec, bars, offset=1000)
    assert result.converge_bars > 0
    assert result.converge_bars <= 6000
    assert result.max_error >= 0.0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(pytest.main([__file__, "-q"]))
