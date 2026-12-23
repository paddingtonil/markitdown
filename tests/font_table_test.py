#!/usr/bin/env python3
"""Tests for correcting a wrong ToUnicode map from the embedded font's table.
The values are measured from the David subsets of a real exam specification.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 tests/font_table_test.py"""
import struct
import sys
from io import BytesIO

from markitdown.converters import _pdf_converter as pdf
from pdfminer.pdffont import TrueTypeFont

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



def font_with(segments):
    """A TrueType file holding only a character table (format 4). A segment is
    (first character, glyphs in a list, amount added to each)."""
    segments = [*segments, (0xFFFF, None, 1)]
    count, slots, listed = len(segments), [], b""
    for i, (_, glyphs, _) in enumerate(segments):
        # An offset counts from its own place in the array of offsets.
        slots.append(2 * (count - i) + len(listed) if glyphs else 0)
        listed += struct.pack(f">{len(glyphs or [])}H", *(glyphs or []))
    ends = [first + len(glyphs) - 1 if glyphs else first for first, glyphs, _ in segments]
    body = struct.pack(">4H", 2 * count, 0, 0, 0) + struct.pack(f">{count}HH", *ends, 0)
    body += struct.pack(f">{count}H", *(first for first, _, _ in segments))
    body += struct.pack(f">{count}h", *(delta for _, _, delta in segments))
    body += struct.pack(f">{count}H", *slots) + listed
    table = struct.pack(">HHHHL", 0, 1, 3, 1, 12) + struct.pack(">HHH", 4, len(body) + 6, 0) + body
    header = b"\0\1\0\0" + struct.pack(">4H", 1, 0, 0, 0) + struct.pack(">4sLLL", b"cmap", 0, 28, len(table))
    return TrueTypeFont("test", BytesIO(header + table)).create_unicode_map().cid2unichr


# Measured: a worksheet's 550 became 772. Its digits are in the third run of the
# font's table, and each was read from two places before its own.
table = font_with([(0x20, [3, 4, 5], 0), (0x27, [6, 7], 0), (0x30, list(range(269, 279)), 0)])
digits = {269 + n: str(n) for n in range(10)}
check("digits in a later run of the font's table are read from their own place",
      digits, table, {})
check("and still correct a map that is wrong",
      {**digits, 274: "7"}, table, {274: "5"})

# Zero in the list means that the font lacks the character: nothing is added.
table = font_with([(0x30, [10, 0, 12], 5)])
if table != {15: "0", 17: "2", 0: "\uffff"}:
    print("FAIL a character the font lacks", table)
    failures.append("a character the font lacks")

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
