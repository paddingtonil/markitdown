#!/bin/bash
# Compiles ConversionNotes.swift with a small harness and runs it.
set -euo pipefail
cd "$(dirname "$0")/.."
out="$(mktemp -d "${TMPDIR:-/tmp}/conversion_notes.XXXXXX")"
trap 'rm -rf "$out"' EXIT
swiftc -swift-version 5 -module-cache-path "$out/cache" \
    app/Sources/MarkItDownMac/ConversionNotes.swift tests/conversion_notes/main.swift -o "$out/test"
"$out/test"
