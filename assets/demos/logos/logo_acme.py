"""The demo project's name, acme, in 2× pixel letters."""

from __future__ import annotations

__version__ = "1.0"
__api__ = "2"

FONT = {
    "a": ["####", "...#", "####", "#..#", "####"],
    "c": [".###", "#...", "#...", "#...", ".###"],
    "m": ["#####", "#.#.#", "#.#.#", "#.#.#", "#.#.#"],
    "e": [".##.", "#..#", "####", "#...", ".###"],
}
"""5-row glyphs of the letters in ``acme``; ``#`` is a lit pixel."""

ART = [
    "".join(ch * 2 for ch in ".".join(FONT[letter][row] for letter in "acme"))
    for row in range(5)
    for _ in range(2)
]
"""Pixel rows of the wordmark: each font row joined with ``.`` and doubled in both directions."""

COLORS = {"#": "$accent"}
"""Theme variables each character resolves to, so the logo follows ``/theme``."""


def register(minimal):
    minimal.register_logo(ART, COLORS, align="center")
