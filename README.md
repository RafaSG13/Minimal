<p align="center">
  <img src="https://raw.githubusercontent.com/RafaSG13/Minimal/main/assets/brand/banner.svg?sanitize=true" alt="minimal — bare by default. yours by config." width="100%">
</p>

<p align="center">
  <a href="https://pypi.org/project/mnml-agent/"><img src="https://img.shields.io/pypi/v/mnml-agent?style=flat-square&label=pypi&labelColor=111111&color=3a3a3a" alt="PyPI version"></a>
  <a href="https://github.com/RafaSG13/Minimal/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/RafaSG13/Minimal/ci.yml?branch=main&style=flat-square&label=ci&labelColor=111111&color=3a3a3a" alt="CI status"></a>
  <a href="https://pypi.org/project/mnml-agent/"><img src="https://img.shields.io/pypi/pyversions/mnml-agent?style=flat-square&labelColor=111111&color=3a3a3a" alt="Supported Python versions"></a>
  <a href="https://github.com/RafaSG13/Minimal/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-3a3a3a?style=flat-square&labelColor=111111" alt="MIT License"></a>
</p>

<p align="center">
  <b>A minimal, extensible coding agent for the terminal.</b><br>
  Small enough to read in one sitting. Every piece replaceable from one Python file.
</p>

<p align="center">
  <a href="#install">Install</a> · <a href="#documentation">Docs</a> · <a href="https://github.com/RafaSG13/minimal-marketplace">Marketplace</a> · <a href="https://github.com/RafaSG13/Minimal/blob/main/CHANGELOG.md">Changelog</a>
</p>

<p align="center">
  <img src="https://raw.githubusercontent.com/RafaSG13/Minimal/main/assets/demos/hero.gif" alt="minimal fixing a bug: plan panel, permission dialog, live diff and green tests in a customised theme" width="100%">
  <br><sub><b>A coding turn</b> — plan, permission, live diff and green tests in a customised minimal</sub>
</p>

## Why minimal

- **Bare by default.** A black-and-white terminal UI, seven built-in tools (`read`, `write`, `edit`, `bash`, `grep`, `glob`, `reload_extensions`) and an agent loop you can read in one sitting.
- **Yours by config.** Themes, panels, status line, keys, layout and the header logo: `/ui`, the `ui.*` settings, or one Python file.
- **It extends itself.** The model writes an extension, hot-reloads it and calls its new tool in the same turn.
- **Any model.** Claude (API key, or a Pro/Max subscription with the `claude_subscription` item), Gemini, or any OpenAI-compatible server (OpenAI, OpenRouter, Ollama, LM Studio). `/provider` switches mid-conversation and keeps the history.
- **Safe by default.** Asks before it writes, edits or runs anything; `permissions` rules pre-approve or forbid calls; a project's own extensions run only after `/trust`.

## See it

<p align="center">
  <img src="https://raw.githubusercontent.com/RafaSG13/Minimal/main/assets/demos/before_after.gif" alt="the same session in a bare minimal, then after copying themes, a logo and panels into ~/.minimal" width="100%">
  <br><sub><b>Bare by default, yours by config</b> — the same session before and after copying a few extensions into <code>~/.minimal</code></sub>
</p>

<table>
<tr>
<td width="50%" align="center"><img src="https://raw.githubusercontent.com/RafaSG13/Minimal/main/assets/demos/themes.gif" alt="switching themes live with /theme" width="100%"><br><sub>Themes switch live with <code>/theme</code></sub></td>
<td width="50%" align="center"><img src="https://raw.githubusercontent.com/RafaSG13/Minimal/main/assets/demos/marketplace.gif" alt="installing a theme and four widgets from the marketplace with /ext" width="100%"><br><sub>Install from the marketplace with <code>/ext</code>, hot-reloaded</sub></td>
</tr>
<tr>
<td width="50%" align="center"><img src="https://raw.githubusercontent.com/RafaSG13/Minimal/main/assets/demos/self_extend.gif" alt="the model writes an extension, reloads it and calls its new tool" width="100%"><br><sub>The model writes an extension and uses it in the same turn</sub></td>
<td width="50%" align="center"><img src="https://raw.githubusercontent.com/RafaSG13/Minimal/main/assets/demos/logo.gif" alt="an image converted into the header logo, then themes built from one colour" width="100%"><br><sub>Your image as the logo (<code>scripts/logo.py</code>) and themes from one colour (<code>/theme_builder</code>)</sub></td>
</tr>
</table>
<p align="center"><sub>Recorded with <a href="https://github.com/charmbracelet/vhs">VHS</a> from <code>assets/demos/</code> (<code>record.sh</code>); the model's replies are scripted so every demo replays exactly</sub></p>

## Install

