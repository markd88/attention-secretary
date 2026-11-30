# Third-party notices

Attention bundles or depends on the following open-source software. Their license texts ship with them.

## Bundled in the repository

| Component | Version | License | Where |
|---|---|---|---|
| xterm.js | 5.3.0 | MIT | `src/attention/resources/web/xterm/` (license file alongside) |
| xterm-addon-fit | 0.8.0 | MIT | `src/attention/resources/web/xterm/` |
| shuorenhua (说人话) Claude Code plugin | — | MIT, © 2026 MrGeDiao | `src/attention/resources/plugins/shuorenhua/` (LICENSE alongside) |

## Included in the built app

The macOS app bundles a Python runtime and these packages (installed from PyPI at build time; `Contents/Resources/backend/build-info.json` records exact versions):

| Package | License |
|---|---|
| Python | PSF License |
| pydantic, pydantic-core | MIT |
| FastAPI | MIT |
| Starlette | BSD-3-Clause |
| Uvicorn | BSD-3-Clause |
| anyio, sniffio, idna, h11, click, typing-extensions, annotated-types | MIT / BSD / PSF (see each package) |
| PyInstaller bootloader | GPL-2.0 with an exception that allows bundling non-GPL apps |

## Not bundled

Attention runs [Claude Code](https://docs.claude.com/en/docs/claude-code) or [Codex](https://github.com/openai/codex), which each user installs and signs into themselves under Anthropic's or OpenAI's terms. Attention does not include or redistribute either.

## Artwork

The desktop pet sprite sheets in `native/pets/` were generated with an AI image model and processed with `scripts/prepare_pet_sheet.py` and `scripts/compose_pet_sheet.py`.
