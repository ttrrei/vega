"""R3 / A6: rank comparability key, `incomparable` exclusion, zero-trade `thin` flag.

The comparability key is ``(data_id, engine_version, report_version, constants_digest)``
(A6, see docs/spec_diffs/2026-12-11-audit-remediation-3.md).  Runs whose key differs
from the reference key are excluded with the reason ``incomparable``; the zero-trade
``thin`` flag is display-only and never reorders or excludes a run.
"""

from __future__ import annotations

from typing import Any

from vega import engine, evaluate, runner, runs, store

CONSTANTS: dict[str, Any] = {"stop_loss_pct": 0.02, "costs": "zero"}
META: dict[str, Any] = {
    "data_id": "D1",
    "vega": {"engine_version": "1", "report_version": "2"},
    "constants": CONSTANTS,
}
REF_KEY = evaluate.comparability_key(META)
# A key that differs from the current environment in every component.
OTHER_KEY = ("D9", "9", "9", "0123456789abcdef")

_NO_META = object()


def _run(
    ref: tuple[str, str, str],
    gm: float | None,
    med: float | None,
    hs: int = 0,
    mae: int = 0,
    *,
    meta: Any = META,
    complete: bool = True,
    frozen: bool = False,
    retired: bool = False,
    n_zero_trade: int = 0,
    n_universe: int = 21,
) -> dict[str, Any]:
    return {
        "ref": ref,
        "meta": None if meta is _NO_META else meta,
        "pool": {
            "complete": complete,
            "geomean_of_geomeans": gm,
            "median_of_medians": med,
            "n_zero_trade": n_zero_trade,
            "n_universe": n_universe,
        },
        "risk": {"hard_stops": hs, "mae_gt_0_5pct": mae},
        "frozen": frozen,
        "retired": retired,
    }


# --- comparability key -------------------------------------------------------


def test_comparability_key_reads_data_id_versions_and_constants_digest() -> None:
    key = evaluate.comparability_key(META)
    assert key[:3] == ("D1", "1", "2")
    assert key[3] == evaluate.constants_digest(CONSTANTS)
    assert isinstance(key[3], str) and len(key[3]) == 16


def test_comparability_key_constants_digest_is_stable_and_value_sensitive() -> None:
    reordered = {"costs": "zero", "stop_loss_pct": 0.02}
    assert evaluate.constants_digest(reordered) == evaluate.constants_digest(CONSTANTS)
    assert evaluate.constants_digest({"stop_loss_pct": 0.02, "costs": "zero"}) == (
        evaluate.constants_digest(CONSTANTS)
    )
    assert evaluate.constants_digest({"stop_loss_pct": 0.03, "costs": "zero"}) != (
        evaluate.constants_digest(CONSTANTS)
    )
    # int 2 and float 2.0 must not change the digest of the same constant
    assert evaluate.constants_digest({"n": 2}) == evaluate.constants_digest({"n": 2.0})


def test_comparability_key_degrades_gracefully_when_fields_are_missing() -> None:
    assert evaluate.comparability_key({}) == (None, None, None, None)
    assert evaluate.comparability_key(None) == (None, None, None, None)
    assert evaluate.comparability_key({"vega": None}) == (None, None, None, None)
    assert evaluate.comparability_key({"data_id": "D1"}) == ("D1", None, None, None)
    assert evaluate.comparability_key({"constants": {}})[:3] == (None, None, None)


# --- incomparable exclusion --------------------------------------------------


def test_rank_runs_excludes_incomparable_runs_and_names_the_differing_field() -> None:
    same = _run(("d", "t1", "r0001"), 0.02, 0.02)
    other_data = _run(
        ("d", "t1", "r0002"), 0.03, 0.03, meta={**META, "data_id": "D2"}
    )
    other_engine = _run(
        ("d", "t1", "r0003"),
        0.04,
        0.04,
        meta={**META, "vega": {**META["vega"], "engine_version": "9"}},
    )
    other_report = _run(
        ("d", "t1", "r0004"),
        0.05,
        0.05,
        meta={**META, "vega": {**META["vega"], "report_version": "9"}},
    )
    other_constants = _run(
        ("d", "t1", "r0005"),
        0.06,
        0.06,
        meta={**META, "constants": {"stop_loss_pct": 0.05, "costs": "zero"}},
    )

    ranked = evaluate.rank_runs(
        [same, other_data, other_engine, other_report, other_constants], key=REF_KEY
    )

    assert [r["ref"] for r in ranked["ordered"]] == [("d", "t1", "r0001")]
    excluded = {r["ref"]: r for r in ranked["excluded"]}
    assert excluded[("d", "t1", "r0002")]["reasons"] == ["incomparable"]
    assert excluded[("d", "t1", "r0002")]["differs"] == ["data_id"]
    assert excluded[("d", "t1", "r0003")]["differs"] == ["engine_version"]
    assert excluded[("d", "t1", "r0004")]["differs"] == ["report_version"]
    assert excluded[("d", "t1", "r0005")]["differs"] == ["constants"]


