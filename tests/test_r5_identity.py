"""R5 — the data identity covers the 1h layer, the feature signature covers
the shared helpers and the dependency versions (A5.1 + A5.2).

Both changes make the published ``data_id`` / ``feature_set_id`` change, so
every existing generation becomes stale.  The two are therefore done in the
same series: the user rebuilds once.
"""

from __future__ import annotations

import importlib.util
import json
import sys
import zipfile
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from vega import cli, config, data, features, runner, store
from vega.errors import DataIdOutdated, FeaturesStale

STRATEGY_YAML = """
name: r5_smoke_01
timeframe_minutes: 5
hypothesis:
  long:
    structure: "Short EMA above medium SMA indicates upward trend"
    break_condition: "Short EMA crosses below medium SMA"
  short: null
entry:
  long:
    all:
      - {feature: ema_12, op: gt, ref: sma_24}
  short: null
exit:
  long:
    any:
      - {feature: ema_12, op: lt, ref: sma_24}
  short: null
"""


def _ingest_one(tmp_path: Path, n_minutes: int = 600) -> None:
    """Ingest a synthetic EUR_USD M1 series into the temporary VEGA_HOME."""
    times = pd.date_range("2024-01-02T00:00:00Z", periods=n_minutes, freq="1min", tz="UTC")
    idx = np.arange(n_minutes, dtype=np.float64)
    mid_c = 1.1000 + 0.0020 * np.sin(idx / 11.0) + 0.00002 * idx
    df = pd.DataFrame({
        "instrument": "EUR_USD",
        "is_complete": True,
        "time": times.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "volume": 10,
        "mid_o": mid_c - 0.0001,
        "mid_h": mid_c + 0.0003,
        "mid_l": mid_c - 0.0003,
        "mid_c": mid_c,
        "bid_o": mid_c - 0.0002,
        "bid_h": mid_c + 0.0002,
        "bid_l": mid_c - 0.0004,
        "bid_c": mid_c - 0.0001,
        "ask_o": mid_c,
        "ask_h": mid_c + 0.0004,
        "ask_l": mid_c - 0.0002,
        "ask_c": mid_c + 0.0001,
    })
    zpath = tmp_path / "eur.zip"
    with zipfile.ZipFile(zpath, "w") as zf:
        zf.writestr("EUR_USD.csv", df.to_csv(index=False))
    data.ingest(zpath, instruments=["EUR_USD"])


def _downgrade_manifest_to_pre_a51() -> dict:
    """Rewrite the ingest summary in the shape it had before A5.1."""
    layout = config.paths()
    payload = json.loads(layout.ingest_manifest.read_text(encoding="utf-8"))
    payload["data_id_version"] = 1
    for record in payload["instruments"].values():
        record["sha256"] = record.pop("sha256_5m")
        record.pop("sha256_1h", None)
    layout.ingest_manifest.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def _rewrite_parquet(path: Path, column: str) -> None:
    """Rewrite a parquet with the same structure but different numbers."""
    df = pd.read_parquet(path)
    df[column] = df[column] * 1.0001
    df.to_parquet(path, index=False)


# --------------------------------------------------------------------------
# A5.1 — the data identity covers both published layers
# --------------------------------------------------------------------------


def test_data_id_covers_the_1h_layer(tmp_path: Path) -> None:
    """The 1h layer must take part in the identity, and its drift must be caught.

    The data id is the digest of the *published* ingest summary, so a
    tampered file is detected by the audit; re-signing the summary (rehash)
    then moves the data id - and only the 1h digest moved.
    """
    _ingest_one(tmp_path)
    before = store.current_data_id()
    payload = json.loads(config.paths().ingest_manifest.read_text(encoding="utf-8"))
    sha_5m_before = payload["instruments"]["EUR_USD"]["sha256_5m"]
    sha_1h_before = payload["instruments"]["EUR_USD"]["sha256_1h"]

    _rewrite_parquet(config.paths().data_1h / "EUR_USD.parquet", "mid_c")

    # The drift is caught: the 1h file is verified like the 5m one.
    rep = data.audit("EUR_USD")
    assert not rep.ok
    assert any("manifest_mismatch:1h" in reason for reason in rep.reasons), rep.reasons

    # Re-signing the summary moves the identity through the 1h digest alone.
    plan = data.rehash(yes=True)
    assert plan["applied"] is True
    after = store.current_data_id()
    assert after != before

    payload = json.loads(config.paths().ingest_manifest.read_text(encoding="utf-8"))
    record = payload["instruments"]["EUR_USD"]
    assert record["sha256_5m"] == sha_5m_before, "the 5m file did not change"
    assert record["sha256_1h"] != sha_1h_before, "the 1h file did change"


