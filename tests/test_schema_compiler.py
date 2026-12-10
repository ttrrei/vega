from __future__ import annotations

import numpy as np
import pandas as pd
import pytest

from vega.compiler import compile as compile_strategy
from vega.errors import (
    BadOp,
    ForbiddenField,
    Missing1h,
    MissingExit,
    MissingHypothesis,
    OrphanExit,
    UnitMismatch,
    UnknownFeature,
    UnknownKey,
    YamlRejected,
)
from vega.schema import FeatureSpec, parse


def _registry() -> list[FeatureSpec]:
    return [
        FeatureSpec(
            name="ema_12",
            source="talib",
            timeframe="both",
            kind="value",
            unit="price",
            warmup_bars=11,
            enabled=True,
            description="12-period EMA of mid close",
        ),
        FeatureSpec(
            name="sma_24",
            source="talib",
            timeframe="both",
            kind="value",
            unit="price",
            warmup_bars=23,
            enabled=True,
            description="24-period SMA of mid close",
        ),
        FeatureSpec(
            name="rsi_12",
            source="talib",
            timeframe="both",
            kind="value",
            unit="osc100",
            warmup_bars=12,
            enabled=True,
            description="12-period RSI",
        ),
        FeatureSpec(
            name="adx_24",
            source="talib",
            timeframe="both",
            kind="value",
            unit="osc100",
            warmup_bars=47,
            enabled=True,
            description="24-period ADX",
        ),
        FeatureSpec(
            name="is_squeeze",
            source="builtin",
            timeframe="5",
            kind="bool",
            unit="bool",
            warmup_bars=20,
            enabled=True,
            description="Boolean squeeze flag",
        ),
        FeatureSpec(
            name="disabled_feat",
            source="talib",
            timeframe="5",
            kind="value",
            unit="osc100",
            warmup_bars=5,
            enabled=False,
            description="Disabled feature",
        ),
    ]


VALID_YAML = """
name: trend_break_01
timeframe_minutes: 5
hypothesis:
  long:
    structure: "Close rises above EMA 12 and SMA 24"
    break_condition: "Close drops back below EMA 12"
  short: null
entry:
  long:
    all:
      - {feature: close, op: gt, ref: ema_12}
      - {feature: rsi_12, op: gte, value: 55}
  short: null
exit:
  long:
    any:
      - {feature: close, op: lt, ref: ema_12}
  short: null
"""


def test_parse_valid_strategy() -> None:
    strat = parse(VALID_YAML, _registry())
    assert strat.name == "trend_break_01"
    assert strat.timeframe_minutes == 5
    assert strat.entry["long"] is not None
    assert strat.entry["short"] is None
    assert strat.exit["long"] is not None
    assert strat.hypothesis["long"] is not None


@pytest.mark.parametrize(
    "bad_yaml, expected_exc, expected_path",
    [
        # Forbidden fields at arbitrary depth
        (
            VALID_YAML + "execution:\n  stop_loss_pct: 0.02\n",
            ForbiddenField,
            "execution",
        ),
        (
            VALID_YAML.replace(
                "value: 55}",
                "value: 55}\n      - {feature: rsi_12, op: lt, value: 10, stop_loss_pct: 0.02}",
            ),
            ForbiddenField,
            "entry.long.all[2].stop_loss_pct",
        ),
        # Unknown keys (including held_for)
        (
            VALID_YAML.replace("value: 55}", "value: 55, held_for: 3}"),
            UnknownKey,
            "entry.long.all[1].held_for",
        ),
        (
            VALID_YAML + "extra_top: 1\n",
            UnknownKey,
            "extra_top",
        ),
        # Unknown or disabled feature
        (
            VALID_YAML.replace("rsi_12", "no_such_feat"),
            UnknownFeature,
            "entry.long.all[1].feature",
        ),
        (
            VALID_YAML.replace("rsi_12", "disabled_feat"),
            UnknownFeature,
            "entry.long.all[1].feature",
        ),
        # Missing / orphan exit / hypothesis
        (
            VALID_YAML.replace("  long:\n    any:\n      - {feature: close, op: lt, ref: ema_12}", "  long: null"),
            MissingExit,
            "exit.long",
        ),
    ],
)
def test_parse_errors_selected(bad_yaml: str, expected_exc: type[Exception], expected_path: str) -> None:
    with pytest.raises(expected_exc) as exc_info:
        parse(bad_yaml, _registry())
    assert exc_info.value.path == expected_path  # type: ignore[attr-defined]


