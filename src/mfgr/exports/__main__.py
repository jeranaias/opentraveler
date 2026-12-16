"""CLI entry point for ``python -m mfgr.exports``."""

from __future__ import annotations

import sys

from mfgr.exports import main


def _run(argv: list[str] | None = None) -> int:
    try:
        return main(argv)
    except SystemExit as exc:
        code = exc.code
        return int(code) if isinstance(code, int) else (0 if code is None else 1)
    except ValueError as exc:
        print(f"exports error: {exc}", file=sys.stderr)
        return 2
    except Exception as exc:
        print(f"exports failed ({type(exc).__name__}): {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(_run())
