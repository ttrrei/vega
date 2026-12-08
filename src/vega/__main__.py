"""Enable `python -m vega` invocation."""

from __future__ import annotations

from vega.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
