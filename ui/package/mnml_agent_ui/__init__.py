"""Where the compiled terminal interface of minimal is."""

from __future__ import annotations

from pathlib import Path


def binary() -> Path | None:
    """The interface's program; ``None`` in a build without it (a checkout, which runs it from its sources)."""
    path = Path(__file__).with_name("minimal-ui")
    return path if path.exists() else None
