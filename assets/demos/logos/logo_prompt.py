"""A pixel-art shell prompt `>_` that recolours with /theme."""

from __future__ import annotations

__version__ = "1.0"
__api__ = "2"

ART = [
    "aa..............",
    ".aa.............",
    "..aa............",
    "...aa...........",
    "..aa............",
    ".aa.............",
    "aa.....bbbbbbbbb",
    "................",
]
"""Pixel rows of the prompt; letters index :data:`COLORS`, ``.`` is transparent."""

COLORS = {"a": "$accent", "b": "$muted"}
"""Theme variables each letter resolves to, so the logo follows ``/theme``."""


def register(minimal):
    minimal.register_logo(ART, COLORS, align="center")
