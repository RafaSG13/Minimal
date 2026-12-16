#!/usr/bin/env bash
# Rebuild the throwaway world (HOME, project, extensions) one demo tape records in.
# usage: setup.sh hero|before_after|themes|marketplace|self_extend|logo
set -euo pipefail

if [ $# -ne 1 ]; then
  echo "usage: setup.sh hero|before_after|themes|marketplace|self_extend|logo" >&2
  exit 2
fi

DEMOS="$(cd "$(dirname "$0")" && pwd)"
REPO="$(cd "$DEMOS/../.." && pwd)"
MARKETPLACE="$(cd "${MARKETPLACE:-$REPO/../minimal-marketplace}" && pwd)"
# Not /tmp: it is a symlink to /private/tmp on macOS, so the status line would show /private/... instead of ~/acme.
ROOT="$HOME/.cache/minimal-demo"
H="$ROOT/home"
UV_CACHE="$(uv cache dir)"
UV_PYTHON="$(uv python dir)"

rm -rf "$ROOT"
mkdir -p "$H/.minimal/extensions"

cat >"$ROOT/env.sh" <<EOF
export HOME="$H"
export PATH="$REPO/.venv/bin:\$PATH"
export TERM=xterm-256color COLORTERM=truecolor
export UV_CACHE_DIR="$UV_CACHE" UV_PYTHON_INSTALL_DIR="$UV_PYTHON"
unset NO_COLOR FORCE_COLOR MINIMAL_MARKETPLACE MINIMAL_PROVIDER MINIMAL_MODEL ANTHROPIC_API_KEY
alias minimal='minimal -e "$DEMOS/scripted_claude.py"'
cd "$H/acme"
EOF
cat >>"$ROOT/env.sh" <<'EOF'
PS1='\[\e[38;2;138;138;138m\]\W\[\e[0m\] \[\e[38;2;255;255;255m\]❯\[\e[0m\] '
EOF

# /ext shows the real default marketplace but clones the local checkout.
git config --file "$H/.gitconfig" user.name "Ada Demo"
git config --file "$H/.gitconfig" user.email ada@example.com
git config --file "$H/.gitconfig" init.defaultBranch main
git config --file "$H/.gitconfig" "url.$MARKETPLACE.insteadOf" https://github.com/RafaSG13/minimal-marketplace.git

mkdir -p "$H/acme/tests"
cat >"$H/acme/README.md" <<'EOF'
# acme

Small text helpers.
EOF
cat >"$H/acme/text.py" <<'EOF'
"""Text helpers for URLs."""

import re


def slugify(text: str) -> str:
    """Lowercase ``text`` and join its words with hyphens: ``"Hello, World!"`` -> ``"hello-world"``."""
    words = re.findall(r"[a-z0-9]+", text.lower())
    return "-".join(words)
EOF
: >"$H/acme/tests/__init__.py"
echo "__pycache__/" >"$H/acme/.gitignore"
cat >"$H/acme/tests/test_text.py" <<'EOF'
import unittest

from text import slugify


class SlugifyTest(unittest.TestCase):
    def test_words_are_joined_with_hyphens(self):
        self.assertEqual(slugify("Hello, World!"), "hello-world")

    def test_numbers_are_kept(self):
        self.assertEqual(slugify("Top 10 tips"), "top-10-tips")

    def test_accents_are_dropped(self):
        self.assertEqual(slugify("Café Crème"), "cafe-creme")

    def test_spanish_letters_are_dropped_to_ascii(self):
        self.assertEqual(slugify("Año nuevo, señor"), "ano-nuevo-senor")


if __name__ == "__main__":
    unittest.main()
EOF
HOME="$H" git -C "$H/acme" init -q
HOME="$H" git -C "$H/acme" add -A
HOME="$H" git -C "$H/acme" commit -qm "Initial commit"

BASE='{"provider": "anthropic", "model": "claude-sonnet-5-5"}'

copy_items() { # DEST kind names...
  local dest="$1" kind="$2"
  shift 2
  mkdir -p "$dest"
  for n in "$@"; do cp "$MARKETPLACE/$kind/$n.py" "$dest/"; done
}

install_look() { # DEST LOGO
  local dest="$1"
  copy_items "$dest/extensions/themes" themes tokyo_night catppuccin cyberpunk rose_pine gruvbox nord dracula kanagawa
  copy_items "$dest/extensions/widgets" widgets usage changes style_pack statusline_kit callouts
  copy_items "$dest/extensions" extensions worklog
  cp "$DEMOS/logos/$2.py" "$dest/extensions/widgets/"
  cat >"$dest/settings.json" <<'EOF'
{"provider": "anthropic", "model": "claude-sonnet-5-5", "theme": "tokyo_night",
 "ui": {"prompt_glyph": "λ", "placeholder": "Ask minimal anything · / for commands", "sidebar_width": 40},
 "permissions": {"allow": ["bash(python -m unittest*)"]}}
EOF
}

case "$1" in
  hero)
    install_look "$H/.minimal" logo_lambda
    ;;
  themes)
    install_look "$H/.minimal" logo_prompt
    ;;
  self_extend)
    install_look "$H/.minimal" logo_ember
    ;;
  before_after)
    echo "$BASE" >"$H/.minimal/settings.json"
    install_look "$H/minimal-look" logo_acme
    ;;
  marketplace)
    echo "$BASE" >"$H/.minimal/settings.json"
    ;;
  logo)
    echo '{"provider": "anthropic", "model": "claude-sonnet-5-5", "theme": "tokyo_night"}' >"$H/.minimal/settings.json"
    copy_items "$H/.minimal/extensions/themes" themes tokyo_night
    copy_items "$H/.minimal/extensions/widgets" widgets style_pack
    copy_items "$H/.minimal/extensions" extensions theme_builder
    mkdir "$H/art"
    cp "$DEMOS/mascot.png" "$REPO/scripts/logo.py" "$H/art/"
    # Warm uv's cache (real HOME) so the tape does not wait for a download.
    uv run "$H/art/logo.py" --help >/dev/null
    ;;
  *)
    echo "usage: setup.sh hero|before_after|themes|marketplace|self_extend|logo" >&2
    exit 2
    ;;
esac
