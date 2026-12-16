# Contributing

Issues and pull requests are welcome at [RafaSG13/Minimal](https://github.com/RafaSG13/Minimal/issues); changes are listed in the [CHANGELOG](CHANGELOG.md). Extensions belong in the [marketplace](https://github.com/RafaSG13/minimal-marketplace) — publish one straight from the app with `/ext publish <path>`.

## Development

```bash
uv sync --all-extras     # the gemini and openai SDKs too (mypy needs them); plain `uv sync` skips them
uv run ruff check
uv run mypy
uv run coverage run -m unittest discover -s tests && uv run coverage report
```

CI runs one Ubuntu job on every pull request and on `main` (Python 3.12: `ruff`, `mypy`, the suite with `coverage report` failing below the threshold in `pyproject.toml`, and `minimal ext check` of every item of the default marketplace). The full matrix (Ubuntu and macOS, Python 3.11–3.13) runs before each release, daily and on demand. Plain `uv run python -m unittest discover -s tests` runs the suite without coverage. The suite needs no network or API key. It covers:

| Test file             | What's covered                                                                                   |
| --------------------- | ------------------------------------------------------------------------------------------------ |
| `test_smoke.py`       | Tools, extensions, hot reload, the agent loop with a fake provider, interruption, sessions, logo validation, the flat project folder, `minimal.api` without Textual |
| `test_providers.py`   | Provider conversions (Gemini and OpenAI history/streaming, Anthropic requests, token usage), optional SDKs, OpenAI-compatible servers, which provider a login acts on |
| `test_parallel_tools.py` | Concurrent read-only tool calls (order, confirmations, interruption), `agent.max_turns`, `tools.max_parallel`, `reasoning_effort` |
| `test_blocks.py`      | Image and thinking blocks: the `read` tool, sessions, each provider's request and reply conversion, the UI replay |
| `test_config.py`      | Saved keys, how the startup provider is chosen                                                   |
| `test_settings.py`    | Settings layers and precedence, validation errors, trust-gated keys, prompt files |
| `test_permissions.py` | Allow/deny rules for bash, paths and extension tools; deny with `-y`; shell operators             |
| `test_extension_api.py` | The `Extension` and `Context` facades: decorators, events, settings, sessions, commands, nested agents, package folders, `__api__`, disabling |
| `test_agents.py`      | Agent ids and `agent_start`/`agent_end`, `run_agent_result`, per-agent cancellation, tool allow-lists, modes |
| `test_prompt.py`      | The default system prompt pinned byte for byte, and prompt sections added, replaced and removed |
| `test_security.py`    | Trust digests and the `/trust` scan, `project_trusted`                                           |
| `test_marketplace.py` | Search, install, publish, package folders, versions, the `/ext` picker, saved marketplaces and `minimal ext check`, against local bare git repos |
| `test_logo.py`        | The image-to-logo converter (skipped without Pillow)                                             |
| `test_customisation.py` | Keybindings, areas and ordering, `ui.*` settings and `/ui` through the pilot, `__depends__`/`__conflicts__` loading |
| `test_tui.py`         | The Textual UI through Textual's pilot: streaming turns, dialogs, `/theme`, widgets and panels, the untrusted notice |
