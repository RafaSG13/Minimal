# Architecture

```mermaid
flowchart LR
  cli[cli.main] --> app[App]
  cli --> bridge["ui/bridge.py: Bridge"] --> host[Host]
  bridge <-->|"JSON lines over a socket"| interface["ui/: the interface<br/>(React on OpenTUI, its own process)"]
  host --> commands[App.run_command]
  host --> turn[App.run_turn]
  turn --> agent[agent.run_agent]
  agent --> provider{Provider}
  provider --> anthropic[(Anthropic API)]
  provider --> gemini[(Gemini API)]
  provider --> openai[(OpenAI-compatible API)]
  agent --> exec[execute_tool_call] --> guard["tool_call handlers: veto, fail closed"] --> perms["permission rules: deny, allow"] --> confirm[user confirmation] --> registry[Registry]
  registry --> tools[built-in tools]
  registry --> ext[extensions]
  app --> reload[App.reload_extensions] --> trust["settings layers; project extensions and settings trusted?<br/>(~/.minimal/trusted.json, /trust)"] --> registry
  turn --> session[Session.save]
```

**One user turn.** `App.run_turn` appends the user message and calls `run_agent`. The loop asks the current provider for a reply; `before_request` handlers may change what one request sends (a summary instead of a long history, say), and a failed request goes to `provider_error` handlers, which may retry it or switch provider (with no handler verdict a transient error is retried, `retry.max_attempts`). If the reply calls tools, each call goes through `tool_call` handlers (which can veto it; one that raises blocks it), permission rules (a deny fails the call, an allow skips the question), user confirmation, the tool itself, and `tool_result` handlers (which can rewrite the output). The calls of one reply run one by one, except that consecutive calls to tools marked `read_only` (`read`, `grep`, `glob`) run concurrently (`tools.max_parallel`, default 4), checked and answered in order. The results go back to the model, and this repeats until it answers without tools (`agent.max_turns` requests at most, default 50). If a turn fails or is interrupted before the model replied, it is dropped from the history; after that, it is kept, with the finished tool results, an error for each call not finished and a closing `[turn interrupted: …]` note. A reply cut off by the output token limit never runs its tool calls: each gets an error asking for smaller steps. The session file is appended to after every turn.

