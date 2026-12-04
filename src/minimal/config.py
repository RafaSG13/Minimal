"""Settings and saved state in ``~/.minimal`` and in a project's ``.minimal`` folder.

Settings are JSON files read as layers, lowest first (see :func:`read_layers`):

- ``~/.minimal/settings.json`` (``global``): written by setup, ``/theme``, ``/ui`` and
  the ``/ext`` picker too (:func:`update_global`); ``ctx.settings`` writes any layer (:func:`update_settings`).
- ``<project>/.minimal/settings.json`` (``project``): shared with the project.
- ``<project>/.minimal/settings.local.json`` (``local``): personal, not committed; the permission dialog's
  "Always allow" adds its rule here (:func:`add_allow_rule`).

``$MINIMAL_PROVIDER``/``$MINIMAL_MODEL`` and the command line beat every layer.
What each key means and how layers merge is :class:`Settings`. A project's
``permissions.allow``, ``extensions.disabled`` and ``extensions.settings`` apply
only once the user trusted the project (``/trust``); every other project key always applies.

Secrets and state live in their own files:

- ``keys.json`` (mode 0600): API keys entered during setup, stored under their
  environment-variable names. :func:`apply_keys` copies them into
  ``os.environ`` at startup, replacing variables from the shell, so every
  provider (built-in or from an extension) reads them the same way.
- ``trusted.json``: project folders the user agreed to run, as
  ``{"projects": {folder: digest}}`` (see :class:`minimal.extensions.loader.ProjectSnapshot`).
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import os
import re
import tempfile
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

HOME_DIR = Path.home() / ".minimal"
SETTINGS_FILE = HOME_DIR / "settings.json"
KEYS_FILE = HOME_DIR / "keys.json"
TRUST_FILE = HOME_DIR / "trusted.json"

SCOPES = ("global", "project", "local")
"""Settings layers, lowest first."""

RULE_RE = re.compile(r"^([A-Za-z0-9_\-]+)(?:\((.*)\))?$", re.DOTALL)
"""A permission rule: ``name`` or ``name(pattern)`` (see :mod:`minimal.core.permissions`)."""

GLOBAL_ONLY = ("marketplaces", "prompt.base", "ui.css")
"""Keys read only from :data:`SETTINGS_FILE`: a project must not choose where code, the base prompt or a stylesheet comes from."""

RISKY = ("permissions.allow", "extensions.disabled", "extensions.settings")
"""Project keys that apply only once the project is trusted."""


def _is_str_list(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(v, str) for v in value)


def _is_marketplace_list(value: object) -> bool:
    return isinstance(value, list) and all(
        isinstance(v, str)
        or (isinstance(v, dict) and set(v) == {"name", "url"} and all(isinstance(x, str) for x in v.values()))
        for v in value
    )


REASONING_EFFORTS = ("low", "medium", "high")
"""Values of the ``reasoning_effort`` setting and of ``ctx.set_reasoning_effort`` (API 2.3)."""

DEFAULT_MAX_TURNS = 50
"""Model requests one turn may make when ``agent.max_turns`` is unset."""

DEFAULT_MAX_PARALLEL = 4
"""Read-only tool calls of one reply run at once when ``tools.max_parallel`` is unset."""

DEFAULT_RETRY_ATTEMPTS = 3
"""Retries of a transient provider error when ``retry.max_attempts`` is unset."""

DEFAULT_GIT_REFRESH = 3.0
"""Seconds between the shared git status polls when ``git.refresh`` is unset."""


def _is_settings_map(value: object) -> bool:
    return isinstance(value, dict) and all(isinstance(v, dict) for v in value.values())


def _is_positive_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value > 0


def _is_non_negative_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _is_non_negative_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and value >= 0


def _is_max_tokens(value: object) -> bool:
    return _is_positive_int(value) or (
        isinstance(value, dict) and all(isinstance(k, str) and _is_positive_int(v) for k, v in value.items())
    )


UI_AREAS = ("top", "bottom", "sidebar", "left", "footer")
"""Where a widget or panel can be placed in the terminal UI (``ui.widgets``; :data:`~minimal.extensions.registry.WIDGET_AREAS`)."""

UI_STATUS_SIDES = ("left", "right")
"""Where a status-line segment can be placed (``ui.status``; :data:`~minimal.extensions.registry.STATUS_SIDES`)."""

UI_SIDEBARS = ("right", "left", "hidden")
"""Values of ``ui.sidebar``: which side the ``sidebar`` area is on, or ``hidden``."""

UI_DENSITIES = ("normal", "compact")
"""Values of ``ui.density``."""

UI_SIDEBAR_WIDTHS = (20, 80)
"""Smallest and largest ``ui.sidebar_width``."""

UI_WIDGET_HEIGHTS = (1, 100)
"""Fewest and most rows of a widget's ``ui.widgets`` ``height``."""

