"""Slash commands: the built-ins, registered into the :class:`~minimal.extensions.registry.Registry` by
:func:`register_builtin_commands` (the :class:`~minimal.core.app.App` calls it on every reload).

Every command is called as ``run(args, ctx)``, where ``args`` is the text after the command
name and ``ctx`` is the app's :class:`~minimal.core.context.Context`; built-ins are core code
and reach the :class:`~minimal.core.app.App` through it (:func:`_app`). Commands registered
by extensions take precedence over built-ins with the same name
(:meth:`~minimal.core.app.App.run_command`). Commands print their output; the terminal UI shows it in the transcript.
"""

from __future__ import annotations

import json
import shlex
import sys
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from minimal import config
from minimal.core.app import App, ExitRepl, _visible
from minimal.core.context import Context
from minimal.core.layout import Placed, resolve, resolve_keys
from minimal.core.session import (
    TORN_NOTICE,
    list_sessions,
    new_id,
    open_session,
    preview,
    project_dir,
    prompt_text,
    session_header,
    user_prompts,
)
from minimal.extensions import audit, loader, marketplace
from minimal.extensions.registry import MODE_OFF, STATUS_SIDES, WIDGET_AREAS, CommandComplete, Registry
from minimal.providers import login_provider
from minimal.ui import ext_settings, setup
from minimal.ui.ext_browse import (
    CATEGORY_LABELS,
    category_label,
    entry_detail,
    entry_key,
    entry_label,
    ext_relations,
    gone_detail,
    gone_key,
    marketplace_label,
    status_text,
)
from minimal.ui.export import assistant_texts, native_copy, session_markdown


def _app(ctx: Context) -> App:
    """The App behind ``ctx``: built-ins are core code and reach the App."""
    return ctx._app


def _help(args: str, ctx: Context) -> None:
    """Print the commands, then the key bindings, optionally filtered.

    ``args`` is a case-insensitive substring tested against a command's ``/name`` and description and a key
    binding's key, action and description.
    """
    needle = args.lower()

    def hit(*fields: str) -> bool:
        return any(needle in field.lower() for field in fields)

    commands = [
        f"  /{name:<10} {cmd.description}"
        for name, cmd in _app(ctx).commands().items()
        if hit(f"/{name}", cmd.description)
    ]
    keys = [
        f"  {k.key:<14} {k.description}" + ("" if k.source == "built-in" else f"  [{k.source}]")
        for k in ctx.keybindings()
        if hit(k.key, k.action, k.description)
    ]
    sections = [["Commands:", *commands]] * bool(commands) + [["Keys:", *keys]] * bool(keys)
    if not sections:
        print(f"Nothing matches {args!r}; /help without text lists everything.")
        return
    print("\n\n".join("\n".join(section) for section in sections))


def _new(args: str, ctx: Context) -> None:
    app = _app(ctx)
    app.switch_session(open_session(new_id(), app.cwd))
    print(f"New session: {app.session.id}")


def _split_all(args: str) -> tuple[bool, list[str]]:
    """Whether ``--all`` is among the words of ``args``, and the other words."""
    words = args.split()
    rest = [w for w in words if w != "--all"]
    return len(rest) != len(words), rest


def _session_label(id: str, all_projects: bool) -> str:
    header = session_header(id)
    where = f"  {header.get('cwd') or '?'}" if all_projects else ""
    parent = f"  (from {header['parent']})" if isinstance(header.get("parent"), str) and header["parent"] else ""
    return f"{id}{where}  {preview(id)}{parent}".rstrip()


def _sessions(args: str, ctx: Context) -> None:
    app = _app(ctx)
    all_projects, rest = _split_all(args)
    if rest:
        raise ValueError("usage: /sessions [--all]")
    ids = list_sessions(None if all_projects else app.cwd)
    print("\n".join(_session_label(i, all_projects) for i in ids) or "(none)")


RESUME_CHOICES = 30
"""Most sessions offered by the ``/resume`` picker: the newest ones."""


def _resume(args: str, ctx: Context) -> None:
    app = _app(ctx)
    all_projects, rest = _split_all(args)
    if len(rest) > 1:
        raise ValueError("usage: /resume [--all] [id]")
    if rest:
        id = rest[0]
        if id == app.session.id:
            print(f"Already in session {id}.")
            return
        if id not in list_sessions():  # open_session would quietly start a new session under that id
            raise ValueError(f"no session {id!r}; /sessions --all lists every project's")
    else:
        ids = list_sessions(None if all_projects else app.cwd)
        recent = [i for i in reversed(ids) if i != app.session.id][:RESUME_CHOICES]
        if not recent:
            print("(none)")
            return
        picked = app.frontend.choose("Resume session", [(i, _session_label(i, all_projects)) for i in recent])
        if picked is None:
            print("Cancelled.")
            return
        id = picked
    app.switch_session(open_session(id))
    elsewhere = f", from {app.session.cwd}" if app.session.cwd and app.session.cwd != project_dir(app.cwd) else ""
    print(f"Resumed session {id} ({len(app.messages)} messages{elsewhere})")
    if app.session.torn_at is not None:
        print(f"warning: {TORN_NOTICE}")


