"""A pixel-art λ, the demo prompt glyph, in the theme's accent colours."""

from __future__ import annotations

__version__ = "1.0"
__api__ = "2"

ART = [
    "aa..........",
    ".aa.........",
    ".aa.........",
    "..aa........",
    "..aa........",
    "...aa.......",
    "...aa.......",
    "...baa......",
    "..bb.aa.....",
    "..bb.aa.....",
    ".bb...aa....",
    ".bb...aa....",
    "bb.....aa...",
    "bb.....aaaa.",
]
"""Pixel rows of the λ; letters index :data:`COLORS`, ``.`` is transparent."""

COLORS = {"a": "$accent", "b": "$secondary"}
"""Theme variables each letter resolves to, so the logo follows ``/theme``."""


def register(minimal):
    minimal.register_logo(ART, COLORS, align="center")
