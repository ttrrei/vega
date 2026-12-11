"""R4.4 — ``vega features list`` shows the convergence metadata."""

from __future__ import annotations

import pytest

from vega import cli, features


def test_features_list_shows_converge_bars(capsys: pytest.CaptureFixture[str]) -> None:
    """The feature list must expose the measured convergence length."""
    assert cli.main(["features", "list"]) == 0
    out = capsys.readouterr().out

    assert "converge_bars" in out
    registry = features.list_features()
    assert registry, "the built-in registry must not be empty"

    # At least one built-in feature carries a measured convergence length.
    measured = [spec for spec in registry if getattr(spec, "converge_bars", None)]
    assert measured, "no built-in feature records converge_bars"
    for spec in measured:
        assert spec.name in out
        assert str(spec.converge_bars) in out