def _title(args: str, ctx: Context) -> None:
    session = _app(ctx).session
    if args.strip():
        session.set_title(args)
    print(f"Title: {session.title}" if session.title else "No title. Name this session with /title <text>.")


def _before_prompt(args: str, ctx: Context, usage: str) -> tuple[int | None, int]:
    """``(cut index, n)`` for ``/fork [n]`` and ``/rewind [n]``: the index of the ``n``-th last message the user
    wrote (``None`` when ``args`` is empty: no cut), checked against the session's messages."""
    word = args.strip()
    if not word:
        return None, 0
    if not word.isdigit() or int(word) < 1:
        raise ValueError(f"usage: {usage}")
    n = int(word)
    prompts = user_prompts(ctx.messages)
    if n > len(prompts):
        noun = "message" if len(prompts) == 1 else "messages"
        raise ValueError(f"this session has only {len(prompts)} of your {noun}")
    return prompts[-n], n


def _fork(args: str, ctx: Context) -> None:
    at, n = _before_prompt(args, ctx, "/fork [n]")
    old = ctx.session_id
    kept = len(ctx.messages) if at is None else at
    last = None if at is None else _preview(ctx.messages[at])
    ctx.fork(at)
    print(f"Forked {old} into {ctx.session_id} with its first {kept} messages; {old} stays saved (/resume {old}).")
    if last is not None:
        print(f"The fork ends before your message {n} from the end: {last}")


def _rewind(args: str, ctx: Context) -> None:
    at, n = _before_prompt(args or "1", ctx, "/rewind [n]")
    assert at is not None  # args is never empty here
    last = _preview(ctx.messages[at])
    dropped = ctx.truncate(at)
    print(f"Rewound: dropped {dropped} messages, from your message {n} from the end: {last}")


def _preview(message: dict) -> str:
    """The start of a user message on one line (60 characters at most), safe to print."""
    return _visible(" ".join(prompt_text(message).split())[:60]) or "(no text)"


def _usage(args: str, ctx: Context) -> None:
    if args:
        raise ValueError("usage: /usage")
    u = ctx.usage
    print(f"Since this minimal started ({u.requests} model requests, every agent included):")
    cache = f"{u.cache_read_tokens:,} read from the cache, {u.cache_write_tokens:,} written to it"
    print(f"  input  {u.input_tokens:>10,} tokens ({cache})")
    print(f"  output {u.output_tokens:>10,} tokens")


def _model(args: str, ctx: Context) -> None:
    app = _app(ctx)
    models: list[str] = []
    if not args or args.isdigit():
        models, problem = app.available_models()
        if problem:
            print(f"(could not fetch the model list: {problem})", file=sys.stderr)
    if args.isdigit():
        index = int(args)
        if not 1 <= index <= len(models):
            raise ValueError(f"no model number {index}; /model lists 1-{len(models)}")
        app.model = models[index - 1]
    elif args:
        app.model = args
    else:
        print(f"Models for {app.provider_name} (* = current):")
        for i, name in enumerate(models, 1):
            print(f"{'*' if name == app.model else ' '} {i:>2}. {name}")
        print("Change with /model <number or name>. Other providers: /provider")
        return
    print(f"Model: {app.model}")


def _provider(args: str, ctx: Context) -> None:
    app = _app(ctx)
    if args:
        name, _, model = args.partition(" ")
        app.use_provider(name, model.strip() or None)
        print(f"Provider: {app.provider_name} · model {app.model}")
        return
    for name, spec in app.registry.providers.items():
        mark = "*" if name == app.provider_name else " "
        print(f"{mark} {name:<10} {spec.default_model:<24} {spec.description}")


def _tools(args: str, ctx: Context) -> None:
    print(", ".join(ctx.tools))


def _mode(args: str, ctx: Context) -> None:
    modes = ctx.modes()
    if not args:
        if not modes:
            print("No modes registered: an extension adds them (/ext).")
            return
        print(f"Mode: {ctx.mode or 'none'} (* = current)")
        for name, description in modes.items():
            print(f"{'*' if name == ctx.mode else ' '} {name:<12} {description}")
        print(f"Change with /mode <name>; /mode {MODE_OFF} for none.")
        return
    name = args.strip()
    ctx.set_mode(None if name == MODE_OFF else name)
    print(f"Mode: {ctx.mode or 'none'}")


def _login(args: str, ctx: Context) -> None:
    app = _app(ctx)
    spec = login_provider(app.registry.providers, args.strip() or None, app.provider_name)
    assert spec.login is not None
    try:
        spec.login()
    except KeyboardInterrupt:  # run_command only catches Exception; keep the UI alive
        print("\nLogin cancelled.")
        return
    app.use_provider(spec.name, app.model if app.provider_name == spec.name else None)
    print(f"Provider: {app.provider_name} · model {app.model}")