**Interface.** The terminal UI is a program of its own (`ui/`, TypeScript: React on [OpenTUI](https://opentui.com)) that `ui/launch.py` starts as a child process sharing the terminal. Python decides and keeps the state; the interface draws what it is told and reports what the user did. The two exchange JSON objects, one per line, over a socket. `ui/protocol.py` is the only definition of the messages: `scripts/gen_protocol.py` writes `ui/src/protocol.gen.ts` from it, a change bumps `VERSION`, and the two sides refuse to talk if theirs differ. `ui/bridge.py` is the Python end: it drives minimal through a `Host` (`core/host.py`: send a message, run a command, interrupt, read the status and what extensions add to the interface) and shows it through the `Frontend` (`core/app.py`) it attaches to the host. `import minimal.api` loads nothing of it. `ConsoleFrontend` (plain stdout) is what an `App` uses before the interface is up and what `/setup` and `/login` use while it is suspended.

**What extensions draw.** A panel's `render` returns styled text or components (`extensions/components.py`), which are data: the bridge sends them and the interface draws them (`ui/src/node.tsx`). A click comes back as a message and the bridge calls the function in Python. The `ui.tsx` of an extension runs inside the interface, loaded from a private copy of the bytes that were read and reviewed for `/trust`, never from the extension's folder. All `render` functions run on one thread and what clicks call on another, so neither holds up the keyboard or the turn.

**Packages.** `mnml-agent` is the Python part. `mnml-agent-ui` (`ui/package/`) is the compiled interface, one wheel per platform, and a dependency of the first; its major version is that of the protocol. In a checkout `ui/launch.py` runs the sources in `ui/` with Bun instead, and `$MINIMAL_UI` names another program to run.

**History.** Stored in one provider-neutral format shaped like the Anthropic Messages API (see `providers/base.py`). Each provider converts it to its own API on every request. When a provider must replay its own replies exactly (Gemini's thought signatures), it keeps that data in the message's `provider_data`; other providers ignore it. Besides text and tool blocks it holds `image` blocks (in user messages and tool results: `read` returns a PNG, JPEG, GIF or WebP file as one) and `thinking` blocks (the model's reasoning, where a provider shows it). Assistant messages also record the request's token `usage` when the provider reports it, which is where the status line's context size comes from. Requests to Anthropic use prompt caching, so the unchanged start of the history is not paid for again.

<details>
<summary><b>Project layout</b></summary>

```
src/minimal/         packages from the bottom up; each imports only from the ones above it
  config.py          layered settings (settings.json global/project/local), API keys, trust records
  glyphs.py          the symbols the UI draws with (minimal.api.theme)
  providers/
    base.py          Provider interface, Reply, Usage, canonical message format
    anthropic.py     Claude via the Anthropic Messages API (API key)
    gemini.py        Gemini via the Google Interactions API
    openai.py        OpenAI-compatible servers via the Chat Completions API
  bundled/           first-party extensions shipped inside minimal, loaded like any other (marketplace_tools: ext_search, ext_install, ext_publish)
  extensions/
    registry.py      internal Registry, Tool, Command, PanelSpec: tools, commands, providers, hooks, panels, themes, logo
    facade.py        Extension: what an extension's register(minimal) receives (decorators, declare_settings)
    components.py    the components of panels and views (minimal.api.ui)
    palette.py       the colours of a theme, those left out derived from the others
    metadata.py      reads docstring, __version__, __api__ and __dependencies__ without running the code; API version checks
    loader.py        finds extension files and package folders (their ui.tsx too), imports them and calls their register(minimal)
    audit.py         static scan of extension source for /trust: what a file can do
    marketplace.py   git-based marketplaces: list, search, install, publish, `minimal ext check` (~/.minimal/marketplace cache)
  tools/
    common.py        output clipping, which paths are read without asking
    files.py         read, write, edit
    shell.py         bash
    search.py        grep, glob
    reload.py        reload_extensions
    builtin.py       the list of built-in tools
  core/
    agent.py         agent loop (model → tools → model …)
    app.py           App: runtime state, settings, provider switching, system prompt, one user turn, extension reload, Frontend
    host.py          Host: what the bridge drives minimal with
    layout.py        the UI layout and key map: what extensions registered plus the user's ui.* settings
    context.py       Context and UI: the ctx extensions receive
    permissions.py   permission rules: allow/deny matching for tool calls
    session.py       JSONL sessions (~/.minimal/sessions)
    history.py       the project's prompt history (Up/Down in the composer)
    mentions.py      @file mentions: project files to complete, files attached to a message
    prompt.md        packaged base prompt
    extending.md     the guide to writing extensions, read by the model on demand
  ui/
    commands.py      slash commands (/help, /provider, /reload, /settings, /trust, /ext, …)
    headless.py      minimal -p: one prompt without the interface
    paste.py         pictures pasted or dropped into the prompt
    setup.py         onboarding wizard: provider, login or API key, model
    export.py        /copy and /export: assistant texts, the session as Markdown, the clipboard tools
    launch.py        starts the interface and gives the terminal back when it ends
    protocol.py      the messages between minimal and the interface
    bridge.py        Bridge: serves an App to the interface (turns, dialogs, panels, transcript)
    view.py          what the transcript shows of a tool call, and components as messages
    completion.py    what the prompt offers to complete
    ext_browse.py, ext_settings.py   what /ext lists, /ext settings
    notify.py        ui.notify: the bell and OSC 9
  cli.py             option parsing, entry point, `minimal ext check`
  api.py             the only module extensions import from: Extension, Context, event types, glyphs, …
extensions/
  example.py         example extension (tool, command, guardrail with a setting, prompt note, sidebar panel, key)
ui/                  the interface (TypeScript)
  src/main.tsx       starts it, and what each message does
  src/app.tsx        the screen: areas.tsx, transcript.tsx, composer.tsx, dialog.tsx
  src/store.ts       the state it was sent; keys.ts who gets a key; connection.ts the socket
  src/kit.tsx        colours, styled text, frames, highlighting
  src/node.tsx       draws the components of extensions
  src/extensions.ts  loads their ui.tsx
  src/api.tsx        what a ui.tsx imports as minimal/ui
  src/protocol.gen.ts  generated from ui/protocol.py
  package/           the Python package mnml-agent-ui
scripts/
  logo.py            standalone image -> header-logo extension converter (`uv run scripts/logo.py IMAGE`; not in the wheel)
  gen_protocol.py    writes ui/src/protocol.gen.ts
  build_ui.py        compiles the interface and builds the wheels of mnml-agent-ui
tests/               unittest suite (see Development)
```

</details>

## Adding a provider

A provider is a class with a `name` and a `stream(*, model, system, messages, tools, on_text, options=None) -> Reply` method (see `providers/base.py`). `options` holds request options such as `max_tokens`, `temperature` and `reasoning_effort`; minimal passes it only when one is set, and a provider ignores keys it does not know:

1. Convert the canonical `messages` and `tools` to the API's request format.
2. Stream the response, calling `on_text(chunk)` for text as it arrives, and if the API streams them `stream_hook(on_text, "thinking")(chunk)` for reasoning and `stream_hook(on_text, "tool_input")(call_id, name, chunk)` for the JSON of a tool call.
3. Return `Reply(content=[text/tool_use blocks, and thinking blocks if the model's reasoning is shown], stop_reason="tool_use" | "end_turn" | ..., provider_data=...)`.

Register it as a built-in in `providers/__init__.py` (`BUILTIN_PROVIDERS`), or from an extension with `minimal.register_provider(...)` or `minimal.add_provider(spec)`; a provider that signs in instead of using a key sets `ProviderSpec.login`, `logout` and `account` (`minimal --login`, `/login` and setup use them), and one whose SDK is optional sets `sdk` and `install`. `providers/gemini.py` is a complete example, including the history conversion.