UI_GLYPH_LENGTHS = (1, 3)
"""Fewest and most characters of ``ui.prompt_glyph``."""


def _is_choice(*choices: str):
    return lambda value: isinstance(value, str) and value in choices


def _is_sidebar_width(value: object) -> bool:
    low, high = UI_SIDEBAR_WIDTHS
    return isinstance(value, int) and not isinstance(value, bool) and low <= value <= high


def _is_prompt_glyph(value: object) -> bool:
    low, high = UI_GLYPH_LENGTHS
    return isinstance(value, str) and low <= len(value) <= high and value.isprintable()


def _is_ui_overrides(places: tuple[str, ...], place_field: str, extra: dict[str, type] | None = None):
    """A check for ``ui.widgets`` / ``ui.status``: names → ``{<place_field>?, order?, enabled?, <extra>?}``.

    ``extra`` maps further allowed fields to their type (``ui.widgets`` also takes ``title``, ``collapsed`` and
    ``height``, a number of rows within :data:`UI_WIDGET_HEIGHTS`)."""
    extra = extra or {}

    def check(value: object) -> bool:
        if not isinstance(value, dict):
            return False
        for name, entry in value.items():
            if not isinstance(name, str) or not name or not isinstance(entry, dict):
                return False
            if not set(entry) <= {place_field, "order", "enabled", *extra}:
                return False
            if place_field in entry and entry[place_field] not in places:
                return False
            if "order" in entry and (isinstance(entry["order"], bool) or not isinstance(entry["order"], int)):
                return False
            if "enabled" in entry and not isinstance(entry["enabled"], bool):
                return False
            if any(
                field in entry and (not isinstance(entry[field], kind) or isinstance(entry[field], bool) != (kind is bool))
                for field, kind in extra.items()
            ):
                return False
            if "height" in entry and not UI_WIDGET_HEIGHTS[0] <= entry["height"] <= UI_WIDGET_HEIGHTS[1]:
                return False
        return True

    return check


def _is_ui_keys(value: object) -> bool:
    return isinstance(value, dict) and all(isinstance(k, str) and k and isinstance(v, str) for k, v in value.items())


_UI_TYPES = {
    "ui.sidebar": (_is_choice(*UI_SIDEBARS), "one of " + ", ".join(UI_SIDEBARS)),
    "ui.sidebar_width": (_is_sidebar_width, "an integer from {} to {}".format(*UI_SIDEBAR_WIDTHS)),
    "ui.widgets": (
        _is_ui_overrides(UI_AREAS, "area", {"title": str, "collapsed": bool, "height": int}),
        f'an object mapping names to {{"area": one of {", ".join(UI_AREAS)}, "order": integer, "enabled": boolean, '
        f'"title": string, "collapsed": boolean, "height": integer from {UI_WIDGET_HEIGHTS[0]} to {UI_WIDGET_HEIGHTS[1]}}}',
    ),
    "ui.status": (
        _is_ui_overrides(UI_STATUS_SIDES, "side"),
        'an object mapping names to {"side": left or right, "order": integer, "enabled": boolean}',
    ),
    "ui.keys": (_is_ui_keys, 'an object mapping action names to key names ("" unbinds)'),
    "ui.prompt_glyph": (_is_prompt_glyph, "1 to 3 printable characters"),
    "ui.placeholder": (lambda v: isinstance(v, str), "a string"),
    "ui.css": (lambda v: isinstance(v, str) and bool(v), "a path (relative to ~/.minimal) of a Textual CSS file"),
    "ui.density": (_is_choice(*UI_DENSITIES), "one of " + ", ".join(UI_DENSITIES)),
}