def _logout(args: str, ctx: Context) -> None:
    spec = login_provider(_app(ctx).registry.providers, args.strip() or None, _app(ctx).provider_name)
    if spec.logout is None:
        raise ValueError(f"{spec.name} has no logout")
    spec.logout()


def _setup(args: str, ctx: Context) -> None:
    app = _app(ctx)
    if not setup.can_run():
        raise ValueError("setup needs a terminal")
    try:
        name, model = setup.run_setup(app.registry, app.frontend)
    except KeyboardInterrupt:  # run_command only catches Exception; keep the UI alive
        print("\nSetup cancelled.")
        return
    app.use_provider(name, model)
    print(f"Provider: {app.provider_name} · model {app.model}")


def _exit(args: str, ctx: Context) -> None:
    raise ExitRepl


def _reload(args: str, ctx: Context) -> None:
    print(ctx.reload())


def _trust(args: str, ctx: Context) -> None:
    """Show a static scan of the project's extensions and its trust-gated settings, and ask once whether to trust them.

    Trust is saved for the digest of what was reported, so files changed after the
    report stay untrusted: the reload that follows reads them again and skips them.
    """
    app = _app(ctx)
    if args:
        raise ValueError("usage: /trust")
    project = loader.read_project_snapshot(app.cwd, config.risky_subset(config.read_layers(app.cwd)[0]))
    if project is None:
        print(f"No project extensions or trust-gated settings in {Path(app.cwd, '.minimal')}.")
        return
    if app.is_trusted(project):
        print(f"The project extensions and settings in {project.root} are already trusted.")
        if app.untrusted is not None:  # trusted elsewhere since the last reload
            print(app.reload_summary())
        return
    print(audit.format_report(project))
    if not app.frontend.ask(
        "Trust and apply these project extensions/settings? Review the scan above: extensions run with your permissions."
    ):
        print("Not trusted: the project extensions and settings stay unapplied.")
        return
    config.save_trusted(project.key, project.digest)
    print(app.reload_summary())


_SCALARS = (
    "provider", "model", "theme", "max_tokens", "reasoning_effort", "agent.max_turns", "tools.max_parallel",
    "retry.max_attempts",
    "prompt.base", "prompt.files",
)  # fmt: skip
"""Settings where the highest layer wins; the others are concatenated, merged or global-only lists."""

_UI_SCALARS = ("ui.sidebar", "ui.sidebar_width", "ui.density", "ui.prompt_glyph", "ui.placeholder")
"""The ``ui.*`` settings where the highest layer wins (the others are objects merged by name, shown per layer)."""


def _settings(args: str, ctx: Context) -> None:
    """Show the settings files, the effective settings with the scope each comes from, and the reload's errors."""
    app = _app(ctx)
    if args:
        raise ValueError("usage: /settings")
    settings = app.settings
    print("Files:")
    for file_scope, path in config.settings_files(app.cwd).items():
        print(f"  {file_scope:<8} {path}{'' if path.exists() else ' (not found)'}")
    lines = []
    for key in (*_SCALARS, *_UI_SCALARS):
        value, scope = settings.scalar(key)
        if scope is not None:
            lines.append(f"{key}  {value if isinstance(value, str) else json.dumps(value)}  ({scope})")
    for layer in settings.layers:
        for key in ("marketplaces", "prompt.append", "permissions.allow", "permissions.deny", "extensions.disabled"):
            for item in layer.data.get(key, []):
                shown = f"{item['name']}={item['url']}" if isinstance(item, dict) else item
                lines.append(f"{key}  {shown}  ({layer.scope}){_untrusted_mark(settings, layer, key)}")
        for key in ("ui.widgets", "ui.status", "ui.keys"):
            if key in layer.data:
                lines.append(f"{key}  {json.dumps(layer.data[key], separators=(',', ':'))}  ({layer.scope})")
        for ext_id, values in layer.data.get("extensions.settings", {}).items():
            mark = _untrusted_mark(settings, layer, "extensions.settings")
            lines.append(f"extensions.settings  {ext_id} {json.dumps(values, separators=(',', ':'))}  ({layer.scope}){mark}")
    print("Effective:")
    print("\n".join(f"  {line}" for line in lines) or "  (defaults only)")
    if app.setting_errors:
        print("Errors:")
        print("\n".join(f"  {e}" for e in app.setting_errors))


def _untrusted_mark(settings: config.Settings, layer: config.Layer, key: str) -> str:
    return " (not trusted: /trust)" if key in config.RISKY and layer.scope != "global" and not settings.trusted else ""


UI_USAGE = (
    "/ui [sidebar right|left|hidden | density normal|compact | hide <name> | show <name> | "
    "move <name> <area> [order] | title <name> [text] | collapse <name> | expand <name> | reset [name]]"
)
UI_HELP = f"show the layout and keys, or change it: {UI_USAGE}"


def _placed_origin(placed: Placed) -> str:
    user = f", user: {' '.join(placed.overridden)}" if placed.overridden else ""
    return f"[{placed.source}{user}]"


