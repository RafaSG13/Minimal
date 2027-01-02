# Roadmap

Status as of 2027-01-02. Covers this repository (`minimal/`, `mnml-agent` on PyPI) and `minimal-marketplace/`.

How to read it:

- **Direction after 1.0.0: the extension API grows by minor versions (2.x), and the work goes into speed, durability and the items people miss most.** Extensions are how minimal grows; the core changes for bugs, performance and API gaps an item ran into.
- **Done** = merged and verified. **Next** = scheduled, with an issue. **Post-1.0** = not before 1.0.0.
- Source of truth for shipped facts: `minimal/CHANGELOG.md`, git tags, PyPI. Work in flight: issues cited as `#N` (`RafaSG13/Minimal`) and `mkt#N` (`RafaSG13/minimal-marketplace`).
- Release procedure: `RELEASING.md`. From 1.0.0 the version is semver: `### Breaking` bumps the major (with the maintainer's explicit approval), `### Added` the minor, anything else the patch.

## 1. Where things stand

| What | State |
| --- | --- |
| PyPI `mnml-agent` | **1.2.0** (2027-01-02), extension API 2.7 |
| `minimal` `main` | 1.2.0; fixes only from here. 2.0 (API 3.0) is built on `v2` |
| `minimal-marketplace` `main` | 69 items: `extensions/` 28, `tools/` 12, `widgets/` 11, `themes/` 18 (mkt#67). Own test harness (`tests/`, `scripts/check_items.py`); the Check workflow runs `ext check`, the gate and the tests against minimal `main` |
| Install | `uv tool install mnml-agent`, or `brew install rafasg13/tap/minimal` (Anthropic provider only) |
| CI | One ubuntu/Python 3.12 job per PR and push to `main`; ubuntu+macOS × 3.13 on tags, daily and on demand |
| Tests | 865 in `minimal` (coverage 90 %, `fail_under` 89), 1052 in the marketplace (CI of #130, 2026-12-31) |
| Open issues | #102 (API backlog), #26 (software factory) |

## 2. Release history

| Version | Date | API | Headline |
| --- | --- | --- | --- |
| 0.2.0 | 2026-11-11 | none | `Extension`/`Context` facades; `minimal.api` as the only import surface; layered settings; PyPI name `mnml-agent` |
| 0.3.0 | 2026-11-11 | 1.0 | `API_VERSION` + mandatory `__api__`; `ctx.commands/run_command/models/set_model/widget`; marketplace contract CI |
| 0.4.0 | 2026-11-12 | 1.1 | `__dependencies__`; lifecycle events; `on_dispose`, `data_dir`, `ctx.notify/use_provider/queue_user_message`; `max_tokens` setting |
| 0.5.0 | 2026-11-16 | 2.0 | API 2.0; `register_panel`/`register_renderer`; `edit` `replace_all`/`edits`; session lock, `/title`; `mypy` + coverage in CI |
| 0.6.0 | 2026-11-18 | 2.1 | Provider SDKs as extras; `claude` provider moved to `claude_subscription`; `minimal ext install`; `openai_compatible`; bundled `marketplace_tools` |
| 0.7.0 | 2026-11-18 | 2.2 | Modes; agent identity and `run_agent_result`; named prompt sections; `ctx.project_trusted`; `minimal --version` |
| 0.8.0 | 2026-11-19 | 2.2 | Named marketplaces; `__tags__` and `/ext search`; `creator`; marketplace quality gate |
| 0.9.0 | 2026-11-20 | 2.3 | Customisation API (`ui.*`, `register_css`, `register_keybinding`, settings schema); multi-line composer; parallel `read_only` tools; `/fork /rewind /usage /copy /export` |
| 0.10.0 | 2026-11-22 | 2.4 | Terminal keybindings, composer draft, `ctx.show`, `ui.pick/overlay/screen`, `ctx.transcript`, `ctx.settings`, `report_problem` |
| 0.11.0 | 2026-12-06 | 2.5 | API freeze (golden surface test), `/ext` lists items the marketplace dropped, default retry of transient errors, `/help [filter]` with key bindings, `set_command_wrapper` |
| 1.0.0 | 2026-12-27 | 2.5 | Stability gate; full-screen `/ext`; brand and docs refresh |
| 1.1.0 | 2026-12-27 | 2.6 | `ctx.run_process`, `ctx.ui.set_terminal_title`, lazy tools, notifications for waiting dialogs |
| 1.1.1 | 2027-01-01 | 2.6 | Streamed text coalesced, turns saved after every request, faster `grep`/`glob`/`edit` and start |
| 1.2.0 | 2027-01-02 | 2.7 | Reasoning and tool calls shown live, pictures, messages that steer a running turn, adaptive thinking, `minimal -p` |

## 3. API freeze (0.11.0 to 1.0.0, lifted)

- `minimal.api` is frozen at **2.5** from 0.11.0 until 1.0.0: nothing is added, changed or removed in `api.py` or in the public members of the classes and modules it exports. `tests/test_api_surface.py` pins the surface against `tests/golden/api_surface.txt` (#103).
- Core work that is not API stays allowed: bug fixes, settings, commands, `/ext` behaviour, CI, packaging.
- A gap an item runs into goes to the post-1.0 backlog (#102); the item works around it or waits. The gaps known at the freeze are in §6.
- After 1.0.0, 2.x only grows: a name that is to go keeps working, with a warning, for at least one minor version before API 3.0 removes it (`docs/extensions.md`, "Changing the API").

## 4. Milestones

### 0.11.0 — Freeze — Released 2026-12-06

Releases API 2.5 and puts the freeze in force. Core only. The number is the maintainer's choice (a milestone, like 0.7.0).

| Issue | Item | Done when |
| --- | --- | --- |
| #103 | Freeze: API-surface golden test, policy in `docs/extensions.md`, rule in `AGENTS.md` | **Done** (#109): the test fails on any public-surface change and passes on `main` |
| #104 | `/ext` shows installed items the marketplace no longer offers: `/ext list` marks a locked item that is missing at its marketplace's HEAD as `no longer offered by <marketplace>`, and the `/ext` picker lists such items in their own group, ticked, so unticking removes them (`marketplace.uninstall`). Items without a lock entry are not affected | **Done** (#110): an item deleted at the marketplace HEAD but present in `.lock.json` is listed and can be removed from the picker |
| #105 | Default retry: when no `provider_error` handler returns a verdict, the loop retries a transient error (HTTP 408, 429, 500, 502, 503, 504, 529, connection and timeout errors; classifier ported from the `retry` item) on the same provider and model while `attempt <= retry.max_attempts`; waits `Retry-After` when given, else 2, 4, 8 s, capped at 60 s; cancellable with Esc; shows a progress line. New setting `retry.max_attempts` (int ≥ 0, default 3; 0 disables) in `config._TYPES` and `docs/settings.md`. A handler verdict still wins, so the `retry` item keeps fallback providers and its own policy | **Done** (#111): a scripted provider that fails twice with 429 and then answers completes the turn; with `retry.max_attempts` 0 the first error surfaces |
| #106 | `/help [filter]` prints the commands and then the key bindings (the list `ctx.keybindings()` returns: minimal's own actions, then the extensions'), filtered by a case-insensitive substring of name, key or description | **Done** (#112): `/help sidebar` prints the `ctrl+b` binding; `help_overlay` can be retired (M1, after this release) |

All four are merged and released as 0.11.0 (PR #113; #107 landed with it: `test_bundled_*.py` deleted, the marketplace's tests run in minimal's CI).

### Marketplace waves — between 0.11.0 and 1.0.0

Every item stays on API ≤ 2.5. Order: M0 first; M1 and M2 in parallel (an item merged in M1 gets its M2 fixes inside the merged item); M3 any time after M0.

#### M0 — Infrastructure (mkt#49)

**Status:** merged (mkt#53). The port also found and fixed `widgets/transcript_minimap` (it assigned Textual's read-only `Widget.colors`, so the widget could not be created).

1. **One home for item tests.** Every item in `extensions/`, `tools/` and `widgets/` has `tests/test_<name>.py` in the marketplace repo. Port the cases the marketplace test lacks from `minimal/tests/test_bundled_*.py`: the 17 items tested in both repos (`ask_user`, `compact`, `creator`, `crystallize`, `delegate`, `help_overlay`, `ledger`, `lenses`, `loose_ends`, `modes`, `retry`, `scope_fence`, `term_title`, `theme_builder`, `tripwire`, `tui_tools`, `web_search`) and those tested only in minimal (`agent_monitor`, `callouts`, `context_gauge`, `diff_panel`, `errors_panel`, `git_panel`, `logo`, `plan_board`, `statusline_kit`, `style_pack`, `token_sparkline`, `accessible_themes`, `ThemesInTheTuiTest`, `CheckItemsGateTest`). Write new tests for `model_picker` and `transcript_minimap` (none today). Skip the items M1 retires without a successor of the same name (`files_touched`, `live_activity`, `tool_timeline`): their successors get the tests. Do not port assertions on item source text (`assertIn('__api__ = "2.4"', …)` in `test_bundled_context.py`).
2. **`scripts/check_items.py`:** the `TESTED` set becomes "every item in `extensions/`, `tools/`, `widgets/` except tombstones"; themes are covered by the contrast gate plus `tests/test_themes.py`, which loads every theme into the TUI.
3. **New gate rules:** a README row without an item fails (orphan rows); the README tag list equals `TAGS`; a tombstone must be in the README "Retired" table and its `register` may only call `minimal.report_problem`; vendored blocks (`# --- vendored <name> ---` … `# --- end vendored <name> ---`) must equal `scripts/vendored/<name>.py` byte for byte.
4. **Retirement convention (tombstone).** A retired item keeps its path and ships one last version: `__version__` bumped; `__api__ = "2.5"`, so minimal ≤ 0.10 keeps installing its last working version; docstring `Retired: <reason>. Remove it with /ext.`; `register` only calls `minimal.report_problem("<id> is retired: <reason>. Remove it with /ext.")`, where `<reason>` is `merged into <new id>, install it with /ext` or the reason given in M1. Its README row moves to a "Retired" table. Tombstones are deleted from HEAD in the 1.0.0 release; from then on #104 lets users remove the installed copy.
5. **README:** the "Requires" paragraph says the catalogue targets API 2.5 (minimal 0.11) and that `/ext` installs, for an older minimal, the newest version written for its API; the per-row "Needs minimal 0.x" notes are removed.

#### M1 — Merges (mkt#50)

**Status:** done in mkt#54 and mkt#57 (the `extensions/help_overlay` tombstone). Setting keys changed: `agent_monitor` takes tool_timeline's `activity_glyphs`/`activity_styles`; theme family `overrides` are keyed by theme name; `worklog`, `usage`, `changes` and `web` read their settings under the new item id.

Tools and themes registered under an existing name replace it, so an old item and its successor loaded together do not fail.

| New or kept item | Absorbs | What it is |
| --- | --- | --- |
| `widgets/changes` | `files_touched`, `diff_panel` | One panel: files read, edited and written with +/−; the diff of `edit`/`write` calls from snapshots taken off the turn thread (as `diff_panel` does); files changed by any other tool (`bash`, `fs_*`, `ast_grep_rewrite`, `git_*`) picked up from `ctx.git()` at turn end; `/diff` in `ctx.ui.overlay` |
| `widgets/usage` | `context_gauge`, `token_sparkline` | One panel: context gauge with cache hit rate, input-token sparkline, session totals; status segment `cost`. One usage digest. Cost per request from the `model` of `after_response` (API 2.4), so a mid-session model switch prices right; the price table is a setting whose defaults carry no dated changes |
| `extensions/worklog` | `widgets/plan_board`, `extensions/loose_ends` | Tools `plan` (`read_only`; validates and stores the step list) and `note` keep their names; one panel with "Plan" and "Loose ends" sections; command `/worklog`, alias `/ends`; state per project in `data_dir`, written atomically, nothing created in `register` |
| `tools/web` | `tools/web_search`, `tools/web_fetch` | Both tools in one item; shared `timeout`, `max_chars`, `user_agent`; search settings keep their names; `web_search`'s description points at `web_fetch` instead of `bash curl` |
| `widgets/agent_monitor` (kept) | `widgets/tool_timeline` | Adds an "Activity" section with each turn's call marks and calls per tool; the `/agents` browser moves to `ctx.ui.screen` and the hidden `AgentBrowser` widget goes |
| `themes/catppuccin` (kept) | `themes/catppuccin_latte` | Registers `catppuccin` and `catppuccin_latte` |
| `themes/rose_pine` (kept) | `themes/rose_pine_dawn` | Registers `rose_pine` and `rose_pine_dawn` |
| `themes/solarized` (new) | `solarized_dark`, `solarized_light` | Registers both names |
| `themes/github` (new) | `github_dark`, `github_light` | Registers both names |
| `themes/classic` (new) | `themes/dark`, `themes/light` | Registers `dark` and `light` |

Theme family items follow `themes/accessible_themes.py`: a `THEMES` dict, one `register_theme` per entry, `overrides` keyed by theme name. Registered theme names do not change, so a saved `theme` setting keeps working.

Retired as tombstones (M0 convention): `widgets/files_touched`, `widgets/diff_panel` (→ `widgets/changes`); `widgets/context_gauge`, `widgets/token_sparkline` (→ `widgets/usage`); `widgets/plan_board`, `extensions/loose_ends` (→ `extensions/worklog`); `tools/web_search`, `tools/web_fetch` (→ `tools/web`); `widgets/tool_timeline` (→ `widgets/agent_monitor`); `widgets/live_activity` (reason: `the running tool and its elapsed time are in minimal's working indicator`); `extensions/help_overlay` (reason: `/help lists key bindings since minimal 0.11`; only after #106 is released); `themes/catppuccin_latte` (→ `themes/catppuccin`); `themes/rose_pine_dawn` (→ `themes/rose_pine`); `themes/solarized_dark`, `themes/solarized_light` (→ `themes/solarized`); `themes/github_dark`, `themes/github_light` (→ `themes/github`); `themes/dark`, `themes/light` (→ `themes/classic`).

#### M2 — Polish (mkt#51)

**Status:** done in mkt#54 together with M1, including the vendored blocks `runner`, `clean`, `git` and `tags` (the gate also checks `scripts/vendored/tags.py` against `TAGS`). Two limits: `theme_builder` and `mcp` (with a server configured) still call `data_dir()` in `register`, because saved themes and cached tools must be registered at load.

Every changed item gets a version bump and a test for the behaviour changed.

Across items:

- Nothing in `register` writes or spawns: `scope_fence`, `tripwire`, `theme_builder`, `mcp`, `skills` (and `worklog`) call `data_dir()` and read state on first use.
- State files are written atomically (temp file + `os.replace`): `crystallize`, `scope_fence`, `tripwire`, `worklog`.
- The subprocess runner (`_run`, `_drain`, `_env`, `_decode`, `CAPTURE`, `SECRET_ENV`) of `tools/ast_grep`, `tools/docker`, `tools/gh`, `tools/git`, `tools/run_tests` and `extensions/pr_review` becomes the vendored block `runner` (canonical `scripts/vendored/runner.py`); `gh` and `pr_review` keep `GH_TOKEN`/`GITHUB_TOKEN` in the child environment.
- The `clean()` copies (`ledger`, `mermaid`, `term_title`, `worklog`) become the vendored block `clean`; the `_git` helpers of `scope_fence`, `tripwire`, `tui_tools`, `git_panel` become the vendored block `git`.
- Compatibility shims for APIs every 2.5 minimal has are removed: `getattr(ctx, "project_trusted", …)` in `skills`, `getattr(ctx, "invalidate", …)` in `errors_panel` and the `changes` successor, `retry._get`.

Per item:

| Item | Change |
| --- | --- |
| `tools/ask_user` | Drop the documented but undeclared `progress` setting; new `timeout` setting (seconds, 0 = wait) passed to `ctx.ui` |
| `tools/ast_grep` | Report unparsable JSON lines instead of skipping them; `subject_key` on `ast_grep_rewrite` |
| `tools/docker` | `subject_key="container"` on `docker_container` |
| `tools/gh` | `subject_key` on the write tools; current branch from `ctx.git()` |
| `tools/fs` | `fs_move` never removes the destination before the move succeeds unless `overwrite`; `os.listdir` errors are reported |
| `tools/repo_map` | Honours `ctx.cancelled`; lists the files it could not parse |
| `tools/delegate` | The progress observer catches its own errors, so it can never block a nested call through the fail-closed `tool_call` path |
| `extensions/creator` | Templates, `GUIDE` and `FEATURE_API` teach API 2.5; its `TAGS` copy is the vendored block `tags` (checked against `check_items.TAGS`); `ext_check` loses `read_only` (it executes the item) |
| `extensions/modes` | No hard-coded marketplace tool names (`PLAN_BLOCKED`); the plan-gate thread is stopped in `on_dispose` |
| `extensions/pr_review` | `review_changes` gets `confirm=True` (it spends tokens, writes a report, can post to GitHub) |
| `extensions/tripwire`, `extensions/scope_fence` | Git fingerprint only after tools that can change files (not after `read_only` tools); `scope_fence`'s panel and status reuse the last measured diff instead of running `git diff` on every redraw |
| `extensions/lsp` | A failing post-edit diagnostic is shown once per server with `ctx.notify`; server stderr goes to a log in `data_dir` |
| `extensions/mcp` | `/mcp` and the README say a server's tools appear after the first discovery and a `/reload` (lazy tools are post-1.0 API) |
| `extensions/sandbox` | README row and `/sandbox` output say it covers the model's `bash` only; extension subprocesses stay outside it until `ctx.run_process` (post-1.0) |
| `extensions/claude_subscription` | Remove the 0.5 → 0.6 login migration (`LEGACY_AUTH_FILE`) |
| `extensions/retry` | README row: minimal retries transient errors by default since 0.11; the item adds fallback providers, extra statuses and the countdown |
| `extensions/term_title` | Unchanged; its docstring states that it writes through Textual's private `app._driver` until `ctx.ui.set_terminal_title` exists (post-1.0) |
| `widgets/model_picker` | Rebuilt on `ctx.ui.pick` (API 2.4); keeps favourites, hidden models and sort |
| `widgets/transcript_minimap` | Scrolls with `ctx.transcript.scroll_to` instead of DOM queries |
| `widgets/errors_panel` | Panel named `errors_panel` (the item id, so `ui.widgets` names match); `/errors clear` calls `ctx.invalidate()` |
| `widgets/git_panel` | The numstat thread is joined on dispose |
| `widgets/statusline_kit` | Drops the segments core already has (`model`, folder, branch, session, tokens); the title comes from `ctx.session_info().title` |
| `widgets/style_pack` | Drops `density` (core `ui.density` covers it) |

#### M3 — New items (mkt#52)

Each on API ≤ 2.5, with tests and a catalogue row.

| Item | What | API used |
| --- | --- | --- |
| `extensions/checkpoints` | At `turn_start` records the working tree as a commit through a temporary index (`GIT_INDEX_FILE`, `git add -A`, `write-tree`, `commit-tree`; untracked non-ignored files included, the user's index untouched), kept under `refs/minimal/checkpoints/<session>/<n>`. `/undo` restores the files of the last checkpoint and truncates the conversation to before that turn (`ctx.truncate`); `/rewind` picks a checkpoint with `ctx.ui.pick`. Files created after the checkpoint are listed and deleted only after a confirm. Outside a git repository both commands say so and do nothing | `turn_start`, `ctx.truncate`, `ctx.ui.pick` (2.4) |
| `extensions/sessions` | `/sessions`: a `ctx.ui.pick` list of this project's sessions (title, date, messages, fork parent) with a preview pane of the first and last messages; typing filters titles and text; Enter resumes it (`/resume <id>` through `ctx.run_command`); a key shows the fork tree; a key exports (`/export`) | `ctx.sessions_info`, `ctx.ui.pick` (2.4) |
| `extensions/providers` | Providers `ollama` (`http://localhost:11434/v1`, no key), `lm_studio` (`http://localhost:1234/v1`, no key) and `openrouter` (`https://openrouter.ai/api/v1`, `OPENROUTER_API_KEY`) over `openai_compatible`; base URL and default model per provider are settings; a local server that is not running fails with how to start it. Needs the `openai` extra | `openai_compatible` (2.1) |
| `extensions/profiles` | `/profile save <name>` stores the current `ui.*` settings and theme in `data_dir("global")`; `/profile <name>` applies them with `ctx.settings.update(…, scope="global")` and `ctx.set_theme`; `/profile list`, `/profile delete <name>`; built-ins `focus` (no sidebar) and `default` (every `ui.*` key unset) | `ctx.settings`, `ctx.set_theme` (2.4) |

#### Catalogue after M1 and M3

| Category | Now | At 1.0.0 |
| --- | --- | --- |
| `extensions/` | 21 | 24 |
| `tools/` | 11 | 10 |
| `widgets/` | 16 | 11 |
| `themes/` | 23 | 18 |
| Total | 71 | 63 |

### 1.0.0 — Stability gate (#108)

- [x] `API_VERSION` is still 2.5 and `tests/golden/api_surface.txt` is unchanged since 0.11.0
- [x] mkt#49, mkt#50, mkt#51, mkt#52 closed; tombstones deleted from marketplace HEAD (mkt#58)
- [x] #107: minimal CI checks out `minimal-marketplace` `main` and runs its `tests/` against the PR's minimal (replacing the `MARKETPLACE_CHECKOUT` run of `tests/test_bundled_*`); `minimal/tests/test_bundled_*.py` deleted once M0 ported them; core tests that only used a marketplace item as a fixture use an in-test extension instead
- [x] Every marketplace item passes `minimal ext check --install-deps .` with the 1.0.0 candidate
- [x] `pyproject.toml` (#116, merged): classifier `Development Status :: 5 - Production/Stable`; `textual>=8.2,<9`; `anthropic>=2.3.0,<3`; extras `google-genai>=2.34.0,<3`, `openai>=3.49.0,<4`
- [x] Test suite wall time ≤ 150 s on the maintainer's machine (measured 2026-12-20, median of 3 runs on a quiet machine: 149.98 s; was 199.5 s on 2026-11-23), with no test skipped or retried for timing. Target moved from 120 s to the measured number, as this gate allows
- [x] CI matrix (ubuntu+macOS × 3.11–3.13; from 2026-12-23 ubuntu+macOS × 3.13 only, to cut macOS runner waits) on a daily schedule (`cron: "0 6 * * *"`, #116)
- [x] That matrix green before the tag (waived by the maintainer on 2026-12-26 at 3 of 7 consecutive runs: the rest failed only on macOS runner capacity, "not acquired"; macOS was then dropped from the release job)
- [x] Coverage gate re-measured (#116): measured 90.72%, `fail_under` 89
- [x] Docs (#116): README drops the "Upgrading from 0.5" and "0.6 slims the core" sections (history stays in the CHANGELOG) and says the Pro/Max login is the marketplace item; `docs/extensions.md` load-error examples use current versions; `GUIA.md` and `PERFORMANCE.md` deleted; `AGENTS.md` regenerated against the final layout
- [x] `RELEASING.md`: version rule from 1.0.0 is semver (`### Breaking` → major and needs the maintainer's explicit approval, `### Added` → minor, else patch)
- [x] Released per `RELEASING.md` (v1.0.0 on PyPI and Homebrew, 2026-12-27)

Not in 1.0.0: non-interactive mode (§7).

## 5. Marketplace rules (unchanged)

No releases of its own: each item carries `__version__` and `__api__`. A new item needs a catalogue row in the README in the same PR; every PR passes `minimal ext check --install-deps .`, `scripts/check_items.py` and the tests against minimal `main`. Because marketplace CI runs against minimal `main`, an item that needs a newer minimal waits until that change is on `main`.

## 6. Post-1.0

### 1.1.0 — API 2.6 — Released 2026-12-27 (minimal #124, #128; mkt #64 and #65)

| Step | What | Done when |
| --- | --- | --- |
| B1 | `tools/process.py`: the `bash` runner shared (`run`, `command_env`, `ProcessResult`) | `bash` tests unchanged and green |
| B2 | `ctx.run_process(argv, *, timeout, input, cwd, env)` + `minimal.api.ProcessResult`: scrubbed environment, `set_command_wrapper` sandbox applied, cancellation | `tests/test_run_process.py`: exit code and streams, input, timeout, interrupt, wrapper, saved keys, bad `cwd` |
| B3 | `ctx.ui.set_terminal_title(text)` + `Frontend.terminal_write`: saves the user's title on first use, `App.shutdown` restores it | recording-frontend tests: push once, pop once, also for a title set by a disposer |
| B4 | Tools registered after `register` (lazy tools) guaranteed; an unloaded extension's `register_tool` raises | a thread-registered tool is offered on the next request; a stale facade raises `was unloaded` |
| B5 | `before_request` `messages` documented as a per-request view; `TurnInterrupted` stops the turn before the request | no `stream` call after the interrupt |
| B6 | `ui.notify` also fires when a dialog waits during a turn in the background (not API) | bell / OSC 9 sent for a permission dialog, nothing for `off`, focus or a slash-command dialog |
| B7 | `API_VERSION` 2.6, golden surface regenerated (only the three new names), freeze text removed | `tests/test_api_surface.py`; ruff, mypy, suite, coverage ≥ 89 |

### M4 — Marketplace on API 2.6 (mkt PRs #64 and #65, after minimal 1.1.0 is on `main`)

| Step | What | Done when |
| --- | --- | --- |
| C1 | `ast_grep`, `docker`, `gh`, `git`, `run_tests`, `pr_review` use `ctx.run_process`; `scripts/vendored/runner.py` deleted | their tests pass; `check_items` ok |
| C2 | `tripwire` runs its wire through `run_process`; `sandbox` covers every `run_process` call | tests pass |
| C3 | `term_title` uses `ctx.ui.set_terminal_title`; `mcp` registers a server's tools at discovery, without `/reload` | recording-frontend and discovery tests pass |
| C4 | `prompts`: `/p` templates with `$ARGUMENTS`, `$1`…`$9` | `tests/test_prompts.py` |
| C5 | `hooks`: shell commands on events, `tool_call` fail-closed, trust-gated project hooks | `tests/test_hooks.py` |
| C6 | `worktrees`: `worktree_task` sub-agent in its own git worktree and branch, `/worktrees` | `tests/test_worktrees.py` on a real repo |
| C7 | `cost_budget`: per-session spend limit, `/budget`; `usage` shares the vendored `prices` block | `tests/test_cost_budget.py`, `tests/test_usage.py` |

### 1.1.1 — Speed and durability — Released 2027-01-01 (#130, #131)

| Step | What | Done when |
| --- | --- | --- |
| P1 | Streamed text is coalesced and drawn at an adaptive pace; the model's stream never waits for the interface | `tests/test_tui.py`: order around tool calls, drawn while the model is silent |
| P2 | `grep`/`glob`: literal pre-filter, folders resolved once | `tests/test_smoke.py`: same results as a line-by-line search |
| P3 | `edit` diffs only what lies between the first and last change | `tests/test_smoke.py` |
| P4 | Anthropic SDK loaded in the background; cache point on the system prompt | `tests/test_providers.py` |
| P5 | The session is saved after every request | `tests/test_smoke.py`: on disk during the turn, resumed after a crash |

### M5 — Marketplace (merged: mkt#67; `claude_subscription` 1.5 gains from P4)

| Step | What | Done when |
| --- | --- | --- |
| D1 | `tools/background`: `bg_start`/`bg`, dev servers and watchers with readiness wait | `tests/test_background.py` on real processes |
| D2 | `agents`: named agents from Markdown files, read-only ones side by side (first part of #26) | `tests/test_agents.py` |
| D3 | `mcp`: remote servers over Streamable HTTP with `${ENV}` headers; no OAuth | `tests/test_mcp.py` against a local HTTP server |

### 1.2.0 — See and steer the agent — Released 2027-01-02 (#132, #133, #134)

| Step | What | Done when |
| --- | --- | --- |
| E0 | Claude 4.6 and later: adaptive thinking and effort instead of a token budget (the API refuses it from 4.7 on), and their reasoning sent back while the request's prefix is unchanged | `tests/test_live_turn.py` on the real SDK with a fake transport; run against the live API before the release, on five models |
| E1 | The model's reasoning shown live, collapsed when it ends | `LiveTranscriptTest` |
| E2 | A tool call shown while the model writes it | `LiveTranscriptTest` |
| E3 | Pictures: `@shot.png`, `Ctrl+V`, a dropped file | `PictureTest` |
| E4 | A message sent during a turn reaches the model with the next tool results | `LoopTest`, `LiveTranscriptTest` |
| E5 | Default output limit per model | `AnthropicModelsTest` |
| E6 | The guide to writing extensions is a file the model reads when it needs it | `tests/test_prompt.py` |
| F1 | `minimal -p`: one prompt without the interface, deny by default, `--output json`, exit statuses | `tests/test_headless.py` runs the real command |

**E7, mode changes without losing the cache: not built.** The mode's note is only half of it. A mode also hides tools, and the tool list comes before everything else in the cached prompt, so moving the note alone changes nothing. It needs both: offer every tool in every mode (a blocked one answers with an error) and put the note in the conversation. The cost is a model in `plan` that sees tools it may not use. On the newest Claude models a mode change also drops the earlier reasoning, which makes it worth more than before. Decision pending (§7).

### 2.0.0 — A new terminal interface (in progress, branch `v2` of both repositories)

Textual is replaced by a separate program written with React on [OpenTUI](https://opentui.com), so that extensions can draw real components. Decided 2027-01-02: a clean cut. `main` stays on 1.x and takes fixes only; 2.0 has one interface, and it is the new one.

Rules that do not change:

- **Python decides, the interface draws.** Turns, permissions, sessions, commands, completion and extension state stay in Python. The interface is a child process with no logic of its own.
- **Bare by default.** The first screen is the conversation, the prompt and the status line, in black and white. Panels and colour come from extensions and themes.
- **One Python file is still an extension.** `ui.tsx` is optional, for what the Python components cannot draw.
- **It extends itself.** The model can write either kind and see it after a reload, without a restart.

| Step | What | State |
| --- | --- | --- |
| H1 | Protocol: `ui/protocol.py`, one definition, TypeScript types generated from it | Done: a test fails when the generated file is stale |
| H2 | `ui/bridge.py`: the core served over the protocol; `ui/launch.py` starts the interface and shares the terminal with it | Done |
| H3 | `ui/`: transcript, composer, dialogs, status line, panels, themes, logo | Done |
| H4 | API 3.0: components described from Python (`minimal.api.ui`), the area `header`, `ctx.ui.view`; removed: `register_widget`, `register_css`, `ctx.ui.screen`, `logo_content`, `ui.css` | Done |
| H5 | `ui.tsx` in an extension folder: loaded, reloaded, and covered by the `/trust` digest and the install scan | Done: `tests/test_interfaces.py` |
| H6 | Textual removed; its 310 tests ported to the bridge or dropped | Done |
| H7 | Marketplace: `agent_monitor`, `logo` and `transcript_minimap` rewritten, `style_pack` retired, the other 65 items only declare API 3; `ui.tsx` type-checked in CI | Done |
| H8 | `mnml-agent-ui`: one wheel per platform with the compiled interface | Built and used in a terminal by CI on Linux; not published (RELEASING.md, "The interface") |
| H9 | Docs, `core/extending.md`, `creator` | In progress; the demos (`assets/demos`) still show 1.x |

Measured on an M-series Mac with a scripted model: 220 ms to the first paint (Textual: 275 ms) and 105 MB of memory (Textual: 52 MB).

Left before 2.0: use it daily for a while; the demos; the PyPI publisher of `mnml-agent-ui`; `--no-sources` in the Homebrew formula.

Ideas for after it: packs that replace the parts of the interface itself (the card of a tool, the prompt), with the cards and colours of the first prototype as one of them; the characters that changed inside a line of a diff; fences drawn while the text streams.

Risks: a release of the interface is 315 MB in four wheels and PyPI allows 10 GB per project (about 30 releases), hence its own package, published only when it changes. OpenTUI is at 0.9: its version is pinned. There is no wheel for Alpine (musl).

### After 2.0 — Automation and structure (proposed, was 1.3.0)

| Step | What | Size | Depends on |
| --- | --- | --- | --- |
| F2 | `ctx.spawn_process`: a long-lived process with pipes, wrapper and scrubbed environment; `lsp`, `mcp` and `background` move to it | M | API 2.7 |
| F3 | `core/app.py` (about 1550 lines) split: turns, permissions, modes, agents, git | M | nothing; no behaviour change |
| F4 | `ctx.run_agents` and per-agent transcripts, saved next to the session (#26) | L | API 2.7 |
| F5 | Benchmarks in the repo (streaming, `grep`, start, redraw) with limits checked daily | S | nothing |
| F6 | Task evaluations: a set of small repositories and prompts, scored, to compare prompts and models | L | `minimal -p` (1.2.0) |

### M6 — Marketplace (proposed)

| Step | What | Why | Size |
| --- | --- | --- | --- |
| G1 | `compact`: drop old tool results from the request before summarising | Frees context without a model call; done in batches so the cache is lost rarely | M |
| G2 | `mcp`: OAuth login | Many hosted servers accept nothing else | L |
| G3 | `mcp`: resources, prompts as `/` commands, `list_changed` | Only tools are supported | M |
| G4 | `mcp`: tools found on demand when servers offer many | Every tool's schema is in every request | M |
| G5 | `memory`: facts and preferences per project, written by the model, reviewed with `/memory` | `crystallize` covers only repeated commands and denials | M |
| G6 | `context_inspector`: what fills the context (prompt sections, tools, files, history), with the cost of each | `ledger` covers only tool results | S |
| G7 | `router`: a cheap model for reading and summaries, a strong one for edits; rules in settings | Cost | M |
| G8 | `verify`: after a turn that changed files, run the project's checks and hand failures back, with a limit of tries | `tripwire` reports; it does not close the loop | S |

### Brainstorm (not scheduled)

**Core and performance**

- `grep` through ripgrep when installed (0.9 s against 7.0 s in 45,603 files). Its regex syntax differs from Python's: only for patterns both read alike.
- A cached file list for `glob`, `grep` and `@file` completion in large folders that are not repositories.
- Transcript virtualisation: unmount blocks far above the view in very long sessions. Measure first.
- One-hour prompt cache as a setting, for sessions with long pauses.
- `openai` through the Responses API: reasoning kept between tool calls.
- Lazy SDK clients for `gemini` and `openai`, as `anthropic` has now.
- Cache report: why a request missed the cache (prompt, tools or history changed).
- Atomic writes in `write` and `edit`.
- Session clean-up: a command and an age limit; sessions are never deleted today.
- Windows: `core/session.py` imports `fcntl`, so minimal does not start there.
- Crash report: `minimal doctor` (versions, settings, extensions, last error).

**Terminal UI**

- `/find` in the transcript, folding long tool blocks, jump between turns.
- Review changes hunk by hunk before accepting an `edit`.
- Side-by-side diff; syntax themes; `glyph_sets`; `auto_theme` (follow the system); `theme_import`; `which_key`.
- Pictures in the transcript (Kitty and iTerm protocols), an embedded terminal widget.
- Two sessions in tabs of one window.
- `/ext update` for everything installed; ratings or download counts; screenshots and a generated catalogue.

**Extensions**

- `jobs`: agents that go on in the background while you keep talking, with a notice when they end.
- `race`: the same task in N worktrees with different models or prompts, then compare diffs and tests and keep one.
- `spec`: idea, then specification, plan and tasks as files that `worklog` and `agents` follow.
- `autocommit`: a commit per turn on a side branch, squashed with a written message on request.
- `ci_watch`: follows the pull request's checks, reads the failing log and proposes the fix.
- `issue`: `/issue 26` brings an issue, makes the worktree and opens the pull request at the end.
- `browser`: opens a page, clicks and takes a screenshot (Playwright), to check front-end work.
- `db`: read-only SQL on SQLite, Postgres and MySQL, with the schema as a map.
- `notebook`: reads and edits `.ipynb` cells, without outputs.
- `docs`: documentation of the exact versions in the lockfile.
- `deps`: outdated and vulnerable packages, and the update with its tests.
- `secrets_guard`: blocks a write or commit holding a key, and hides keys in tool results.
- `profiler`: runs py-spy, Instruments or `cProfile` and summarises the hot path.
- `coverage`: the changed lines no test runs.
- `xcode`: builds, tests and simulator through `xcodebuild` and `simctl`, with parsed errors.
- `session_search`: full text over every session; `share`: a session as an HTML page with keys removed.
- `stats`: cost and tokens per project, model and day.
- `voice`: dictates the message. `remote`: approve permissions from the phone (builds on `minimal -p`).
- `pair`: a second model that reads each plan or diff and objects before you see it.
- Providers `bedrock`, `vertex`, `azure`; a `mock` provider that replays a session, for item authors.
- Import agents, skills and commands written for other harnesses.
- Starter packs: one item that installs a set (`__depends__`) for Python, web, iOS or review work.

Not built: `notifications` (`ui.notify` covers turn ends and waiting dialogs).

### API backlog (2.7+, #102)

- `ctx.spawn_process` (F2) and `ctx.run_agents` with per-agent transcripts (F4)
- A documented history-view transform: `compact` and any pruning item both replace `messages` in `before_request`, and the last one wins
- A `confirm` that asks per call and still counts as writing in read-only modes: they block only `confirm=True`, not a callable
- Deprecation machinery: a name that is to go warns once and keeps working for one minor
- `ctx.count_tokens`, an `image` render kind, `glyph_set`, a `fence:*` wildcard renderer, an embedded terminal widget

## 7. Open decisions and risks

- **Modes and the prompt cache (E7).** Offer every tool in every mode and refuse the blocked ones at call time, or keep hiding them and pay for reading the history again at each mode change.
- **Context windows.** `providers/windows.py` says 200K for every Claude model; Claude 4.6 and later have 1M. Correcting it makes `compact` start five times later, so requests get larger and cost more. Decide together with a limit in tokens for `compact`.
- **Non-interactive mode** denies by default: what would ask is refused unless `permissions.allow` passes it, and `-y` is not accepted. Evaluations (F6) and remote approvals can build on it.
- **`.minimal/**` and `/trust`.** The core snapshots only `.minimal/extensions`; any feature that executes a file from the repository goes through `data_dir` or `/trust`.
- **Static audit** (`audit.py`) is name-based and evadable; `/trust` says so. Not a sandbox.
- **`sandbox` does not cover long-lived servers** started by `lsp` and `mcp`: they need pipes, which `ctx.run_process` does not give.
- **Textual majors** can break items (`ctx.ui.screen` hands out Textual screens; CSS selectors are documented), hence `textual<9` at 1.0.0.
- **`claude_subscription`** logs in with Claude Code's OAuth client id; a change on Anthropic's side breaks it.

## 8. Done, by area (condensed)

| Area | Delivered |
| --- | --- |
| Agent loop | `max_tokens` with truncated `tool_use` repaired (#13); partial turns kept on error/Esc (#14); `provider_error` retry/fallback hook (#52); parallel `read_only` tools (0.9.0) |
| Sessions | per-project `-c`/`/resume` (#15); tolerant JSONL (#19); `flock`, `/title`, `parent` (#59); `/fork /rewind /usage /copy /export` (0.9.0) |
| Tools | `edit`/`read` hardening (#59); `set_command_wrapper` for `bash` (#100) |
| Permissions | compound-command `deny` for `bash` (#16); "allow always / this session" dialog (0.9.0) |
| Security | marketplace provenance + lockfile (#17); audit report on global install (#18); extension state in `data_dir` (mkt#27) |
| Extension API | 1.0 → 2.5: facades, events, modes, agent identity, customisation, screens, settings, command wrapper |
| CI | macOS; `mypy` + coverage gate; marketplace contract job; test-race fixes (#85, #95–#98) |
| Marketplace | Modes, `delegate`, `agent_monitor` (mkt#42); `creator` and the quality gate (mkt#44); UI items and themes on the 0.9 API (mkt#45, mkt#46); API 2.4 adoption (mkt#47); `skills`, `mcp`, `lsp`, `sandbox`, `pr_review`, tools `git`/`fs`/`docker`/`gh`/`web_fetch`/`run_tests`/`repo_map`/`ast_grep`, `tui_tools` presets, test harness (mkt#48); `ask_user` (mkt#40); U-1 items (mkt#41) |