_TYPES = {
    "provider": (lambda v: isinstance(v, str), "a string"),
    "model": (lambda v: isinstance(v, str), "a string"),
    "theme": (lambda v: isinstance(v, str), "a string"),
    "reasoning_effort": (lambda v: v in REASONING_EFFORTS, "one of " + ", ".join(REASONING_EFFORTS)),
    "agent.max_turns": (_is_positive_int, "a positive integer"),
    "tools.max_parallel": (_is_positive_int, "a positive integer"),
    "retry.max_attempts": (_is_non_negative_int, "a non-negative integer"),
    "context_window": (_is_positive_int, "a positive integer"),
    "git.refresh": (lambda v: _is_non_negative_number(v) and v > 0, "a positive number of seconds"),
    "max_tokens": (
        _is_max_tokens,
        'a positive integer or an object mapping "provider" or "provider/model" to positive integers',
    ),
    "marketplaces": (_is_marketplace_list, "a list of URLs or {name, url} objects"),
    "prompt.base": (lambda v: isinstance(v, str), "a string"),
    "prompt.append": (lambda v: isinstance(v, str) or _is_str_list(v), "a string or a list of strings"),
    "prompt.files": (_is_str_list, "a list of strings"),
    "permissions.allow": (_is_str_list, "a list of strings"),
    "permissions.deny": (_is_str_list, "a list of strings"),
    "extensions.disabled": (_is_str_list, "a list of strings"),
    "extensions.settings": (_is_settings_map, "an object mapping extension ids to objects"),
    "ui.composer_max_lines": (_is_positive_int, "a positive integer"),
    "ui.history_size": (_is_non_negative_int, "a non-negative integer"),
    "ui.mention_max_chars": (_is_positive_int, "a positive integer"),
    "ui.notify": (lambda v: v in ("off", "bell", "osc9"), 'one of "off", "bell", "osc9"'),
    "ui.notify_after": (_is_non_negative_number, "a non-negative number of seconds"),
    "ui.preview_lines": (_is_positive_int, "a positive integer"),
}
"""Every setting as a dotted key: ``(type check, type name for errors)``."""
_TYPES.update(_UI_TYPES)

_GROUPS = ("prompt", "permissions", "extensions", "agent", "tools", "retry", "ui", "git")
"""Top-level keys holding an object of settings."""


def split_key(key: str | tuple[str, ...]) -> tuple[str, list[str]]:
    """``(setting, rest)`` of a dotted key: the longest prefix that is a setting of :data:`_TYPES`, and the names below it.

    ``ui.widgets.git.area`` is ``("ui.widgets", ["git", "area"])``; a tuple holds the names when one contains a dot.
    API 2.4.

    Raises:
        ValueError: if no prefix is a setting, naming the settings.
    """
    parts = list(key) if isinstance(key, tuple) else key.split(".")
    for end in range(len(parts), 0, -1):
        base = ".".join(parts[:end])
        if base in _TYPES:
            return base, parts[end:]
    shown = key if isinstance(key, str) else ".".join(key)
    raise ValueError(f"unknown setting '{shown}'; see docs/settings.md for the keys (/settings shows the ones in effect)")


def deep_merge(low: dict, high: dict) -> dict:
    """``low`` with ``high`` over it: objects present in both are merged key by key, anything else is ``high``'s.
    Neither argument is changed."""
    merged = dict(low)
    for key, value in high.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            value = deep_merge(merged[key], value)
        merged[key] = value
    return merged


def project_settings_files(cwd: str) -> dict[str, Path]:
    """The project and local settings files of ``cwd``, by scope."""
    folder = Path(cwd) / ".minimal"
    return {"project": folder / "settings.json", "local": folder / "settings.local.json"}


def settings_files(cwd: str) -> dict[str, Path]:
    """Every settings file read for ``cwd``, by scope, lowest layer first."""
    return {"global": SETTINGS_FILE, **project_settings_files(cwd)}


@dataclass(frozen=True)
class Layer:
    """One settings file as read: ``data`` maps dotted keys (``prompt.append``) to validated values."""

    scope: str
    path: Path
    data: dict


def read_layers(cwd: str) -> tuple[list[Layer], list[str]]:
    """Read the global, project and local settings files, skipping missing ones.

    Returns:
        ``(layers, errors)``. A file that is not a JSON object is left out with one
        error; a key that is unknown, has the wrong type, or is global-only in a
        project file is dropped with one error each.
    """
    layers, errors = [], []
    for scope, path in settings_files(cwd).items():
        if not path.exists():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, ValueError) as e:
            errors.append(f"{path}: not valid JSON ({e})")
            continue
        if not isinstance(raw, dict):
            errors.append(f"{path}: not valid JSON (the top level must be an object)")
            continue
        data, problems = _validate(raw, scope)
        errors.extend(f"{path}: {p}" for p in problems)
        layers.append(Layer(scope, path, data))
    return layers, errors


