# Contributing

Issues and pull requests are welcome at [RafaSG13/Minimal](https://github.com/RafaSG13/Minimal/issues); changes are listed in the [CHANGELOG](CHANGELOG.md). Extensions belong in the [marketplace](https://github.com/RafaSG13/minimal-marketplace) — publish one straight from the app with `/ext publish <path>`.

## Development

```bash
uv sync --all-extras     # the gemini and openai SDKs too (mypy needs them); plain `uv sync` skips them
uv run ruff check
uv run mypy
uv run coverage run -m unittest discover -s tests && uv run coverage report
```

### The interface

The terminal UI is TypeScript, in `ui/` ([how it works](docs/architecture.md)). `uv run minimal` in a checkout runs it from there, without a build, once its packages are installed (needs Node; Bun comes with them):

```bash
cd ui
npm install
node_modules/.bin/tsc -p .      # types
node_modules/.bin/bun test
```

- A change shows the next time minimal starts.
- After editing `src/minimal/ui/protocol.py`, bump its `VERSION`, the major version in `ui/package/pyproject.toml` and the requirement of `mnml-agent-ui` in `pyproject.toml`, and run `uv run python scripts/gen_protocol.py`, which writes `ui/src/protocol.gen.ts`.
- `python3 scripts/check_tsx.py <folder>...` checks the types of the `ui.tsx` of extensions.
- `python3 scripts/build_ui.py [platform]` compiles it into the wheels of `mnml-agent-ui` (`dist-ui/`), and `python3 scripts/smoke_ui.py [path/to/minimal]` uses minimal with its real interface in a pseudo-terminal.

### Tests

CI runs two Ubuntu jobs on every pull request and on `main`: the Python one (3.12: `ruff`, `mypy`, the suite with `coverage report` failing below the threshold in `pyproject.toml`, the marketplace's tests, and `minimal ext check` of every item of the default marketplace) and the interface's (types, tests, and the built wheels in a real terminal). The full matrix (Ubuntu and macOS, Python 3.13) runs before each release, daily and on demand. Plain `uv run python -m unittest discover -s tests` runs the suite without coverage. The suite needs no network, API key or `npm install`: a stand-in for the interface talks to the real bridge (`tests/bridge_base.py`). It covers:

| Test file             | What's covered                                                                                   |
| --------------------- | ------------------------------------------------------------------------------------------------ |
| `test_smoke.py`       | Tools, extensions, hot reload, the agent loop with a fake provider, interruption, sessions, what `register_*` validates, the flat project folder, `minimal.api` without the interface |
| `test_providers.py`   | Provider conversions (Gemini and OpenAI history/streaming, Anthropic requests, token usage), optional SDKs, OpenAI-compatible servers, which provider a login acts on |
| `test_parallel_tools.py` | Concurrent read-only tool calls (order, confirmations, interruption), `agent.max_turns`, `tools.max_parallel`, `reasoning_effort` |
| `test_content_blocks.py` | Image and thinking blocks: the `read` tool, sessions, each provider's request and reply conversion |
| `test_config.py`      | Saved keys, how the startup provider is chosen                                                   |
| `test_settings.py`    | Settings layers and precedence, validation errors, trust-gated keys, prompt files |
| `test_permissions.py` | Allow/deny rules for bash, paths and extension tools; deny with `-y`; shell operators             |
| `test_extension_api.py` | The `Extension` and `Context` facades: decorators, events, settings, sessions, commands, nested agents, package folders, `__api__`, disabling |
| `test_extension_depends.py` | `__depends__` and `__conflicts__`: which extensions load and in which order |
| `test_api_surface.py` | The public surface of `minimal.api`, pinned in `golden/api_surface.txt` |
| `test_api24_agentapi.py`, `test_session_api.py`, `test_run_process.py`, `test_git.py` | What `ctx` offers: agents, usage, sessions, progress, programs, the repository's state |
| `test_api24_settings.py` | `ctx.settings`, `declare_settings`, `report_problem`, `/ext settings` and `minimal.ctx` |
| `test_headless.py`    | `minimal -p` as a process of its own |
| `test_agents.py`      | Agent ids and `agent_start`/`agent_end`, `run_agent_result`, per-agent cancellation, tool allow-lists, modes |
| `test_prompt.py`      | The default system prompt pinned byte for byte, and prompt sections added, replaced and removed |
| `test_security.py`    | Trust digests and the `/trust` scan, `project_trusted`                                           |
| `test_marketplace.py` | Search, install, publish, package folders, versions, the `/ext` picker, saved marketplaces and `minimal ext check`, against local bare git repos |
| `test_logo.py`        | The image-to-logo converter (skipped without Pillow)                                             |
| `test_layout.py`      | The layout and the keys without an interface: areas, order, `ui.*` settings, `/ui`, `/help` |
| `test_bridge.py`, `test_bridge_*.py` | The core as the interface sees it: turns, streaming, dialogs, panels, layout, the prompt |
| `test_interfaces.py`  | The `ui.tsx` of an extension: trusted, scanned, loaded, and what its components send |
| `test_launch.py`      | The interface as a child process: started, served and cleaned up |
| `ui/test/`            | The interface's own state, keys and filters (`bun test`) |
