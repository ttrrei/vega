"""Pure Kleene three-valued strategy signal compiler."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Sequence

import numpy as np
import pandas as pd

from vega.engine import Signals
from vega.errors import Missing1h, MissingColumns
from vega.schema import PRICE_ALIASES, FeatureSpec, Strategy

PRICE_COLUMN_MAP = {
    "open": "mid_o",
    "high": "mid_h",
    "low": "mid_l",
    "close": "mid_c",
}


def _resolve_col_name(name: str) -> str:
    return PRICE_COLUMN_MAP[name] if name in PRICE_ALIASES else name


def _collect_1h_columns(node: dict[str, Any] | None, cols: set[str]) -> None:
    if node is None:
        return
    if "all" in node:
        for child in node["all"]:
            _collect_1h_columns(child, cols)
    elif "any" in node:
        for child in node["any"]:
            _collect_1h_columns(child, cols)
    elif "not" in node:
        _collect_1h_columns(node["not"], cols)
    elif node.get("tf") == 60:
        cols.add(_resolve_col_name(node["feature"]))
        if "ref" in node:
            cols.add(_resolve_col_name(node["ref"]))


def _align_1h_to_main(
    feats_main: pd.DataFrame,
    feats_1h: pd.DataFrame | None,
    needed_cols: set[str],
) -> pd.DataFrame | None:
    if not needed_cols:
        return None
    if feats_1h is None:
        raise Missing1h("Strategy uses tf: 60 but feats_1h was not provided")
    if "time" not in feats_1h.columns or "time" not in feats_main.columns:
        raise MissingColumns("Both main and 1h feature frames must contain 'time'")

    missing = [c for c in needed_cols if c not in feats_1h.columns]
    if missing:
        raise MissingColumns(f"1h feature table missing columns: {missing}")

    if len(feats_main) == 0:
        return pd.DataFrame({c: np.empty(0, dtype=np.float64) for c in needed_cols})
    if len(feats_1h) == 0:
        return pd.DataFrame({c: np.full(len(feats_main), np.nan, dtype=np.float64) for c in needed_cols})

    ordered_cols = sorted(needed_cols)
    df_1h = feats_1h[["time", *ordered_cols]].copy()
    df_1h["time"] = pd.to_datetime(df_1h["time"], utc=True)
    df_1h = df_1h.sort_values("time").reset_index(drop=True)

    # Shift feature values by +1 row so a 5m bar only sees the previous closed 1h bar.
    shifted = pd.DataFrame({"time": df_1h["time"]})
    for col in ordered_cols:
        shifted[col] = df_1h[col].shift(1).astype(np.float64)

    main_times = pd.DataFrame({"time": pd.to_datetime(feats_main["time"], utc=True)})
    aligned = pd.merge_asof(main_times, shifted, on="time", direction="backward")
    return aligned[ordered_cols]


def _eval_leaf(
    node: dict[str, Any],
    feats_main: pd.DataFrame,
    aligned_1h: pd.DataFrame | None,
    diagnostics: list[dict[str, Any]] | None = None,
    path: str = "",
    row_filter: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    frame = aligned_1h if node.get("tf") == 60 else feats_main
    assert frame is not None

    left_col = _resolve_col_name(node["feature"])
    if left_col not in frame.columns:
        raise MissingColumns(f"Missing feature column '{left_col}'")
    left = frame[left_col].to_numpy(dtype=np.float64, copy=False)
    op = node["op"]

    if "value" in node:
        val = node["value"]
        valid = np.isfinite(left)
        if isinstance(val, bool):
            left_bool = left != 0.0
            raw = (left_bool == val) if op == "eq" else (left_bool != val)
        else:
            fval = float(val)
            raw = _compare_arrays(left, fval, op)
        t_mask = valid & raw
        if diagnostics is not None:
            diagnostics.append(
                _leaf_diagnostic(path, node, left_col, valid, t_mask, None, float(val), row_filter)
            )
        return t_mask, valid & (~raw)

    right_col = _resolve_col_name(node["ref"])
    if right_col not in frame.columns:
        raise MissingColumns(f"Missing feature column '{right_col}'")
    right = frame[right_col].to_numpy(dtype=np.float64, copy=False)
    valid = np.isfinite(left) & np.isfinite(right)
    raw = _compare_arrays(left, right, op)
    t_mask = valid & raw
    if diagnostics is not None:
        diagnostics.append(
            _leaf_diagnostic(path, node, left_col, valid, t_mask, right_col, None, row_filter)
        )
    return t_mask, valid & (~raw)


def _leaf_diagnostic(
    path: str,
    node: dict[str, Any],
    left_col: str,
    valid: np.ndarray,
    t_mask: np.ndarray,
    right_col: str | None,
    value: float | None,
    row_filter: np.ndarray | None = None,
) -> dict[str, Any]:
    """Per-leaf trigger statistics: how often the leaf can fire at all."""
    if row_filter is not None:
        valid = valid & row_filter
        t_mask = t_mask & row_filter
    n_valid = int(valid.sum())
    n_true = int(t_mask.sum())
    return {
        "path": path,
        "feature": left_col,
        "op": node["op"],
        "ref": right_col,
        "value": value,
        "n_valid": n_valid,
        "n_true": n_true,
        "trigger_rate": (n_true / n_valid) if n_valid else None,
    }


def _compare_arrays(left: np.ndarray, right: np.ndarray | float, op: str) -> np.ndarray:
    if op == "eq":
        return left == right
    if op == "ne":
        return left != right
    if op == "gt":
        return left > right
    if op == "gte":
        return left >= right
    if op == "lt":
        return left < right
    if op == "lte":
        return left <= right
    raise ValueError(f"Unsupported operator: {op}")


def _eval_node(
    node: dict[str, Any],
    feats_main: pd.DataFrame,
    aligned_1h: pd.DataFrame | None,
    diagnostics: list[dict[str, Any]] | None = None,
    path: str = "",
    row_filter: np.ndarray | None = None,
) -> tuple[np.ndarray, np.ndarray]:
    if "not" in node:
        t, f = _eval_node(node["not"], feats_main, aligned_1h, diagnostics, f"{path}.not", row_filter)
        return f, t

    if "all" in node:
        children = [
            _eval_node(c, feats_main, aligned_1h, diagnostics, f"{path}.all[{i}]", row_filter)
            for i, c in enumerate(node["all"])
        ]
        t_out = children[0][0].copy()
        f_out = children[0][1].copy()
        for t_c, f_c in children[1:]:
            t_out &= t_c
            f_out |= f_c
        return t_out, f_out

    if "any" in node:
        children = [
            _eval_node(c, feats_main, aligned_1h, diagnostics, f"{path}.any[{i}]", row_filter)
            for i, c in enumerate(node["any"])
        ]
        t_out = children[0][0].copy()
        f_out = children[0][1].copy()
        for t_c, f_c in children[1:]:
            t_out |= t_c
            f_out &= f_c
        return t_out, f_out

    return _eval_leaf(node, feats_main, aligned_1h, diagnostics, path, row_filter)


#: Comparisons that are constant by construction; each entry needs a reason.
#: Shape: ``{"<left>|<op>|<right>": {"reason": "<why it is constant>"}}``.
CONSTANT_SCAN_WHITELIST: dict[str, dict[str, str]] = {}


def validate_constant_scan_whitelist(
    whitelist: Mapping[str, Any] | None = None,
) -> None:
    """Reject whitelist entries that do not explain themselves.

    Every entry must be a mapping with a non-empty ``"reason"`` string; a
    silent whitelist entry would hide a dead leaf without telling anybody
    why.  Raises :class:`ValueError` on the first offending entry.
    """
    entries = CONSTANT_SCAN_WHITELIST if whitelist is None else whitelist
    for key, entry in entries.items():
        reason = entry.get("reason") if isinstance(entry, Mapping) else None
        if not isinstance(reason, str) or not reason.strip():
            raise ValueError(
                f"constant-scan whitelist entry '{key}' needs a non-empty 'reason'"
            )


# The shipped whitelist must satisfy the rule at import time.
validate_constant_scan_whitelist()

#: Minimum number of valid rows before a comparison counts as constant.
CONSTANT_SCAN_MIN_ROWS = 100

#: Rows the scan looks at; a larger sample is strided down to this size.
CONSTANT_SCAN_MAX_ROWS = 20_000

#: Trailing parameter groups (``_12``, ``_12_26``) of a feature name.
_FAMILY_SUFFIX_RE = re.compile(r"(?:_\d+)+$")


def feature_family(name: str) -> str:
    """Return the feature family of a feature name.

    Rule: strip every trailing ``_<digits>`` group, so the period variants of
    one feature collapse into a single family:

    * ``ema_24`` / ``ema_288`` -> ``ema``
    * ``bb_upper_20`` -> ``bb_upper``
    * ``donchian_high_48`` -> ``donchian_high``
    * ``donchian_high_prev_48`` -> ``donchian_high_prev`` (the ``prev`` marker
      is not numeric, so the previous-bar channel stays a family of its own
      and is never mixed with the current-bar channel)
    * ``sep_ema_12_60`` -> ``sep_ema``

    A name without a trailing numeric group is its own family (``close`` ->
    ``close``).  The rule is purely textual and deterministic; it never looks
    at the registry.
    """
    return _FAMILY_SUFFIX_RE.sub("", name) or name


def scan_constant_features(
    registry: Sequence[FeatureSpec],
    bars_sample: pd.DataFrame,
    *,
    min_rows: int = CONSTANT_SCAN_MIN_ROWS,
    max_rows: int = CONSTANT_SCAN_MAX_ROWS,
) -> list[dict[str, Any]]:
    """Find comparisons that cannot change truth value on the sample.

    A leaf whose comparison is constant is a dead leaf: it silently produces
    no trades instead of failing.  The classic case is ``close > donchian_high_N``
    whose channel already contains the current bar, so it is never true.

    Findings are aggregated by *feature family* x operator x price alias (see
    :func:`feature_family`), so a 600-bar sample reports a handful of groups
    instead of one finding per (period, column) pair.  The two operand
    orders of a pair are kept apart (``feature_side``) because they are
    complementary -- ``F gt A`` is always-false exactly when ``A gt F`` is
    always-true -- so each group carries one unambiguous truth value.

    Every group carries:

    * ``family`` -- the feature family (e.g. ``donchian_high``),
    * ``op`` / ``alias`` -- the operator and the price alias,
    * ``feature_side`` -- ``left`` or ``right``, the side the feature is on,
    * ``always`` / ``constant`` -- ``"true"``/``"false"`` for the whole group,
    * ``severity`` -- ``dead`` (ordering operator) or ``trivial`` (equality),
    * ``n_valid`` -- the smallest valid-row count among the members,
    * ``n_members`` and ``members`` -- the raw per-comparison findings, each
      with its own ``left``/``op``/``right``/``always``/``n_valid``,
    * ``left``/``right`` -- the first member, kept for consumers that print a
      single comparison.

    Findings are ordered by severity: ``dead`` (an ordering comparison that is
    constant) first, then ``trivial`` (an equality comparison that is constant).

    The sample is strided down to ``max_rows`` so that the scan stays cheap on
    a full feature table.
    """
    validate_constant_scan_whitelist()
    groups: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = {}
    if bars_sample is None or len(bars_sample) == 0:
        return []
    if len(bars_sample) > max_rows:
        step = int(np.ceil(len(bars_sample) / max_rows))
        bars_sample = bars_sample.iloc[::step]

    alias_columns = {
        alias: col for alias, col in PRICE_COLUMN_MAP.items() if col in bars_sample.columns
    }
    if not alias_columns:
        return []

    for spec in registry:
        if not spec.enabled or spec.kind != "value" or spec.name not in bars_sample.columns:
            continue
        # Only price-unit features can be compared with a price alias at all
        # (the schema requires matching units), so only those can hide a dead
        # leaf; comparing an oscillator with a price is rejected up front.
        if spec.unit != "price":
            continue
        family = feature_family(spec.name)
        left = bars_sample[spec.name].to_numpy(dtype=np.float64, copy=False)
        for alias, col in alias_columns.items():
            right = bars_sample[col].to_numpy(dtype=np.float64, copy=False)
            valid = np.isfinite(left) & np.isfinite(right)
            n_valid = int(valid.sum())
            if n_valid < min_rows:
                continue
            l_vals = left[valid]
            r_vals = right[valid]
            for left_name, right_name, l_side, r_side in (
                (spec.name, alias, l_vals, r_vals),
                (alias, spec.name, r_vals, l_vals),
            ):
                if left_name == right_name:
                    continue
                feature_side = "left" if left_name == spec.name else "right"
                for op in ("gt", "gte", "lt", "lte", "eq", "ne"):
                    outcome = _compare_arrays(l_side, r_side, op)
                    if outcome.all():
                        constant, severity = True, ("dead" if op in ("gt", "gte", "lt", "lte") else "trivial")
                    elif not outcome.any():
                        constant, severity = False, ("dead" if op in ("gt", "gte", "lt", "lte") else "trivial")
                    else:
                        continue
                    key = f"{left_name}|{op}|{right_name}"
                    if key in CONSTANT_SCAN_WHITELIST:
                        continue
                    always = "true" if constant else "false"
                    groups.setdefault((family, op, alias, feature_side, always), []).append({
                        "left": left_name,
                        "op": op,
                        "right": right_name,
                        "constant": constant,
                        "always": always,
                        "severity": severity,
                        "n_valid": n_valid,
                    })

    findings: list[dict[str, Any]] = []
    for (family, op, alias, feature_side, always), members in groups.items():
        members.sort(key=lambda m: (m["left"], m["right"]))
        findings.append({
            "family": family,
            "op": op,
            "alias": alias,
            "feature_side": feature_side,
            "constant": always == "true",
            "always": always,
            "severity": members[0]["severity"],
            "n_valid": min(m["n_valid"] for m in members),
            "n_members": len(members),
            "members": members,
            "left": members[0]["left"],
            "right": members[0]["right"],
        })

    findings.sort(
        key=lambda f: (
            f["severity"] != "dead",
            f["family"],
            f["op"],
            f["alias"],
            f["feature_side"],
            f["always"],
        )
    )
    return findings


def compile(
    strategy: Strategy,
    feats_main: pd.DataFrame,
    feats_1h: pd.DataFrame | None = None,
    *,
    diagnostics: list[dict[str, Any]] | None = None,
    row_filter: np.ndarray | None = None,
) -> Signals:
    """Compile a validated Strategy into Kleene three-valued boolean Signals.

    When ``diagnostics`` is given, every leaf appends its trigger statistics
    (valid rows, true rows, trigger rate) to that list.  ``row_filter``
    restricts those statistics to the rows the run actually trades on.
    """
    needed_1h: set[str] = set()
    for node in (*strategy.entry.values(), *strategy.exit.values()):
        _collect_1h_columns(node, needed_1h)

    aligned_1h = _align_1h_to_main(feats_main, feats_1h, needed_1h)
    n = len(feats_main)

    def _compile_branch(node: dict[str, Any] | None, path: str) -> np.ndarray:
        if node is None:
            return np.zeros(n, dtype=bool)
        t_mask, _ = _eval_node(node, feats_main, aligned_1h, diagnostics, path, row_filter)
        return t_mask

    return Signals(
        entry_long=_compile_branch(strategy.entry.get("long"), "entry.long"),
        entry_short=_compile_branch(strategy.entry.get("short"), "entry.short"),
        exit_long=_compile_branch(strategy.exit.get("long"), "exit.long"),
        exit_short=_compile_branch(strategy.exit.get("short"), "exit.short"),
        timeframe_minutes=strategy.timeframe_minutes,
    )
