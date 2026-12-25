#!/usr/bin/env python3
"""
A local, content-free log of conversions that did not go cleanly, so that
patterns in what fails can be found and fixed later without anyone having to
hand over the failing files.

What is written (one JSON object per line, to a file on THIS machine only):
    ts, ext, size_class, outcome, route, kinds, hebrew_rate, counts
and nothing else: never the file's name, path or text, and never a warning's
own wording (several warnings quote a line of the document). `kinds` are fixed
labels from `_KINDS`; `size_class` is a power-of-two bucket of the file size.

  outcome  "ok"            converted, nothing flagged            (NOT logged)
           "warned"        converted, with warnings
           "needs_review"  converted, flagged as unreliable
           "failed"        no conversion produced
  route    the engines that touched it, e.g. ["docling", "repair", "indra"]

Turned off with MARKITDOWN_DIAGNOSTICS=0 (the app's Settings does this).
The file is MARKITDOWN_DIAGNOSTICS_FILE, else
~/Library/Application Support/MarkItDownMac/diagnostics.jsonl.

Summary for a person (or an assistant) to read:
    python diagnostics.py summary [--file F] [--days N]
"""

from __future__ import annotations

import argparse
import collections
import datetime
import json
import os
import re
import sys

_MAX_BYTES = 2 * 1024 * 1024  # keep the newest half when the log passes this

# (label, regex over a warning's text). Order is irrelevant; a warning may
# match several. Anything unmatched is "other" -- itself worth a look.
_KINDS = [
    ("missing_text", r"Text appears to be missing"),
    ("no_text", r"No readable content was extracted"),
    ("images_not_converted", r"visual content"),
    ("page_fallback", r"hit an internal error during extraction"),
    ("hebrew_orthography", r"orthography"),
    ("symbol_for_hebrew_letter", r"symbol such as"),
    ("reversed_brackets", r"brackets back to front"),
    ("split_niqqud", r"vowel points \(niqqud\) split"),
    ("scan_not_text", r"no text layer \(it is a scan\)"),
    ("layout_defect", r"layout of the text is not clean"),
    ("reading_order", r"reading order may be wrong|order of the text could not be checked"),
    ("torn_points", r"[Vv]owel points stand on the wrong letter"),
    ("unaligned_sums", r"exercise written in columns"),
    ("scanned_sums", r"[Ee]xercises written in columns on .* were read from a picture"),
    ("lost_fractions", r"Fractions written one number above the other"),
    ("unsure_exercises", r"Some exercises could not be read with certainty"),
    ("formula_letters", r"Letters in the formulas on"),
    ("picture_text", r"^Text inside pictures on "),
    ("unread_picture_text", r"^There is text inside pictures on "),
    ("possible_sums", r"may be an exercise in columns"),
    ("little_text", r"with little text of (its|their) own"),
    ("backwards_xml", r"Hebrew in this file was stored backwards"),
    ("helper_file", r"[Tt]he helper files? "),
    ("damaged_first_pass", r"first conversion of this file looked damaged"),
    ("slide_pictures", r"from (?:them with offline text|the pictures on slides?)|in the pictures on slides?"),
    ("read_by_ocr", r"read from its image with offline"),
]


def log_path() -> str:
    return os.environ.get("MARKITDOWN_DIAGNOSTICS_FILE") or os.path.expanduser(
        "~/Library/Application Support/MarkItDownMac/diagnostics.jsonl"
    )


def enabled() -> bool:
    return os.environ.get("MARKITDOWN_DIAGNOSTICS", "1") != "0"


def classify(warnings: list[str]) -> tuple[list[str], dict]:
    """Returns (kinds, counts) from warning texts, keeping none of the text."""
    kinds: list[str] = []
    for warning in warnings:
        matched = [label for label, pattern in _KINDS if re.search(pattern, warning)]
        for label in matched or ["other"]:
            if label not in kinds:
                kinds.append(label)
    counts: dict = {}
    for warning in warnings:
        m = re.search(r"(\d[\d,]*) image\(s\) across (\d[\d,]*) page", warning)
        if m:
            counts["images"] = int(m.group(1).replace(",", ""))
            counts["pages_with_images"] = int(m.group(2).replace(",", ""))
        m = re.search(r"(\d[\d,]*) lines? (?:contain|have)", warning)
        if m:
            counts["bad_lines"] = counts.get("bad_lines", 0) + int(m.group(1).replace(",", ""))
    return kinds, counts


