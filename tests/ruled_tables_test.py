#!/usr/bin/env python3
"""
Tables drawn with rules must be written row by row as drawn, not line by line
as their text is set (science assessment booklet: 768 nearly empty rows).

    build/python-runtime/bin/python3 tests/ruled_tables_test.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace as NS

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
sys.path.insert(0, str(ROOT / "engine" / "vendor" / "markitdown" / "src"))
import convert_driver as cd  # noqa: E402
from markitdown.converters import _pdf_converter as pc  # noqa: E402

failures = 0


def check(name, cond, detail=""):
    global failures
    print(("ok   " if cond else "FAIL ") + name + ("" if cond else f"  {detail}"))
    failures += not cond


# --- OCR: lines of text are put into the cells drawn on the page ---
import numpy as np  # noqa: E402
import ocr_tables as ot  # noqa: E402

page = np.full((400, 600), 255, np.uint8)
for y in (50, 90, 250, 350):
    page[y : y + 2, 50:552] = 0
for x in (50, 450, 550):
    page[50:352, x : x + 2] = 0
items = [  # (box, text) as they stand on the page; right-to-left, so mirrored for Indra
    ([470, 60, 530, 80], "פריט"), ([200, 60, 300, 80], "תשובה"),
    ([490, 100, 510, 120], "9"), ([70, 100, 440, 120], "התשובה כוללת התייחסות לפעולה"),
    ([340, 130, 440, 150], "שיש לבצע"), ([300, 160, 440, 180], "0 = כל תשובה"),
    ([490, 260, 510, 280], "10"), ([340, 260, 440, 280], "נחושת"),
]
mirrored = [[600 - b[2], b[1], 600 - b[0], b[3]] for b, _ in items]
tables = [("<table>X</table>", mirrored, [t for _, t in items])]
lines = NS(lines=[NS(box=b, text=t) for b, t in items])
out = cd._indra_tables_to_markdown(ot.rebuild(page, lines, tables, "לפני\n\n<table>X</table>\n\nאחרי"))
rows = [r for r in out.splitlines() if r.startswith("|")]
check("one row for each drawn row", len(rows) == 4, out)
check("first column on the right", rows[0] == "| פריט | תשובה |", out)
check("wrapped line joined, new line kept",
      rows[2] == "| 9 | התשובה כוללת התייחסות לפעולה שיש לבצע<br>0 = כל תשובה |", out)
check("text around the table stays", out.startswith("לפני") and out.endswith("אחרי"), out)
blank = np.full((400, 600), 255, np.uint8)
check("a table without rules is left to Indra",
      ot.rebuild(blank, lines, tables, "<table>X</table>") == "<table>X</table>")
box = blank.copy()
box[50:352, 50:52] = box[50:352, 550:552] = box[50:52, 50:552] = box[350:352, 50:552] = 0
check("a frame around text is not a table",
      ot.rebuild(box, lines, tables, "<table>X</table>") == "<table>X</table>")

across = [([300, 160, 530, 180], "משימה 18 נוער הולך") if t == "0 = כל תשובה" else (b, t) for b, t in items]
out = ot.rebuild(page, NS(lines=[NS(box=b, text=t) for b, t in across]),
                 [("<table>X</table>", [[600 - b[2], b[1], 600 - b[0], b[3]] for b, _ in across],
                   [t for _, t in across])], "<table>X</table>")
check("a line read across a rule stands where it begins", "<td>9<br>משימה 18" in out or "<td>9 משימה 18" in out, out)
apart = items + [([60, 260, 120, 280], "ברזל")]
out = ot.rebuild(page, NS(lines=[NS(box=b, text=t) for b, t in apart]),
                 [("<table>X</table>", [[600 - b[2], b[1], 600 - b[0], b[3]] for b, _ in apart],
                   [t for _, t in apart])], "<table>X</table>")
check("columns without a visible rule are left to Indra", out == "<table>X</table>", out)

# A table drawn inside a cell follows the outer one.
nested = np.full((600, 800), 255, np.uint8)
for y in (20, 60, 460, 560):
    nested[y : y + 2, 20:762] = 0
for x in (20, 660, 760):
    nested[20:562, x : x + 2] = 0
for y in (120, 160, 200, 240):
    nested[y : y + 2, 200:602] = 0
for x in (200, 330, 460, 600):
    nested[120:242, x : x + 2] = 0
inside = [
    ([690, 30, 740, 50], "פריט"), ([400, 30, 500, 50], "תשובה"), ([700, 70, 720, 90], "22"),
    ([520, 70, 650, 90], "התשובות הנכונות:"), ([500, 130, 590, 150], "שם הצמח"),
    ([370, 130, 430, 150], "שורש"), ([240, 130, 300, 150], "עלים"), ([520, 170, 590, 190], "צנונית"),
    ([385, 170, 405, 190], "区"), ([530, 210, 590, 230], "כרוב"), ([255, 210, 275, 230], "X"),
    ([420, 270, 650, 290], "3 = חמש תשובות נכונות"), ([700, 470, 720, 490], "23"),
    ([560, 470, 650, 490], "זימים"),
]
out = cd._indra_tables_to_markdown(
    ot.rebuild(nested, NS(lines=[NS(box=b, text=t) for b, t in inside]),
               [("<table>X</table>", [[800 - b[2], b[1], 800 - b[0], b[3]] for b, _ in inside],
                 [t for _, t in inside])], "<table>X</table>"))
check("the outer cell names its inner table",
      "| 22 | התשובות הנכונות:<br>[טבלה פנימית 1]<br>3 = חמש תשובות נכונות |" in out, out)
check("the inner table follows with its own columns",
      "| 23 | זימים |\n\n[טבלה פנימית 1]\n\n| שם הצמח | שורש | עלים |" in out, out)
crowded = np.full((400, 500), 255, np.uint8)
for a, b, c, d in ((20, 20, 480, 380), (40, 40, 460, 360)):
    crowded[b:d, a : a + 2] = crowded[b:d, c - 2 : c] = crowded[b : b + 2, a:c] = crowded[d - 2 : d, a:c] = 0
check("a cell filled by an inner table is still a cell", len(ot.find_cells(crowded, 20)) == 2)
check("ticks stand in their columns", "| צנונית | X |  |\n| כרוב |  | X |" in out, out)

# The same glyph is a real Chinese character. It is only evidence of Indra's
# checked-box misreading when the surrounding table is right-to-left.
ltr_cell = [ot.Cell(0, 0, 100, 20, 1)]
out = ot._table(ltr_cell, {0: [([10, 2, 30, 18], "区")]}, False, 10)
check("a genuine CJK character is not changed into a tick", "<td>区</td>" in out, out)


# --- text layer: the background behind a line is not a rule ---
def rect(x0, top, x1, bottom, color=(0, 0, 0)):
    return dict(object_type="rect", fill=True, stroke=False, non_stroking_color=color,
                x0=x0, x1=x1, top=top, bottom=bottom)


check("a background is told from a rule",
      pc._is_background(rect(70, 100, 500, 118, (1, 1, 1))) and not pc._is_background(rect(70, 100, 500, 100.5)))
check("white is not a callout's colour",
      pc._is_white((1.0, 1.0, 1.0)) and pc._is_white((0, 0, 0, 0)) and not pc._is_white((0.85,) * 3))


class Table:
    def __init__(self, bbox, rows):
        self.bbox, self.rows = bbox, rows

    def extract(self):
        return self.rows


torn = Table((65, 82, 530, 302), [["", "כותרת", ""]] + [["", "", ""]] * 12)
ruled = Table((65, 82, 530, 300), [["תכנית", "מערכת"], ["רמה", "גבוהה"]])
fake = NS(rects=[rect(70, 100, 500, 118, (1, 1, 1))],
          filter=lambda keep: NS(find_tables=lambda: [ruled]))
check("the drawn rules replace the torn table", pc._tables_from_rules(fake, [torn]) == [ruled])
inner = Table((100, 120, 240, 168), [["", ""], ["", ""]])
check("the table around a small one does not replace it", pc._tables_from_rules(fake, [inner]) == [inner])
check("a filled table is kept", pc._tables_from_rules(fake, [ruled]) == [ruled])
fake.filter = lambda keep: NS(find_tables=lambda: [])
check("without rules the table is kept", pc._tables_from_rules(fake, [torn]) == [torn])

key = "".join(sorted("2"))
check("a paragraph mark does not break a table",
      pc._mark_paragraphs("| 1 | |\n| 2 | |", [key]) == "| 1 | |\n| 2 | |")

# --- the warning: a form to fill in is not a torn table ---
form = "| תלמיד | 1א | 1ב | 2 | 3 |\n|---|---|---|---|---|\n" + "\n".join(f"| {n} | | | | |" for n in range(1, 9))
check("a blank form is not reported", cd._mostly_empty_table_rows(form) == [])
wrapped = ("| נושא | תת | סטנדרט | משקל |\n|---|---|---|---|\n| חומרים | א | ב | ג |\n"
           "| ואנרגיה | | | |\n| ועולם | | | |\n| מעשה | | | |")
check("a wrapped first column is", len(cd._mostly_empty_table_rows(wrapped)) == 3)

# --- which reading of a page is used ---
good = "שורה ראשונה של העמוד\n\n| פריט | תשובה (עמ' 48) ועוד הסבר |\n|---|---|\n| 1 | כן |"
hidden = "הרשות הארצית למדידה\nמדינת ישראל\nמשרד החינוך הגדול\n" + good


def used(text):
    return cd._merge_text_layer_and_ocr([(1, text)], [(1, good + "\n\nמהתמונה")], check_order=True)


check("a page with unseen lines is read from its image", used(hidden).endswith("מהתמונה"))
check("a sound page keeps its text", not used(good).endswith("מהתמונה"))

print("FAILED" if failures else "all passed")
sys.exit(bool(failures))
