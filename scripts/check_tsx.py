"""Check the types of the ``ui.tsx`` of extensions: ``python scripts/check_tsx.py FOLDER...`` with ``npm install`` done in
``ui/``. Each folder is searched, so a whole marketplace can be given. Exits with the status of the TypeScript compiler.
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
from pathlib import Path

UI = Path(__file__).resolve().parents[1] / "ui"


def main(folders: list[str]) -> int:
    """Run the command line; return the exit status."""
    found = (path for folder in folders for path in sorted(Path(folder).resolve().rglob("*.ts*")))
    files = [str(path) for path in found if path.suffix in (".ts", ".tsx") and "node_modules" not in path.parts]
    if not files:
        print("no TypeScript to check")
        return 0
    modules = UI / "node_modules"
    options = {
        "paths": {  # the extensions have no node_modules of their own: minimal gives them these
            "minimal/ui": [str(UI / "src" / "api.tsx")],
            "react": [str(modules / "@types" / "react")],
            "react/*": [str(modules / "@types" / "react" / "*")],
            "@opentui/*": [str(modules / "@opentui" / "*")],
        },
        "typeRoots": [str(modules / "@types")],
        "types": ["bun"],
    }
    with tempfile.TemporaryDirectory(dir=UI) as tmp:
        config = Path(tmp, "tsconfig.json")
        project = {"extends": str(UI / "tsconfig.json"), "compilerOptions": options, "files": files, "include": []}
        config.write_text(json.dumps(project))
        status = subprocess.run([str(modules / ".bin" / "tsc"), "-p", str(config)]).returncode
    print(f"{'ok' if status == 0 else 'failed'}: {len(files)} TypeScript files")
    return status


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