def test_parse_missing_hypothesis_and_orphan_exit() -> None:
    no_hyp = VALID_YAML.replace(
        '  long:\n    structure: "Close rises above EMA 12 and SMA 24"\n    break_condition: "Close drops back below EMA 12"',
        "  long: null",
    )
    with pytest.raises(MissingHypothesis) as e1:
        parse(no_hyp, _registry())
    assert e1.value.path == "hypothesis.long"

    orphan = """
name: orphan_01
timeframe_minutes: 5
hypothesis:
  long: {structure: "s", break_condition: "b"}
  short: null
entry:
  long: {feature: rsi_12, op: gt, value: 50}
  short: null
exit:
  long: {feature: rsi_12, op: lt, value: 40}
  short: {feature: rsi_12, op: gt, value: 60}
"""
    with pytest.raises(OrphanExit) as e2:
        parse(orphan, _registry())
    assert e2.value.path == "exit.short"


def test_parse_unit_mismatch_and_bad_op() -> None:
    # price unit compared to constant value -> UnitMismatch at .value
    price_const = VALID_YAML.replace("ref: ema_12", "value: 1.1050")
    with pytest.raises(UnitMismatch) as e1:
        parse(price_const, _registry())
    assert e1.value.path == "entry.long.all[0].value"

    # ref with mismatched unit -> UnitMismatch at .ref
    unit_ref = VALID_YAML.replace("ref: ema_12", "ref: rsi_12")
    with pytest.raises(UnitMismatch) as e2:
        parse(unit_ref, _registry())
    assert e2.value.path == "entry.long.all[0].ref"

    # bool feature with gt -> BadOp at .op
    bool_bad_op = """
name: bool_op_01
timeframe_minutes: 5
hypothesis:
  long: {structure: "s", break_condition: "b"}
  short: null
entry:
  long: {feature: is_squeeze, op: gt, value: true}
  short: null
exit:
  long: {feature: is_squeeze, op: eq, value: false}
  short: null
"""
    with pytest.raises(BadOp) as e3:
        parse(bool_bad_op, _registry())
    assert e3.value.path == "entry.long.op"

    # bool feature with numeric constant -> UnitMismatch at .value
    bool_num_val = bool_bad_op.replace("op: gt, value: true", "op: eq, value: 1")
    with pytest.raises(UnitMismatch) as e4:
        parse(bool_num_val, _registry())
    assert e4.value.path == "entry.long.value"


def test_parse_strict_yaml_violations() -> None:
    # Duplicate key
    dup_yaml = VALID_YAML + "name: dup_name\n"
    with pytest.raises(YamlRejected) as e_dup:
        parse(dup_yaml, _registry())
    assert e_dup.value.path == "name"

    # Anchor / alias
    anchor_yaml = VALID_YAML.replace("value: 55", "value: &v 55")
    with pytest.raises(YamlRejected):
        parse(anchor_yaml, _registry())

    # NaN / Inf
    nan_yaml = VALID_YAML.replace("value: 55", "value: .nan")
    with pytest.raises(YamlRejected) as e_nan:
        parse(nan_yaml, _registry())
    assert e_nan.value.path == "entry.long.all[1].value"

    # Oversized > 32768 UTF-8 bytes
    huge = VALID_YAML + "# " + ("a" * 33000)
    with pytest.raises(YamlRejected) as e_size:
        parse(huge, _registry())
    assert e_size.value.path == ""

    # Nesting depth > 16
    nested = "{feature: rsi_12, op: gt, value: 50}"
    for _ in range(16):
        nested = f"{{not: {nested}}}"
    deep_yaml = f"""
name: deep_01
timeframe_minutes: 5
hypothesis:
  long: {{structure: "s", break_condition: "b"}}
  short: null
entry:
  long: {nested}
  short: null
exit:
  long: {{feature: rsi_12, op: lt, value: 40}}
  short: null
"""
    with pytest.raises(YamlRejected):
        parse(deep_yaml, _registry())

    # Trailing newline in name rejected
    bad_name = VALID_YAML.replace("name: trend_break_01", 'name: "trend_break_01\\n"')
    with pytest.raises(YamlRejected) as e_name:
        parse(bad_name, _registry())
    assert e_name.value.path == "name"


