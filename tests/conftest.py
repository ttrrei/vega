from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(autouse=True)
def _isolate_vega_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    vega_home = tmp_path / "vega_home"
    monkeypatch.setenv("VEGA_HOME", str(vega_home))
    return vega_home
