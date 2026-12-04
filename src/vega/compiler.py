"""Pure Kleene three-valued strategy signal compiler."""

from __future__ import annotations

from typing import Any

import numpy as np
import pandas as pd

from vega.engine import Signals
from vega.errors import Missing1h, MissingColumns
from vega.schema import PRICE_ALIASES, Strategy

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
        return valid & raw, valid & (~raw)

    right_col = _resolve_col_name(node["ref"])
    if right_col not in frame.columns:
        raise MissingColumns(f"Missing feature column '{right_col}'")
    right = frame[right_col].to_numpy(dtype=np.float64, copy=False)
    valid = np.isfinite(left) & np.isfinite(right)
    raw = _compare_arrays(left, right, op)
    return valid & raw, valid & (~raw)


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
) -> tuple[np.ndarray, np.ndarray]:
    if "not" in node:
        t, f = _eval_node(node["not"], feats_main, aligned_1h)
        return f, t

    if "all" in node:
        children = [_eval_node(c, feats_main, aligned_1h) for c in node["all"]]
        t_out = children[0][0].copy()
        f_out = children[0][1].copy()
        for t_c, f_c in children[1:]:
            t_out &= t_c
            f_out |= f_c
        return t_out, f_out

    if "any" in node:
        children = [_eval_node(c, feats_main, aligned_1h) for c in node["any"]]
        t_out = children[0][0].copy()
        f_out = children[0][1].copy()
        for t_c, f_c in children[1:]:
            t_out |= t_c
            f_out &= f_c
        return t_out, f_out

    return _eval_leaf(node, feats_main, aligned_1h)


def compile(
    strategy: Strategy,
    feats_main: pd.DataFrame,
    feats_1h: pd.DataFrame | None = None,
) -> Signals:
    """Compile a validated Strategy into Kleene three-valued boolean Signals."""
    needed_1h: set[str] = set()
    for node in (*strategy.entry.values(), *strategy.exit.values()):
        _collect_1h_columns(node, needed_1h)

    aligned_1h = _align_1h_to_main(feats_main, feats_1h, needed_1h)
    n = len(feats_main)

    def _compile_branch(node: dict[str, Any] | None) -> np.ndarray:
        if node is None:
            return np.zeros(n, dtype=bool)
        t_mask, _ = _eval_node(node, feats_main, aligned_1h)
        return t_mask

    return Signals(
        entry_long=_compile_branch(strategy.entry.get("long")),
        entry_short=_compile_branch(strategy.entry.get("short")),
        exit_long=_compile_branch(strategy.exit.get("long")),
        exit_short=_compile_branch(strategy.exit.get("short")),
        timeframe_minutes=strategy.timeframe_minutes,
    )