def _placed_heading(placed: Placed) -> str:
    """What ``/ui`` adds to a panel's line about its heading: ``title 'GIT'``, ``collapsible``, ``collapsed``, ``height 12``."""
    parts = []
    if placed.title:
        parts.append(f"title {placed.title!r}")
    elif placed.title == "":
        parts.append("title hidden")
    if placed.collapsible:
        parts.append("collapsible")
    if placed.collapsed:
        parts.append("collapsed")
    if placed.height is not None:
        parts.append(f"height {placed.height}")
    return f"  ({', '.join(parts)})" if parts else ""


def _ui_report(app: App) -> str:
    """The effective layout and keys: where each panel and status segment is, in order, and what is bound to which key."""
    settings = app.settings
    layout = resolve(app.registry, settings)
    bound, problems = resolve_keys(app.registry, settings)
    width = settings.ui_sidebar_width
    lines = [
        f"sidebar {settings.ui_sidebar} (width {width if width is not None else 'default'}), "
        f"density {settings.ui_density}",
        "",
        "Areas (panels, in order):",
    ]
    for area in WIDGET_AREAS:
        items = layout.in_area(area)
        lines.append(f"  {area}" + ("" if items else ": (none)"))
        lines += [f"    {p.order:>4}  {p.name}  {p.kind}{_placed_heading(p)}  {_placed_origin(p)}" for p in items]
    lines += ["", "Status line (segments, in order):"]
    for side in STATUS_SIDES:
        lines.append(f"  {side}")
        lines += [f"    {p.order:>4}  {p.name}  {_placed_origin(p)}" for p in layout.segments(side)]
    off = [p for p in layout.placements if not p.enabled]
    if off:
        lines += ["", "Hidden:"]
        lines += [
            f"  {p.name}  {p.kind} of {p.place}  {p.note or 'hidden by you'}  {_placed_origin(p)}" for p in off
        ]
    lines += ["", "Keys (rebind with ui.keys in the settings):"]
    for b in bound:
        origin = "built-in" if b.builtin else "extension"
        lines.append(
            f"  {b.key or '(unbound)':<14} {b.id}  {b.description}  [{origin}{', user: ui.keys' if b.overridden else ''}]"
        )
    if layout.problems or problems:
        lines += ["", "Problems:", *[f"  {p}" for p in [*layout.problems, *problems]]]
    lines += ["", f"Change it with {UI_USAGE}; a reload applies edits to the ui.* settings."]
    return "\n".join(lines)


def _ui_targets(app: App, name: str) -> tuple[bool, bool]:
    """Whether ``name`` is a panel, and whether it is a status segment. Raises if it is neither."""
    layout = resolve(app.registry, app.settings)
    panel = any(p.name == name for p in layout.placements if p.kind != "status")
    status = any(p.name == name for p in layout.placements if p.kind == "status")
    if not (panel or status):
        panels = sorted({p.name for p in layout.placements if p.kind != "status"})
        segments = sorted({p.name for p in layout.placements if p.kind == "status"})
        raise ValueError(
            f"no panel or status segment called {name!r}; panels: {', '.join(panels) or 'none'}; "
            f"status segments: {', '.join(segments)}"
        )
    return panel, status


def _ui_entry(entries: dict, name: str, **fields: object) -> None:
    """Set ``fields`` of ``entries[name]``; a ``None`` field is removed, and an entry left empty with it."""
    entry = {**entries.get(name, {}), **fields}
    entry = {key: value for key, value in entry.items() if value is not None}
    if entry:
        entries[name] = entry
    else:
        entries.pop(name, None)


