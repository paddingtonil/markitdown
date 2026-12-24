#!/usr/bin/env python3
"""
A line set in two sizes gets one common top, but a large blank at the end of a
paragraph is not a second size: it lifted half of the line and tore a word.

    PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/mixed_size_line_test.py
"""
import sys
from types import SimpleNamespace

from markitdown.converters._pdf_converter import _align_mixed_size_baselines

failures = 0


def check(name, cond, detail=""):
    global failures
    failures += not cond
    print(("PASS " if cond else "FAIL ") + name, "" if cond else detail)


def char(text, x, size, baseline=600):
    top = 800 - baseline - size
    return {"text": text, "x0": x, "size": size, "top": top, "doctop": top,
            "bottom": top + size, "upright": True, "matrix": (1, 0, 0, 1, x, baseline)}


def tops(chars):
    _align_mixed_size_baselines(SimpleNamespace(chars=chars))
    return {c["top"] for c in chars if c["text"].strip()}


# The line crosses x=200, where the baselines are divided into stretches.
line = [char("א", x, 12) for x in range(180, 430, 7)]
found = tops([char(" ", 171, 18)] + line)
check("a large blank does not split its line", len(found) == 1, found)

title = [char("T", 50, 18)] + [char("h", x, 12) for x in range(62, 150, 7)]
found = tops(title)
check("a title with a large first letter is one line", len(found) == 1, found)

print(f"\n{failures} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
