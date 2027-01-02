"""Build the wheels of ``mnml-agent-ui``: the interface in ``ui/``, compiled for each platform.

Usage: ``python scripts/build_ui.py [PLATFORM...]`` with ``npm install`` done in ``ui/``; without arguments, every
platform of :data:`PLATFORMS`. Any of them can be built on any machine. The wheels go to ``dist-ui/``.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
UI = ROOT / "ui"
OUT = ROOT / "dist-ui"

PLATFORMS = {
    "darwin-arm64": "macosx_13_0_arm64",
    "darwin-x64": "macosx_13_0_x86_64",
    "linux-x64": "manylinux_2_28_x86_64",
    "linux-arm64": "manylinux_2_28_aarch64",
}
"""The platforms, as Bun and OpenTUI name them, and the tags of their wheels."""

LIBC = '--define=process.env.OPENTUI_LIBC="glibc"'
"""The C library of the Linux builds: it leaves out the import of OpenTUI's musl library."""


def native_library(platform: str) -> Path:
    """OpenTUI's native library for ``platform``, installed next to the others if npm left it out."""
    package = f"@opentui/core-{platform}"
    folder = UI / "node_modules" / package
    if not folder.exists():
        version = json.loads((UI / "package.json").read_text())["dependencies"]["@opentui/core"]
        with tempfile.TemporaryDirectory() as tmp:
            packed = subprocess.run(
                ["npm", "pack", "--silent", f"{package}@{version}"], cwd=tmp, check=True, capture_output=True, text=True
            ).stdout.strip()
            folder.mkdir()
            subprocess.run(["tar", "-xzf", Path(tmp, packed), "--strip-components=1", "-C", folder], check=True)
    return folder


def build(platform: str) -> None:
    """Compile the interface for ``platform`` and put it in a wheel."""
    library = native_library(platform)
    modules = UI / "node_modules"
    with tempfile.TemporaryDirectory() as tmp:
        binary = Path(tmp, "minimal-ui")
        target = f"--target=bun-{platform}"
        bun = [str(modules / ".bin" / "bun"), "build", "--compile", "--minify", target, LIBC, "src/main.tsx"]
        subprocess.run([*bun, f"--outfile={binary}"], cwd=UI, check=True)
        licenses = [library, modules / "@opentui" / "core", modules / "@opentui" / "react", modules / "react"]
        env = {
            **os.environ,
            "MINIMAL_UI_BINARY": str(binary),
            "MINIMAL_UI_PLATFORM": PLATFORMS[platform],
            "MINIMAL_UI_LICENSES": os.pathsep.join(map(str, licenses)),
        }
        subprocess.run(["uv", "build", "--wheel", "--out-dir", str(OUT), str(UI / "package")], env=env, check=True)


def main(platforms: list[str]) -> int:
    """Run the command line; return the exit status."""
    if unknown := set(platforms) - set(PLATFORMS):
        print(f"unknown platform {', '.join(sorted(unknown))}; use {', '.join(PLATFORMS)}", file=sys.stderr)
        return 2
    for platform in platforms or PLATFORMS:
        build(platform)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