def _ui_change(app: App, words: list[str]) -> tuple[str, dict]:
    """The ``/ui`` subcommand ``words`` as changes to the global ``ui.*`` settings; returns what to tell the user and the changes."""
    verb, args = words[0], words[1:]
    glob = config.load_global()
    panels, status = dict(glob.get("ui.widgets", {})), dict(glob.get("ui.status", {}))
    changes: dict = {}
    if verb in ("sidebar", "density") and len(args) == 1:
        choices = config.UI_SIDEBARS if verb == "sidebar" else config.UI_DENSITIES
        if args[0] not in choices:
            raise ValueError(f"/ui {verb}: use one of {', '.join(choices)}")
        changes[f"ui.{verb}"] = args[0]
        done = f"{verb}: {args[0]}"
    elif verb in ("hide", "show") and len(args) == 1:
        is_panel, is_status = _ui_targets(app, args[0])
        value = False if verb == "hide" else None
        if is_panel:
            _ui_entry(panels, args[0], enabled=value)
        if is_status:
            _ui_entry(status, args[0], enabled=value)
        done = f"{verb} {args[0]}"
    elif verb == "move" and len(args) in (2, 3):
        name, place = args[0], args[1]
        order: int | None = None
        if len(args) == 3:
            try:
                order = int(args[2])
            except ValueError:
                raise ValueError(f"/ui move: the order must be an integer, not {args[2]!r}") from None
        is_panel, is_status = _ui_targets(app, name)
        fits_panel, fits_status = is_panel and place in WIDGET_AREAS, is_status and place in STATUS_SIDES
        if not (fits_panel or fits_status):
            valid = WIDGET_AREAS if is_panel else STATUS_SIDES
            raise ValueError(f"/ui move: {name} goes in one of {', '.join(valid)}, not {place!r}")
        if fits_panel:
            _ui_entry(panels, name, area=place, order=order)
        if fits_status:
            _ui_entry(status, name, side=place, order=order)
        done = f"move {name} to {place}" + (f", order {order}" if order is not None else "")
    elif verb == "title" and len(args) >= 1:
        _ui_panel(app, verb, args[0])
        text = " ".join(args[1:]) if len(args) > 1 else None
        _ui_entry(panels, args[0], title=text)
        done = f"title of {args[0]}: " + ("the extension's" if text is None else repr(text) if text else "hidden")
    elif verb in ("collapse", "expand") and len(args) == 1:
        _ui_panel(app, verb, args[0])
        _ui_entry(panels, args[0], collapsed=verb == "collapse")
        done = f"{verb} {args[0]}"
    elif verb == "reset" and len(args) <= 1:
        if args:
            _ui_targets(app, args[0])
            panels.pop(args[0], None)
            status.pop(args[0], None)
            done = f"reset {args[0]}"
        else:
            panels, status = {}, {}
            changes.update({"ui.sidebar": None, "ui.density": None})
            done = "reset the layout (sidebar, density, panels and status segments)"
    else:
        raise ValueError(f"usage: {UI_USAGE}")
    if verb in ("hide", "show", "move", "title", "collapse", "expand", "reset"):
        changes["ui.widgets"], changes["ui.status"] = panels or None, status or None
    return done, changes


def _ui(args: str, ctx: Context) -> None:
    app = _app(ctx)
    words = shlex.split(args)
    if not words:
        print(_ui_report(app))
        return
    done, changes = _ui_change(app, words)
    try:
        ctx.settings.update(changes)
    except (OSError, ValueError) as e:
        raise ValueError(f"not saved: {e}") from None
    print(f"UI: {done} (saved in {config.SETTINGS_FILE})")
    project = [
        layer.scope for layer in app.settings.layers if layer.scope != "global" and any(k.startswith("ui.") for k in layer.data)
    ]
    if project:
        print(f"A {' or '.join(project)} settings file also sets ui.*: it beats this change where it sets the same thing.")


def _ui_panel(app: App, verb: str, name: str) -> None:
    """Raise ``ValueError`` unless ``name`` is a panel (a status segment has no heading to title or collapse)."""
    is_panel, _ = _ui_targets(app, name)
    if not is_panel:
        raise ValueError(f"/ui {verb}: {name} is a status segment; only panels have a heading")

EXT_USAGE = f"/ext [list|search <query> [category]|publish <path> [name]|{ext_settings.USAGE.removeprefix('/ext ')}]"

_ADD = "\x00add"
_REMOVE = "\x00remove"
_ORPHANS = "\x00orphans"
"""Marketplace- and category-picker option values that cannot be URLs or categories."""


def _ext(args: str, ctx: Context) -> None:
    app = _app(ctx)
    if args.split(None, 1)[:1] == ["settings"]:  # its value is JSON or free text: not shlex-split
        ext_settings.run(args.split(None, 1)[1] if " " in args.strip() else "", app)
        return
    words = shlex.split(args)
    if not words:
        _ext_picker(app)
    elif words == ["list"]:
        rows = marketplace.installed(app.cwd)
        gone = {o.path: o.url for o in marketplace.orphans(app.cwd)}
        for where, category, path in rows:
            notes = [
                "disabled" if loader.ext_id(path) in app.settings.disabled else "",
                f"no longer offered by {marketplace.label(gone[path])}" if path in gone else "",
                ext_relations(path),
            ]
            print(f"{where:<8} {category:<10} {path.stem:<20} {path} {' '.join(n for n in notes if n)}".rstrip())
        if not rows:
            print("(none)")
        for problem in app.extension_problems:
            print(f"warning  {problem}")
    elif words[0] == "search" and 2 <= len(words) <= 3:
        lines = marketplace.search_lines(words[1], words[2] if len(words) > 2 else None)
        print("\n".join(lines) if lines else "No extensions found.")
    elif words[0] == "publish" and 2 <= len(words) <= 3:
        print(marketplace.publish(Path(app.cwd, words[1]), words[2] if len(words) > 2 else None))
    else:
        raise ValueError(f"usage: {EXT_USAGE}")


