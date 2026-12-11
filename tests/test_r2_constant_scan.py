"""R2.1: the constant-feature scan is aggregated, and its whitelist is validated."""

from __future__ import annotations

import importlib
import importlib.util
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from vega import compiler, features


def _bars_from_quotes(
    mid_c: np.ndarray,
    *,
    mid_h: np.ndarray | None = None,
    mid_l: np.ndarray | None = None,
) -> pd.DataFrame:
    n = len(mid_c)
    high = mid_c if mid_h is None else mid_h
    low = mid_c if mid_l is None else mid_l
    return pd.DataFrame({
        "time": pd.date_range("2024-01-02T00:00:00Z", periods=n, freq="5min", tz="UTC"),
        "volume": np.full(n, 10, dtype=np.int64),
        "n_bars": np.full(n, 5, dtype=np.int16),
        "mid_o": mid_c,
        "mid_h": high,
        "mid_l": low,
        "mid_c": mid_c,
        "bid_o": mid_c, "bid_h": high, "bid_l": low, "bid_c": mid_c,
        "ask_o": mid_c, "ask_h": high, "ask_l": low, "ask_c": mid_c,
    })


def _sample_table(n: int = 600) -> pd.DataFrame:
    """A 600-bar random-walk sample with the built-in feature set."""
    rng = np.random.default_rng(11)
    close = 1.1 * np.exp(np.cumsum(rng.normal(0, 4e-4, n)))
    open_ = np.r_[1.1, close[:-1]]
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 2e-4, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 2e-4, n)))
    bars = _bars_from_quotes(close, mid_h=high, mid_l=low)
    reg = features.list_features()
    return features.compute_table(bars, reg, tf=5)


def _raw_constant_comparisons(
    registry: list, table: pd.DataFrame
) -> set[tuple[str, str, str]]:
    """Recompute the constant comparisons directly, bypassing the aggregator."""
    out: set[tuple[str, str, str]] = set()
    for spec in registry:
        if not spec.enabled or spec.kind != "value" or spec.unit != "price":
            continue
        if spec.name not in table.columns:
            continue
        feature = table[spec.name].to_numpy(dtype=np.float64)
        for alias, col in compiler.PRICE_COLUMN_MAP.items():
            if col not in table.columns:
                continue
            price = table[col].to_numpy(dtype=np.float64)
            valid = np.isfinite(feature) & np.isfinite(price)
            if int(valid.sum()) < compiler.CONSTANT_SCAN_MIN_ROWS:
                continue
            f_vals, p_vals = feature[valid], price[valid]
            for left, right, l_side, r_side in (
                (spec.name, alias, f_vals, p_vals),
                (alias, spec.name, p_vals, f_vals),
            ):
                for op in ("gt", "gte", "lt", "lte", "eq", "ne"):
                    if op == "gt":
                        res = l_side > r_side
                    elif op == "gte":
                        res = l_side >= r_side
                    elif op == "lt":
                        res = l_side < r_side
                    elif op == "lte":
                        res = l_side <= r_side
                    elif op == "eq":
                        res = l_side == r_side
                    else:
                        res = l_side != r_side
                    if res.all() or not res.any():
                        out.add((left, op, right))
    return out


def _members(findings: list[dict]) -> list[dict]:
    return [m for f in findings for m in f["members"]]


def test_feature_family_strips_the_trailing_numeric_periods() -> None:
    """The family rule is textual and deterministic (R2.1)."""
    assert compiler.feature_family("ema_24") == "ema"
    assert compiler.feature_family("ema_288") == "ema"
    assert compiler.feature_family("bb_upper_20") == "bb_upper"
    assert compiler.feature_family("donchian_high_48") == "donchian_high"
    assert compiler.feature_family("donchian_high_prev_48") == "donchian_high_prev"
    assert compiler.feature_family("sep_ema_12_60") == "sep_ema"
    assert compiler.feature_family("close") == "close"
    assert compiler.feature_family("my_custom_feature") == "my_custom_feature"


def test_scan_aggregates_by_family_operator_and_alias() -> None:
    """One finding per (family, operator, alias, side) instead of one per column."""
    table = _sample_table()
    findings = compiler.scan_constant_features(features.list_features(), table)

    assert findings, "the sample must produce findings"
    for finding in findings:
        assert finding["family"], "every finding names its feature family"
        assert finding["op"] in {"gt", "gte", "lt", "lte", "eq", "ne"}
        assert finding["alias"] in {"open", "high", "low", "close"}
        assert finding["feature_side"] in {"left", "right"}
        assert finding["always"] in {"true", "false"}
        assert finding["constant"] is (finding["always"] == "true")
        assert finding["severity"] in {"dead", "trivial"}
        assert finding["n_members"] == len(finding["members"]) >= 1
        assert finding["n_valid"] >= compiler.CONSTANT_SCAN_MIN_ROWS
        for member in finding["members"]:
            assert member["op"] == finding["op"]
            assert member["always"] == finding["always"]
            assert member["constant"] is (member["always"] == "true")
            assert member["severity"] == finding["severity"]
            assert member["n_valid"] >= compiler.CONSTANT_SCAN_MIN_ROWS
            feature = (
                member["left"]
                if member["left"] not in {"open", "high", "low", "close"}
                else member["right"]
            )
            assert compiler.feature_family(feature) == finding["family"]

    total = sum(f["n_members"] for f in findings)
    assert total > 500, "the sample must still find plenty of constant comparisons"
    assert len(findings) * 4 < total, "the output must be aggregated, not flat"


