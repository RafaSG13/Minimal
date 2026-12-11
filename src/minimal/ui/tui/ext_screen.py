"""The full-screen ``/ext`` browser: marketplaces, then a marketplace's extensions with their details.

One screen, two levels. The marketplace list opens a marketplace (fetching it in a thread); esc goes back to the list to
pick another, and nothing ticked is lost on the way. ``a`` in the list adds a marketplace, ``d`` removes a saved one. In
a marketplace the extensions are ticked (installed ones start ticked) and the pane on the right follows the cursor with
everything the marketplace says about the highlighted one. Applying closes the screen with the ticks of that marketplace;
``/ext`` installs and removes, then reopens the screen where it was (:class:`~minimal.ui.ext_browse.ExtBrowseState`).
"""

from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.screen import ModalScreen
from textual.widgets import Input, Label, OptionList, SelectionList, Static
from textual.widgets.option_list import Option
from textual.widgets.selection_list import Selection

from minimal.extensions import marketplace
from minimal.ui.ext_browse import (
    CATEGORY_LABELS,
    GONE,
    GONE_LABEL,
    Catalog,
    ExtBrowseResult,
    ExtBrowseState,
    entry_detail,
    entry_key,
    gone_detail,
    gone_key,
    marketplace_label,
    status_text,
)

ADD = "\x00add"
"""The id of the "add a marketplace" row of the marketplace list."""