def _pick_marketplace(app: App) -> str | None:
    """Ask for a marketplace, letting the user add or remove saved ones; ``None`` if cancelled."""
    while True:
        saved = marketplace.saved_marketplaces()
        options = [(url, marketplace_label(url)) for url in marketplace.marketplaces()]
        options.append((_ADD, "+ Add a marketplace…"))
        if saved:
            options.append((_REMOVE, "- Remove a saved marketplace…"))
        choice = app.frontend.choose("Marketplace", options)
        if choice == _ADD:
            url = app.frontend.ask_text("Add a marketplace (git URL or local path)")
            if url is None:
                continue
            name = app.frontend.ask_text("Name for this marketplace (optional)")
            try:
                return marketplace.add_marketplace(url, name)
            except (ValueError, RuntimeError) as e:
                print(f"Could not add {url}: {e}", file=sys.stderr)
        elif choice == _REMOVE:
            url = app.frontend.choose("Remove a saved marketplace", [(u, marketplace_label(u)) for u in saved])
            if url is not None:
                marketplace.remove_marketplace(url)
                print(f"Removed marketplace {marketplace_label(url)}")
        else:
            return choice


def _ext_picker(app: App) -> None:
    """Pick a marketplace, then tick what to have of it: in one list with a filter and details if the frontend has one,
    else category by category with prompts.

    Either way, ticked extensions are installed and unticked ones uninstalled; ticked extensions whose installed
    copy is not the offered version (the newest one written for this minimal's API) are offered for update, and
    those with local changes start unticked and say that updating overwrites them. Nothing changes on disk until
    every question is answered.
    """
    while (url := _pick_marketplace(app)) is not None:
        try:
            entries = marketplace.catalog(url, app.cwd)
        except (RuntimeError, ValueError) as e:
            print(f"Could not open {url}: {e}", file=sys.stderr)
            continue
        gone = marketplace.orphans(app.cwd, url)  # catalog() has just synced url's clone
        if not entries and not gone:
            print(f"No extensions in {url}.")
            return
        browse = getattr(app.frontend, "browse", None)
        if browse is None:
            _ext_prompts(app, url, entries, gone)
            return
        if _ext_browser(app, url, entries, gone, browse):
            return
    print("Cancelled.")


def _ext_browser(
    app: App, url: str, entries: list[marketplace.Entry], gone: list[marketplace.Orphan], browse: Callable[..., list[str] | None]
) -> bool:
    """Everything ``url`` has in one list to tick, with the details of the highlighted item beside it; ``False`` if the
    user closed it, to look at another marketplace."""
    offered = {entry_key(e): e for e in entries}
    dropped = {gone_key(o): o for o in gone}
    options = [
        (key, e.listing.name, " · ".join(filter(None, (e.listing.category, status_text(e)))), bool(e.installed))
        for key, e in offered.items()
    ]
    options += [(key, o.name, f"{o.category} · no longer offered", True) for key, o in dropped.items()]

    def details(key: str) -> str:
        return entry_detail(offered[key]) if key in offered else gone_detail(dropped[key], url)

    ticked = browse(f"Extensions · {marketplace.label(url)}", options, details)
    if ticked is None:
        return False
    chosen = {(e.listing.category, e.listing.name) for key, e in offered.items() if key in ticked}
    _apply_changes(app, entries, chosen, [o for key, o in dropped.items() if key not in ticked])
    return True


def _ext_prompts(app: App, url: str, found: list[marketplace.Entry], gone: list[marketplace.Orphan]) -> None:
    """The prompt-by-prompt picker: a category, then its extensions to tick."""
    by_category: dict[str, list[marketplace.Entry]] = {}
    for entry in found:
        by_category.setdefault(entry.listing.category, []).append(entry)
    options = [(c, category_label(c, entries)) for c, entries in by_category.items()]
    if gone:
        options.append((_ORPHANS, f"No longer offered by {marketplace.label(url)} ({len(gone)} installed)"))
    category = app.frontend.choose(f"Category · {url}", options)
    if category is None:
        print("Cancelled.")
        return
    if category == _ORPHANS:
        _remove_orphans(app, url, gone)
        return
    entries = by_category[category]
    ticked = app.frontend.choose_many(
        f"{CATEGORY_LABELS[category]} · {url}", [(e.listing.name, entry_label(e), bool(e.installed)) for e in entries]
    )
    if ticked is None:
        print("Cancelled.")
        return
    _apply_changes(app, entries, {(category, name) for name in ticked})


