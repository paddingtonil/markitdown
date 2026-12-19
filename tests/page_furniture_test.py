#!/usr/bin/env python3
"""A running header that changes with each chapter is not lost text.
Usage: build/python-runtime/bin/python3 tests/page_furniture_test.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine"))
import completeness  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


# Ten chapters of five pages: each header is on a tenth of the book. A repeated
# sentence sits in the middle of every page and is content.
def word(n):
    return chr(1488 + n // 22) + chr(1488 + n % 22)


pages = [
    f"chapter title {chr(97 + n // 5) * 3}\nfirst line {word(n)}\nrepeated instruction\nlast line {word(n)}\n{n + 1}"
    for n in range(50)
]
pages[0:5] = [p.replace("repeated instruction", "inside words") for p in pages[0:5]]
kept = completeness._without_furniture(pages)
check("chapter headers are removed", not any("chapter title" in p for p in kept), kept[7])
check("body lines stay", all("first line" in p and "last line" in p for p in kept), kept[7])
check("a line inside the page stays", all("inside words" in p for p in kept[:5]), kept[0])
sys.exit(1 if failures else 0)
