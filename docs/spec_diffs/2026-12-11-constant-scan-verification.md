# R2.1 — Constant-scan aggregation & no-false-positive verification

Date: 2026-12-11
Scope: `src/vega/compiler.py` (`scan_constant_features`, `feature_family`,
`CONSTANT_SCAN_WHITELIST`, `validate_constant_scan_whitelist`),
`tests/test_r2_constant_scan.py`.

## 1. What changed

`scan_constant_features` used to emit **one finding per (feature column, operator,
price alias)** — 1248 findings on the 600-bar sample below (492 `dead`,
756 `trivial`).  It now emits **one finding per (feature family × operator ×
price alias × operand side × truth value)** — 256 findings for the same sample
(116 `dead` groups covering the 492 raw dead comparisons, 140 `trivial` groups
covering the 756 raw trivial ones).  No raw comparison is lost: every one of
the 1248 comparisons is still reported, inside the `members` list of its group.

### 1.1 Feature-family rule (`compiler.feature_family`)

**Rule: strip every trailing `_<digits>` group from the feature name.**  The rule
is purely textual and deterministic; it never consults the registry.

| feature | family | note |
|---|---|---|
| `ema_24`, `ema_288` | `ema` | period variants collapse |
| `bb_upper_20` | `bb_upper` | |
| `donchian_high_48` | `donchian_high` | current-bar channel |
| `donchian_high_prev_48` | `donchian_high_prev` | `prev` is not numeric, so the previous-bar channel stays a **separate** family and is never mixed with the current-bar one |
| `sep_ema_12_60` | `sep_ema` | all trailing parameter groups are stripped |
| `close` | `close` | no trailing numeric group → own family |

### 1.2 Aggregated finding shape

```python
{
  "family": "donchian_high",   # feature family
  "op": "gt",                   # operator
  "alias": "close",             # price alias
  "feature_side": "right",      # which side the feature is on ("left"/"right")
  "always": "false",            # "true"/"false" for the whole group
  "constant": False,
  "severity": "dead",           # "dead" (ordering op) / "trivial" (eq/ne)
  "n_valid": 313,               # smallest valid-row count among the members
  "n_members": 6,
  "members": [                  # the raw per-comparison findings
     {"left": "close", "op": "gt", "right": "donchian_high_48",
      "constant": False, "always": "false", "severity": "dead", "n_valid": 589},
     ...,
  ],
  "left": "close",              # first member, kept for consumers that print one comparison
  "right": "donchian_high_48",
}
```

**Why `feature_side` is part of the key:** the two operand orders of one pair are
complementary — `F gt A` is always-false exactly when `A gt F` is always-true.
Merging them would leave the group's "always-true or always-false" flag
ambiguous, so the two orders are reported as separate groups and each group
carries one unambiguous truth value.

`n_valid` on the group is the **minimum** over the members (the number of rows on
which *every* member was evaluated); each member keeps its own `n_valid`.

### 1.3 Whitelist validation

`CONSTANT_SCAN_WHITELIST` changed from `dict[str, str]` to
`dict[str, dict[str, str]]` with the shape
`{"<left>|<op>|<right>": {"reason": "<why it is constant>"}}`.
(The whitelist was empty, so the shape change is backward compatible.)

`compiler.validate_constant_scan_whitelist(whitelist=None)` raises `ValueError`
on the first entry whose `reason` is missing, blank, or not a string.  It is
called

* at **import time** (a module with a reasonless entry cannot be imported), and
* at the **start of `scan_constant_features`** (a whitelist mutated at runtime
  is rejected before any work is done).

---

## 2. Sampling procedure (the verification)

1. **Sample under test** — the same 600-bar synthetic random-walk sample used by
   `tests/test_r2_constant_scan.py` (seed `11`, `close` a GBM with σ=4e-4 per
   bar, `high`/`low` ±2e-4 around the open/close envelope), with the built-in
   133-column feature set computed by `features.compute_table`.
2. **Scan** — `compiler.scan_constant_features(registry, table)` → 256 aggregated
   findings / 1248 raw comparisons.
3. **Sample 20 findings** — `np.random.default_rng(20261211).choice(len(findings),
   size=20, replace=False)`, sorted → indices
   `[13, 22, 23, 27, 30, 40, 66, 67, 72, 105, 125, 207, 213, 224, 227, 228, 229,
   234, 236, 248]`.  (Fixed seed ⇒ the same 20 findings on every run.)
