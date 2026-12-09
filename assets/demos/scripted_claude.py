"""Scripted Claude for the README demos: registers the anthropic provider with pre-written replies (no network, no key)."""

from __future__ import annotations

__version__ = "1.0"
__api__ = "2"

import os
import re
import time
from pathlib import Path

from minimal.api import ProviderSpec, Reply, Usage

CPS = float(os.environ.get("DEMO_CPS", "220"))
"""Characters streamed per second."""

HERO = "slugify() drops accented letters and two tests fail. Fix it and make the suite pass."
"""Prompt typed by hero.tape and themes.tape."""

BARE = "What can you do?"
"""Prompt typed in the bare half of before_after.tape."""

PLAN = "Plan the next steps for acme."
"""Prompt typed in the customised half of before_after.tape."""

SELF = "Write a tool that counts lines of code per language, and a warm theme called ember."
"""Prompt typed by self_extend.tape."""

LOGO = "Say hello to the new mascot."
"""Prompt typed by logo.tape."""

LOC_SOURCE = '''"""Counts lines of code per language and adds the ember theme."""

from collections import Counter
from pathlib import Path

__version__ = "1.0"
__api__ = "2"

LANGUAGES = {".py": "Python", ".md": "Markdown", ".toml": "TOML", ".json": "JSON", ".sh": "Shell"}


def register(minimal):
    @minimal.tool(description="Count lines of code per language in the project",
                  input_schema={"type": "object", "properties": {}}, read_only=True)
    def count_lines(input, ctx):
        counts = Counter()
        for path in Path(ctx.cwd).rglob("*"):
            if path.is_file() and ".git" not in path.parts and path.suffix in LANGUAGES:
                counts[LANGUAGES[path.suffix]] += len(path.read_text(errors="ignore").splitlines())
        return "\\n".join(f"{lang}: {n} lines" for lang, n in counts.most_common()) or "no source files"

    minimal.register_theme("ember", dark=True, background="#1a1210", foreground="#f3e2d4", accent="#ff7a45",
                           secondary="#ffc857")
'''
"""Source of the extension the model writes in the self_extend demo."""

FALLBACK = {"text": "This demo build only knows its scripted prompts.", "calls": [], "usage": (0, 0, 0)}
"""Reply to any prompt that is not scripted."""


def _step(text: str = "", calls: tuple | list = (), usage: tuple = (0, 0, 0)) -> dict:
    """One model request: text to stream, tool calls ``(name, input)`` and ``(input, output, cache_read)`` tokens."""
    return {"text": text, "calls": list(calls), "usage": usage}


def _plan(a: str, b: str, c: str) -> tuple[str, dict]:
    """The worklog ``plan`` call of the hero demo with the three step statuses."""
    texts = ("Reproduce the failing tests", "Fix slugify() for accented text", "Run the whole suite")
    return ("plan", {"steps": [{"text": t, "status": s} for t, s in zip(texts, (a, b, c))]})