def test_scan_keeps_every_raw_comparison_in_the_member_lists() -> None:
    """Aggregation must not drop or alter a single comparison."""
    reg = features.list_features()
    table = _sample_table()
    findings = compiler.scan_constant_features(reg, table)

    got = {(m["left"], m["op"], m["right"]) for m in _members(findings)}
    assert got == _raw_constant_comparisons(reg, table)


def test_scan_keeps_the_keys_the_doctor_check_reads() -> None:
    """The pre-aggregation consumer keeps working on the aggregated findings."""
    table = _sample_table()
    findings = compiler.scan_constant_features(features.list_features(), table)
    for finding in findings:
        assert "left" in finding and "right" in finding and "op" in finding
        assert finding["severity"] in {"dead", "trivial"}
        assert isinstance(finding["constant"], bool)


def test_live_breakout_comparisons_are_not_reported_as_dead() -> None:
    """`close > bb_upper` and `high > donchian_high_prev` can fire; never dead."""
    table = _sample_table()
    findings = compiler.scan_constant_features(features.list_features(), table)

    dead = {
        (m["left"], m["op"], m["right"])
        for f in findings if f["severity"] == "dead"
        for m in f["members"]
    }
    assert ("close", "gt", "bb_upper_20") not in dead
    assert ("close", "gt", "bb_upper_60") not in dead
    assert ("high", "gt", "donchian_high_prev_48") not in dead
    assert ("close", "gt", "donchian_high_prev_48") not in dead

    dead_groups = [
        f for f in findings
        if f["severity"] == "dead"
        and f["alias"] == "close"
        and f["family"] in {"bb_upper", "donchian_high_prev"}
    ]
    assert dead_groups == []


def test_whitelist_entry_without_a_reason_is_rejected() -> None:
    """A whitelist entry without a reason is a silent hole; reject it."""
    with pytest.raises(ValueError):
        compiler.validate_constant_scan_whitelist({"close|gt|donchian_high_48": {}})
    with pytest.raises(ValueError):
        compiler.validate_constant_scan_whitelist({"close|gt|donchian_high_48": {"reason": "  "}})
    with pytest.raises(ValueError):
        compiler.validate_constant_scan_whitelist({"close|gt|donchian_high_48": "because"})


def test_whitelist_entry_with_a_reason_is_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    """A documented entry passes validation and hides its comparison."""
    monkeypatch.setitem(
        compiler.CONSTANT_SCAN_WHITELIST,
        "close|gt|donchian_high_48",
        {"reason": "the channel contains the current bar, so the leaf is dead by design"},
    )
    compiler.validate_constant_scan_whitelist()

    table = _sample_table()
    findings = compiler.scan_constant_features(features.list_features(), table)
    triples = {(m["left"], m["op"], m["right"]) for m in _members(findings)}
    assert ("close", "gt", "donchian_high_48") not in triples


def test_scan_rejects_an_invalid_whitelist(monkeypatch: pytest.MonkeyPatch) -> None:
    """The scan enforces the whitelist shape before it does any work."""
    monkeypatch.setitem(compiler.CONSTANT_SCAN_WHITELIST, "close|gt|donchian_high_48", {})
    with pytest.raises(ValueError):
        compiler.scan_constant_features(features.list_features(), _sample_table())


def test_import_validates_the_whitelist(tmp_path: Path) -> None:
    """Importing a module whose whitelist entry has no reason fails loudly."""
    source = Path(compiler.__file__).read_text(encoding="utf-8")
    broken = source.replace(
        "CONSTANT_SCAN_WHITELIST: dict[str, dict[str, str]] = {}",
        'CONSTANT_SCAN_WHITELIST: dict[str, dict[str, str]] = {"close|gt|donchian_high_48": {}}',
    )
    assert broken != source, "the whitelist literal must still look like this"

    path = tmp_path / "broken_compiler.py"
    path.write_text(broken, encoding="utf-8")
    spec = importlib.util.spec_from_file_location("vega_compiler_broken", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    with pytest.raises(ValueError):
        spec.loader.exec_module(module)
