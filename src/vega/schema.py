"""Declarative strategy YAML parser and strict validator."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Any

import yaml

from vega.errors import (
    BadOp,
    ForbiddenField,
    MissingExit,
    MissingHypothesis,
    OrphanExit,
    UnitMismatch,
    UnknownFeature,
    UnknownKey,
    YamlRejected,
)

MAX_YAML_BYTES = 32_768
MAX_YAML_DEPTH = 16
NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_]{0,47}\Z")

TOP_KEYS = {"name", "timeframe_minutes", "hypothesis", "entry", "exit"}
SIDE_KEYS = {"long", "short"}
HYPOTHESIS_KEYS = {"structure", "break_condition"}
COMBINATOR_KEYS = {"all", "any", "not"}
LEAF_KEYS = {"feature", "op", "value", "ref", "tf"}
ALL_COND_KEYS = COMBINATOR_KEYS | LEAF_KEYS
NUMERIC_OPS = {"eq", "ne", "gt", "gte", "lt", "lte"}
BOOL_OPS = {"eq", "ne"}

FORBIDDEN_PREFIXES = (
    "stop_loss",
    "take_profit",
    "max_holding",
    "timeout",
    "cost",
    "commission",
    "slippage",
    "spread",
    "fee",
)

PRICE_ALIASES = frozenset({"open", "high", "low", "close"})
SCALE_DEPENDENT_UNITS = frozenset({"price", "price_delta"})

#: Units with a provable value range; a constant outside it is a dead leaf.
UNIT_BOUNDS: dict[str, tuple[float, float]] = {
    "osc100": (0.0, 100.0),
    "osc100_neg": (-100.0, 0.0),
}

#: Units with a natural lower bound of zero and no upper bound.
UNIT_MINIMUM: dict[str, float] = {
    "vol_ratio": 0.0,
    "vol_regime": 0.0,
    "band_width": 0.0,
}


@dataclass(frozen=True)
class FeatureSpec:
    """Feature metadata entry used by schema, compiler, and features."""

    name: str
    source: str
    timeframe: str | int
    kind: str
    unit: str
    warmup_bars: int
    enabled: bool = True
    description: str = ""
    module: str | None = None
    params: dict[str, Any] | None = None
    #: Measured number of bars the feature needs before its value has converged
    #: (R4).  Metadata only: it never enters ``feature_signature`` and never
    #: changes ``feature_set_id``.
    converge_bars: int | None = None


@dataclass(frozen=True)
class Hypothesis:
    structure: str
    break_condition: str


@dataclass(frozen=True)
class Strategy:
    name: str
    timeframe_minutes: int
    hypothesis: dict[str, Hypothesis | None]
    entry: dict[str, dict[str, Any] | None]
    exit: dict[str, dict[str, Any] | None]
    raw: dict[str, Any]


def _join_path(base: str, key: str | int) -> str:
    if isinstance(key, int):
        return f"{base}[{key}]"
    return f"{base}.{key}" if base else key


def _is_forbidden_key(key: str) -> bool:
    if key == "execution":
        return True
    return any(key.startswith(prefix) for prefix in FORBIDDEN_PREFIXES)


def _strict_load_yaml(yaml_text: str) -> dict[str, Any]:
    if not isinstance(yaml_text, str):
        raise YamlRejected("Strategy YAML must be a string", path="")
    if len(yaml_text.encode("utf-8")) > MAX_YAML_BYTES:
        raise YamlRejected(f"YAML exceeds {MAX_YAML_BYTES} UTF-8 bytes", path="")

    try:
        loader = yaml.SafeLoader(yaml_text)
    except yaml.YAMLError as exc:
        raise YamlRejected(f"Invalid YAML: {exc}", path="") from exc

    def _read_event() -> yaml.Event:
        try:
            return loader.get_event()
        except yaml.YAMLError as exc:
            raise YamlRejected(f"Invalid YAML: {exc}", path="") from exc

    def _peek_event() -> yaml.Event:
        try:
            return loader.peek_event()
        except yaml.YAMLError as exc:
            raise YamlRejected(f"Invalid YAML: {exc}", path="") from exc

    def _construct_scalar(ev: yaml.ScalarEvent, path: str) -> Any:
        if ev.anchor is not None:
            raise YamlRejected("YAML anchors are forbidden", path=path)
        tag = ev.tag
        if tag is None:
            tag = loader.resolve(yaml.ScalarNode, ev.value, ev.implicit)
        if not tag.startswith("tag:yaml.org,2002:"):
            raise YamlRejected(f"Unsupported YAML tag: {tag}", path=path)
        node = yaml.ScalarNode(tag, ev.value, ev.start_mark, ev.end_mark, ev.style)
        try:
            val = loader.construct_object(node, deep=True)
        except yaml.YAMLError as exc:
            raise YamlRejected(f"Invalid YAML scalar: {exc}", path=path) from exc
        if isinstance(val, float) and not math.isfinite(val):
            raise YamlRejected("Non-finite float (NaN/Inf) is forbidden", path=path)
        return val

    def _parse_node(path: str, depth: int) -> Any:
        ev = _read_event()
        if isinstance(ev, yaml.AliasEvent):
            raise YamlRejected("YAML aliases are forbidden", path=path)
        if getattr(ev, "anchor", None) is not None:
            raise YamlRejected("YAML anchors are forbidden", path=path)

        if isinstance(ev, yaml.ScalarEvent):
            return _construct_scalar(ev, path)

        if isinstance(ev, yaml.SequenceStartEvent):
            next_depth = depth + 1
            if next_depth > MAX_YAML_DEPTH:
                raise YamlRejected(f"YAML nesting depth exceeds {MAX_YAML_DEPTH}", path=path)
            items: list[Any] = []
            idx = 0
            while not isinstance(_peek_event(), yaml.SequenceEndEvent):
                items.append(_parse_node(_join_path(path, idx), next_depth))
                idx += 1
            _read_event()  # consume SequenceEndEvent
            return items

        if isinstance(ev, yaml.MappingStartEvent):
            next_depth = depth + 1
            if next_depth > MAX_YAML_DEPTH:
                raise YamlRejected(f"YAML nesting depth exceeds {MAX_YAML_DEPTH}", path=path)
            mapping: dict[str, Any] = {}
            while not isinstance(_peek_event(), yaml.MappingEndEvent):
                key_ev = _read_event()
                if isinstance(key_ev, yaml.AliasEvent):
                    raise YamlRejected("YAML aliases are forbidden", path=path)
                if not isinstance(key_ev, yaml.ScalarEvent):
                    raise YamlRejected("Mapping keys must be scalars", path=path)
                key = _construct_scalar(key_ev, path)
                if not isinstance(key, str):
                    raise YamlRejected("Mapping keys must be strings", path=path)
                child_path = _join_path(path, key)
                if key in mapping:
                    raise YamlRejected(f"Duplicate key '{key}'", path=child_path)
                mapping[key] = _parse_node(child_path, next_depth)
            _read_event()  # consume MappingEndEvent
            return mapping

        raise YamlRejected("Unexpected YAML structure", path=path)

    first = _read_event()  # StreamStartEvent
    assert isinstance(first, yaml.StreamStartEvent)
    if isinstance(_peek_event(), yaml.StreamEndEvent):
        raise YamlRejected("Empty YAML document", path="")

    doc_start = _read_event()
    if not isinstance(doc_start, yaml.DocumentStartEvent):
        raise YamlRejected("Expected YAML document", path="")
    if isinstance(_peek_event(), yaml.DocumentEndEvent):
        raise YamlRejected("Empty YAML document", path="")

    root = _parse_node("", depth=0)
    doc_end = _read_event()
    if not isinstance(doc_end, yaml.DocumentEndEvent):
        raise YamlRejected("Invalid YAML document end", path="")
    if not isinstance(_peek_event(), yaml.StreamEndEvent):
        raise YamlRejected("Multiple YAML documents are forbidden", path="")

    if not isinstance(root, dict):
        raise YamlRejected("Strategy YAML root must be a mapping", path="")
    return root


def _scan_keys(node: Any, path: str, allowed_here: set[str] | None) -> None:
    if isinstance(node, list):
        for i, item in enumerate(node):
            _scan_keys(item, _join_path(path, i), allowed_here)
        return
    if not isinstance(node, dict):
        return

    for k, v in node.items():
        child_path = _join_path(path, k)
        if _is_forbidden_key(k):
            raise ForbiddenField(f"Forbidden field '{k}'", path=child_path)
        if allowed_here is not None and k not in allowed_here:
            raise UnknownKey(f"Unknown key '{k}'", path=child_path)

        if path == "":
            next_allowed = SIDE_KEYS if k in {"hypothesis", "entry", "exit"} else None
        elif path == "hypothesis" and k in SIDE_KEYS:
            next_allowed = HYPOTHESIS_KEYS
        elif path in {"entry", "exit"} and k in SIDE_KEYS:
            next_allowed = ALL_COND_KEYS
        elif k in {"all", "any", "not"}:
            next_allowed = ALL_COND_KEYS
        else:
            next_allowed = None
        _scan_keys(v, child_path, next_allowed)


def _spec_supports_tf(spec: FeatureSpec, tf_minutes: int) -> bool:
    tf = str(spec.timeframe)
    return tf == "both" or tf == str(tf_minutes)


def _resolve_feature(
    name: Any,
    eff_tf: int,
    reg_map: dict[str, FeatureSpec],
    path: str,
) -> FeatureSpec:
    if not isinstance(name, str) or not name:
        raise UnknownFeature("Feature name must be a non-empty string", path=path)
    if name in PRICE_ALIASES:
        return FeatureSpec(
            name=name,
            source="builtin",
            timeframe="both",
            kind="value",
            unit="price",
            warmup_bars=0,
            enabled=True,
        )
    spec = reg_map.get(name)
    if spec is None or not spec.enabled or not _spec_supports_tf(spec, eff_tf):
        raise UnknownFeature(f"Unknown or unavailable feature '{name}' for {eff_tf}m", path=path)
    return spec


def _validate_condition(
    node: Any,
    path: str,
    strategy_tf: int,
    reg_map: dict[str, FeatureSpec],
) -> None:
    if not isinstance(node, dict) or not node:
        raise YamlRejected("Condition must be a non-empty mapping", path=path)

    has_comb = [k for k in COMBINATOR_KEYS if k in node]
    has_leaf = [k for k in LEAF_KEYS if k in node]
    if has_comb and has_leaf:
        raise YamlRejected("Condition cannot mix combinators and leaf fields", path=path)

    if has_comb:
        if len(has_comb) != 1:
            raise YamlRejected("Condition combinator must have exactly one of all/any/not", path=path)
        comb = has_comb[0]
        comb_path = _join_path(path, comb)
        val = node[comb]
        if comb in {"all", "any"}:
            if not isinstance(val, list) or len(val) == 0:
                raise YamlRejected(f"'{comb}' must be a non-empty list", path=comb_path)
            for i, child in enumerate(val):
                _validate_condition(child, _join_path(comb_path, i), strategy_tf, reg_map)
        else:
            _validate_condition(val, comb_path, strategy_tf, reg_map)
        return

    # Leaf validation
    if "feature" not in node:
        raise YamlRejected("Leaf condition missing 'feature'", path=path)
    if "op" not in node:
        raise YamlRejected("Leaf condition missing 'op'", path=path)
    has_value = "value" in node
    has_ref = "ref" in node
    if has_value == has_ref:
        raise YamlRejected("Leaf condition must define exactly one of 'value' or 'ref'", path=path)

    eff_tf = strategy_tf
    if "tf" in node:
        tf_val = node["tf"]
        tf_path = _join_path(path, "tf")
        if isinstance(tf_val, bool) or tf_val != 60 or strategy_tf != 5:
            raise YamlRejected("'tf: 60' is only valid inside a 5m strategy", path=tf_path)
        eff_tf = 60

    feat_spec = _resolve_feature(node["feature"], eff_tf, reg_map, _join_path(path, "feature"))
    ref_spec: FeatureSpec | None = None
    if has_ref:
        ref_spec = _resolve_feature(node["ref"], eff_tf, reg_map, _join_path(path, "ref"))

    op = node["op"]
    op_path = _join_path(path, "op")
    if not isinstance(op, str) or op not in NUMERIC_OPS:
        raise BadOp(f"Invalid operator '{op}'", path=op_path)
    if feat_spec.kind == "bool" and op not in BOOL_OPS:
        raise BadOp(f"Boolean feature '{feat_spec.name}' only supports eq/ne, got '{op}'", path=op_path)

    if has_value:
        val = node["value"]
        val_path = _join_path(path, "value")
        if feat_spec.kind == "bool":
            if not isinstance(val, bool):
                raise UnitMismatch(f"Boolean feature '{feat_spec.name}' requires boolean value", path=val_path)
        else:
            if isinstance(val, bool) or not isinstance(val, (int, float)) or not math.isfinite(val):
                raise UnitMismatch(f"Numeric feature '{feat_spec.name}' requires finite number", path=val_path)
            if feat_spec.unit in SCALE_DEPENDENT_UNITS:
                # A price *difference* has a natural zero (no change), so
                # comparing it against 0 is dimensionally safe; every other
                # constant would mix scales across the 21 instruments.
                zero_is_safe = feat_spec.unit == "price_delta" and float(val) == 0.0
                if not zero_is_safe:
                    raise UnitMismatch(
                        f"Scale-dependent unit '{feat_spec.unit}' cannot be compared against a constant",
                        path=val_path,
                    )
            _check_constant_in_unit_range(feat_spec, float(val), val_path)
    else:
        assert ref_spec is not None
        ref_path = _join_path(path, "ref")
        if feat_spec.kind != ref_spec.kind or feat_spec.unit != ref_spec.unit:
            raise UnitMismatch(
                f"Unit/kind mismatch between '{feat_spec.name}' ({feat_spec.kind}/{feat_spec.unit}) "
                f"and '{ref_spec.name}' ({ref_spec.kind}/{ref_spec.unit})",
                path=ref_path,
            )


def _check_constant_in_unit_range(spec: FeatureSpec, value: float, path: str) -> None:
    """Reject constants that fall outside the unit's provable value range."""
    bounds = UNIT_BOUNDS.get(spec.unit)
    if bounds is not None:
        low, high = bounds
        if not (low <= value <= high):
            raise UnitMismatch(
                f"Constant {value} is outside the value range of unit '{spec.unit}' "
                f"([{low}, {high}]) for feature '{spec.name}'",
                path=path,
            )
        return
    minimum = UNIT_MINIMUM.get(spec.unit)
    if minimum is not None and value < minimum:
        raise UnitMismatch(
            f"Constant {value} is below the minimum of unit '{spec.unit}' ({minimum}) "
            f"for feature '{spec.name}'",
            path=path,
        )