def test_compile_kleene_three_valued_logic_with_nan_warmup() -> None:
    # not(rsi_12 < 30) MUST be False (unknown) when rsi_12 is NaN!
    yaml_text = """
name: kleene_test
timeframe_minutes: 5
hypothesis:
  long: {structure: "s", break_condition: "b"}
  short: null
entry:
  long:
    not: {feature: rsi_12, op: lt, value: 30}
  short: null
exit:
  long:
    all:
      - {feature: rsi_12, op: lt, value: 50}
      - {feature: adx_24, op: gt, value: 20}
  short: null
"""
    strat = parse(yaml_text, _registry())
    feats = pd.DataFrame({
        "time": pd.date_range("2024-01-02T10:00:00Z", periods=4, freq="5min", tz="UTC"),
        "mid_c": [1.0, 1.0, 1.0, 1.0],
        # bar 0: NaN -> not(NaN) = unknown -> False
        # bar 1: 25 < 30 is True -> not(True) = False
        # bar 2: 40 < 30 is False -> not(False) = True
        # bar 3: 60 < 30 is False -> not(False) = True
        "rsi_12": [np.nan, 25.0, 40.0, 60.0],
        # exit all:
        # bar 0: NaN & NaN -> False
        # bar 1: True & False(15>20) -> False
        # bar 2: True & NaN -> unknown -> False
        # bar 3: False(60<50) & True(25>20) -> False
        "adx_24": [np.nan, 15.0, np.nan, 25.0],
    })
    sigs = compile_strategy(strat, feats)
    assert list(sigs.entry_long) == [False, False, True, True]
    assert list(sigs.exit_long) == [False, False, False, False]

    # Verify any(True, NaN) == True and all(False, NaN) == False (via not(any(...)))
    yaml_any = yaml_text.replace("    all:", "    any:")
    strat_any = parse(yaml_any, _registry())
    sigs_any = compile_strategy(strat_any, feats)
    # bar 2: (40 < 30 -> False) OR (NaN > 20 -> unknown) -> unknown -> False
    # Wait: make bar 2 rsi_12 = 40 < 50 (True) OR adx_24 = NaN (unknown) -> True!
    assert list(sigs_any.exit_long) == [False, True, True, True]


def test_compile_1h_alignment_and_missing_1h_error() -> None:
    yaml_1h = """
name: mtf_01
timeframe_minutes: 5
hypothesis:
  long: {structure: "s", break_condition: "b"}
  short: null
entry:
  long:
    all:
      - {feature: rsi_12, op: gt, value: 50}
      - {feature: adx_24, tf: 60, op: gte, value: 25}
  short: null
exit:
  long: {feature: rsi_12, op: lt, value: 40}
  short: null
"""
    strat = parse(yaml_1h, _registry())

    feats_5m = pd.DataFrame({
        "time": pd.to_datetime([
            "2024-01-02T08:30:00Z",  # within first 1h -> unknown
            "2024-01-02T10:00:00Z",  # sees 09:00 1h (adx=30)
            "2024-01-02T10:55:00Z",  # sees 09:00 1h (adx=30), NOT 10:00
            "2024-01-02T11:00:00Z",  # sees 10:00 1h (adx=10)
        ], utc=True),
        "rsi_12": [60.0, 60.0, 60.0, 60.0],
    })
    feats_1h = pd.DataFrame({
        "time": pd.to_datetime([
            "2024-01-02T08:00:00Z",
            "2024-01-02T09:00:00Z",
            "2024-01-02T10:00:00Z",
            "2024-01-02T11:00:00Z",
        ], utc=True),
        "adx_24": [40.0, 30.0, 10.0, 50.0],
    })

    with pytest.raises(Missing1h):
        compile_strategy(strat, feats_5m, feats_1h=None)

    sigs = compile_strategy(strat, feats_5m, feats_1h=feats_1h)
    assert list(sigs.entry_long) == [False, True, True, False]

    # Gap case: 10:00 1h row missing -> 11:00 5m sees 09:00 1h (adx=30)
    feats_1h_gap = feats_1h.drop(index=2).reset_index(drop=True)
    sigs_gap = compile_strategy(strat, feats_5m, feats_1h=feats_1h_gap)
    assert list(sigs_gap.entry_long) == [False, True, True, True]


def _value_yaml(condition: str, feature: str = "rsi_12") -> str:
    return f"""
name: unit_range_probe
timeframe_minutes: 5
hypothesis:
  long: {{structure: "s", break_condition: "b"}}
  short: null
entry:
  long: {condition}
  short: null
exit:
  long: {{feature: {feature}, op: lt, value: 50}}
  short: null
"""


