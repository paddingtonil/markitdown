#!/usr/bin/env python3
"""Tests for engine/ocr_pages.py with a stand-in for the OCR engine.
Usage: build/python-runtime/bin/python3 tests/ocr_pages_test.py"""
import sys
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
import convert_driver as cd  # noqa: E402
import ocr_pages as op  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


def page(text, conf, rotation=0, count=30):
    lines = [NS(text=text, conf=conf, box=[0, i * 10, 100, i * 10 + 8]) for i in range(count)]
    return NS(lines=lines, markdown=f"{text}", rotation=rotation, blocks=[])


class Ocr:
    """Reads the page marked by pixel [0, 0] == 1 as upright; `chosen` is the
    rotation the engine picks by itself."""

    def __init__(self, by_turn, chosen):
        self.by_turn, self.chosen, self.calls = by_turn, chosen, 0

    def __call__(self, gray, turn=True):
        self.calls += 1
        corner = [gray[0, 0], gray[0, -1], gray[-1, -1], gray[-1, 0]].index(1)
        # rot90(gray, -k) moves the mark from corner 0 to corner k
        return self.by_turn[self.chosen if turn else corner]


gray = np.zeros((8, 6), np.uint8)
gray[0, 0] = 1
GOOD = "שורה של טקסט עברי קריא"
bad = page("CAGL NACCIN", 0.6)

ocr = Ocr([page(GOOD, 0.95), bad, page("gurua taa", 0.64, 180), bad], chosen=2)
text, doubtful = op.read_page(ocr, gray)
check("upright page turned by mistake is read upright", text == GOOD and not doubtful, text)

title = page("", 0.2)
title.lines[0] = NS(text="כותרת הספר הישרה", conf=0.97, box=[0, 0, 100, 8])
ocr = Ocr([title, bad, bad, page(GOOD, 0.9, 270)], chosen=0)
text, doubtful = op.read_page(ocr, gray)
check("sideways article is read, upright title kept above it",
      text == "כותרת הספר הישרה\n\n" + GOOD, text)

ocr = Ocr([page(GOOD, 0.95)] + [bad] * 3, chosen=0)
op.read_page(ocr, gray)
check("a clearly read page is read once", ocr.calls == 1, ocr.calls)

ocr = Ocr([bad] * 4, chosen=0)
check("a page no rotation can read is doubtful", op.read_page(ocr, gray)[1] is True)

# Sparse pages used to bypass both rotation retry and the doubtful flag even
# when every detected line had near-zero confidence.
sparse_bad = page("CAGL", 0.01, count=19)
ocr = Ocr([sparse_bad, page(GOOD, 0.95, count=8), sparse_bad, sparse_bad], chosen=0)
text, doubtful = op.read_page(ocr, gray)
check("a sparse low-confidence page tries other rotations", text == GOOD, text)
check("a sparse page no rotation can read is doubtful",
      op.is_doubtful(sparse_bad), op.mean_confidence(sparse_bad))

# Long bad text must not be hidden by many short high-confidence labels.
weighted = NS(lines=[NS(text="x", conf=0.99)] * 20 + [NS(text="bad " * 100, conf=0.1)])
check("confidence is weighted by recognized text", op.mean_confidence(weighted) < 0.2,
      op.mean_confidence(weighted))

# Ornaments.
lines = [NS(text="80", conf=0.6, box=None), NS(text="22", conf=0.99, box=None)]
out = op._drop_ornament_headings("## 80\n\nטקסט\n\n## 22\n\n## מבוא", lines)
check("ornament heading dropped, sure number and title kept", out == "טקסט\n\n## 22\n\n## מבוא", out)


# Columns: four equal columns of prose against a table of the same size.
def grid(lefts, widths, rows=12):
    return [[x, r * 20, x + w, r * 20 + 15] for r in range(rows) for x, w in zip(lefts, widths)]


prose = "שורה של כתבה בעיתון הממלאת את הטור"
boxes = grid([0, 310, 620, 930], [300] * 4)
columns = op.column_grid(boxes, [prose] * len(boxes))
check("equal full columns of prose are newspaper columns", columns is not None and len(columns) == 4, columns)
stray = op.column_grid([[-90, 0, 200, 15]] + boxes, [prose] * (len(boxes) + 1))
check("one line sticking out does not move the edge", stray == columns, stray)
check("short cells are a table", op.column_grid(boxes, ["משימה 12"] * len(boxes)) is None)
boxes = grid([0, 110, 420, 900], [100, 300, 470, 330])
check("columns of different widths are a table", op.column_grid(boxes, [prose] * len(boxes)) is None)

# Tables.
html = ("<table><tr><th>משימה</th><th>שם</th><th>ממדים</th><th>עמוד</th></tr>"
        '<tr><td colspan="2">משימה 18 נוער</td><td>פרשנות</td><td>70</td></tr></table>')
rows = cd._indra_tables_to_markdown(html).splitlines()
check("a spanning cell keeps the cells after it in their columns",
      rows[2] == "| משימה 18 נוער |  | פרשנות | 70 |", rows[2])
html = '<table><tr><td colspan="3">מבוא</td><td>5</td></tr><tr><td colspan="3">עלונים</td><td>13</td></tr></table>'
check("columns with no text are dropped",
      cd._indra_tables_to_markdown(html).splitlines()[0] == "| מבוא | 5 |")

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
