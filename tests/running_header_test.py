#!/usr/bin/env python3
"""Tests for running headers and footers in the per-page PDF reading.
Usage: build/python-runtime/bin/python3 tests/running_header_test.py"""
import sys

from markitdown.converters import _pdf_converter as pdf

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


# A footer that separates the book's name from the page number with "|", on
# alternating sides for odd and even pages.
NAME = "מדריך למורה - במבט חדש"
WORDS = ["אלף", "בית", "גימל", "דלת", "היי", "ויו"]
pages = [
    f"פסקה על {w} בספר.\n\nעוד טקסט על {w}{w}.\n\n"
    + (f"{NAME} | {n}" if n % 2 else f"{n} | {NAME}")
    for n, w in enumerate(WORDS, start=1)
]
cleaned = pdf._drop_running_headers(pages)
check("footer with a | separator is removed", all(NAME not in c for c in cleaned), cleaned)
check("body text is kept", all(f"עוד טקסט על {w}{w}." in c for w, c in zip(WORDS, cleaned)))

rows = [f"טקסט {w}\n\n| שם הפריט בטבלה | כמות לכל קבוצה |" for w in WORDS]
check("a table row repeated on every page is kept", pdf._drop_running_headers(rows) == rows)

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
