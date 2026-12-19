#!/usr/bin/env python3
"""Tests for bulleted points inside a table cell. The cell text is as
pdfplumber returns it: lines in visual order, so a Hebrew bullet ends its
line and is a Symbol-font character with no Unicode meaning.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 tests/cell_bullets_test.py"""
import sys

from markitdown.converters import _pdf_converter as pdf

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


def table(*rows):
    pdf._pending_tables.clear()
    return pdf._resolve_deferred_tables(pdf._markdown_table_from_cells(list(rows)))


def visual(text):
    return text[::-1]


hebrew = table(
    [visual("משקל"), visual("נושאי משנה")],
    ["5", visual("שימוש ביחידות מידה") + " \n"
          + visual("מעבר בין יחידות") + " \n" + visual("אין שבר") + "\n"
          + visual("קריאת שעון") + " "],
)
check("each point starts its own line of the cell, wrapped lines staying with it",
      "• שימוש ביחידות מידה<br>• מעבר בין יחידות אין שבר<br>• קריאת שעון" in hebrew, hebrew)

english = table(["Topic", "Points"], ["Time", "Both of these:\n• read a clock\n• add hours"])
check("text before the first point stays on a line of its own",
      "Both of these:<br>• read a clock<br>• add hours" in english, english)

single = table(["Topic", "Points"], ["Time", "• read a clock\nand a watch"])
check("a cell with one point has nothing to separate", "<br>" not in single, single)

plain = table(["Topic", "Points"], ["Time", "read a clock\nand a watch"])
check("a cell without bullets is joined as before",
      "read a clock and a watch" in plain and "<br>" not in plain, plain)

middle = table(["Topic", "Points"], ["Names", "a • b\nc • d"])
check("a dot inside a line is not a bullet", "<br>" not in middle, middle)

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