def test_rank_runs_excludes_old_run_missing_metadata_fields_without_raising() -> None:
    no_data_id = _run(("d", "t1", "r0001"), 0.02, 0.02, meta={"vega": META["vega"]})
    no_constants = _run(("d", "t1", "r0002"), 0.03, 0.03, meta={"data_id": "D1"})
    empty_meta = _run(("d", "t1", "r0003"), 0.04, 0.04, meta={})

    ranked = evaluate.rank_runs([no_data_id, no_constants, empty_meta], key=REF_KEY)

    assert ranked["ordered"] == []
    excluded = {r["ref"]: r for r in ranked["excluded"]}
    assert excluded[("d", "t1", "r0001")]["reasons"] == ["incomparable"]
    assert "data_id" in excluded[("d", "t1", "r0001")]["differs"]
    assert "constants" in excluded[("d", "t1", "r0001")]["differs"]
    assert excluded[("d", "t1", "r0002")]["reasons"] == ["incomparable"]
    assert "constants" in excluded[("d", "t1", "r0002")]["differs"]
    assert excluded[("d", "t1", "r0003")]["reasons"] == ["incomparable"]


def test_rank_runs_reasons_keep_the_documented_order() -> None:
    run = _run(
        ("d", "t1", "r0001"),
        None,
        0.01,
        meta={**META, "data_id": "D2"},
        complete=False,
        frozen=True,
        retired=True,
    )
    ranked = evaluate.rank_runs([run], key=REF_KEY)
    assert ranked["excluded"][0]["reasons"] == ["incomplete", "frozen", "retired", "incomparable"]


def test_rank_runs_keeps_runs_without_a_meta_mapping_on_the_board() -> None:
    """A run dict without any `meta` mapping carries no comparability information."""
    run = _run(("d", "t1", "r0001"), 0.02, 0.02, meta=_NO_META)
    ranked = evaluate.rank_runs([run])
    assert [r["ref"] for r in ranked["ordered"]] == [("d", "t1", "r0001")]
    assert ranked["excluded"] == []


def test_rank_runs_explicit_key_excludes_runs_without_a_meta_mapping() -> None:
    """An explicit key states an exact comparability contract: no meta means no match."""
    run = _run(("d", "t1", "r0001"), 0.02, 0.02, meta=_NO_META)
    ranked = evaluate.rank_runs([run], key=REF_KEY)
    assert ranked["ordered"] == []
    assert ranked["excluded"][0]["reasons"] == ["incomparable"]
    assert ranked["excluded"][0]["differs"] == [
        "data_id",
        "engine_version",
        "report_version",
        "constants",
    ]


# --- ordering is unchanged ---------------------------------------------------

BASELINE_ORDER = [
    ("d", "t1", "r0003"),
    ("d", "t2", "r0005"),
    ("d", "t2", "r0006"),
    ("e", "t1", "r0010"),
    ("d", "t2", "r0007"),
    ("d", "t1", "r0001"),
    ("d", "t1", "r0002"),
    ("d", "t3", "r0008"),
    ("d", "t3", "r0009"),
    ("d", "t2", "r0004"),
]
BASELINE_EXCLUDED = [
    {"ref": ("d", "t1", "r0011"), "reasons": ["incomplete", "frozen"]},
    {"ref": ("d", "t3", "r0012"), "reasons": ["retired"]},
]


def _baseline_fixture() -> list[dict[str, Any]]:
    """The fixture whose order was captured from the pre-change implementation."""
    return [
        _run(("d", "t1", "r0001"), 0.03, 0.02, 3, 5),
        _run(("d", "t1", "r0002"), 0.03, 0.02, 3, 5),
        _run(("d", "t1", "r0003"), 0.05, 0.01, 0, 0),
        _run(("d", "t2", "r0004"), 0.01, 0.04, 1, 1, n_zero_trade=5, n_universe=21),
        _run(("d", "t2", "r0005"), 0.03, 0.02, 1, 0),
        _run(("d", "t2", "r0006"), 0.03, 0.02, 1, 0),
        _run(("d", "t2", "r0007"), 0.03, 0.02, 1, 2),
        _run(("d", "t3", "r0008"), 0.02, 0.09, 0, 0),
        _run(("d", "t3", "r0009"), 0.01, 0.04, 0, 0),
        _run(("e", "t1", "r0010"), 0.03, 0.02, 1, 0),
        _run(("d", "t1", "r0011"), 0.09, 0.09, 0, 0, complete=False, frozen=True),
        _run(("d", "t3", "r0012"), 0.08, 0.08, 0, 0, retired=True),
    ]


def test_rank_runs_keeps_the_baseline_order_for_same_key_runs() -> None:
    ranked = evaluate.rank_runs(_baseline_fixture(), key=REF_KEY)
    assert [r["ref"] for r in ranked["ordered"]] == BASELINE_ORDER
    assert ranked["excluded"] == BASELINE_EXCLUDED


# --- thin flag ---------------------------------------------------------------