Requires Python 3.11+ and [uv](https://github.com/astral-sh/uv), or [Homebrew](https://brew.sh) (macOS and Linux), which brings both. The package is `mnml-agent`; the command it installs is `minimal`. The Anthropic SDK comes with it; Gemini and OpenAI-compatible servers need theirs, which are extras:

```bash
uv tool install mnml-agent                  # Anthropic (API key)
uv tool install 'mnml-agent[all]'           # also Gemini and OpenAI-compatible servers
uv tool install 'mnml-agent[openai]'        # or just one extra: [gemini], [openai]
minimal
```

With Homebrew (Python and uv come as dependencies; the Anthropic provider only):

```bash
brew install rafasg13/tap/minimal
minimal
```

Add Gemini or OpenAI to that install with `uv pip install --python "$(brew --prefix minimal)/libexec/bin/python" google-genai openai`; repeat it after each `brew upgrade minimal`, which builds a fresh environment. Or use `uv tool install 'mnml-agent[all]'` instead.

The first run asks for a provider, its key or login, and a model; `minimal --setup` asks again. [From source and first-run details →](https://github.com/RafaSG13/Minimal/blob/main/docs/usage.md)

## Quick start

```bash
minimal                          # the terminal UI
minimal -c                       # resume the last session of this directory
minimal -e extensions/example.py # load an extension file or folder (repeatable)
minimal --setup                  # change the default provider, login/key or model
```

Inside: `/` lists commands, `@` attaches a file, `Esc` interrupts the turn, `Ctrl+P` lists the commands. Everything else is in [Using minimal](https://github.com/RafaSG13/Minimal/blob/main/docs/usage.md).

## Providers

| Provider | `--provider` | Key | Install |
| --- | --- | --- | --- |
| Anthropic | `anthropic` | `ANTHROPIC_API_KEY` | included |
| Google Gemini | `gemini` | `GEMINI_API_KEY` | `mnml-agent[gemini]` |
| OpenAI-compatible | `openai` | `OPENAI_API_KEY` + `OPENAI_BASE_URL` | `mnml-agent[openai]` |

A Claude Pro/Max subscription works through the marketplace item `claude_subscription` (`minimal ext install claude_subscription`, then `minimal --login claude`).

## Extend it

```python
"""Blocks force pushes and tells the time."""

from datetime import datetime

__version__ = "1.0"
__api__ = "3"


def register(minimal):
    settings = minimal.declare_settings({"blocked": "git push --force"})   # extensions.settings.<id> in settings.json

    @minimal.tool(input_schema={"type": "object", "properties": {}})
    def now(input, ctx):
        """Return the current date and time."""
        return datetime.now().isoformat()

    @minimal.command(description="show the session size")
    def stats(args, ctx):
        print(f"{len(ctx.messages)} messages · {ctx.model}")

    @minimal.on("tool_call")
    def guard(event):
        if settings["blocked"] in event["input"].get("command", ""):
            return {"block": True, "reason": "blocked by settings"}

    minimal.append_system_prompt("Always reply in the user's language.")
```

`register(minimal)` can add tools, commands, providers, hooks, panels, themes and the header logo. Panels are Python too: text, tables, charts, buttons. For anything else, a folder with a `ui.tsx` draws with React. Install ready-made ones with `/ext` from the [marketplace](https://github.com/RafaSG13/minimal-marketplace); the whole API is in [docs/extensions.md](https://github.com/RafaSG13/Minimal/blob/main/docs/extensions.md).

## Documentation

| Guide | What's in it |
| --- | --- |
| [docs/usage.md](https://github.com/RafaSG13/Minimal/blob/main/docs/usage.md) | CLI, slash commands, composer keys, sessions, providers, environment |
| [docs/settings.md](https://github.com/RafaSG13/Minimal/blob/main/docs/settings.md) | Layered settings, permissions, `ui.*` |
| [docs/extensions.md](https://github.com/RafaSG13/Minimal/blob/main/docs/extensions.md) | The extension API |
| [docs/marketplace.md](https://github.com/RafaSG13/Minimal/blob/main/docs/marketplace.md) | `/ext`, versions, publishing, global-install scan |
| [docs/architecture.md](https://github.com/RafaSG13/Minimal/blob/main/docs/architecture.md) | One turn, history format, project layout, adding a provider |
| [docs/brand.md](https://github.com/RafaSG13/Minimal/blob/main/docs/brand.md) | Logo, colour, voice, assets |
| [CONTRIBUTING.md](https://github.com/RafaSG13/Minimal/blob/main/CONTRIBUTING.md) | Dev setup, checks, test suite |
| [CHANGELOG.md](https://github.com/RafaSG13/Minimal/blob/main/CHANGELOG.md) | What changed in each release |

<p align="center">
  <img src="https://raw.githubusercontent.com/RafaSG13/Minimal/main/assets/brand/monogram.svg?sanitize=true" alt="minimal" width="48"><br>
  MIT · built by <a href="https://github.com/RafaSG13">RafaSG13</a>
</p>
