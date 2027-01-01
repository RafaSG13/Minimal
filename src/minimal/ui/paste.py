"""Pictures the user pastes into the prompt: from the system clipboard, or as the path of a file dropped on the terminal."""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import urllib.parse

from minimal.tools.files import IMAGE_MAX_BYTES, image_type

_APPLE_PNG = re.compile(rb"\xc2\xabdata PNGf([0-9A-Fa-f]+)\xc2\xbb")
_TIMEOUT = 5


def clipboard_picture() -> bytes | None:
    """The picture on the system clipboard as PNG (``osascript`` on macOS, ``wl-paste`` or ``xclip`` on Linux);
    ``None`` if it holds none or no such tool is installed."""
    for argv in (
        ["osascript", "-e", "get the clipboard as \u00abclass PNGf\u00bb"],
        ["wl-paste", "--no-newline", "--type", "image/png"],
        ["xclip", "-selection", "clipboard", "-target", "image/png", "-out"],
    ):
        if shutil.which(argv[0]) is None:
            continue
        try:
            out = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL, timeout=_TIMEOUT).stdout
        except (OSError, subprocess.SubprocessError):
            continue
        if found := _APPLE_PNG.search(out):  # osascript prints the bytes as «data PNGf89504E…»
            out = bytes.fromhex(found.group(1).decode("ascii"))
        if image_type(out[:16]) is not None:
            return out
    return None


def dropped_picture(text: str) -> bytes | None:
    """The picture ``text`` is the absolute path of (as terminals paste a dropped file: quoted, escaped or a ``file://``
    URL); ``None`` if it is anything else, or larger than the model APIs take."""
    text = text.strip()
    if not text.startswith(("/", "~", "'", '"', "file://")) or "\n" in text:
        return None
    try:
        words = shlex.split(text)
    except ValueError:
        return None
    if len(words) != 1:
        return None
    path = urllib.parse.unquote(words[0].removeprefix("file://")) if words[0].startswith("file://") else words[0]
    path = os.path.expanduser(path)
    if not os.path.isabs(path) or not os.path.isfile(path):
        return None
    try:
        with open(path, "rb") as f:
            head = f.read(16)
            if image_type(head) is None:
                return None
            data = head + f.read(IMAGE_MAX_BYTES + 1 - len(head))
    except OSError:
        return None
    return data if len(data) <= IMAGE_MAX_BYTES else None