def test_thin_flag_vectors() -> None:
    assert evaluate.thin_flag({"n_zero_trade": 5, "n_universe": 21}) is True
    assert evaluate.thin_flag({"n_zero_trade": 4, "n_universe": 21}) is False
    assert evaluate.thin_flag({"n_zero_trade": 0, "n_universe": 0}) is False
    assert evaluate.thin_flag({}) is False
    assert evaluate.thin_flag(None) is False


def test_rank_runs_marks_thin_runs_without_reordering_or_excluding_them() -> None:
    thin = _run(("d", "t1", "r0001"), 0.02, 0.02, n_zero_trade=5, n_universe=21)
    fat = _run(("d", "t1", "r0002"), 0.03, 0.03, n_zero_trade=4, n_universe=21)

    ranked = evaluate.rank_runs([thin, fat], key=REF_KEY)

    assert [r["ref"] for r in ranked["ordered"]] == [("d", "t1", "r0002"), ("d", "t1", "r0001")]
    assert ranked["ordered"][1]["thin"] is True
    assert "thin" not in ranked["ordered"][0]
    assert ranked["excluded"] == []


def test_rank_runs_marks_thin_excluded_entries() -> None:
    run = _run(
        ("d", "t1", "r0001"),
        0.02,
        0.02,
        meta={**META, "data_id": "D2"},
        n_zero_trade=5,
        n_universe=21,
    )
    ranked = evaluate.rank_runs([run], key=REF_KEY)
    assert ranked["excluded"][0]["thin"] is True
    assert ranked["excluded"][0]["reasons"] == ["incomparable"]


# --- reference key -----------------------------------------------------------


def test_current_comparability_key_matches_the_current_environment() -> None:
    key = evaluate.current_comparability_key()
    assert key[0] == store.current_data_id()
    assert key[1] == engine.ENGINE_VERSION
    assert key[2] == evaluate.REPORT_VERSION
    assert key[3] == evaluate.constants_digest(
        {"stop_loss_pct": engine.Rules().stop_loss_pct, "costs": "zero"}
    )


def test_rank_runs_default_key_is_the_current_environment() -> None:
    env_meta = {
        "data_id": store.current_data_id(),
        "vega": {
            "engine_version": engine.ENGINE_VERSION,
            "report_version": evaluate.REPORT_VERSION,
        },
        "constants": {"stop_loss_pct": engine.Rules().stop_loss_pct, "costs": "zero"},
    }
    matching = _run(("d", "t1", "r0001"), 0.02, 0.02, meta=env_meta)
    other = _run(("d", "t1", "r0002"), 0.03, 0.03, meta={**env_meta, "data_id": "OTHER"})

    ranked = evaluate.rank_runs([matching, other])

    assert [r["ref"] for r in ranked["ordered"]] == [("d", "t1", "r0001")]
    assert ranked["excluded"][0]["reasons"] == ["incomparable"]
    assert ranked["excluded"][0]["differs"] == ["data_id"]


def test_rank_runs_explicit_key_overrides_the_current_environment() -> None:
    env_meta = {
        "data_id": store.current_data_id(),
        "vega": {
            "engine_version": engine.ENGINE_VERSION,
            "report_version": evaluate.REPORT_VERSION,
        },
        "constants": {"stop_loss_pct": engine.Rules().stop_loss_pct, "costs": "zero"},
    }
    run = _run(("d", "t1", "r0001"), 0.02, 0.02, meta=env_meta)

    ranked = evaluate.rank_runs([run], key=OTHER_KEY)
    assert ranked["ordered"] == []
    assert ranked["excluded"][0]["reasons"] == ["incomparable"]
    assert ranked["excluded"][0]["differs"] == [
        "data_id",
        "engine_version",
        "report_version",
        "constants",
    ]


# --- persisted runs carry the metadata the key needs -------------------------


def test_ranking_inputs_from_persisted_runs_carry_the_comparability_meta(
    tmp_path, monkeypatch
) -> None:
    monkeypatch.setenv("VEGA_HOME", str(tmp_path / "vega_home"))
    env_meta = {
        "split": "research",
        "data_id": store.current_data_id(),
        "vega": {
            "engine_version": engine.ENGINE_VERSION,
            "report_version": evaluate.REPORT_VERSION,
        },
        "constants": {"stop_loss_pct": engine.Rules().stop_loss_pct, "costs": "zero"},
    }
    result = runner.RunResult(
        strategy=None,  # type: ignore[arg-type]
        results={},
        report={
            "pool": {
                "complete": True,
                "geomean_of_geomeans": 0.02,
                "median_of_medians": 0.02,
                "n_zero_trade": 0,
                "n_universe": 21,
            },
            "risk": {"hard_stops": 0, "mae_gt_0_5pct": 0},
        },
        meta=env_meta,
    )
    run_id = runs.write_run("long", "t1", "strategy: {}\n", result)

    inputs = runs.ranking_inputs("long", "t1")
    assert [i["ref"] for i in inputs] == [("long", "t1", run_id)]
    assert evaluate.comparability_key(inputs[0]["meta"]) == evaluate.current_comparability_key()

    ranked = evaluate.rank_runs(inputs)
    assert [r["ref"] for r in ranked["ordered"]] == [("long", "t1", run_id)]