def test_parse_rejects_constants_outside_the_unit_range() -> None:
    """A constant outside its unit's range can never fire (A2)."""
    registry = _registry() + [
        FeatureSpec(
            name="willr_12", source="talib", timeframe="both", kind="value",
            unit="osc100_neg", warmup_bars=11, enabled=True, description="WILLR",
        ),
        FeatureSpec(
            name="macd_hist_12_26_9", source="talib", timeframe="both", kind="value",
            unit="price_delta", warmup_bars=33, enabled=True, description="MACD histogram",
        ),
    ]

    # osc100 lives in [0, 100]
    with pytest.raises(UnitMismatch):
        parse(_value_yaml("{feature: rsi_12, op: gt, value: 150}"), registry)
    # osc100_neg lives in [-100, 0]: WILLR overbought is -20, oversold is -80
    with pytest.raises(UnitMismatch):
        parse(_value_yaml("{feature: willr_12, op: gt, value: 80}", feature="willr_12"), registry)
    # price_delta may be compared against zero (a difference has a natural zero)
    with pytest.raises(UnitMismatch):
        parse(_value_yaml("{feature: macd_hist_12_26_9, op: gt, value: 0.0001}"), registry)
    # price (a level) still may not be compared against any constant
    with pytest.raises(UnitMismatch):
        parse(_value_yaml("{feature: close, op: gt, value: 0}", feature="close"), registry)


def test_parse_accepts_zero_against_a_price_difference() -> None:
    """`macd_hist gt 0` is dimensionally safe and must be accepted (A2)."""
    registry = _registry() + [FeatureSpec(
        name="macd_hist_12_26_9", source="talib", timeframe="both", kind="value",
        unit="price_delta", warmup_bars=33, enabled=True, description="MACD histogram",
    )]
    strat = parse(_value_yaml("{feature: macd_hist_12_26_9, op: gt, value: 0}"), registry)
    assert strat.entry["long"] is not None


def test_compile_reports_leaf_trigger_rates() -> None:
    """Every leaf must report how often it can fire (A2)."""
    yaml_text = """
name: leaf_trigger_probe
timeframe_minutes: 5
hypothesis:
  long: {structure: "s", break_condition: "b"}
  short: null
entry:
  long:
    all:
      - {feature: rsi_12, op: gt, value: 30}
      - {feature: close, op: gt, ref: ema_12}
  short: null
exit:
  long:
    any:
      - {feature: rsi_12, op: lt, value: 50}
  short: null
"""
    strat = parse(yaml_text, _registry())
    feats = pd.DataFrame({
        "time": pd.date_range("2024-01-02T10:00:00Z", periods=4, freq="5min", tz="UTC"),
        "mid_c": [1.0, 1.1, 1.2, 1.3],
        "ema_12": [1.0, 1.0, 1.2, 1.3],
        "rsi_12": [np.nan, 40.0, 20.0, 60.0],
    })
    diagnostics: list[dict] = []
    compile_strategy(strat, feats, diagnostics=diagnostics)

    by_path = {d["path"]: d for d in diagnostics}
    assert set(by_path) == {
        "entry.long.all[0]", "entry.long.all[1]", "exit.long.any[0]",
    }
    rsi_leaf = by_path["entry.long.all[0]"]
    assert rsi_leaf["feature"] == "rsi_12"
    assert rsi_leaf["op"] == "gt"
    assert rsi_leaf["value"] == 30.0
    assert rsi_leaf["n_valid"] == 3  # the NaN bar is not valid
    assert rsi_leaf["n_true"] == 2
    assert rsi_leaf["trigger_rate"] == pytest.approx(2 / 3)

    # A leaf that can never fire is visible as trigger_rate == 0
    dead = by_path["entry.long.all[1]"]
    assert dead["ref"] == "ema_12"
    assert dead["n_true"] == 1


def test_compile_diagnostics_respect_the_row_filter() -> None:
    """Trigger statistics must describe the rows the run trades on (A2)."""
    yaml_text = """
name: leaf_window_probe
timeframe_minutes: 5
hypothesis:
  long: {structure: "s", break_condition: "b"}
  short: null
entry:
  long: {feature: rsi_12, op: gt, value: 30}
  short: null
exit:
  long: {feature: rsi_12, op: lt, value: 50}
  short: null
"""
    strat = parse(yaml_text, _registry())
    feats = pd.DataFrame({
        "time": pd.date_range("2024-01-02T10:00:00Z", periods=4, freq="5min", tz="UTC"),
        "mid_c": [1.0, 1.1, 1.2, 1.3],
        "rsi_12": [40.0, 40.0, 20.0, 20.0],
    })
    diagnostics: list[dict] = []
    compile_strategy(
        strat, feats, diagnostics=diagnostics,
        row_filter=np.array([False, False, True, True]),
    )
    entry = next(d for d in diagnostics if d["path"] == "entry.long")
    assert entry["n_valid"] == 2
    assert entry["n_true"] == 0
