#!/usr/bin/env python3
"""Tests for correcting a wrong ToUnicode map from the embedded font's table.
The values are measured from the David subsets of a real exam specification.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 tests/font_table_test.py"""
import sys

from markitdown.converters import _pdf_converter as pdf

failures = []


def check(name, to_unicode, font_table, expected):
    got = pdf._codes_the_font_corrects(to_unicode, font_table)
    ok = got == expected
    print(("PASS" if ok else "FAIL"), name, "" if ok else f"got {got}, expected {expected}")
    if not ok:
        failures.append(name)


check("wrong digits take the font's value",
      {19: "1", 20: "1", 21: "6", 22: "3", 24: "3", 25: "2"},
      {19: "0", 20: "1", 21: "2", 22: "3", 24: "5", 25: "6"},
      {19: "0", 21: "2", 24: "5", 25: "6"})

check("a vowel point declared as a space is restored",
      {3: " ", 141: " "}, {3: " ", 141: "ֶ"}, {141: "ֶ"})

# Right-to-left text draws "(" with the ")" glyph, so ToUnicode is right here.
check("mirrored brackets are left alone",
      {11: ")", 12: "("}, {11: "(", 12: ")"}, {})

check("another spelling of the same letter is left alone",
      {227: "וּ"}, {227: "וּ"}, {})

# A subset whose own table is junk must not turn letters into digits.
check("letters are never replaced by the font's digits",
      {154: "א", 155: "ב"}, {154: "4", 155: "7"}, {})

# Several characters can share one glyph, and the table read from the font may
# give back a private-use one.
check("a private-use value never replaces a letter",
      {170: "\u05e0"}, {170: "\uf8ff"}, {})

check("codes the font says nothing about are left alone",
      {19: "1"}, {}, {})

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
