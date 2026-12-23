# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

A native macOS app (SwiftUI) that converts dropped files to Markdown with a bundled Python engine, offline by default. Its focus is Hebrew PDFs. `README.md` records why each rule in the engine exists and what was measured; read the matching section before changing a heuristic, and update it with the change.

## Branches

- The app's branches share no git history with `origin/main`, which mirrors upstream `microsoft/markitdown` (`packages/` at the root, no `app/` or `engine/`). If you see that layout, you are on the wrong branch. New worktrees may start there.
- Local history is private. GitHub gets history-free snapshots on the `macos-app` branch, made by `tools/publish_snapshot.sh`. Never `git push` an app branch, and publish only when asked.
- Snapshots contain every tracked file except that script, so keep personal paths and names out of tracked files, this one included. `tests/regression_fixtures/` holds personal documents and is gitignored: stage files by name, not with `git add -A`.

## Commands

Run from the repo root. Tests are plain scripts, not pytest, and use the bundled Python.

```bash
./tools/build_app.sh                  # full build into build/MarkItDown.app
./tools/install_app.sh                # build, then install into /Applications
swift build --package-path app        # compile the Swift code only
swift run --package-path app          # run from source with build/python-runtime

# one unit test
PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/reading_order_test.py

# real documents, using the source driver
build/python-runtime/bin/python3 -B tests/regression_test.py --dev
build/python-runtime/bin/python3 -B tests/regression_test.py --dev --only "Travel"   # checks whose name contains the text
build/python-runtime/bin/python3 -B tests/regression_test.py --dev --full            # adds the slow Docling checks
build/python-runtime/bin/python3 -B tests/benchmark.py                               # quality numbers per book against the baseline

# convert one file; prints JSON
build/python-runtime/bin/python3 -B engine/convert_driver.py file.pdf
```

After any change to `_pdf_converter.py` or `convert_driver.py`, run the regression suite and the benchmark, not just the document that prompted the change. Fixes for one book have repeatedly broken another.

## Which code is actually running

- `engine/*.py` runs from source in the dev layout. `engine/vendor/markitdown` does **not**: the driver imports the copy installed in `build/python-runtime`. After editing vendored code, set `PYTHONPATH=engine/vendor/markitdown/src` or install it into the runtime, or you will test the old version.
- Without `--dev`, `regression_test.py` tests `build/MarkItDown.app`, which is stale until the next build.
- `build_python_runtime.sh` hashes the vendored package. If the hash differs from the stamp in `build/python-runtime`, it **deletes the runtime** and rebuilds it, downloading over 1 GB.
- Always pass `-B` when running the app bundle's Python. A new `.pyc` file inside the bundle breaks its code signature. `PYTHONDONTWRITEBYTECODE` has no effect together with `-I`.
- `tools/build_app.sh` copies engine modules one by one: a new file in `engine/` needs its own `cp` line there, or the built app will lack it.
- Runtime packages are pinned in `tools/runtime-constraints.txt`.

## Architecture

`ConversionService.swift` runs `engine/convert_driver.py <file>` as a subprocess, one file at a time, and decodes a single JSON object from stdout: `markdown`, `warnings`, `needs_confirmation`, `completeness`, `image_count`. Nothing else may be printed to stdout. Progress goes to stderr as `@progress {...}` lines (`progress.py`). A non-zero exit means the conversion failed.

The driver's flow for a PDF:

1. **Route.** Sample the text layer. Under 15% Hebrew goes to Docling (ML layout), falling back to markitdown if it fails. Otherwise it goes to the vendored markitdown, always, because Docling reverses Hebrew word order.
2. **Validate** (`_validate`, `_structure_defects`), and try repairs if the result looks damaged.
3. **Check independently.** `completeness.py` looks for lost words, and sampled OCR looks for fonts that decode to the wrong letters (`font_learning.py`).
4. **Last resort.** Indra OCR reads the page images (`ocr_pages.py`, `ocr_tables.py`). Its result is used only if it validates clean or measures better, and is merged page by page with the text layer where possible.
5. **Finish.** Restore links and code blocks (`pdf_extras.py`), then run the final checks: completeness, `reading_order.py` and any helper files.

Docling and Indra run in child processes (the driver restarting itself with a worker flag), so a native crash cannot take the conversion down.

Most Hebrew logic (line direction, columns, tables, broken font maps) is in the vendored `converters/_pdf_converter.py`, which is heavily patched compared with upstream. Merge upstream updates into it by hand; never overwrite it.

## Product rules

- **Never silently wrong.** Fix problems automatically and choose engines without asking the user. If a problem can't be fixed, say so in `warnings`, or set `needs_confirmation` so the file lands in "Needs review". A new kind of failure needs three things: the fix, a detection signal and a regression check.
- Warnings must be worth reading. Measure a new threshold against the existing fixtures so that clean documents stay quiet.
- **Offline by default.** Conversion never touches the network on its own. `web_import.py` connects only for addresses the user supplies. The one permitted exception for conversion is cloud reading of failed pages (planned, not built yet), under all of these conditions:
  - It is off by default, and is offered only after every local reading of a page has failed.
  - The user approves each file separately, after seeing the page numbers and the estimated cost. There is no "always allow".
  - Only images of the failed pages are sent, never the file name or other pages.
  - The API key is entered by the user and kept in the Keychain, never in a file or a log.
  - The result passes the same checks as local readings and is marked as coming from the cloud.
  - Don't add any other cloud transcription or cloud OCR, and no cloud package to the runtime.
- The diagnostics log records kinds of problems, never file names, paths or document text.
- Trust a new test only after seeing it fail with the bug put back.
