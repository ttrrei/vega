"""R5.2 — the feature signature covers the shared helpers and the dependency
versions (A5.2).

Changing the shared helper semantics, or building the same features with a
different TA-Lib/numpy, must move ``feature_set_id``: otherwise the same id
would ship different numbers (D-H2).
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import numpy as np
import pytest

from vega import features


# --------------------------------------------------------------------------
# A5.2 — the feature signature covers the helpers and the dependency versions
# --------------------------------------------------------------------------


def test_feature_set_id_changes_with_the_talib_version(monkeypatch: pytest.MonkeyPatch) -> None:
    """A different TA-Lib build must produce a different feature set id."""
    import talib

    reg = features.list_features()
    before = features.compute_feature_set_id(reg)

    monkeypatch.setattr(talib, "__version__", "999.0.0")

    assert features.compute_feature_set_id(reg) != before


def test_feature_signature_follows_the_shared_helper(monkeypatch: pytest.MonkeyPatch) -> None:
    """Changing the shared helper must move the features that use it.

    A pure TA-Lib feature does not use the helper, so its *helper* part stays
    unchanged - but its *dependency version* part still moves.
    """
    reg = {spec.name: spec for spec in features.list_features()}
    rsi = reg["rsi_12"]
    dist = reg["dist_ema_12"]

    # The helper digest exists exactly for the features that depend on it.
    assert features._helper_digest("RSI") == ""
    assert features._helper_digest("DIST_EMA") != ""

    rsi_before = features.feature_signature(rsi)
    dist_before = features.feature_signature(dist)

    def _swapped_helper(num, den, *, scale=None, eps=1e-9):
        """A different helper body: the digest must follow it."""
        return np.zeros(np.shape(den), dtype=np.float64)

    monkeypatch.setattr(features, "_safe_ratio", _swapped_helper)

    # The helper part of a feature that does not use the helper is unchanged.
    assert features.feature_signature(rsi) == rsi_before
    # The feature that depends on the helper must change.
    assert features.feature_signature(dist) != dist_before
    assert features._helper_digest("DIST_EMA") != ""
    assert features._helper_digest("RSI") == ""

    # The dependency-version part is shared by every built-in feature.
    import talib

    monkeypatch.setattr(talib, "__version__", "999.0.0")
    assert features.feature_signature(rsi) != rsi_before


def test_unrelated_edit_in_features_py_does_not_change_the_feature_set_id(tmp_path: Path) -> None:
    """An edit outside the hashed helpers must not invalidate the feature set."""
    source = Path(features.__file__)
    patched = source.read_text(encoding="utf-8").replace(
        "def compute_table(",
        "# an unrelated comment that changes nothing\n\ndef compute_table(",
        1,
    )
    copy = tmp_path / "features_copy.py"
    copy.write_text(patched, encoding="utf-8")

    spec = importlib.util.spec_from_file_location("vega_features_copy", copy)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["vega_features_copy"] = module
    try:
        spec.loader.exec_module(module)
        reg = features.list_features()
        assert module.compute_feature_set_id(reg) == features.compute_feature_set_id(reg)
    finally:
        sys.modules.pop("vega_features_copy", None)
