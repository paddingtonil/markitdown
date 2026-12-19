#!/usr/bin/env python3
"""Tests for finding a table ruled one cell at a time when a shaded band
touches one of its rules. Positions measured from an exam specification.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 tests/rule_grid_test.py"""
import sys
from types import SimpleNamespace

from markitdown.converters import _pdf_converter as pdf

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


def rects(breaks, top, bottom):
    return [{"x0": a, "x1": b, "top": top, "bottom": bottom} for a, b in zip(breaks, breaks[1:])]


COLUMNS = [53, 123, 435, 543]
# A shaded band is drawn in pieces of its own: padding, text, padding.
BAND = [53, 58, 117, 123, 128, 429, 435, 440, 537, 543]

page = SimpleNamespace(
    bbox=(0, 0, 595, 842), lines=[],
    rects=rects(COLUMNS, 121.0, 121.5) + rects(COLUMNS, 139.5, 140.0)
    + rects(BAND, 140.0, 154.0) + rects(COLUMNS, 154.0, 154.5)
    + rects(COLUMNS, 341.5, 342.0) + rects(COLUMNS, 406.0, 406.5),
)
grids = pdf._find_rule_segment_grids(page)
check("one table is found", len(grids) == 1, grids)
rows = [round(y) for y in grids[0][1]] if grids else []
check("every rule is a row edge, also those the band touches",
      len(rows) == 5 and abs(rows[1] - 140) <= 1 and abs(rows[2] - 154) <= 1, rows)

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
