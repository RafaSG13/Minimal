"""A pixel-art flame for the ember theme the self-extension demo creates."""

from __future__ import annotations

__version__ = "1.0"
__api__ = "2"

ART = [
    ".....a......",
    ".....aa.....",
    "....aaa.....",
    "....aaaa..a.",
    "...aaaaa..a.",
    "..aaaabaa.aa",
    "..aaabbaaaaa",
    ".aaabbbbaaa.",
    ".aaabbcbbaaa",
    "aaabbcccbbaa",
    "aaabbcccbbaa",
    "aaabcccccbaa",
    ".aabcccccba.",
    ".aabbcccbba.",
    "..aabbbbaa..",
    "....aaaa....",
]
"""Pixel rows of the flame; letters index :data:`COLORS`, ``.`` is transparent."""

COLORS = {"a": "$error", "b": "$warning", "c": "$foreground"}
"""Theme variables each letter resolves to, so the logo follows ``/theme``."""


def register(minimal):
    minimal.register_logo(ART, COLORS, align="center")