def _validate(raw: dict, scope: str) -> tuple[dict, list[str]]:
    """Flatten ``raw`` to dotted keys, keeping the valid ones; return them and one problem per dropped key."""
    flat, problems = {}, []
    for key, value in raw.items():
        if key == "$schema":
            continue
        if key in _GROUPS:
            if not isinstance(value, dict):
                problems.append(f"{key} must be an object")
                continue
            flat.update({f"{key}.{sub}": v for sub, v in value.items()})
        else:
            flat[key] = value
    data = {}
    for key, value in flat.items():
        check = _TYPES.get(key)
        if check is None:
            problems.append(f"unknown setting '{key}'")
        elif not check[0](value):
            problems.append(f"{key} must be {check[1]}")
        elif key in GLOBAL_ONLY and scope != "global":
            problems.append(f"{key} is only read from ~/.minimal/settings.json")
        else:
            if key == "prompt.append" and isinstance(value, str):
                value = [value]
            if key.startswith("permissions."):
                bad = [rule for rule in value if not RULE_RE.fullmatch(rule)]
                problems.extend(f"invalid permission rule {rule!r}: use name or name(pattern)" for rule in bad)
                value = [rule for rule in value if rule not in bad]
            data[key] = value
    return data, problems


@dataclass(frozen=True)
class Settings:
    """The effective settings: ``layers`` merged, with project trust applied.

    Args:
        layers: From :func:`read_layers`, lowest first.
        trusted: Whether the project's trust-gated keys (:data:`RISKY`) apply.
        project_trusted: Whether the user trusted the project: ``/trust`` accepted what it asks to be trusted
            for, or ``--trust-project``. Unlike ``trusted`` it is false for a project that asks for nothing.
    """

    layers: tuple[Layer, ...] = ()
    trusted: bool = False
    project_trusted: bool = False

    def scalar(self, key: str) -> tuple[Any, str | None]:
        """``(value, scope)`` of ``key`` from the highest layer that sets it; ``(None, None)`` if none does."""
        for layer in reversed(self.layers):
            if key in layer.data:
                return layer.data[key], layer.scope
        return None, None

    @property
    def provider(self) -> str | None:
        return self.scalar("provider")[0]

    @property
    def model(self) -> str | None:
        return self.scalar("model")[0]

    @property
    def theme(self) -> str | None:
        return self.scalar("theme")[0]

    @property
    def reasoning_effort(self) -> str | None:
        """The ``reasoning_effort`` setting (one of :data:`REASONING_EFFORTS`); ``None`` if unset."""
        return self.scalar("reasoning_effort")[0]

    @property
    def max_turns(self) -> int:
        """The ``agent.max_turns`` setting: most model requests of one turn; :data:`DEFAULT_MAX_TURNS` if unset."""
        return self.scalar("agent.max_turns")[0] or DEFAULT_MAX_TURNS

    @property
    def max_parallel(self) -> int:
        """The ``tools.max_parallel`` setting: most read-only tool calls run at once; :data:`DEFAULT_MAX_PARALLEL` if unset."""
        return self.scalar("tools.max_parallel")[0] or DEFAULT_MAX_PARALLEL

    @property
    def retry_max_attempts(self) -> int:
        """The ``retry.max_attempts`` setting: how often a transient provider error is retried when no ``provider_error``
        handler decides; :data:`DEFAULT_RETRY_ATTEMPTS` if unset, ``0`` turns the default retry off."""
        value = self.scalar("retry.max_attempts")[0]
        return DEFAULT_RETRY_ATTEMPTS if value is None else value

    @property
    def context_window(self) -> int | None:
        """The ``context_window`` setting: the model's context size in tokens, overriding what minimal knows; ``None`` if unset."""
        return self.scalar("context_window")[0]

    @property
    def git_refresh(self) -> float:
        """The ``git.refresh`` setting: seconds between the shared git status polls (:meth:`Context.git`); :data:`DEFAULT_GIT_REFRESH` if unset."""
        return float(self.scalar("git.refresh")[0] or DEFAULT_GIT_REFRESH)

    def max_tokens_for(self, provider: str, model: str) -> int | None:
        """The ``max_tokens`` setting for ``model`` of ``provider``: the integer, or the object's
        ``"provider/model"`` entry, else its ``"provider"`` entry; ``None`` if unset (the provider's default)."""
        value = self.scalar("max_tokens")[0]
        if isinstance(value, int):
            return value
        if isinstance(value, dict):
            return value.get(f"{provider}/{model}") or value.get(provider)
        return None

    def _applies(self, layer: Layer, key: str) -> bool:
        return self.trusted or layer.scope == "global" or key not in RISKY

    def _concat(self, key: str) -> list[tuple[Any, str]]:
        return [
            (value, layer.scope)
            for layer in self.layers
            if self._applies(layer, key)
            for value in layer.data.get(key, [])
        ]

    @property
    def marketplaces(self) -> list[str | dict[str, str]]:
        return list(self._global().get("marketplaces", []))

    @property
    def prompt_base(self) -> Path | None:
        base = self._global().get("prompt.base")
        return None if base is None else Path(base).expanduser()

    @property
    def prompt_append(self) -> list[str]:
        return [text for text, _ in self._concat("prompt.append")]

    @property
    def prompt_files(self) -> tuple[list[str], str]:
        """``(files, scope)``; ``(["AGENTS.md"], "default")`` when no layer sets them."""
        files, scope = self.scalar("prompt.files")
        return (list(files), scope) if scope else (["AGENTS.md"], "default")

    @property
    def allow(self) -> list[tuple[str, str]]:
        """``(rule, scope)`` of every allow rule that applies (a project's only once trusted)."""
        return self._concat("permissions.allow")

    @property
    def deny(self) -> list[tuple[str, str]]:
        return self._concat("permissions.deny")

    @property
    def disabled(self) -> frozenset[str]:
        """Ids not to load (a project's only once trusted: it could switch off a global guardrail)."""
        return frozenset(ext for ext, _ in self._concat("extensions.disabled"))

    def extension_settings(self, ext_id: str, deep: Collection[str] = ()) -> dict:
        """The user's settings for extension ``ext_id``: each layer's object updating the lower ones (a project's only once trusted).

        A key listed in ``deep`` (an extension's ``"merge": "deep"`` settings, API 2.4) whose values are objects is merged
        key by key through the layers instead of replaced by the highest one.
        """
        merged: dict = {}
        for layer in self.layers:
            if not self._applies(layer, "extensions.settings"):
                continue
            for key, value in layer.data.get("extensions.settings", {}).get(ext_id, {}).items():
                if key in deep and isinstance(value, dict) and isinstance(merged.get(key), dict):
                    value = deep_merge(merged[key], value)
                merged[key] = value
        return merged

    def get(self, key: str, default: Any = None, *, deep: Mapping[str, Collection[str]] | None = None) -> Any:
        """The effective value of ``key`` (dotted, e.g. ``ui.sidebar`` or ``extensions.settings.lenses.head``): the layers
        merged the way minimal reads them; ``default`` if no layer that applies sets it. API 2.4.

        Scalars come from the highest layer that sets them; ``prompt.append``, ``permissions.*`` and
        ``extensions.disabled`` are the layers' lists joined (project and local ones only once trusted); ``ui.widgets``,
        ``ui.status`` and ``ui.keys`` are merged entry by entry (:meth:`ui_map`); ``extensions.settings`` is merged per
        extension id (:meth:`extension_settings`; ``deep`` maps an extension id to its ``"merge": "deep"`` keys). A key
        below one of those (``ui.widgets.git.area``, ``extensions.settings.lenses.head``) is looked up in the merged
        object. The result is a copy: changing it does not change the settings.

        Raises:
            ValueError: if ``key`` is not a setting (see :func:`split_key`).
        """
        base, rest = split_key(key)
        found = True
        if base in ("prompt.append", "permissions.allow", "permissions.deny", "extensions.disabled"):
            value: Any = [v for v, _ in self._concat(base)]
            found = any(base in layer.data and self._applies(layer, base) for layer in self.layers)
        elif base == "marketplaces":
            value, found = self._global().get(base), base in self._global()
        elif base in ("ui.widgets", "ui.status", "ui.keys"):
            value = self.ui_map(base)
            found = any(base in layer.data for layer in self.layers)
        elif base == "extensions.settings":
            ids = {
                ext
                for layer in self.layers
                if self._applies(layer, base)
                for ext in layer.data.get(base, {})
            }
            value = {ext: self.extension_settings(ext, (deep or {}).get(ext, ())) for ext in sorted(ids)}
            found = bool(ids)
        else:
            value, scope = self.scalar(base)
            found = scope is not None
        for part in rest:
            if not (found and isinstance(value, dict) and part in value):
                return default
            value = value[part]
        return copy.deepcopy(value) if found else default

    def layers_setting(self, key: str) -> dict[str, Any]:
        """``{scope: value}`` for every layer that sets ``key`` and applies, lowest layer first. API 2.4.

        ``key`` is dotted as for :meth:`get`; the values are the layers' own, not merged. A project's
        trust-gated key is left out while the project is not trusted.

        Raises:
            ValueError: if ``key`` is not a setting.
        """
        base, rest = split_key(key)
        found: dict[str, Any] = {}
        for layer in self.layers:
            if base not in layer.data or not self._applies(layer, base) or (base in GLOBAL_ONLY and layer.scope != "global"):
                continue
            value = layer.data[base]
            for part in rest:
                if not isinstance(value, dict) or part not in value:
                    break
                value = value[part]
            else:
                found[layer.scope] = copy.deepcopy(value)
        return found

    @property
    def ui_sidebar(self) -> str:
        """Which side the ``sidebar`` area is on (``ui.sidebar``): ``right`` (default), ``left`` or ``hidden``."""
        return self.scalar("ui.sidebar")[0] or "right"

    @property
    def ui_sidebar_width(self) -> int | None:
        """``ui.sidebar_width``; ``None`` if unset (the UI's own width, 36)."""
        return self.scalar("ui.sidebar_width")[0]

    @property
    def ui_density(self) -> str:
        """``ui.density``: ``normal`` (default) or ``compact``."""
        return self.scalar("ui.density")[0] or "normal"

    @property
    def ui_prompt_glyph(self) -> str | None:
        """``ui.prompt_glyph``; ``None`` if unset (the theme's)."""
        return self.scalar("ui.prompt_glyph")[0]

    @property
    def ui_placeholder(self) -> str | None:
        """``ui.placeholder``; ``None`` if unset (the built-in hint)."""
        return self.scalar("ui.placeholder")[0]

    @property
    def ui_css(self) -> Path | None:
        """The user stylesheet (``ui.css``, global only): relative to :data:`HOME_DIR`, ``~`` allowed; ``None`` if unset."""
        value = self._global().get("ui.css")
        return None if value is None else HOME_DIR / Path(value).expanduser()

    def ui_map(self, key: str) -> dict[str, Any]:
        """``ui.widgets``, ``ui.status`` or ``ui.keys``: each layer's entries update the lower ones, entry by entry.

        ``ui.keys`` entries are strings; the others objects, merged field by field: a higher layer's
        ``{"order": 3}`` keeps the lower layer's ``area``.
        """
        merged: dict[str, Any] = {}
        for layer in self.layers:
            for name, entry in layer.data.get(key, {}).items():
                merged[name] = {**merged.get(name, {}), **entry} if isinstance(entry, dict) else entry
        return merged

    @property
    def untrusted_risky(self) -> bool:
        """Whether project or local files set trust-gated keys that do not apply because the project is not trusted."""
        return not self.trusted and bool(risky_subset(self.layers))

    def _global(self) -> dict:
        return next((layer.data for layer in self.layers if layer.scope == "global"), {})


