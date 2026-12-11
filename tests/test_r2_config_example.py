"""R2.4 — the shipped configuration example states the feature-generation policy."""

from __future__ import annotations

from pathlib import Path

import yaml

from vega import config


def test_shipped_config_example_loads_cleanly() -> None:
    """R2.4: the shipped example must parse under ``vega.config.load``."""
    example = Path(__file__).resolve().parents[1] / "config" / "config_example.yml"
    cfg = config.load(example)
    assert cfg.features_keep_generations == 2
    assert cfg.duckdb_threads == 12
    assert cfg.duckdb_memory_limit == "24GB"

    # The block must be explicit in the shipped file, not just the default.
    raw = yaml.safe_load(example.read_text(encoding="utf-8"))
    assert raw["features"]["keep_generations"] == 2
