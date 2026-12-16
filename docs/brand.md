# Brand

## Name

Always lowercase `minimal`, also at the start of a sentence. The PyPI package is `mnml-agent`, the command is `minimal`, the repository is `RafaSG13/Minimal`. The tagline is `bare by default. yours by config.`

## Logo

The wordmark is `─●─  m i n i m a l ▌  ─●─`: two nodes, the name in spaced letters, a block cursor. Its source of truth is `HEADER_NODE` and `CURSOR` in `src/minimal/glyphs.py` and `_wordmark()` in `src/minimal/ui/tui/widgets.py`; the terminal UI draws it, and the SVGs in `assets/brand/` redraw it with geometry so it does not depend on a font.

The monogram `─●▌` is for squares and for anything under about 200 px (avatars, favicons).

- Keep clear space of at least one cursor width on every side.
- Never recolour it, never put it on a gradient or a photo, never add a version number.

## Colour

The brand is monochrome. These are the colours of the built-in `minimal` theme:

| Token | Hex | Role |
| --- | --- | --- |
| canvas | `#111111` | banner, social card and monogram background; GIF margin |
| ink | `#ffffff` | wordmark letters, cursor `▌` |
| text | `#d4d4d4` | body text on dark |
| muted | `#8a8a8a` | nodes `─●─`, tagline |
| dim | `#5c5c5c` | secondary lines, URLs, the `$` prompt |
| border | `#2a2a2a` | 2 px card border, pill border |
| raised | `#1a1a1a` | install-command pill fill |

Colour belongs to themes, not to the brand. The demo GIFs show colourful themes inside the terminal; every brand surface (banner, social card, monogram, badges) stays in the table above. No gradients, no accent colour.

## Type

Monospace only. In SVG text: `ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace`.

## Voice

- The tagline is lowercase.
- Terse and concrete: say what a thing does.
- No hype words ("seamless", "powerful", "next-gen", "unleash").
- No invented numbers.

## Assets

| File | Size | Used for |
| --- | --- | --- |
| `assets/brand/banner.svg` | 1280×400 | top of the README; the cursor blinks |
| `assets/brand/banner-marketplace.svg` | 1280×400 | top of the marketplace README |
| `assets/brand/social-preview.svg` / `.png` | 1280×640 | GitHub social preview of `Minimal` (Settings → General) |
| `assets/brand/social-preview-marketplace.svg` / `.png` | 1280×640 | GitHub social preview of `minimal-marketplace` |
| `assets/brand/monogram.svg` / `.png` | 512×512 | footer mark, avatars |

The PNGs are rasterised from the SVGs with headless Chrome (`--screenshot --window-size=<w>,<h>`) and must stay under 1 MB, GitHub's limit for social previews.

### Demo GIFs

The GIFs in `assets/demos/` are recorded with [VHS](https://github.com/charmbracelet/vhs):

- Tokyo Night inside the terminal, a `#111111` margin around the window, a monochrome shell prompt.
- Each GIF shows a different custom logo from `assets/demos/logos/` (`λ`, `>_`, a flame, `acme`), never the marketplace's gradient pixel-art `M`. `marketplace.gif` shows the bare wordmark and `logo.gif` converts `mascot.png`.
- Re-record with `assets/demos/record.sh [name…]`; it needs `vhs`, `ttyd` and `ffmpeg`.