class ExtensionsScreen(ModalScreen["ExtBrowseResult | None"]):
    """Browse marketplaces and tick extensions; dismisses with the ticks to apply, or ``None`` when closed."""

    DEFAULT_CSS = """
    ExtensionsScreen { background: $surface; align: left top; }
    ExtensionsScreen #ext-root { width: 100%; height: 100%; padding: 0 2; }
    ExtensionsScreen .title { width: 100%; text-style: bold; text-wrap: nowrap; text-overflow: ellipsis; }
    ExtensionsScreen #ext-tabs { width: 100%; height: 1; margin-bottom: 1; color: $dim; }
    ExtensionsScreen #ext-body { height: 1fr; }
    ExtensionsScreen #ext-markets, ExtensionsScreen #ext-items { width: 3fr; height: 100%; background: $surface; }
    ExtensionsScreen #ext-side {
        width: 2fr; height: 100%; margin-left: 1; padding: 0 1; border-left: solid $border-muted;
    }
    ExtensionsScreen #ext-detail { color: $muted; }
    ExtensionsScreen OptionList:focus, ExtensionsScreen SelectionList:focus { background-tint: $foreground 0%; }
    ExtensionsScreen OptionList > .option-list--option-highlighted,
    ExtensionsScreen OptionList:focus > .option-list--option-highlighted,
    ExtensionsScreen SelectionList > .option-list--option-highlighted,
    ExtensionsScreen SelectionList:focus > .option-list--option-highlighted {
        color: $foreground; background: $panel; text-style: bold;
    }
    ExtensionsScreen SelectionList > .selection-list--button { color: $border-muted; background: $surface; }
    ExtensionsScreen SelectionList > .selection-list--button-highlighted { color: $border-muted; background: $panel; }
    ExtensionsScreen SelectionList > .selection-list--button-selected { color: $success; background: $surface; }
    ExtensionsScreen SelectionList > .selection-list--button-selected-highlighted { color: $success; background: $panel; }
    ExtensionsScreen Input.-textual-compact { background: $panel; padding: 0 1; }
    ExtensionsScreen #ext-status { width: 100%; height: 1; }
    ExtensionsScreen #ext-status.-error { color: $error; }
    ExtensionsScreen .hint { color: $dim; width: 100%; height: 1; }
    """

    BINDINGS = [
        Binding("escape", "back", "Back"),
        Binding("left", "back", "Back", show=False),
        Binding("backspace", "back", "Back", show=False),
        Binding("tab", "category(1)", "Next category", show=False),
        Binding("shift+tab", "category(-1)", "Previous category", show=False),
        Binding("a", "primary", "Apply / add", show=False),
        Binding("d", "remove", "Remove marketplace", show=False),
        Binding("r", "refresh", "Fetch again", show=False),
    ]

    def __init__(self, state: ExtBrowseState, cwd: str) -> None:
        super().__init__()
        self.state = state
        self.cwd = cwd
        self.url: str | None = None  # the marketplace being browsed; ``None`` on the marketplace list
        self.category: str | None = None  # the category shown; ``None`` for all of them
        self.listed: list[str] = []  # the ids of the rows listed, in order
        self.details: dict[str, str] = {}  # id of an extension row to its detail text
        self.fetching: str | None = None  # the marketplace being fetched
        self.adding: list[str] | None = None  # the answers so far while a marketplace is being added
        self.rebuilding = False  # the list is being rebuilt: its change events are not the user's
        self.closed = False

    def compose(self) -> ComposeResult:
        with Vertical(id="ext-root"):
            yield Label("", classes="title", id="ext-crumb", markup=False)
            yield Label("", id="ext-tabs")
            with Horizontal(id="ext-body"):
                yield OptionList(compact=True, id="ext-markets")
                yield SelectionList[str](compact=True, id="ext-items")
                with VerticalScroll(id="ext-side"):
                    yield Static("", id="ext-detail", markup=False)
            yield Input(compact=True, id="ext-input")
            yield Label("", id="ext-status", markup=False)
            yield Label("", classes="hint", id="ext-hint", markup=False)

    def on_mount(self) -> None:
        self.query_one("#ext-input", Input).display = False
        self.category = self.state.category
        if self.state.url is not None:
            self.open_marketplace(self.state.url)
        else:
            self.show_marketplaces()

    def on_unmount(self) -> None:
        self.closed = True

    # -- helpers

    def status(self, text: str = "", error: bool = False) -> None:
        label = self.query_one("#ext-status", Label)
        label.update(text)
        label.set_class(error, "-error")

    def detail(self, text: str) -> None:
        self.query_one("#ext-detail", Static).update(text)

    def hint(self, text: str) -> None:
        self.query_one("#ext-hint", Label).update(text)

    def pending(self, url: str) -> int:
        """How many ticks of ``url`` differ from what is installed."""
        catalog = self.state.catalogs.get(url)
        return catalog.changes(self.state.ticks[url]) if catalog is not None and url in self.state.ticks else 0

    # -- the marketplace list

    def show_marketplaces(self, highlight: str | None = None) -> None:
        self.url = None
        self.state.url = None
        self.query_one("#ext-items").display = False
        markets = self.query_one("#ext-markets", OptionList)
        markets.display = True
        urls = marketplace.marketplaces()
        self.listed = [*urls, ADD]
        options = []
        for url in urls:
            text = marketplace_label(url)
            pending = self.pending(url)
            options.append(Option(f"{text} · {pending} change(s) ticked" if pending else text))
        options.append(Option("+ Add a marketplace…"))
        markets.clear_options()
        markets.add_options(options)
        markets.highlighted = self.listed.index(highlight) if highlight in self.listed else 0
        self.detail(self.describe_marketplace(self.listed[markets.highlighted]) if markets.highlighted < len(urls) else "")
        markets.focus()
        self.query_one("#ext-crumb", Label).update("Extensions · choose a marketplace")
        self.query_one("#ext-tabs", Label).update("")
        self.hint("↑↓ move · enter opens · a adds a marketplace · d removes a saved one · esc closes")

    def describe_marketplace(self, url: str) -> str:
        lines = [marketplace_label(url), ""]
        catalog = self.state.catalogs.get(url)
        if catalog is not None:
            installed = sum(1 for e in catalog.entries if e.installed)
            lines.append(f"{len(catalog.entries)} extensions, {installed} installed")
            if self.pending(url):
                lines.append(f"{self.pending(url)} change(s) ticked, not applied yet")
        saved = url in marketplace.saved_marketplaces()
        lines += ["", "Saved in your settings; d removes it." if saved else "Built in or from $MINIMAL_MARKETPLACE; it cannot be removed."]
        return "\n".join(lines)

    def start_add(self) -> None:
        self.adding = []
        field = self.query_one("#ext-input", Input)
        field.value = ""
        field.placeholder = "git URL or local path"
        field.display = True
        field.focus()
        self.status("Add a marketplace: its git URL or a local path (enter confirms, esc cancels)")

    def stop_add(self) -> None:
        self.adding = None
        self.query_one("#ext-input", Input).display = False
        self.query_one("#ext-markets", OptionList).focus()
        self.status()

    def on_input_submitted(self, event: Input.Submitted) -> None:
        event.stop()  # otherwise MinimalTui.on_input_submitted sends it as a message
        if self.adding is None:
            return
        value = event.value.strip()
        if not self.adding:
            if not value:
                return
            self.adding.append(value)
            event.input.value = ""
            event.input.placeholder = "name (optional)"
            self.status(f"Name for {value} (optional; enter to skip)")
            return
        url = self.adding[0]
        self.stop_add()
        self.status(f"Adding {url}…")
        self.run_worker(lambda: self.add_marketplace(url, value), thread=True, group="ext-add")

    def add_marketplace(self, url: str, name: str) -> None:
        """Worker thread: save the marketplace (this clones it)."""
        try:
            added, error = marketplace.add_marketplace(url, name), None
        except (ValueError, RuntimeError) as e:
            added, error = None, str(e)
        if not self.closed:
            self.app.call_from_thread(self.added, url, added, error)

    def added(self, url: str, added: str | None, error: str | None) -> None:
        if self.url is not None:
            return
        if error is not None:
            self.status(f"Could not add {url}: {error}", error=True)
            return
        self.show_marketplaces(added)
        self.status(f"Added {marketplace_label(added or url)}")

    # -- a marketplace's extensions

    def open_marketplace(self, url: str) -> None:
        self.url = url
        self.state.url = url
        self.query_one("#ext-markets").display = False
        items = self.query_one("#ext-items", SelectionList)
        items.display = True
        items.focus()
        if url in self.state.catalogs:
            self.show_items()
            return
        self.rebuilding = True
        items.clear_options()
        self.rebuilding = False
        self.listed, self.details = [], {}
        self.fetching = url
        self.query_one("#ext-crumb", Label).update(f"Extensions › {marketplace.label(url)}")
        self.query_one("#ext-tabs", Label).update("")
        self.detail("")
        self.status(f"Fetching {marketplace_label(url)}…")
        self.hint("esc goes back to the marketplaces")
        self.run_worker(lambda: self.fetch(url), thread=True, group="ext-fetch", exclusive=True)

    def fetch(self, url: str) -> None:
        """Worker thread: update the marketplace's clone and read its extensions."""
        try:
            catalog, error = Catalog(marketplace.catalog(url, self.cwd), []), None
            catalog.gone = marketplace.orphans(self.cwd, url)  # catalog() has just synced the clone
        except (ValueError, RuntimeError, OSError) as e:
            catalog, error = None, str(e)
        if not self.closed:
            self.app.call_from_thread(self.fetched, url, catalog, error)

    def fetched(self, url: str, catalog: Catalog | None, error: str | None) -> None:
        if self.fetching != url:
            return
        self.fetching = None
        if catalog is None or error is not None:
            if self.url == url:
                self.show_marketplaces(url)
            self.status(f"Could not open {marketplace.label(url)}: {error}", error=True)
            return
        self.state.catalogs[url] = catalog
        self.state.ticks.setdefault(url, catalog.installed_keys())
        if self.url == url:
            self.show_items()

    def categories(self, catalog: Catalog) -> list[str]:
        return [*catalog.by_category(), *([GONE] if catalog.gone else [])]

    def show_items(self) -> None:
        """List the extensions of the marketplace being browsed, narrowed to the category shown."""
        url = self.url
        assert url is not None
        catalog = self.state.catalogs[url]
        categories = self.categories(catalog)
        if self.category not in categories:
            self.category = None
        self.state.category = self.category
        ticks = self.state.ticks[url]
        selections: list[Selection[str]] = []
        self.listed, self.details = [], {}
        for category, entries in catalog.by_category().items():
            if self.category not in (None, category):
                continue
            for entry in entries:
                key = entry_key(entry)
                text = Content(f"{entry.listing.name}  {entry.listing.version}".rstrip())
                if status := status_text(entry):
                    text = Content.assemble(text, (f"  {status}", "$dim"))
                if self.category is None:
                    text = Content.assemble((f"{CATEGORY_LABELS[category]:<15}", "$dim"), text)
                selections.append(Selection(text, key, key in ticks))
                self.listed.append(key)
                self.details[key] = entry_detail(entry)
        if self.category in (None, GONE):
            for orphan in catalog.gone:
                key = gone_key(orphan)
                text = Content.assemble(Content(orphan.name), (f"  installed ({orphan.scope}) · no longer offered", "$dim"))
                if self.category is None:
                    text = Content.assemble((f"{GONE_LABEL[:14]:<15}", "$dim"), text)
                selections.append(Selection(text, key, key in ticks))
                self.listed.append(key)
                self.details[key] = gone_detail(orphan, url)
        items = self.query_one("#ext-items", SelectionList)
        self.rebuilding = True
        items.clear_options()
        items.add_options(selections)
        self.rebuilding = False
        items.highlighted = 0 if selections else None
        self.detail(self.details[self.listed[0]] if selections else "")
        items.focus()
        self.show_header()
        self.status("" if selections else "Nothing here.")

    def show_header(self) -> None:
        url = self.url
        assert url is not None
        catalog = self.state.catalogs[url]
        pending = self.pending(url)
        crumb = f"Extensions › {marketplace.label(url)}"
        self.query_one("#ext-crumb", Label).update(f"{crumb} · {pending} change(s) ticked" if pending else crumb)
        names: dict[str | None, str] = {None: "All", GONE: GONE_LABEL}
        names.update(CATEGORY_LABELS)
        parts: list[str | tuple[str, str]] = []
        for category in (None, *self.categories(catalog)):
            parts.append((f" {names[category]} ", "bold reverse") if category == self.category else f" {names[category]} ")
        self.query_one("#ext-tabs", Label).update(Content.assemble(*parts))
        self.hint("↑↓ move · space ticks · tab category · a applies · r fetches again · esc back to the marketplaces")

    def on_selection_list_selected_changed(self, event: SelectionList.SelectedChanged) -> None:
        event.stop()
        if self.rebuilding or self.url is None:
            return
        ticks = self.state.ticks[self.url]
        ticks -= set(self.listed)
        ticks |= set(event.selection_list.selected)
        self.show_header()

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        event.stop()
        if self.rebuilding or event.option_index >= len(self.listed):
            return
        if self.url is None:  # the marketplace list (a SelectionList reports through SelectionHighlighted)
            key = self.listed[event.option_index]
            self.detail("" if key == ADD else self.describe_marketplace(key))

    def on_selection_list_selection_highlighted(self, event: SelectionList.SelectionHighlighted) -> None:
        event.stop()
        if not self.rebuilding and event.selection_index < len(self.listed):
            self.detail(self.details.get(self.listed[event.selection_index], ""))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        if self.url is not None or event.option_index >= len(self.listed):
            return
        key = self.listed[event.option_index]
        if key == ADD:
            self.start_add()
        else:
            self.status()
            self.open_marketplace(key)

    # -- actions

    def action_back(self) -> None:
        if self.adding is not None:
            self.stop_add()
        elif self.url is not None:
            url = self.url
            self.fetching = None
            self.show_marketplaces(url)
        else:
            self.dismiss(None)

    def action_category(self, step: int) -> None:
        if self.url is None or self.url not in self.state.catalogs or self.adding is not None:
            return
        cycle = [None, *self.categories(self.state.catalogs[self.url])]
        self.category = cycle[(cycle.index(self.category) + step) % len(cycle)]
        self.show_items()

    def action_primary(self) -> None:
        """``a``: add a marketplace on the list; apply the ticks inside one."""
        if self.adding is not None:
            return
        if self.url is None:
            self.start_add()
            return
        catalog = self.state.catalogs.get(self.url)
        if catalog is None:
            return
        ticked = set(self.state.ticks[self.url])
        if not catalog.changes(ticked):
            self.status("No changes: tick extensions to install them, untick installed ones to remove them.")
            return
        self.dismiss(ExtBrowseResult(self.url, ticked))

    def action_remove(self) -> None:
        if self.url is not None or self.adding is not None:
            return
        markets = self.query_one("#ext-markets", OptionList)
        index = markets.highlighted
        if index is None or self.listed[index] == ADD:
            return
        url = self.listed[index]
        if url not in marketplace.saved_marketplaces():
            self.status(f"{marketplace.label(url)} is built in or comes from $MINIMAL_MARKETPLACE; it cannot be removed.", error=True)
            return
        marketplace.remove_marketplace(url)
        self.state.catalogs.pop(url, None)
        self.state.ticks.pop(url, None)
        self.show_marketplaces()
        self.status(f"Removed {marketplace_label(url)}")

    def action_refresh(self) -> None:
        if self.url is None or self.adding is not None:
            return
        url = self.url
        self.state.catalogs.pop(url, None)
        self.state.ticks.pop(url, None)
        self.open_marketplace(url)