def _size_class(path: str) -> str:
    try:
        size = os.path.getsize(path)
    except OSError:
        return "unknown"
    bucket = 1
    while bucket < size:
        bucket *= 2
    return f"<={bucket // 1024}KB" if bucket >= 1024 else "<=1KB"


def record(
    path: str,
    *,
    outcome: str,
    warnings: list[str] | None = None,
    route: list[str] | None = None,
) -> None:
    """Appends one entry. Never raises: diagnostics must not break a conversion."""
    try:
        if not enabled() or outcome == "ok":
            return
        kinds, counts = classify(warnings or [])
        rate = None
        for warning in warnings or []:
            m = re.search(r"shows (\d+(?:\.\d+)?) orthography", warning)
            if m:
                rate = float(m.group(1))
        entry = {
            "ts": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "ext": os.path.splitext(path)[1].lower() or "(none)",
            "size_class": _size_class(path),
            "outcome": outcome,
            "route": route or [],
            "kinds": kinds,
        }
        if rate is not None:
            entry["hebrew_rate"] = rate
        if counts:
            entry["counts"] = counts
        target = log_path()
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        _trim(target)
    except Exception:
        pass


def _trim(target: str) -> None:
    if os.path.getsize(target) <= _MAX_BYTES:
        return
    with open(target, encoding="utf-8") as handle:
        lines = handle.readlines()
    with open(target, "w", encoding="utf-8") as handle:
        handle.writelines(lines[len(lines) // 2:])


def load(path: str, days: int | None = None) -> list[dict]:
    entries = []
    cutoff = None
    if days:
        cutoff = (datetime.datetime.now(datetime.timezone.utc) - datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                try:
                    entry = json.loads(line)
                except ValueError:
                    continue
                if cutoff is None or entry.get("ts", "") >= cutoff:
                    entries.append(entry)
    except OSError:
        pass
    return entries


def summarize(entries: list[dict]) -> str:
    if not entries:
        return "No problem conversions recorded."
    out = [f"{len(entries)} problem conversion(s), {entries[0]['ts']} .. {entries[-1]['ts']}", ""]

    def table(title: str, counter: collections.Counter) -> None:
        out.append(title)
        for key, n in counter.most_common():
            out.append(f"  {n:4d}  {key}")
        out.append("")

    table("By outcome", collections.Counter(e["outcome"] for e in entries))
    table("By file type", collections.Counter(e["ext"] for e in entries))
    table("By problem", collections.Counter(k for e in entries for k in e.get("kinds", []) or ["(none: failed outright)"]))
    table("By engine route", collections.Counter("+".join(e.get("route") or ["(none)"]) for e in entries))
    table("Type x problem (most frequent pairs)", collections.Counter(f"{e['ext']}  {k}" for e in entries for k in e.get("kinds", [])))
    rates = sorted((e["hebrew_rate"] for e in entries if "hebrew_rate" in e), reverse=True)
    if rates:
        out.append(f"Hebrew orthography rate on flagged files: worst {rates[0]}, median {rates[len(rates) // 2]}")
    return "\n".join(out)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Summarize the local conversion-problem log.")
    parser.add_argument("command", choices=["summary", "path", "clear"])
    parser.add_argument("--file")
    parser.add_argument("--days", type=int)
    args = parser.parse_args(argv)
    target = args.file or log_path()
    if args.command == "path":
        print(target)
    elif args.command == "clear":
        try:
            os.remove(target)
        except FileNotFoundError:
            pass
        print("cleared")
    else:
        print(summarize(load(target, args.days)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