def risky_subset(layers) -> dict:
    """The trust-gated keys set by project and local layers: ``{scope: {key: value}}``; ``{}`` if none."""
    subset = {}
    for layer in layers:
        if layer.scope == "global":
            continue
        found = {key: layer.data[key] for key in RISKY if key in layer.data}
        if found:
            subset[layer.scope] = found
    return subset


def load_global() -> dict:
    """The validated global settings (dotted keys); ``{}`` if the file is missing or not a JSON object."""
    try:
        raw = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return {}
    return _validate(raw, "global")[0] if isinstance(raw, dict) else {}


def update_global(changes: dict[str | tuple[str, ...], Any]) -> None:
    """:func:`update_settings` on :data:`SETTINGS_FILE`: what setup, ``/theme``, ``/ext`` and the marketplaces use."""
    update_settings(changes)


def update_settings(
    changes: Mapping[str | tuple[str, ...], Any], *, scope: str = "global", cwd: str = "", trusted: bool = False
) -> Path:
    """Set keys of the settings file of ``scope`` (``None`` deletes one), keeping everything else; return that file.

    A dotted key (``ui.sidebar``, ``extensions.settings.lenses.head``) sets a key inside its group objects, which are
    created as needed; a key may also be a tuple of names (for one that contains a dot). Group objects left empty are
    removed. Every key must be a setting (:data:`_TYPES`) and the value left at it must pass the same check as when
    settings are loaded; the file is written (atomically, mode 0600, by :func:`write_private` for the global one) only
    if every change is valid, so a refused change writes nothing. API 2.4 added ``scope``.

    Args:
        changes: Dotted key (or tuple of names) -> value; ``None`` deletes.
        scope: ``"global"``, ``"project"`` or ``"local"`` (:data:`SCOPES`).
        cwd: The project folder, for ``project`` and ``local``.
        trusted: Whether the project's trust-gated keys apply now (:attr:`Settings.trusted`): :data:`RISKY` keys are
            written to a project or local file only then.

    Raises:
        ValueError: if ``scope`` is unknown, a key is unknown, :data:`GLOBAL_ONLY` or (untrusted) :data:`RISKY` in a
            project or local file, a value is invalid, or the file exists but is not a JSON object, or a group in it
            is not one: it is left untouched for the user to fix.
    """
    if scope not in SCOPES:
        raise ValueError(f"scope must be one of {', '.join(SCOPES)}, not {scope!r}")
    if scope == "global":
        path = SETTINGS_FILE
    elif not cwd:
        raise ValueError(f"the {scope} settings need the project folder")
    else:
        path = project_settings_files(cwd)[scope]
    touched: dict[str, str] = {}
    for key in changes:
        base, _ = split_key(key)
        shown = key if isinstance(key, str) else ".".join(key)
        if scope != "global" and base in GLOBAL_ONLY:
            raise ValueError(f"{shown} is only read from ~/.minimal/settings.json: set it in the global scope")
        if scope != "global" and base in RISKY and not trusted:
            raise ValueError(
                f"{shown} is a trust-gated setting and this project is not trusted yet: review and accept it with "
                f"/trust first, or set it in the global scope"
            )
        touched[base] = shown
    data = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            raise ValueError(f"{path} is not valid JSON ({e}); fix it first") from None
        if not isinstance(data, dict):
            raise ValueError(f"{path} is not a JSON object; fix it first")
    for key, value in changes.items():
        names = list(key) if isinstance(key, tuple) else key.split(".")
        target = data
        parents: list[tuple[dict, str]] = []
        for i, part in enumerate(names[:-1]):
            child = target.get(part, {})
            if not isinstance(child, dict):
                raise ValueError(f"{path}: {'.'.join(names[: i + 1])} is not a JSON object; fix it first")
            target[part] = child
            parents.append((target, part))
            target = child
        if value is None:
            target.pop(names[-1], None)
        else:
            target[names[-1]] = value
        for container, part in reversed(parents):
            if container[part]:
                break
            del container[part]
    for base, shown in touched.items():
        _check_written(data, base, shown)
    if scope == "global":
        write_private(path, data)
    else:
        path.parent.mkdir(exist_ok=True)
        _write_atomic(path, data)
    return path


