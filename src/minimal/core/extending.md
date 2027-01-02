# Extending minimal

An extension is one Python file, or a folder with an `__init__.py` (one extension that may hold helper modules),
defining `register(minimal)`. `minimal` is an `Extension` and every `ctx` is a `Context`: their docstrings are the
reference, in the two files the system prompt names. Import only from `minimal.api`; never import other minimal modules,
they move between releases.

Start the file with a docstring (its first line describes the extension) and set `__version__ = "1.0"` and `__api__`,
the major version of the minimal API it is written for (the system prompt says which). Without `__api__`, minimal does
not load the file.

Save it as `<name>.py` in the global or the project extensions folder. Themes, tools and UI widgets go in the `themes/`,
`tools/` or `widgets/` subfolder, as the marketplace groups them.

After writing or editing an extension, call `reload_extensions` and fix any reported errors.

```python
"""Counts the words of a file."""
__version__ = "1.0"
__api__ = "2"

from pathlib import Path


def register(minimal):
    @minimal.tool(
        description="Count the words of a text file.",
        input_schema={"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]},
        read_only=True,
    )
    def count_words(input, ctx):
        return str(len(Path(ctx.cwd, input["path"]).read_text(encoding="utf-8").split()))
```

## Tools, commands and events

- `@minimal.tool(description=..., input_schema=..., confirm=...)` on `run(input, ctx)` adds a tool; name and description
  default to the function's name and docstring.
- `@minimal.command()` on `run(args, ctx)` adds a slash command.
- `@minimal.on(event)` on `handler(event)` hooks an event: `tool_call`, `tool_result`, `turn_start`, `turn_end`,
  `before_request`, `after_response`, `session_start`, `session_switch`, `provider_error`, `agent_start`, `agent_end`,
  `mode_change` or `shutdown`.
  - `event["ctx"]` is the `Context`. `turn_end`, `before_request` and `after_response` have `event["nested"]` for a
    subagent's loop, and the events of a loop have `event["agent_id"]` and `event["parent_id"]`.
  - `turn_start` may return `{"text": ...}` to rewrite the user's message.
  - `before_request` may return `{"messages", "system", "tools"}` to send instead, for that request only.
  - `provider_error` may return `{"retry_after": seconds}` or `{"provider": name, "model": name}` to retry.
- The same exist as `minimal.register_tool`, `register_command` and `on(event, handler)`.
- `minimal.register_provider(...)` adds a model provider.

## The system prompt and modes

- `minimal.append_system_prompt(text)` adds instructions.
- `minimal.register_prompt_section(name, text, replace=None)` and `remove_prompt_section(name)` add, replace or remove a
  named section (`ctx.prompt_sections()` lists them).
- `minimal.register_mode(name, description=..., tools=None, exclude_tools=(), system_note="", read_only=False)` adds a
  mode that restricts the tools the model may use. The user picks it with `/mode` or shift+tab; see `ctx.mode`,
  `ctx.modes()`, `ctx.set_mode(name)` and `ctx.cycle_mode()`.

## Life cycle, files and settings

- `minimal.on_dispose(fn)` runs `fn` before a reload and at exit: stop threads, timers and subprocesses there.
- `minimal.data_dir(scope="project"|"global")` is a private folder for the extension's own files, outside the repository.
- `settings = minimal.declare_settings({...defaults})` declares settings the user sets under `extensions.settings.<id>` in
  `~/.minimal/settings.json` (the id is the name, or `category/name` in a subfolder).
- `minimal.project_trusted` and `ctx.project_trusted` say whether the user trusted this project.

## The terminal UI

- `minimal.register_panel(name, render, area="sidebar", live=None, interval=0)` adds a panel of styled text; prefer it to
  a widget. `render(ctx)` returns `None` to hide it, a str, or a list of lines, each a str or a list of str and
  `(text, style)` pieces, where style is space-separated names from `minimal.api.STYLES` such as `"bold muted"`.
  `live(ctx, event)` gets event kind `start`, `tool_call`, `tool_result` or `end`; `interval > 0` redraws every so many
  seconds.
- `minimal.register_widget(name, create, area)` adds a Textual widget: `create(ctx)` returns it, for area `top`, `bottom`
  or `sidebar`, styled with its `DEFAULT_CSS`. Its optional `refresh_state(ctx)` is called after every turn and
  `refresh_live(ctx, event)` during one (kinds `start`, `tool_call`, `tool_result`).
- `minimal.register_status(name, render, side="right")` adds a status-line segment: `render(ctx)` returns `None`, a str or
  a list of str and `(text, style)` pieces.
- `minimal.register_renderer(kind, render)` draws `fence:<language>` code blocks, `blockquote:alert` GitHub alerts or
  `tool:<name>` tool-call bodies: `render(ctx, block)` returns lines like a panel, or `None` for the default drawing.
- `minimal.register_theme(name, dark=..., background=..., foreground=..., accent=..., **more)` adds a colour theme
  (`#rrggbb` colours) the user picks with `/theme`.
- `minimal.register_logo(art, colors, align="center")` replaces the welcome wordmark with pixel art, aligned `left`,
  `center` or `right`. `art` is a list of equal-length strings, one character per pixel (`" "` or `"."` transparent), two
  pixel rows per terminal row; `colors` maps every other character to `#rrggbb` or a theme variable such as `$accent`.

## What `ctx` does

- `ctx.ui.ask/choose/choose_many/ask_text` question the user; `ctx.notify(text, kind="info"|"warning"|"error")` shows a
  notice; `ctx.widget(name)` is the widget shown for `register_widget(name, ...)`.
- `ctx.complete(messages)` makes one model request. `ctx.run_agent(prompt)` runs a nested agent loop (keywords `name`,
  `system`, `tools`, `model`, `provider`, `max_turns`); `ctx.run_agent_result` returns an `AgentResult` instead of raising.
  `ctx.agents()` lists the agents and `ctx.cancel_agent(id)` stops one.
- `ctx.run_process(argv)` runs a program, with the user's interrupt and sandbox applied.
- `ctx.new_session(messages)` switches to a new session.
- `ctx.commands()` lists the slash commands and `ctx.run_command(line, builtin=False)` runs one (`builtin=True` reaches a
  built-in the extension replaced).
- `ctx.models()` and `ctx.set_model(name)` list and switch models; `ctx.use_provider(name, model=None)` switches provider.
- `ctx.queue_user_message(text)` sends text as the user's next message once the current turn ends.
- `ctx.cancelled` and `ctx.check_cancelled()` notice an interrupt.
