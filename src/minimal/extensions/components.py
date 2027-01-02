"""What an extension can put in a panel besides lines of text: ``from minimal.api import ui``.

A component is a description; the interface draws it::

    @minimal.panel(title="tests")
    def tests(ctx):
        return ui.column(
            ui.progress(passed, total, f"{passed} of {total}"),
            ui.table([[name, (seconds, "dim")] for name, seconds in failed]),
            ui.button("Run them again", rerun),
        )

Text is styled as everywhere else: a ``str``, a ``(text, style)`` pair or a list of those, with the names of ``STYLES``,
``$name`` or ``#rrggbb``. Functions given to a component are called as ``fn(ctx)`` (plus what the docstring says) on a
thread of their own, also while a turn runs, and the panel is redrawn afterwards.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from minimal.extensions.registry import StyledLine, styled_line, styled_lines

Click = Callable[..., Any]
"""A function a component calls: ``fn(ctx)``, or ``fn(ctx, value)``."""


@dataclass(frozen=True)
class Component:
    """One component, made by the functions of this module.

    Attributes:
        kind: Which one.
        props: What to draw, as JSON values (styled text as ``(text, style)`` pieces).
        children: The components inside it.
        on_event: What to call when the user acts on it.
        key: Tells it from others like it in the same panel, for ``on_event``.
    """

    kind: str
    props: Mapping[str, Any] = field(default_factory=dict)
    children: tuple[Component, ...] = ()
    on_event: Click | None = None
    key: str = ""


def component_of(value: Any) -> Component | None:
    """What a panel returned as a component; ``None`` for nothing to show.

    Raises:
        ValueError: if it is neither a component nor styled text.
    """
    if value is None or isinstance(value, Component):
        return value
    lines = styled_lines([value] if isinstance(value, tuple) else value)  # a (text, style) pair is one line
    return Component("lines", {"lines": lines}) if lines else None


def _children(values: Iterable[Any]) -> tuple[Component, ...]:
    return tuple(child for value in values if (child := component_of(value)) is not None)


def _number(what: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(f"{what} must be a finite number, not {value!r}")
    return float(value)


def _click(what: str, fn: Any) -> Click:
    if not callable(fn):
        raise ValueError(f"{what} must be callable")
    return fn


def column(*children: Any) -> Component:
    """``children`` one below the other. ``None`` is skipped, so a part can be left out with ``x if wanted else None``."""
    return Component("column", children=_children(children))


def row(*children: Any) -> Component:
    """``children`` side by side, sharing the width."""
    return Component("row", children=_children(children))


def text(value: Any) -> Component:
    """Styled text: what a panel may return as it is, to put next to other components."""
    return component_of(value) or Component("lines", {"lines": []})


def progress(value: float, total: float = 1.0, label: str = "", style: str = "accent") -> Component:
    """A bar filled to ``value`` of ``total``, with ``label`` after it."""
    full = _number("progress: total", total)
    part = _number("progress: value", value) / full if full > 0 else 0.0
    return Component("progress", {"value": min(1.0, max(0.0, part)), "label": str(label), "style": _style(style)})


def chart(values: Iterable[float], label: str = "", style: str = "accent") -> Component:
    """A small bar chart of ``values`` in one line, the newest at the right, with ``label`` after it."""
    numbers = [_number("chart: a value", value) for value in values]
    return Component("chart", {"values": numbers, "label": str(label), "style": _style(style)})


def table(rows: Iterable[Sequence[Any]], header: bool = False) -> Component:
    """``rows`` of cells in aligned columns; the first column takes the room that is left and is cut if it does not fit.
    With ``header`` the first row is a heading."""
    cells: list[list[StyledLine]] = [[styled_line(cell) for cell in line] for line in rows]
    return Component("table", {"rows": cells, "header": header})


def button(label: str, on_click: Click, *, key: str = "") -> Component:
    """A button that calls ``on_click(ctx)``. Give buttons with the same label in one panel a different ``key`` each
    (an id, not a position), so that a click on one never reaches another after a redraw."""
    return Component("button", {"label": str(label)}, on_event=_click("button: on_click", on_click), key=key or str(label))


def grid(cells: Iterable[Any], columns: int, on_click: Click | None = None, *, key: str = "grid") -> Component:
    """Short styled ``cells`` in rows of ``columns``; a click on one calls ``on_click(ctx, index)``."""
    if isinstance(columns, bool) or not isinstance(columns, int) or columns < 1:
        raise ValueError("grid: columns must be an integer >= 1")
    pieces = [styled_line(cell) for cell in cells]
    return Component(
        "grid",
        {"cells": pieces, "columns": columns},
        on_event=None if on_click is None else _click("grid: on_click", on_click),
        key=key,
    )


def markdown(source: str) -> Component:
    """``source`` drawn as the model's replies are."""
    return Component("markdown", {"text": str(source)})


def code(source: str, path: str = "", start: int = 1) -> Component:
    """Source code highlighted for the file ``path``, its lines numbered from ``start``."""
    return Component("code", {"text": str(source), "path": str(path), "start": start})


def diff(unified: str, path: str = "") -> Component:
    """A unified diff (``git diff`` of one file), highlighted for ``path``."""
    return Component("diff", {"diff": str(unified), "path": str(path)})


def _style(style: str) -> str:
    return styled_line(("", style))[0][1]  # checks the names