def _check_written(data: dict, base: str, shown: str) -> None:
    """Raise ``ValueError`` naming ``shown`` unless the value ``data`` holds for setting ``base`` passes its check."""
    value: Any = data
    for part in base.split("."):
        if not isinstance(value, dict) or part not in value:
            return  # deleted (or never set): nothing to check
        value = value[part]
    check = _TYPES[base]
    if not check[0](value):
        raise ValueError(f"{shown}: {base} must be {check[1]}")
    if base.startswith("permissions."):
        bad = [rule for rule in value if not RULE_RE.fullmatch(rule)]
        if bad:
            raise ValueError(f"{shown}: invalid permission rule {bad[0]!r}: use name or name(pattern)")


def add_allow_rule(cwd: str, rule: str) -> Path:
    """Add ``rule`` to ``permissions.allow`` in the project's ``settings.local.json`` (not committed); return that file.

    The file is read, validated with the same checks as when settings are loaded, and written back atomically with
    mode 0600 as :func:`write_private` does; the project's ``.minimal`` folder is created if missing but its mode is
    left alone (it is the project's, not minimal's private state).
    Everything else in the file is kept, and nothing is written if ``rule`` is already there.

    Raises:
        ValueError: if ``rule`` is not ``name`` or ``name(pattern)``, or the file exists but is not a JSON object,
            has a ``permissions`` that is not an object or a ``permissions.allow`` that is not a list of strings:
            it is left untouched for the user to fix.
    """
    if RULE_RE.fullmatch(rule) is None:
        raise ValueError(f"invalid permission rule {rule!r}: use name or name(pattern)")
    path = project_settings_files(cwd)["local"]
    data: Any = {}
    if path.exists():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (UnicodeDecodeError, ValueError) as e:
            raise ValueError(f"{path} is not valid JSON ({e}); fix it first") from None
        if not isinstance(data, dict):
            raise ValueError(f"{path} is not a JSON object; fix it first")
    permissions = data.setdefault("permissions", {})
    if not isinstance(permissions, dict):
        raise ValueError(f"{path}: permissions must be an object; fix it first")
    allow = permissions.setdefault("allow", [])
    if not _TYPES["permissions.allow"][0](allow):
        raise ValueError(f"{path}: permissions.allow must be {_TYPES['permissions.allow'][1]}; fix it first")
    if rule not in allow:
        allow.append(rule)
        path.parent.mkdir(exist_ok=True)
        _write_atomic(path, data)
    return path