def test_data_id_covers_the_5m_layer(tmp_path: Path) -> None:
    """The 5m layer keeps taking part in the identity."""
    _ingest_one(tmp_path)
    before = store.current_data_id()

    _rewrite_parquet(config.paths().data_5m / "EUR_USD.parquet", "mid_c")

    rep = data.audit("EUR_USD")
    assert not rep.ok
    assert any("manifest_mismatch:5m" in reason for reason in rep.reasons), rep.reasons

    assert data.rehash(yes=True)["applied"] is True
    assert store.current_data_id() != before


def test_unmigrated_summary_is_reported_explicitly(tmp_path: Path) -> None:
    """An unmigrated summary must not pass silently (A5.1)."""
    _ingest_one(tmp_path)
    _downgrade_manifest_to_pre_a51()

    reason = store.data_id_outdated_reason(store.ingest_manifest())
    assert reason is not None
    assert "data_id_version" in reason

    # Even with a current version, a summary without the 1h digest is outdated.
    layout = config.paths()
    payload = json.loads(layout.ingest_manifest.read_text(encoding="utf-8"))
    payload["data_id_version"] = store.DATA_ID_VERSION
    for record in payload["instruments"].values():
        record.pop("sha256_1h", None)
    layout.ingest_manifest.write_text(json.dumps(payload), encoding="utf-8")
    reason = store.data_id_outdated_reason(store.ingest_manifest())
    assert reason is not None and "sha256_1h" in reason

    rep = data.audit("EUR_USD")
    assert not rep.ok
    assert any("data_id_outdated" in r for r in rep.reasons), rep.reasons

    with pytest.raises(DataIdOutdated):
        runner.run(STRATEGY_YAML)


def test_rehash_migrates_the_summary_and_changes_the_data_id(tmp_path: Path) -> None:
    """``vega data rehash`` rewrites the summary and recomputes the identity."""
    _ingest_one(tmp_path)
    _downgrade_manifest_to_pre_a51()
    before = store.current_data_id()

    dry = data.rehash(yes=False)
    assert dry["applied"] is False
    assert dry["instruments"] == ["EUR_USD"]
    # A dry run must not change anything.
    assert store.data_id_outdated_reason(store.ingest_manifest()) is not None

    plan = data.rehash(yes=True)
    assert plan["applied"] is True
    assert store.data_id_outdated_reason(store.ingest_manifest()) is None

    payload = json.loads(config.paths().ingest_manifest.read_text(encoding="utf-8"))
    assert payload["data_id_version"] == store.DATA_ID_VERSION
    record = payload["instruments"]["EUR_USD"]
    assert record["sha256_5m"]
    assert record["sha256_1h"]
    assert store.current_data_id() != before
    assert "stale" in plan["warning"]


def test_rehash_cli_requires_yes(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    """The migration command must not write anything without ``--yes``."""
    _ingest_one(tmp_path)
    _downgrade_manifest_to_pre_a51()

    assert cli.main(["data", "rehash"]) == 1
    out = capsys.readouterr().out
    assert "--yes" in out
    assert "stale" in out
    assert store.data_id_outdated_reason(store.ingest_manifest()) is not None

    assert cli.main(["data", "rehash", "--yes"]) == 0
    assert store.data_id_outdated_reason(store.ingest_manifest()) is None


# --------------------------------------------------------------------------
# The full chain on synthetic data, and the refusal of a stale generation
# --------------------------------------------------------------------------


def test_full_chain_ingest_build_run(tmp_path: Path) -> None:
    """ingest (synthetic) -> build -> run must work end to end."""
    _ingest_one(tmp_path)
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]

    rep = features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)
    assert rep["state"] == "ready"

    result = runner.run(STRATEGY_YAML, registry=reg, instruments=["EUR_USD"])
    assert result.meta["data_id"] == store.current_data_id()
    assert result.report["pool"]["n_ok"] == 1


def test_generation_from_the_previous_code_is_refused(tmp_path: Path) -> None:
    """A generation published by the previous code must not be used silently."""
    _ingest_one(tmp_path)
    reg = [f for f in features.list_features() if f.name in {"ema_12", "sma_24"}]
    features.build_all(tfs=(5, 60), instruments=["EUR_USD"], registry=reg)

    # Pretend the published generation was built by the previous code: its
    # feature_set_id belongs to the old signature recipe.
    pointer = config.paths().features_current
    payload = json.loads(pointer.read_text(encoding="utf-8"))
    payload["feature_set_id"] = "0123456789ab"
    pointer.write_text(json.dumps(payload), encoding="utf-8")

    with pytest.raises(FeaturesStale):
        runner.run(STRATEGY_YAML, registry=reg, instruments=["EUR_USD"])
