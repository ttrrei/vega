from __future__ import annotations

from pathlib import Path

import pytest

from vega.config import home, load, paths, redact_url
from vega.errors import RealHomeInTests, VegaError


def test_home_raises_real_home_in_tests_when_env_unset(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("VEGA_HOME", raising=False)
    with pytest.raises(RealHomeInTests) as exc_info:
        home()
    assert exc_info.value.code == "RealHomeInTests"


def test_home_uses_vega_home_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    custom = tmp_path / "custom_home"
    monkeypatch.setenv("VEGA_HOME", str(custom))
    assert home() == custom
    layout = paths()
    assert layout.data_1m == custom / "data" / "1m"
    assert layout.data_5m == custom / "data" / "5m"
    assert layout.data_1h == custom / "data" / "1h"
    assert layout.features_generations == custom / "data" / "features" / "generations"
    assert layout.features_current == custom / "data" / "features" / "current.json"
    assert layout.catalog == custom / "catalog.duckdb"
    assert layout.runs == custom / "runs"


def test_load_allows_missing_data_par_url(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yml"
    cfg_file.write_text("paths:\n  home: ~/.vega\nduckdb:\n  threads: 4\n  memory_limit: 8GB\n", encoding="utf-8")
    cfg = load(cfg_file)
    assert cfg.duckdb_threads == 4
    assert cfg.duckdb_memory_limit == "8GB"
    assert cfg.oci_data_par_url is None


def test_load_missing_file_raises_vega_error(tmp_path: Path) -> None:
    with pytest.raises(VegaError):
        load(tmp_path / "nonexistent.yml")


def test_load_missing_required_section_raises_vega_error(tmp_path: Path) -> None:
    cfg_file = tmp_path / "config.yml"
    cfg_file.write_text("oci: {}\n", encoding="utf-8")
    with pytest.raises(VegaError):
        load(cfg_file)


def test_redact_url_masks_secret_par_and_repr_hides_secret(tmp_path: Path) -> None:
    secret_url = "https://objectstorage.ap-sydney-1.oraclecloud.com/p/SECRET_TOKEN_123/n/ns/b/vega/o/data.zip"
    masked = redact_url(secret_url)
    assert "SECRET_TOKEN_123" not in masked
    assert "objectstorage.ap-sydney-1.oraclecloud.com" in masked

    cfg_file = tmp_path / "config.yml"
    cfg_file.write_text(
        f"oci:\n  data_par_url: {secret_url}\npaths:\n  home: ~/.vega\nduckdb:\n  threads: 12\n  memory_limit: 24GB\n",
        encoding="utf-8",
    )
    cfg = load(cfg_file)
    assert "SECRET_TOKEN_123" not in repr(cfg)