def load_keys() -> dict[str, str]:
    """Return the saved API keys by environment-variable name.

    Raises:
        ValueError: if the file exists but cannot be parsed.
    """
    return _read_json(KEYS_FILE) or {}


_injected_keys: set[str] = set()
"""Names this process copied into ``os.environ`` from the key store; kept even if the file later changes."""


def injected_key_names() -> frozenset[str]:
    """Names of the saved keys this process put in ``os.environ`` (by :func:`apply_keys` or :func:`save_key`)."""
    return frozenset(_injected_keys)


def save_key(name: str, value: str) -> None:
    """Save API key ``value`` under environment-variable ``name`` and set it in ``os.environ``."""
    keys = load_keys()
    keys[name] = value
    write_private(KEYS_FILE, keys)
    os.environ[name] = value
    _injected_keys.add(name)


def apply_keys() -> None:
    """Copy the saved API keys into ``os.environ``, overriding the shell's values."""
    keys = load_keys()
    os.environ.update(keys)
    _injected_keys.update(keys)


def load_trusted() -> dict[str, str]:
    """Return the trusted project folders: resolved path -> digest of what the user accepted.

    Empty if nothing was trusted yet or the file is unreadable (an unreadable store trusts nothing).
    """
    try:
        data = _read_json(TRUST_FILE) or {}
    except ValueError:
        return {}
    projects = data.get("projects")
    if not (isinstance(projects, dict) and all(isinstance(v, str) for v in projects.values())):
        return {}
    return projects


