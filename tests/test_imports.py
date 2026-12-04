from __future__ import annotations

import ast
from pathlib import Path

SRC_ROOT = Path(__file__).resolve().parents[1] / "src" / "vega"


def _imported_vega_modules(py_file: Path) -> set[str]:
    tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
    mods: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "vega" or alias.name.startswith("vega."):
                    parts = alias.name.split(".")
                    if len(parts) > 1:
                        mods.add(parts[1])
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "vega":
                for alias in node.names:
                    mods.add(alias.name)
            elif node.module.startswith("vega."):
                mods.add(node.module.split(".")[1])
    return mods


def test_layer_dependencies_and_split_prep_isolation() -> None:
    l1_modules = {"schema", "compiler", "engine", "evaluate"}
    l2_l3_l4 = {"data", "oanda", "catalog", "store", "indicators", "features", "runs", "lessons", "runner", "patch", "loop", "llm", "holdout", "cli"}

    for mod in l1_modules:
        f = SRC_ROOT / f"{mod}.py"
        if not f.is_file():
            continue
        imported = _imported_vega_modules(f)
        forbidden = imported & l2_l3_l4
        assert not forbidden, f"L1 module {mod}.py must not import {sorted(forbidden)}"

    for mod in ("runner", "patch", "loop"):
        f = SRC_ROOT / f"{mod}.py"
        if not f.is_file():
            continue
        imported = _imported_vega_modules(f)
        assert "holdout" not in imported, f"{mod}.py must not import holdout"

    # Split.PREP may only appear in features.py and data.py (plus store.py where defined)
    for f in sorted(SRC_ROOT.glob("*.py")):
        if f.stem in {"store", "features", "data"}:
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"), filename=str(f))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == "PREP":
                raise AssertionError(f"Split.PREP referenced outside allowed modules in {f.name}")


def test_prep_string_constants_are_confined_to_store_features_and_data() -> None:
    """String spellings of the preparation split must not leak out of the
    allow-listed modules: the store sentinel token is the only door (D-H3)."""
    allowed = {"store", "features", "data"}
    for f in sorted(SRC_ROOT.glob("*.py")):
        if f.stem in allowed:
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"), filename=str(f))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str):
                assert node.value.strip().lower() != "prep", (
                    f"PREP string constant {node.value!r} found outside "
                    f"{sorted(allowed)} in {f.name}"
                )
