#!/usr/bin/env bash
# Record the README demo GIFs: ./record.sh [hero before_after themes marketplace self_extend logo]
# Needs vhs (with ttyd and ffmpeg) and `uv sync --locked --all-extras` in minimal/.
# The model's replies come from scripted_claude.py, so every run replays exactly, offline.
set -euo pipefail
cd "$(dirname "$0")"
tapes=("$@")
[ ${#tapes[@]} -gt 0 ] || tapes=(hero before_after themes marketplace self_extend logo)
for t in "${tapes[@]}"; do
  ./setup.sh "$t"
  # The shell VHS starts inherits NO_COLOR/TERM from here; without this Textual draws in monochrome.
  env -u NO_COLOR TERM=xterm-256color COLORTERM=truecolor vhs "$t.tape"
done
