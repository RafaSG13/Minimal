"""What the ``/ext`` picker shows of a marketplace's items: labels for its lists and the details beside them."""

from __future__ import annotations

import os
from pathlib import Path

from minimal.extensions import loader, marketplace
from minimal.extensions.metadata import read_metadata

CATEGORY_LABELS = {"extensions": "Extensions", "themes": "Themes", "tools": "Tools", "widgets": "TUI components"}
"""How the ``/ext`` picker names each marketplace category."""

GONE = "gone"
"""The pseudo-category of installed items their marketplace no longer offers."""


def marketplace_label(url: str) -> str:
    """A marketplace as the pickers name it: ``name (url)``, plus where it comes from."""
    name = marketplace.names().get(url)
    text = url if name is None else f"{name} ({url})"
    if url == marketplace.DEFAULT_URL:
        text += " (default)"
    if url == os.environ.get("MINIMAL_MARKETPLACE"):
        text += " ($MINIMAL_MARKETPLACE)"
    return text


def relations(path: Path) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """The extension's ``__depends__`` and ``__conflicts__``; both empty if it has none or cannot be read."""
    try:
        source = loader.read_extensions([path])[0]
        meta = read_metadata(source.entry, str(source.entry_path))
    except (OSError, ValueError):
        return (), ()
    return tuple(meta.depends), tuple(meta.conflicts)


def ext_relations(path: Path) -> str:
    """``(needs a, b; conflicts with c)`` from the extension's ``__depends__`` and ``__conflicts__``; ``""`` if none or unreadable."""
    depends, conflicts = relations(path)
    parts = [f"needs {', '.join(depends)}"] if depends else []
    parts += [f"conflicts with {', '.join(conflicts)}"] if conflicts else []
    return f"({'; '.join(parts)})" if parts else ""


def entry_label(entry: marketplace.Entry) -> str:
    """One line for an extension: its listing, then what is installed and what an update would do."""
    label = marketplace.format_listing(entry.listing)
    if entry.release.newer is not None:
        label += f" · latest for this minimal (newer needs API {entry.release.newer.api})"
    if entry.outdated:
        label += " · update available"
        old, new = entry.installed_version, entry.listing.version
        if old and new and old != new:
            label += f" ({old} → {new})"
    elif entry.installed:
        label += f" · installed ({', '.join(entry.installed)})"
        if entry.modified:
            label += " · local changes"
    if not entry.listing.compatible:
        label += f" · not for this minimal (API {entry.listing.api})"
    return label


def category_label(category: str, entries: list[marketplace.Entry]) -> str:
    installed = sum(1 for e in entries if e.installed)
    label = f"{CATEGORY_LABELS[category]} ({len(entries)}"
    return label + (f", {installed} installed)" if installed else ")")


def entry_key(entry: marketplace.Entry) -> str:
    """The id of an extension in the list: ``category/name``."""
    return f"{entry.listing.category}/{entry.listing.name}"


def gone_key(orphan: marketplace.Orphan) -> str:
    """The id of an installed copy its marketplace dropped: ``gone:scope:category/name``."""
    return f"{GONE}:{orphan.scope}:{marketplace.lock_id(orphan.category, orphan.name)}"


def status_text(entry: marketplace.Entry) -> str:
    """The short state of an extension for a list row: ``""`` if it is not installed and compatible."""
    if not entry.listing.compatible:
        return "not for this minimal"
    if entry.outdated:
        return "update available"
    if entry.installed:
        return "installed · local changes" if entry.modified else "installed"
    return ""


def entry_detail(entry: marketplace.Entry) -> str:
    """Everything the marketplace says about an extension, for the pane beside the list."""
    listing = entry.listing
    head = [listing.name, f"{CATEGORY_LABELS.get(listing.category, listing.category)} · version {listing.version or '?'}"]
    if listing.api:
        head[1] += f" · API {listing.api}"
    lines = [*head, "", listing.description or "(no description)", ""]
    if entry.installed:
        installed = f"Installed: {', '.join(entry.installed)}"
        if entry.installed_version:
            installed += f" (version {entry.installed_version})"
        lines.append(installed)
    else:
        lines.append("Not installed")
    if entry.outdated:
        change = f"{entry.installed_version} → {listing.version}" if entry.installed_version != listing.version else ""
        lines.append(f"Update available: {change}".rstrip(": "))
    if entry.modified:
        lines.append(f"Local changes in: {', '.join(entry.modified)} (updating overwrites them)")
    if not listing.compatible:
        lines.append(f"Not for this minimal: {listing.problem}")
    if entry.release.newer is not None:
        lines.append(f"HEAD has version {entry.release.newer.version}, which needs API {entry.release.newer.api}; this offers the newest for this minimal")
    depends, conflicts = relations(listing.path)
    extras = (
        ("Tags", listing.tags),
        ("Python packages", listing.dependencies),
        ("Needs extensions", depends),
        ("Conflicts with", conflicts),
    )
    lines += [f"{name}: {', '.join(values)}" for name, values in extras if values]
    lines += ["", f"From {marketplace.label(entry.release.url)} at {entry.release.commit[:8]}"]
    return "\n".join(lines)


def gone_detail(orphan: marketplace.Orphan, url: str) -> str:
    """The details of an installed copy that its marketplace no longer offers."""
    return "\n".join(
        [
            orphan.name,
            f"{CATEGORY_LABELS.get(orphan.category, orphan.category)} · installed ({orphan.scope})",
            "",
            f"{marketplace.label(url)} no longer offers it. Unticking removes the installed copy.",
            "",
            str(orphan.path),
        ]
    )
