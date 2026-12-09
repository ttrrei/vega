"""Centralized configuration and local workspace path layout."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlparse

import yaml

from vega.errors import RealHomeInTests, VegaError

_MEMORY_LIMIT_RE = re.compile(
    r"^\s*\d+(?:\.\d+)?\s*(?:KiB|MiB|GiB|TiB|KB|MB|GB|TB|B)\s*$",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class VegaPaths:
    """All local workspace paths under VEGA_HOME, defined once."""

    root: Path

    @property
    def data(self) -> Path:
        return self.root / "data"

    @property
    def data_1m(self) -> Path:
        return self.data / "1m"

    @property
    def data_5m(self) -> Path:
        return self.data / "5m"

    @property
    def data_1h(self) -> Path:
        return self.data / "1h"

    @property
    def ingest_manifest(self) -> Path:
        return self.data / "_ingest_manifest.json"

    @property
    def features_root(self) -> Path:
        return self.data / "features"

    @property
    def features_generations(self) -> Path:
        return self.data / "features" / "generations"

    @property
    def features_current(self) -> Path:
        return self.data / "features" / "current.json"

    @property
    def features_lock(self) -> Path:
        return self.data / "features" / "features.lock"

    @property
    def custom_features_dir(self) -> Path:
        return self.root / "features"

    @property
    def custom_alpha_dir(self) -> Path:
        return self.root / "alpha"

    @property
    def catalog(self) -> Path:
        return self.root / "catalog.duckdb"

    @property
    def runs(self) -> Path:
        return self.root / "runs"

    @property
    def lessons(self) -> Path:
        return self.root / "lessons"

    @property
    def exports(self) -> Path:
        return self.root / "exports"

    @property
    def patches(self) -> Path:
        return self.root / "patches"

    @property
    def holdout(self) -> Path:
        return self.root / "holdout"


@dataclass(frozen=True)
class Config:
    """Loaded Vega runtime configuration with secrets hidden from repr."""

    home_dir: Path
    duckdb_threads: int = 12
    duckdb_memory_limit: str = "24GB"
    features_keep_generations: int = 2
    oci_data_par_url: str | None = field(default=None, repr=False)

    def __repr__(self) -> str:
        par = redact_url(self.oci_data_par_url) if self.oci_data_par_url else None
        return (
            f"Config(home_dir={self.home_dir!r}, duckdb_threads={self.duckdb_threads!r}, "
            f"duckdb_memory_limit={self.duckdb_memory_limit!r}, "
            f"features_keep_generations={self.features_keep_generations!r}, "
            f"oci_data_par_url={par!r})"
        )


def redact_url(url: str) -> str:
    """Mask PAR path/query tokens while retaining scheme and host for diagnostics."""
    parsed = urlparse(url)
    if not parsed.scheme or not parsed.netloc:
        return "***"
    return f"{parsed.scheme}://{parsed.netloc}/***"


def repo_root() -> Path:
    """Return the Vega repository root directory."""
    return Path(__file__).resolve().parents[2]


def builtin_features_dir() -> Path:
    """Return the in-repo built-in feature index directory."""
    return repo_root() / "features"


def home() -> Path:
    """Resolve VEGA_HOME; forbid touching real ~/.vega during pytest."""
    env_home = os.environ.get("VEGA_HOME", "").strip()
    if env_home:
        return Path(env_home).expanduser()
    if "PYTEST_CURRENT_TEST" in os.environ:
        raise RealHomeInTests("VEGA_HOME must be set during pytest runs")
    return Path("~/.vega").expanduser()


def paths(root: Path | None = None) -> VegaPaths:
    """Return centralized workspace directory layout."""
    return VegaPaths(root=root if root is not None else home())


def load(path: Path | str | None = None) -> Config:
    """Load config.yml from the specified path or VEGA_HOME/config.yml."""
    cfg_path = Path(path).expanduser() if path is not None else home() / "config.yml"
    if not cfg_path.is_file():
        raise VegaError(f"Config file not found: {cfg_path}", code="ConfigMissing")

    yaml_error_loc: str | None = None
    try:
        raw = yaml.safe_load(cfg_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        yaml_error_loc = (
            f" at line {mark.line + 1}, column {mark.column + 1}"
            if mark is not None
            else ""
        )
        del mark
    if yaml_error_loc is not None:
        raise VegaError(f"Invalid YAML in config{yaml_error_loc}", code="ConfigInvalid") from None

    if not isinstance(raw, dict):
        raise VegaError("Config root must be a mapping", code="ConfigInvalid")

    paths_cfg = raw.get("paths")
    duckdb_cfg = raw.get("duckdb")
    if not isinstance(paths_cfg, dict) or not isinstance(duckdb_cfg, dict):
        raise VegaError("Config must contain 'paths' and 'duckdb' sections", code="ConfigInvalid")

    raw_home = paths_cfg.get("home")
    if not isinstance(raw_home, str) or not raw_home.strip():
        raise VegaError("Config 'paths.home' must be a non-empty string", code="ConfigInvalid")

    threads = duckdb_cfg.get("threads", 12)
    memory_limit = duckdb_cfg.get("memory_limit", "24GB")
    if isinstance(threads, bool) or not isinstance(threads, int) or threads <= 0:
        raise VegaError("Config 'duckdb.threads' must be a positive integer", code="ConfigInvalid")
    if not isinstance(memory_limit, str) or not _MEMORY_LIMIT_RE.fullmatch(memory_limit):
        raise VegaError("Config 'duckdb.memory_limit' has an invalid format", code="ConfigInvalid")

    features_cfg = raw.get("features") or {}
    if not isinstance(features_cfg, dict):
        raise VegaError("Config 'features' must be a mapping", code="ConfigInvalid")
    keep_generations = features_cfg.get("keep_generations", 2)
    if (
        isinstance(keep_generations, bool)
        or not isinstance(keep_generations, int)
        or keep_generations not in (1, 2)
    ):
        raise VegaError("Config 'features.keep_generations' must be 1 or 2", code="ConfigInvalid")

    oci_cfg = raw.get("oci") or {}
    if not isinstance(oci_cfg, dict):
        raise VegaError("Config 'oci' must be a mapping", code="ConfigInvalid")
    par_url = oci_cfg.get("data_par_url")
    if par_url is not None and (not isinstance(par_url, str) or not par_url.strip()):
        raise VegaError("Config 'oci.data_par_url' must be a non-empty string", code="ConfigInvalid")

    resolved_home = Path(os.environ["VEGA_HOME"]).expanduser() if os.environ.get("VEGA_HOME", "").strip() else Path(raw_home).expanduser()
    return Config(
        home_dir=resolved_home,
        duckdb_threads=threads,
        duckdb_memory_limit=memory_limit,
        features_keep_generations=keep_generations,
        oci_data_par_url=par_url.strip() if isinstance(par_url, str) else None,
    )
