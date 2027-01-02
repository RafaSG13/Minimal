# Using minimal

## Quick Install

Requires Python 3.11+ and [uv](https://github.com/astral-sh/uv), or [Homebrew](https://brew.sh) (macOS and Linux), which brings both.

### Install the `minimal` command

The package is `mnml-agent`; the command it installs is `minimal`. The Anthropic SDK comes with it; Gemini and OpenAI-compatible servers need theirs, which are extras:

```bash
uv tool install mnml-agent                  # Anthropic (API key)
uv tool install 'mnml-agent[all]'           # also Gemini and OpenAI-compatible servers
uv tool install 'mnml-agent[openai]'        # or just one extra: [gemini], [openai]
minimal
```

The terminal UI comes with it as the package `mnml-agent-ui`, a compiled program for macOS 13 or later and Linux with glibc 2.28 or later (not Alpine), on ARM and x86-64. Node and Bun are not needed.

With Homebrew (Python and uv come as dependencies; the Anthropic provider only):

```bash
brew install rafasg13/tap/minimal
minimal
```

Add Gemini or OpenAI to that install with `uv pip install --python "$(brew --prefix minimal)/libexec/bin/python" google-genai openai`; repeat it after each `brew upgrade minimal`, which builds a fresh environment. Or use `uv tool install 'mnml-agent[all]'` instead.

Installed extensions live in `~/.minimal/extensions/` (and a project's `.minimal/extensions/`); see [extensions.md](extensions.md#layout-and-where-to-save).

### Run from source

```bash
git clone https://github.com/RafaSG13/Minimal.git
cd Minimal
uv sync
(cd ui && npm install)  # what the terminal UI is made of; needs Node
uv run minimal          # first run: setup, then the terminal UI
uv tool install --editable .   # optional: `minimal` everywhere, tracking this checkout
```

On the first start, setup asks (numbered lists) for the default provider, its credentials (a login for a provider that has one; for an API-key provider, the key from the environment or a new one, typed hidden) and the model, then saves the choice in `~/.minimal/settings.json`. It runs again whenever the saved provider can no longer start (for example after `minimal --logout`), and on demand with `minimal --setup` or `/setup`. Without a terminal (a pipe, CI) there is no setup: save a choice first or pass `--provider`.

## Getting Started

```bash
minimal                          # the terminal UI
minimal -c                       # resume the last session of this directory
minimal -s <id>                  # open (or create) a specific session
minimal -e extensions/example.py # load an extension file or folder (repeatable)
minimal --setup                  # change the default provider, login/key or model
minimal --login [provider]       # sign in to a provider that uses a login (e.g. claude, from the marketplace)
minimal --logout [provider]      # forget that login
minimal -y                       # skip tool confirmations
minimal -p "prompt"              # run one prompt without the interface and print the answer
minimal --trust-project          # apply ./.minimal extensions and trust-gated settings without /trust
minimal ext check [--install-deps] <path>...   # validate extension files, package folders or a marketplace checkout
minimal ext install [--project] <name>         # install one marketplace item (a global one shows its scan first)
```

If an `AGENTS.md` exists in the current directory, it is added to the system prompt (`prompt.files` in [settings](settings.md) changes which files). The interface needs a terminal; `minimal -p` does not.

### Without the interface

```bash
minimal -p "Why does tests/test_api.py fail?"
git diff | minimal -p "Review this diff"             # what is piped goes after the prompt
minimal -p "List the public functions" --output json | jq -r .result
minimal -c -p "And the private ones?"                # goes on with the last session of this directory
```

`-p` runs one turn and prints the answer on stdout when it is complete; the tool calls, warnings and whatever an extension prints go to stderr. `@file` works in the prompt, not in what is piped. The session is saved like any other.

Nobody can approve anything there, so **a tool call that would ask is refused**, and the model is told which rule would allow it. Say what may run with `permissions.allow` in the [settings](settings.md), for example `"bash(git status*)"` or `"write(docs/*)"`. Reading inside the working directory never asks. `-y` is not accepted. A project's own rules and extensions apply only if you trusted the project, or with `--trust-project`. A question from an extension is answered with no.

`--output json` prints one object: `status` (`done` or `error`), `result`, `error`, `denied` (the questions that were refused), `session_id`, `provider`, `model` and `usage`.

| Exit status | Means |
| --- | --- |
| `0` | The turn ended; some calls may have been refused |
| `1` | It failed: the model, the provider, or the limit of requests per turn |
| `2` | Wrong options, or no prompt |
| `130` | `Ctrl-C` |

Only a pipe or a file is read as input. If a CI runner leaves an open pipe on stdin, add `</dev/null`, or `-p` waits for it to close.

**Interface.** Without `-p`, `minimal` opens the terminal UI, a program of its own that it starts and stops. `/setup` and `/login` suspend it and run in the plain terminal. If it ever stops by itself, the session is saved: `minimal -c` goes on with it.

**Confirmations.** `write`, `edit`, `bash`, `reload_extensions`, `ext_install` and `ext_publish` ask before running, and so do `read`, `grep` and `glob` for paths outside the working directory, minimal's own source and `~/.minimal/extensions` (a symlink counts where it leads). `-y` skips these questions. `permissions.allow` rules in [settings](settings.md) skip them for matching calls (`bash(git status*)`, `write(src/**)`), and `permissions.deny` rules block matching calls even with `-y`. The terminal UI's dialog also offers to allow it in this session or always, which adds the rule it shows (the narrowest that covers the call) in memory or to the project's `.minimal/settings.local.json` ([details](settings.md#allow-this-session-allow-always)). A `tool_call` handler that raises blocks the call. Session files are private to your user (`~/.minimal/sessions`, mode 0700).

**Files.** `edit` replaces one exact, unique piece of text, every occurrence with `replace_all`, or several pieces in one call with `edits` (all or none), and returns the changed lines. `edit` and `write` refuse a file that changed on disk since the model last read, wrote or edited it (you, a formatter or a `bash` command touched it), so the model reads it again instead of overwriting your changes. `read` shows bytes that are not UTF-8 as `�` and does not print binary files.

**Sessions.** A session is open in one minimal at a time: `-c`, `-s` or `/resume` of a session another minimal has open fails and says which process holds it. `/title` names a session; `/sessions` and `/resume` show the title (else the first message) and, for a session an extension started from another one (as `compact` does), the one it came from. `/fork` copies a session into a new one and `/rewind` cuts the last exchange off the current one (never between a tool call and its result).

### Providers

| Provider            | `--provider` | Credentials                                                                                                      | Default model       |
| ------------------- | ------------ | ---------------------------------------------------------------------------------------------------------------- | ------------------- |
| Anthropic           | `anthropic`  | `ANTHROPIC_API_KEY` or a key saved in setup                                                                      | `claude-sonnet-5-5` |
| Google Gemini       | `gemini`     | `GEMINI_API_KEY` / `GOOGLE_API_KEY` or a key saved in setup ([get one](https://aistudio.google.com/docs/api-key), free tier); needs `mnml-agent[gemini]` | `gemini-3.8-flash`  |
| OpenAI-compatible   | `openai`     | `OPENAI_API_KEY` or a key saved in setup; `OPENAI_BASE_URL` points it at OpenRouter, Ollama, LM Studio (local servers accept any key); needs `mnml-agent[openai]` | `gpt-5.5`           |

More providers come from extensions. The marketplace's `claude_subscription` adds `claude`, a Claude Pro/Max subscription through a browser login (`minimal ext install claude_subscription`, then `minimal --login claude`). For several OpenAI-compatible servers at once, an extension registers each with `minimal.add_provider(openai_compatible("ollama", "http://localhost:11434/v1", "llama3.3"))` (see [extensions.md](extensions.md)).

**Resolution order.** Provider: `--provider` → `MINIMAL_PROVIDER` → `provider` in [settings](settings.md). Model: `-m` → `MINIMAL_MODEL` → `model` in settings (if the provider is the settings' one) → the provider's default. Keys entered in setup are saved in `~/.minimal/keys.json` and take precedence over environment variables. They are removed from the environment of `bash` commands; export a key in your shell instead (and remove it from `keys.json`) if commands need it.

### Slash commands

| Command                      | What it does                                                               |
| ---------------------------- | -------------------------------------------------------------------------- |
| `/help [filter]`             | Show the commands and key bindings (those matching the filter, if given)   |
| `/new`, `/sessions [--all]`  | Start a new session, list this project's saved sessions (every project's with `--all`) |
| `/resume [--all] [id]`       | Resume a saved session of this project: pick one of the latest (`--all`: of any project), or give an id |
| `/title [text]`              | Show or set this session's title                                           |
| `/fork [n]`                  | Continue in a new session copied from this one (up to before your n-th last message); the old one stays saved |
| `/rewind [n]`                | Drop your n-th last message (default 1) and everything after it from this session |
| `/usage`                     | Show the tokens and model requests spent since minimal started             |
| `/model [number\|name]`      | List models, or change model                                               |
| `/provider [name [model]]`   | List providers, or switch for this session and keep the conversation       |
| `/tools`                     | List the tools                                                             |
| `/mode [name\|off]`          | List the modes extensions added and the current one, or switch (`Shift+Tab` cycles them) |
| `/theme [name]`              | Pick the colour theme; the choice is saved in `~/.minimal/settings.json`   |
| `/copy [n]`                  | Copy the last assistant message (the `n`-th from the end) to the clipboard: OSC 52 through the terminal, and `pbcopy`, `wl-copy`, `xclip` or `xsel` when installed; it says which |
| `/export [path] [--force]`   | Write the session as Markdown to `path` (default `./minimal-session-<id>.md`); an existing file is only overwritten with `--force`. Tool calls and results are summarised and cut, images are placeholders |
| `/ui …`                      | Show the layout and keys, or change them: `sidebar left\|right\|hidden`, `density compact`, `hide`/`show`/`move <name> …`, `title`/`collapse`/`expand <name>`, `reset` |
| `/reload`                    | Reload extensions and settings from disk                                   |
| `/settings`                  | Show the settings files and each effective setting with where it comes from |
| `/trust`                     | Scan this project's extensions and trust-gated settings, then choose whether to trust and apply them |
| `/ext …`                     | Browse marketplaces, install, update, remove, list and publish extensions (also `/extensions`) |
| `/setup`, `/login`, `/logout`| Change the saved default, sign in to a provider that uses a login (`/login [provider]`), forget that login |
| `/exit`                      | Quit (also `/quit`, `Ctrl+Q`, `Ctrl+C` twice, and `Ctrl+D` with an empty prompt) |

`/setup` and `/login` run with the UI suspended, in the plain terminal. `/setup` changes the saved default; `/provider` only affects the current session.

`Esc` interrupts the turn in progress: a running `bash` command is killed. It takes effect at the next streamed chunk (text, reasoning or tool input), tool call or model request. If the model had already replied, the turn stays in the history, closed with a `[turn interrupted: …]` note and an error result for each tool call that had not finished, so the model still knows what it did; otherwise the turn is dropped and the same prompt can be sent again. Interrupting during an automatic compaction (the `compact` extension) aborts it and keeps the answer. Resuming a session (`-c`, `-s`, `/resume`) redraws its last 200 messages in the transcript.

While a reply arrives you see the model's reasoning, if it shows any, and each tool call as it is written, with its file and size. The reasoning collapses to one line when the answer starts: click it to expand it. Claude 5 and later always think, and Opus 5.6 and Sonnet 5.6 send each summary only once they finish thinking; earlier Claude models, Gemini and OpenAI-compatible servers show reasoning when `reasoning_effort` is set and the model provides it.

Click a tool call to expand its output (up to 500 lines) and again to collapse it; edits show a diff with the file's line numbers, and `write` shows syntax-highlighted code. `read`, `grep` and `glob` take one line until you click them. `PageUp`, `PageDown` and the mouse wheel scroll the conversation; at the end it follows the reply again. Selecting text with the mouse copies it, in terminals that allow it (OSC 52).

Questions, such as whether a command may run, open in the place of the prompt, so the conversation stays in view. `↑`/`↓` and `Enter` answer, or the letter shown; `Esc` is no.

The panels of extensions go around the conversation. In a terminal under 100 columns the sidebars stay hidden until you press `Ctrl+B`, which hides and shows them in any terminal. The layout is yours to shape without code: `/ui` and the `ui.*` settings move, reorder and hide panels and status segments, rebind keys (`ui.keys`), and set the density and the prompt; extensions can bind keys too ([settings.md](settings.md#ui-settings)).

### The composer

The prompt is a multi-line editor that grows with the text up to `ui.composer_max_lines` rows ([settings](settings.md)).

| Key | Does |
| --- | --- |
| `Enter` | Send the message (or the `/command`) |
| `Shift+Enter`, `Ctrl+J`, `Alt+Enter` | Insert a newline. Most terminals send a plain `Enter` for `Shift+Enter` unless they speak the kitty keyboard protocol (kitty, WezTerm, Ghostty, recent iTerm2; tmux needs `extended-keys`): use `Ctrl+J` or `Alt+Enter` (on macOS Terminal and iTerm2 set Option to send Esc+) there |
| `Up` on the first line, `Down` on the last | Walk the project's prompt history (kept in `~/.minimal/data/projects/<key>/history.json`); what you had typed comes back after the newest entry |
| `@` and some letters | Complete a project file (`.gitignore` is respected; letters may skip: `@rdm` finds `README.md`). `Up`/`Down` move, `Tab` puts one in the text (again for the next), `Enter` accepts it, `Esc` closes the list |
| `/command ` and some letters | Complete the command's arguments when it offers completions: `/theme`, `/mode`, `/resume`, `/provider`, `/ext` and extension commands ([`complete`](extensions.md#commands)); same keys |
| `/` and some letters | List the slash commands that start with them, with their descriptions. `Up`/`Down` move, `Enter` runs the highlighted one, `Tab` puts it in the text to add arguments, `Esc` closes the list |
| `→` after `/re` | Accept the dimmed rest of the command name |
| `Ctrl+P` | List every slash command, with a filter; choosing one runs it, or types `/name ` when it needs an argument |
| `Ctrl+C` | Clear the prompt; with an empty one, pressing it twice quits |

`Ctrl+V` with a picture on the clipboard, or dropping a picture file on the terminal, puts `[image 1]` in the prompt and sends the picture with the message (PNG, JPEG, GIF or WebP up to 3.75 MB). The clipboard is read with `osascript` on macOS and `wl-paste` or `xclip` on Linux. Deleting the mark detaches the picture. `@shot.png` attaches a picture of the project the same way.

Every `@path` in a sent message that names a text file inside the working directory stays in the text and its content (cut at `ui.mention_max_chars`, 20000 characters) is appended to the message in a `<file path="…">` block, so the model has it without a tool call. Binary files, files outside the working directory (also through links) and paths that name nothing are not attached; the first two are reported.

The prompt stays usable while a turn runs: a message sent meanwhile is shown dimmed above it as `queued: …` and reaches the model with the results of the tools it is running, so you can correct it without stopping it. If the turn ends first, the message is sent as the next one; `Esc` still interrupts the turn and the message goes out after it. A `/command` typed meanwhile is refused with a notice and kept in the prompt.

With `ui.notify` set to `bell` or `osc9`, a turn that took longer than `ui.notify_after` seconds (default 10) rings the bell or sends a desktop notification when it ends while the terminal is in the background. A terminal that does not report focus changes is notified every time. The same notification fires when a dialog (a permission prompt, a question from a tool) opens during a turn while the terminal is in the background, whatever the turn's length.

### Environment

| Variable                          | Purpose                                                                                     |
| --------------------------------- | ------------------------------------------------------------------------------------------- |
| `ANTHROPIC_API_KEY`               | Key for `--provider anthropic`                                                              |
| `GEMINI_API_KEY` / `GOOGLE_API_KEY` | Key for `--provider gemini`                                                               |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL` | Key for `--provider openai`, and the server it talks to (default: OpenAI)                 |
| `MINIMAL_PROVIDER`, `MINIMAL_MODEL` | Default provider and model                                                                |
| `MINIMAL_MARKETPLACE`             | Git URL or local path of a marketplace used by the model's tools and listed first by `/ext` |
| `MINIMAL_HOME`                    | Folder to use instead of `~/.minimal`: settings, keys, extensions and sessions of its own, to try another version |
| `MINIMAL_UI`                      | Path of another program to run as the terminal UI                                           |

## Self-extension and hot reload

The model knows how to write extensions: the system prompt explains the API and where to save them. After writing or editing one, it calls the `reload_extensions` tool, which asks for confirmation like `write` (skipped with `-y`). Reloading rebuilds the registry from disk in place, so new tools are offered on the model's next request — even in the middle of a turn — and panels, themes and keys change without restarting. Load errors are returned to the model so it can fix them. Reload manually with `/reload`.