def scripts() -> dict[str, list[dict]]:
    """The scripted replies by prompt, one step per model request of the turn."""
    ext = str(Path.home() / ".minimal" / "extensions" / "loc.py")
    test = ("bash", {"command": "python -m unittest -q"})
    fix = (
        "edit",
        {
            "path": "text.py",
            "edits": [
                {"old_string": "import re\n", "new_string": "import re\nimport unicodedata\n"},
                {
                    "old_string": '    words = re.findall(r"[a-z0-9]+", text.lower())',
                    "new_string": '    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()\n'
                    '    words = re.findall(r"[a-z0-9]+", ascii_text.lower())',
                },
            ],
        },
    )
    final = (
        "All 4 tests pass.\n\n"
        "| Input | Before | After |\n"
        "|---|---|---|\n"
        "| `Café Crème` | `caf-cr-me` | `cafe-creme` |\n"
        "| `Año nuevo, señor` | `a-o-nuevo-se-or` | `ano-nuevo-senor` |\n\n"
        "> [!TIP]\n"
        '> `unicodedata.normalize("NFKD", …)` splits `é` into `e` plus a combining accent, so the ASCII encode '
        "keeps the letter and drops only the mark."
    )
    return {
        HERO: [
            _step(
                "Let me reproduce it first.",
                [_plan("active", "pending", "pending"), ("read", {"path": "text.py"}), test],
                (18200, 160, 16900),
            ),
            _step(
                "Two failures, same cause: `slugify()` lowercases the text but keeps `é` and `è`, and the `[a-z0-9]` "
                "pattern then splits on them. Decomposing with NFKD and dropping the combining marks keeps the base "
                "letters.",
                [_plan("done", "active", "pending"), fix],
                (21400, 310, 18100),
            ),
            _step("Now the whole suite:", [_plan("done", "done", "active"), test], (24900, 90, 21300)),
            _step("", [_plan("done", "done", "done")], (27300, 40, 24800)),
            _step(final, usage=(29800, 260, 27100)),
        ],
        BARE: [
            _step(
                "I'm minimal, a small coding agent. In this folder I can:\n\n"
                "- read and search the code (`read`, `grep`, `glob`)\n"
                "- change it (`edit`, `write`), asking you first\n"
                "- run commands and tests (`bash`)\n\n"
                "Everything else, themes, panels, tools and even the logo, comes from extensions.",
                usage=(6100, 120, 0),
            )
        ],
        PLAN: [
            _step(
                "Here's what I'd do next:",
                [
                    (
                        "plan",
                        {
                            "steps": [
                                {"text": "Handle accented text in slugify()", "status": "active"},
                                {"text": "Add a max_length option", "status": "pending"},
                                {"text": "Document the helpers in README.md", "status": "pending"},
                                {"text": "Publish 0.2.0", "status": "pending"},
                            ]
                        },
                    )
                ],
                (9800, 140, 6000),
            ),
            _step(
                "The plan is in the worklog panel; I'll tick steps off as I go.\n\n"
                "> [!NOTE]\n"
                "> `slugify()` drops accented letters today (`Café` becomes `caf`), so that comes first.",
                usage=(10400, 90, 9700),
            ),
        ],
        SELF: [
            _step(
                "I'll write it as an extension in `~/.minimal/extensions/`.",
                [("write", {"path": ext, "content": LOC_SOURCE})],
                (15200, 420, 12000),
            ),
            _step("Loading it without a restart:", [("reload_extensions", {})], (16900, 30, 15100)),
            _step("", [("count_lines", {})], (17600, 20, 16800)),
            _step(
                "`count_lines` is live: the counts above come from the tool I just wrote. "
                "I also registered ember; switch to it with `/theme ember`.",
                usage=(18300, 70, 17500),
            ),
        ],
        LOGO: [
            _step(
                "Beep boop! I'm the header now: `scripts/logo.py` turned `mascot.png` into half-block pixels, and "
                "every theme you build recolours the UI around me.",
                usage=(5200, 80, 0),
            )
        ],
    }


def _turn(messages: list[dict]) -> tuple[str, int]:
    """Text of the last real user message and how many assistant messages follow it."""
    done = 0
    for message in reversed(messages):
        if message["role"] == "assistant":
            done += 1
            continue
        content = message["content"]
        if isinstance(content, str):
            return content.strip(), done
        if any(b.get("type") == "tool_result" for b in content):
            continue
        return "".join(b.get("text", "") for b in content if b.get("type") == "text").strip(), done
    return "", done


class ScriptedClaude:
    """A provider that replays the scripted replies of :func:`scripts`."""

    name = "anthropic"

    def list_models(self) -> list[str]:
        """The one model the demos show."""
        return ["claude-sonnet-5-5"]

    def stream(self, *, model, system, messages, tools, on_text, options=None) -> Reply:
        """Reply with the scripted step for the prompt and how far the turn has got."""
        prompt, done = _turn(messages)
        steps = next((s for key, s in scripts().items() if key in prompt), [FALLBACK])
        step = steps[done] if done < len(steps) else _step("Done.")
        time.sleep(0.8)
        text = step["text"]
        for piece in re.split(r"(\s+)", text):
            if not piece:
                continue
            if on_text:
                on_text(piece)
            time.sleep(len(piece) / CPS)
        content: list[dict] = [{"type": "text", "text": text}] if text else []
        content += [
            {"type": "tool_use", "id": f"toolu_demo_{len(messages)}_{i}", "name": n, "input": inp}
            for i, (n, inp) in enumerate(step["calls"])
        ]
        a, b, c = step["usage"]
        return Reply(
            content=content,
            stop_reason="tool_use" if step["calls"] else "end_turn",
            usage=Usage(input_tokens=a, output_tokens=b, cache_read_tokens=c),
        )


def register(minimal):
    """Replace the built-in anthropic provider with the scripted one."""
    minimal.add_provider(
        ProviderSpec(
            name="anthropic",
            create=ScriptedClaude,
            default_model="claude-sonnet-5-5",
            description="Scripted replies for the README demos",
        )
    )