def save_trusted(directory: str, digest: str) -> None:
    """Remember that the user trusted what hashes to ``digest`` in project folder ``directory``."""
    write_private(TRUST_FILE, {"projects": {**load_trusted(), directory: digest}})


def _read_json(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text())
    except ValueError:
        data = None
    if not isinstance(data, dict):
        raise ValueError(f"{path} is unreadable; run `minimal --setup` again.")
    return data


def private_dir(path: Path) -> None:
    """Create folder ``path`` if missing and make it accessible to the owner only (mode 0700).

    Missing parents are created with mode 0700 too (``~/.minimal`` before
    ``~/.minimal/sessions``); existing parents are left as they are.
    """
    if not path.parent.exists():
        private_dir(path.parent)
    path.mkdir(exist_ok=True, mode=0o700)
    if path.stat().st_mode & 0o077:
        os.chmod(path, 0o700)


def project_data_dir(cwd: str) -> Path:
    """``~/.minimal/data/projects/<key>``: where the project in ``cwd`` keeps its saved state outside the repository.

    ``<key>`` is a hash of the real path of ``cwd``. The folder is not created; see :func:`private_dir`.
    """
    key = hashlib.sha256(os.path.realpath(cwd).encode()).hexdigest()[:16]
    return HOME_DIR / "data" / "projects" / key


def write_private(path: Path, data: dict) -> None:
    """Write ``data`` as JSON atomically with mode 0600, in a folder with mode 0700.

    The temporary file has a fresh random name and is created exclusively, so a
    file or symlink planted next to ``path`` is never written through.
    """
    private_dir(path.parent)
    _write_atomic(path, data)


def _write_atomic(path: Path, data: dict) -> None:
    """:func:`write_private` without touching the folder: the file is mode 0600 and replaced atomically."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(json.dumps(data, indent=2))
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