def parse(yaml_text: str, registry: list[FeatureSpec]) -> Strategy:
    """Parse and strictly validate a declarative strategy YAML string."""
    raw = _strict_load_yaml(yaml_text)
    _scan_keys(raw, "", TOP_KEYS)

    # Top-level scalars
    name = raw.get("name")
    if not isinstance(name, str) or not NAME_RE.match(name):
        raise YamlRejected("Invalid strategy 'name'", path="name")

    tf = raw.get("timeframe_minutes")
    if isinstance(tf, bool) or not isinstance(tf, int) or tf not in (5, 60):
        raise YamlRejected("'timeframe_minutes' must be the integer 5 or 60", path="timeframe_minutes")

    for section in ("hypothesis", "entry", "exit"):
        if not isinstance(raw.get(section), dict):
            raise YamlRejected(f"'{section}' must be a mapping", path=section)

    hyp_raw: dict[str, Any] = raw["hypothesis"]
    entry_raw: dict[str, Any] = raw["entry"]
    exit_raw: dict[str, Any] = raw["exit"]

    hypotheses: dict[str, Hypothesis | None] = {"long": None, "short": None}
    entries: dict[str, dict[str, Any] | None] = {"long": None, "short": None}
    exits: dict[str, dict[str, Any] | None] = {"long": None, "short": None}

    for side in ("long", "short"):
        en_node = entry_raw.get(side)
        ex_node = exit_raw.get(side)
        hy_node = hyp_raw.get(side)

        if en_node is not None and hy_node is None:
            raise MissingHypothesis(f"Missing hypothesis for enabled side '{side}'", path=f"hypothesis.{side}")
        if en_node is None and hy_node is not None:
            raise YamlRejected(f"Disabled side '{side}' must have hypothesis: null", path=f"hypothesis.{side}")
        if hy_node is not None:
            if not isinstance(hy_node, dict):
                raise YamlRejected(f"hypothesis.{side} must be a mapping", path=f"hypothesis.{side}")
            for field_name in ("structure", "break_condition"):
                f_val = hy_node.get(field_name)
                if not isinstance(f_val, str) or not f_val.strip():
                    raise YamlRejected(
                        f"hypothesis.{side}.{field_name} must be a non-empty string",
                        path=f"hypothesis.{side}.{field_name}",
                    )
            hypotheses[side] = Hypothesis(
                structure=hy_node["structure"],
                break_condition=hy_node["break_condition"],
            )

        if en_node is not None and ex_node is None:
            raise MissingExit(f"Missing exit for enabled side '{side}'", path=f"exit.{side}")
        if en_node is None and ex_node is not None:
            raise OrphanExit(f"Orphan exit for disabled side '{side}'", path=f"exit.{side}")

        entries[side] = en_node
        exits[side] = ex_node

    if entries["long"] is None and entries["short"] is None:
        raise YamlRejected("At least one entry direction must be enabled", path="entry")

    reg_map = {spec.name: spec for spec in registry}
    for section_name, section_map in (("entry", entry_raw), ("exit", exit_raw)):
        for side in section_map:
            node = section_map[side]
            if node is not None:
                _validate_condition(node, f"{section_name}.{side}", tf, reg_map)

    return Strategy(
        name=name,
        timeframe_minutes=tf,
        hypothesis=hypotheses,
        entry=entries,
        exit=exits,
        raw=raw,
    )
