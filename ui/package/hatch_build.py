"""Puts the compiled interface in the wheel, which is then for one platform. ``scripts/build_ui.py`` sets what to put."""

from __future__ import annotations

import os
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface


class InterfaceHook(BuildHookInterface):
    def initialize(self, version: str, build_data: dict) -> None:
        binary = os.environ.get("MINIMAL_UI_BINARY")
        if binary is None:
            return  # a checkout: minimal runs the sources
        build_data["pure_python"] = False
        build_data["tag"] = f"py3-none-{os.environ['MINIMAL_UI_PLATFORM']}"
        build_data["force_include"][binary] = "mnml_agent_ui/minimal-ui"
        for folder in os.environ["MINIMAL_UI_LICENSES"].split(os.pathsep):
            package = Path(folder)
            name = "-".join(package.parts[package.parts.index("node_modules") + 1 :])
            for file in package.iterdir():
                if file.name.startswith(("LICENSE", "AUTHORS", "PATENTS", "FFMPEG", "COPYING")):
                    build_data["force_include"][str(file)] = f"mnml_agent_ui/licenses/{name}/{file.name}"
