#!/usr/bin/env python3
"""Tests for vowel points drawn well above their letter (shin dot, holam).
Usage: build/python-runtime/bin/python3 tests/raised_mark_test.py"""
import sys
from types import SimpleNamespace

from markitdown.converters import _pdf_converter as pdf

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


def char(text, x0, x1, top):
    return {"text": text, "x0": x0, "x1": x1, "top": top, "doctop": top,
            "bottom": top + 12.0, "size": 12.0}


def snapped(mark, *letters):
    pdf._snap_marks_to_letters(SimpleNamespace(chars=[mark, *letters]))
    return mark


# Measured positions: the dot's box starts 8.7 points above its letter's, so
# it overlaps the line above more than its own.
shin = char("ש", 105.13, 115.3, 539.54)
above = char("ה", 107.65, 115.34, 523.54)
dot = snapped(char("ׁ", 113.19, 113.19, 530.87), shin, above)
check("raised shin dot joins the line of the letter under it",
      (dot["top"], dot["doctop"], dot["bottom"]) == (539.54, 539.54, 551.54), dot)
check("and sits on that letter", dot["x1"] == shin["x1"], dot)

level = char("ֹ", 113.19, 113.19, 523.71)
snapped(level, shin, above)
check("a point level with its letter stays on its line", abs(level["top"] - 523.71) < 0.01, level)

lone = snapped(char("ׁ", 300.0, 300.0, 530.87), shin, above)
check("a raised point with no letter under it is left alone", lone["top"] == 530.87, lone)

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