def _apply_changes(
    app: App,
    entries: list[marketplace.Entry],
    ticked: set[tuple[str, str]],
    gone: Sequence[marketplace.Orphan] = (),
) -> bool:
    """Install the ``entries`` ticked (as ``(category, name)``) that are not installed and uninstall the installed ones
    that are not; offer to update the outdated ticked ones; uninstall ``gone``. Then reload.

    Asks where to install, which updates to take and (for a global install) whether the code looks safe. Nothing
    changes on disk until all of that is answered.

    Returns:
        ``False`` if the user cancelled a question; ``True`` otherwise (also when nothing was to be done).
    """

    def is_ticked(e: marketplace.Entry) -> bool:
        return (e.listing.category, e.listing.name) in ticked

    to_install = [e for e in entries if not e.installed and is_ticked(e)]
    for e in to_install:
        if not e.listing.compatible:
            print(f"Skipped {e.listing.name}: {e.listing.problem}")
    to_install = [e for e in to_install if e.listing.compatible]
    to_remove = [e for e in entries if e.installed and not is_ticked(e)]
    outdated = [e for e in entries if e.outdated and e.listing.compatible and is_ticked(e)]
    scope = "global"
    if to_install:
        categories = {e.listing.category for e in to_install}
        if len(categories) == 1:
            [category] = categories
            global_dir = loader.category_dir(loader.global_extensions_dir(), category)
            project_dir = loader.category_dir(loader.project_extensions_dir(app.cwd), category)
        else:
            global_dir, project_dir = loader.global_extensions_dir(), loader.project_extensions_dir(app.cwd)
        where = app.frontend.choose(
            f"Install {len(to_install)} item(s) into",
            [("global", f"Global: {global_dir}"), ("project", f"This project: {project_dir}")],
        )
        if where is None:
            print("Cancelled.")
            return False
        scope = where
    to_update = []
    if outdated:
        picked = app.frontend.choose_many(
            "Update these?",
            [
                (
                    e.listing.name,
                    entry_label(e) + (" · local changes will be overwritten" if set(e.modified) & set(e.outdated) else ""),
                    not set(e.modified) & set(e.outdated),
                )
                for e in outdated
            ],
        )
        if picked is None:
            print("Cancelled.")
            return False
        to_update = [e for e in outdated if e.listing.name in picked]
    if not (to_install or to_remove or to_update or gone):
        print("No changes.")
        return True
    to_review = [e.release for e in to_install if scope == "global"]
    to_review += [e.release for e in to_update if "global" in e.outdated]
    if to_review and not marketplace.confirm_global(to_review, app.frontend.ask):
        print("Cancelled.")
        return False
    for e in to_install:
        dest, _ = marketplace.install_release(e.release, scope, app.cwd)
        print(f"Installed {e.listing.name} at {dest}")
    for e in to_update:
        for s in e.outdated:
            dest, _ = marketplace.install_release(e.release, s, app.cwd)
            print(f"Updated {e.listing.name} at {dest}")
    try:
        msg = marketplace.ensure_dependencies([e.release.listing for e in to_install + to_update], app.frontend.ask)
    except RuntimeError as err:
        msg = str(err)
    if msg:
        print(msg)
    for e in to_remove:
        for s in e.installed:
            print(f"Removed {marketplace.uninstall(e.listing.name, s, app.cwd, e.listing.category)}")
    for o in gone:
        print(f"Removed {marketplace.uninstall(o.name, o.scope, app.cwd, o.category)}")
    print(app.reload_summary())
    return True


def _remove_orphans(app: App, url: str, gone: list[marketplace.Orphan]) -> None:
    """Tick installed items that ``url`` no longer offers: they start ticked, and unticking removes them."""
    keys = {f"{o.scope}:{marketplace.lock_id(o.category, o.name)}": o for o in gone}
    ticked = app.frontend.choose_many(
        f"No longer offered · {url}",
        [(key, f"{key.partition(':')[2]} · installed ({o.scope}) · no longer offered by {marketplace.label(url)}", True)
         for key, o in keys.items()],
    )
    if ticked is None:
        print("Cancelled.")
        return
    _apply_changes(app, [], set(), [o for key, o in keys.items() if key not in ticked])


def _complete_word(args: str, options: Iterable[str]) -> list[str]:
    """``args`` with its last word replaced by each of ``options`` that starts with it: the completions of a command
    whose arguments are words from a list."""
    head, sep, last = args.rpartition(" ")
    return [f"{head}{sep}{o}" for o in options if o.startswith(last)]


def _complete_mode(args: str, ctx: Context) -> list[str]:
    return _complete_word(args, [*ctx.modes(), MODE_OFF]) if " " not in args else []


def _complete_provider(args: str, ctx: Context) -> list[str]:
    return _complete_word(args, _app(ctx).registry.providers) if " " not in args else []


def _complete_resume(args: str, ctx: Context) -> list[str]:
    app = _app(ctx)
    all_projects = "--all" in args.split()
    ids = [i for i in reversed(list_sessions(None if all_projects else app.cwd)) if i != app.session.id]
    return _complete_word(args, ["--all", *ids[:RESUME_CHOICES]])


def _complete_ext(args: str, ctx: Context) -> list[str]:
    if " " not in args:
        return _complete_word(args, ("list", "search", "publish", "settings"))
    command, _, rest = args.partition(" ")
    if command != "settings":
        return []
    return [f"settings {found}" for found in ext_settings.complete(rest, _app(ctx))]


def _complete_ui(args: str, ctx: Context) -> list[str]:
    verbs = ("sidebar", "density", "hide", "show", "move", "title", "collapse", "expand", "reset")
    words = args.split(" ")
    if len(words) == 1:
        return _complete_word(args, verbs)
    verb, last = words[0], len(words) == 2
    registry = _app(ctx).registry
    if verb in ("sidebar", "density") and last:
        return _complete_word(args, config.UI_SIDEBARS if verb == "sidebar" else config.UI_DENSITIES)
    names = list(registry.panels)
    if verb in ("title", "collapse", "expand") and last:
        return _complete_word(args, names)
    if verb in ("hide", "show", "reset") and last:
        return _complete_word(args, [*names, *registry.status])
    if verb == "move" and len(words) == 3:
        return _complete_word(args, [*WIDGET_AREAS, *STATUS_SIDES])
    return []


