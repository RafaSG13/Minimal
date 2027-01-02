# Releasing minimal (`mnml-agent`)

Publishing is automatic: pushing a `vX.Y.Z` tag runs `.github/workflows/release.yml`, which builds, checks, and uploads to PyPI. Your job is to get `main` ready and push the tag.

The commands expect `minimal/` and `minimal-marketplace/` checked out side by side, and start from the folder that holds both.

## 0. Pick the number

Semver, from 1.0.0:

| Changelog contains          | Bump  | Example       |
| --------------------------- | ----- | ------------- |
| `### Breaking`              | major | 1.2.3 → 2.0.0 |
| `### Added`                 | minor | 1.2.3 → 1.3.0 |
| only `### Changed` / `### Fixed` | patch | 1.2.3 → 1.2.4 |

A major bump needs the maintainer's explicit approval and an API major bump (`docs/extensions.md`, "Changing the API").

`minimal.API_VERSION` (`src/minimal/__init__.py`) is separate from the package version. Bump it only when `minimal.api` changes: minor for additions, major for changes or removals (recorded in `minimal.api.REMOVED`). See `docs/extensions.md`.

## 1. Marketplace first (only if items change)

If the release moves, adds, or needs updated marketplace items:

```bash
cd minimal-marketplace
git switch -c <branch> origin/main
# edit items; keep __version__ and __api__ correct
uvx --refresh-package mnml-agent --from ../minimal minimal ext check --install-deps .   # must exit 0
# README.md line 3: "Requires minimal X.Y or later." if items need the new API
git commit -am "…" && git push -u origin <branch>
```

Merge that PR **before** the minimal PR. Minimal's CI and `release.yml` both test against marketplace `main`.

## The interface (only if `ui/` changed)

The terminal interface is a package of its own, `mnml-agent-ui` (`ui/package`), with a wheel per platform. `mnml-agent` depends on it, so publish it **first**.

- Its version is `MAJOR.MINOR`. `MAJOR` is `VERSION` of `src/minimal/ui/protocol.py`: bump both, and the requirement in `pyproject.toml`, when a message changes (a test compares the three). Anything else bumps `MINOR`.
- `python scripts/build_ui.py` builds the four wheels on any machine (`npm install` in `ui/` first); `scripts/smoke_ui.py` uses an installed minimal in a terminal.
- Publish from `main`: `git tag ui-vX.Y && git push origin ui-vX.Y`. `release-ui.yml` builds the wheels, uses each one on its own platform and uploads them. `gh workflow run release-ui.yml` does the same without uploading.
- Once, before the first release: on PyPI, add a pending trusted publisher for the project `mnml-agent-ui` (repository `RafaSG13/Minimal`, workflow `release-ui.yml`, environment `pypi`); in the Homebrew formula, add `--no-sources` to `uv pip install`, or it would take the interface from the source tree, where it is not compiled.

## 2. Prepare minimal

```bash
cd minimal
git switch -c release-X.Y.Z origin/main
```

- `src/minimal/__init__.py`: `__version__ = "X.Y.Z"` (the only source of the version, through hatch's dynamic version; `uv.lock` doesn't change).
- `CHANGELOG.md`: rename `## Unreleased` to `## X.Y.Z` (no date, matching earlier headings).
- README and docs: no stale paths or metadata names.

## 3. Verify locally

```bash
uv sync --locked
uv run ruff check
uv run python -m unittest discover -s tests
uv run python -c "import minimal; print(minimal.__version__)"   # X.Y.Z
uv build && ls dist/ && rm -rf dist/                              # mnml_agent-X.Y.Z*
uvx --refresh-package mnml-agent --from . minimal ext check --install-deps \
    ../minimal-marketplace                                        # what release.yml runs
```

`--refresh-package` makes `uvx` rebuild the local checkout. Without it, `uvx` can reuse a cached build of an older version.

The marketplace's own tests (`../minimal-marketplace/tests`) run in minimal's CI against the PR's minimal; locally: `cd ../minimal-marketplace && uv run --no-project --with-editable "../minimal[all]" python -m unittest discover -s tests`.

## 4. PR → main

```bash
git commit -am "Release X.Y.Z" && git push -u origin release-X.Y.Z
gh pr create --fill
```

CI (`ci.yml`) runs one job on the PR (ubuntu, Python 3.12: ruff, mypy, tests with coverage, and `minimal ext check` on marketplace `main`); Markdown-only changes skip it. Merge when it's green. The matrix (ubuntu and macos × Python 3.13) runs again as the first job of `release.yml` when you push the tag (step 5), before anything is built or published; run it earlier with `gh workflow run ci.yml` if you want to know first.

## 5. Tag and publish

```bash
git switch main && git pull
git tag vX.Y.Z
git push origin vX.Y.Z
gh run watch          # or: gh run list --workflow=release.yml
```

`release.yml` then:

1. `test`: the full CI matrix (`ci.yml`), nothing is built if it fails
2. `uv build`
3. fails unless the tag without its `v` equals `minimal.__version__`
4. runs `minimal ext check` on marketplace `main`
5. `publish` job (environment `pypi`, trusted publishing / OIDC) → PyPI
6. `homebrew` job (`homebrew.yml`): commits the new sdist URL and checksum to `Formula/minimal.rb` of `RafaSG13/homebrew-tap`, using the repository secret `HOMEBREW_TAP_TOKEN` (fine-grained, contents: write on the tap). Without the secret it only warns. Redo or check it any time with `gh workflow run homebrew.yml -f version=X.Y.Z`, or by hand: `python scripts/update_brew_formula.py X.Y.Z "$(brew --repository rafasg13/tap)/Formula/minimal.rb"`, then commit and push in the tap. A failure here leaves PyPI published and only the formula stale.

The `pypi` environment may require approval in GitHub before step 5 runs.

## 6. Check the release

```bash
uvx --from mnml-agent==X.Y.Z python -c "import minimal; print(minimal.__version__)"   # X.Y.Z from PyPI
gh release create vX.Y.Z --notes-file <(awk '/^## X.Y.Z/{f=1;next} /^## /{f=0} f' CHANGELOG.md)   # optional
brew update && brew upgrade rafasg13/tap/minimal && /opt/homebrew/opt/minimal/libexec/bin/python -c "import minimal; print(minimal.__version__)"   # X.Y.Z from Homebrew
```

Then add a new `## Unreleased` section to `CHANGELOG.md` on `main`.

## If it fails

| Failure                                    | Fix                                                                                                    |
| ------------------------------------------ | ------------------------------------------------------------------------------------------------------ |
| "Tag matches minimal.__version__" step     | `git push --delete origin vX.Y.Z && git tag -d vX.Y.Z`, fix `__version__` on main, tag again           |
| `test` job (the CI matrix) fails           | Nothing was published: fix on main, then delete and re-push the tag as above. A flaky runner (not acquired, timeout): `gh run rerun <id> --failed` |
| `minimal ext check` on the marketplace     | Fix the item in the marketplace (or minimal), merge, then delete and re-push the tag as above          |
| `publish` fails before upload              | Re-run the job from the Actions UI (`gh run rerun <id> --failed`)                                       |
| Published with a bug                       | PyPI never accepts the same version twice: bump to X.Y.Z+1 and release again (optionally yank on PyPI) |
