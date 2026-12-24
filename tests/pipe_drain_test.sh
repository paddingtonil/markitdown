#!/bin/bash
# Compiles PipeDrain.swift with a small harness and runs it.
set -euo pipefail
cd "$(dirname "$0")/.."
out="$(mktemp -d "${TMPDIR:-/tmp}/pipe_drain.XXXXXX")"
trap 'rm -rf "$out"' EXIT
swiftc -swift-version 5 -module-cache-path "$out/cache" \
    app/Sources/MarkItDownMac/PipeDrain.swift tests/pipe_drain/main.swift -o "$out/test"
"$out/test"