4. **Verify each finding against the underlying data** — every *member* of every
   sampled finding is re-checked on an **independent recomputation from the raw
   bars** (pandas, not the TA-Lib path the feature table was built with):

   | check | meaning |
   |---|---|
   | `n_valid_ok` | the number of rows where both operands are finite equals the reported `n_valid` (recomputed from the raw bars) |
   | `values_ok` | the scanner's operand values equal the independently recomputed ones (`rtol=1e-9, atol=1e-12`) |
   | `constant_ok` | the comparison, evaluated on the independently recomputed values over the scanner's valid rows, is constant and has the reported truth value |
   | `contradicting_rows_wide_window` | number of rows that contradict the claim over a **wider** window (every row where the independent series is finite, including the rows Vega masks as warm-up) |

   Independent formulas used (pandas semantics, matched against TA-Lib):
   `donchian_high/low_N` = rolling max/min of `mid_h`/`mid_l` over N bars;
   `donchian_high/low_prev_N` = the same rolling window shifted one bar
   (the current bar excluded); `bb_upper/lower_N` = rolling mean ± 2 ×
   **population** std (`ddof=0`); `bb_mid_N` = rolling mean; `sma_N` = rolling
   mean; `ema_N` = recursion seeded with the SMA of the first N closes,
   α = 2/(N+1) (TA-Lib's EMA seeding).

## 3. Per-item verdicts (20 sampled findings)

| # | family | op | alias | side | always | severity | n_valid | members | verdict |
|---|---|---|---|---|---|---|---|---|---|
| 13 | bb_upper | lt | low | right | true | dead | 577 | 3 | **CONFIRMED** (3/3) |
| 22 | donchian_high | gt | open | right | false | dead | 313 | 6 | **CONFIRMED** (6/6) |
| 23 | donchian_high | gte | close | left | true | dead | 313 | 6 | **CONFIRMED** (6/6) |
| 27 | donchian_high | gte | low | right | false | dead | 313 | 6 | **CONFIRMED** (6/6) |
| 30 | donchian_high | lt | close | left | false | dead | 313 | 6 | **CONFIRMED** (6/6) |
| 40 | donchian_high | lte | low | left | false | dead | 313 | 6 | **CONFIRMED** (6/6) |
| 66 | donchian_low | gte | open | left | false | dead | 313 | 6 | **CONFIRMED** (6/6) |
| 67 | donchian_low | gte | open | right | true | dead | 313 | 6 | **CONFIRMED** (6/6) |
| 72 | donchian_low | lt | low | left | true | dead | 313 | 1 | **CONFIRMED** (1/1) |
| 105 | donchian_low_prev | lt | low | right | false | dead | 312 | 1 | **CONFIRMED** (1/1) |
| 125 | bb_lower | ne | close | right | true | trivial | 541 | 4 | **CONFIRMED** (4/4) |
| 207 | donchian_low | ne | open | right | true | trivial | 313 | 6 | **CONFIRMED** (6/6) |
| 213 | donchian_low_prev | eq | low | right | false | trivial | 312 | 6 | **CONFIRMED** (6/6) |
| 224 | ema | eq | close | left | false | trivial | 313 | 7 | **CONFIRMED** (7/7) |
| 227 | ema | eq | high | right | false | trivial | 313 | 7 | **CONFIRMED** (7/7) |
| 228 | ema | eq | low | left | false | trivial | 313 | 7 | **CONFIRMED** (7/7) |
| 229 | ema | eq | low | right | false | trivial | 313 | 7 | **CONFIRMED** (7/7) |
| 234 | ema | ne | high | left | true | trivial | 313 | 7 | **CONFIRMED** (7/7) |
| 236 | ema | ne | low | left | true | trivial | 313 | 7 | **CONFIRMED** (7/7) |
| 248 | sma | ne | close | left | true | trivial | 313 | 7 | **CONFIRMED** (7/7) |

**Result: 20 / 20 confirmed genuinely dead, 0 false positives.**
Every member of every sampled finding passed all four checks, and
`contradicting_rows_wide_window = 0` everywhere — i.e. the claim does not only
hold on the rows the scanner looked at, it holds on every row of the wider
window where the feature is defined.

### 3.1 The two comparisons that must never be reported as dead

| comparison | true on | reported dead? |
|---|---|---|
| `close gt bb_upper_12` | 21 / 589 rows | **no** |
| `close gt bb_upper_20` | 25 / 581 rows | **no** |
| `close gt bb_upper_24` | 29 / 577 rows | **no** |
| `close gt bb_upper_60` | 40 / 541 rows | **no** |
| `high gt donchian_high_prev_12` | 96 / 588 rows | **no** |
| `high gt donchian_high_prev_48` | 43 / 552 rows | **no** |
| `high gt donchian_high_prev_288` | 17 / 312 rows | **no** |

Consequently there is **no** `dead` group for family `bb_upper` against alias
`close`, nor for family `donchian_high_prev` against alias `close`
(asserted in `tests/test_r2_constant_scan.py::
test_live_breakout_comparisons_are_not_reported_as_dead`).

## 4. Scope note (what is *not* claimed)

The scan is a **sample-internal** fact (as documented in `docs/interfaces.md`):
"the conclusion is a fact within the sample".  Several `dead` groups are
structurally impossible (e.g. `close gt donchian_high_N`, because the current-bar
channel contains the current bar) while others are merely *not triggered in this
600-bar sample* (e.g. `low gt donchian_high_prev_N`: a gap-up bar could break
it).  The scan reports both as "constant on this sample"; it never claims a
structural impossibility.  This is unchanged by the aggregation.

## 5. Known follow-up for the parent (file not owned by R2.1)

`tests/test_features.py::test_constant_scanner_flags_dead_breakout_comparisons`
still reads the **flat** shape and therefore fails after this change (it is not
in R2.1's file ownership, so it was left untouched).  One line fixes it — the
per-comparison triples now live in `members`:

```python
    dead = {
        (m["left"], m["op"], m["right"])
        for f in findings
        if f["severity"] == "dead"
        for m in f["members"]
    }
```

`src/vega/cli.py`'s `_check_constant_leaves` keeps working (the aggregated
finding still exposes `left`, `op`, `right`, `severity`, `constant`), but its
counts are now **group** counts, not raw comparison counts, and the wording
"N dead comparison(s)" should become "N dead comparison group(s)".

`docs/interfaces.md` §2.3 describes the scan output shape and should mention the
aggregation and the family rule.

## 6. Reproducing the verification

The verification script is embedded in the commit message / runnable from the
repo root (it needs no writes outside `VEGA_HOME`):

```python
# see §2 steps 1-4; the script used for this document is
# reproduced in the R2.1 commit message and re-runnable with
#   VEGA_HOME=$(mktemp -d) .venv/bin/python <script>
```