def _copy(args: str, ctx: Context) -> None:
    """Copy the last assistant message (or the n-th from the end) to the clipboard."""
    app = _app(ctx)
    word = args.strip()
    if word and not (word.isdigit() and int(word) >= 1):
        raise ValueError("usage: /copy [n]")
    n = int(word) if word else 1
    texts = assistant_texts(app.messages)
    if not texts:
        raise ValueError("no assistant message to copy yet")
    if n > len(texts):
        raise ValueError(f"no assistant message number {n} from the end; there are {len(texts)}")
    text = texts[-n]
    used = []
    copy_text = getattr(app.frontend, "copy_text", None)  # the terminal UI's: OSC 52 through the terminal
    if copy_text is not None and copy_text(text):
        used.append("OSC 52")
    if tool := native_copy(text):
        used.append(tool)
    if not used:
        raise ValueError("no clipboard available: install pbcopy, wl-copy, xclip or xsel, or use a terminal with OSC 52")
    which = "the last reply" if n == 1 else f"reply {n} from the end"
    print(f"Copied {len(text)} characters of {which} ({' + '.join(used)}).")


def _export(args: str, ctx: Context) -> None:
    """Write the session as Markdown to a file."""
    app = _app(ctx)
    words = shlex.split(args)
    force = "--force" in words
    rest = [w for w in words if w != "--force"]
    if len(rest) > 1:
        raise ValueError("usage: /export [path] [--force]")
    if not app.messages:
        raise ValueError("nothing to export yet")
    name = rest[0] if rest else f"minimal-session-{app.session.id}.md"
    path = Path(app.cwd, Path(name).expanduser())
    text = session_markdown(app.messages, app.session.id, app.session.title, app.cwd)
    try:
        with open(path, "w" if force else "x", encoding="utf-8") as f:
            f.write(text)
    except FileExistsError:
        raise ValueError(f"{path} already exists; /export {name} --force overwrites it") from None
    except OSError as e:
        raise ValueError(f"cannot write {path}: {e.strerror or e}") from None
    print(f"Exported {len(app.messages)} messages to {path}")


_COMPLETERS: dict[str, CommandComplete] = {
    "resume": _complete_resume,
    "provider": _complete_provider,
    "login": _complete_provider,
    "logout": _complete_provider,
    "mode": _complete_mode,
    "ext": _complete_ext,
    "extensions": _complete_ext,
    "ui": _complete_ui,
}
"""The built-in commands whose arguments the composer completes, by name."""


def register_builtin_commands(registry: Registry) -> None:
    """Register the built-in slash commands into ``registry`` (:attr:`~minimal.extensions.registry.Registry.builtin_commands`)."""
    ext = f"pick extensions to install, update or remove; {EXT_USAGE}"
    for name, run, description, terminal in (
        ("help", _help, "show the commands and key bindings, or those matching a text: /help [filter]", False),
        ("new", _new, "start a new session", False),
        ("sessions", _sessions, "list this project's saved sessions: /sessions [--all]", False),
        ("resume", _resume, "resume a saved session of this project: /resume [--all] [id]", False),
        ("title", _title, "show or set this session's title (shown by /sessions and /resume): /title [text]", False),
        ("fork", _fork, "continue in a new session copied from this one, up to your n-th last message: /fork [n]", False),
        ("rewind", _rewind, "drop your n-th last message (default 1) and all after it: /rewind [n]", False),
        ("usage", _usage, "show the tokens and model requests spent since minimal started", False),
        ("model", _model, "list models, or change: /model [number|name]", False),
        ("provider", _provider, "list providers, or switch: /provider <name> [model]", False),
        ("tools", _tools, "list the tools", False),
        ("mode", _mode, f"list the modes, or switch: /mode [name|{MODE_OFF}]", False),
        ("reload", _reload, "reload extensions from disk", False),
        ("settings", _settings, "show the settings files and the effective settings with where each comes from", False),
        ("trust", _trust, "review this project's extensions and choose whether to trust and load them", False),
        ("ext", _ext, ext, False),
        ("extensions", _ext, ext, False),
        ("copy", _copy, "copy the last assistant message, or the n-th from the end: /copy [n]", False),
        ("export", _export, "write the session as Markdown, default ./minimal-session-<id>.md: /export [path] [--force]", False),
        ("ui", _ui, UI_HELP, False),
        ("quit", _exit, "quit", False),
        ("setup", _setup, "choose and save the default provider, its login or key, and the model", True),
        ("login", _login, "sign in to a provider that uses a login (a subscription, an account): /login [provider]", True),
        ("logout", _logout, "forget a provider's login: /logout [provider]", False),
        ("exit", _exit, "quit", False),
    ):
        registry.register_builtin_command(name, run, description, terminal, _COMPLETERS.get(name))
