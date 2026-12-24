#!/usr/bin/env python3
"""Lines that only happen to have gaps are not a table; a form to fill in is.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/guessed_table_test.py"""
import io
import sys

import pdfplumber
from markitdown.converters import _pdf_converter as converter

FAULTS = 0


def check(name, passed, shown=""):
    global FAULTS
    FAULTS += not passed
    print("PASS" if passed else "FAIL", name)
    if not passed and shown:
        print(shown)


# What the word positions gave, and whether it is a table.
GUESSES = [
    ("one justified line", [["20 ול", "הכין ממנו", "", "מאכלים מתוקים"]], False),
    ("a numbered list", [["", "שורה ראשונה", "1."], ["", "שורה שנייה", "2."], ["", "שורה שלישית", "3."]], False),
    ("bullets", [["מה למדתם?", "•"], ["מה תרם לכך?", "•"], ["מה הלאה?", "•"]], False),
    ("the labels of a drawing", [["", "25˚", "25˚ B"], ["", "E B", "E"], ["", "35˚", "25˚"]], False),
    ("two lines with different gaps", [["6", "", "6", ""], ["", "בננות", "", "בננות"]], False),
    ("a letter-spaced title", [["מ ש", "ר ד", "ה ח"], ["ה מ", "ז כ", "י ר"]], False),
    ("a table with a header", [["ערך", "ספרות", "עצרת"], ["3,628", "7", "10!"], ["2,432", "19", "20!"]], True),
    ("a table of numbers", [["1", "2", "3"], ["4", "5", "6"]], True),
    ("two columns of words", [["חתול", "cat"], ["כלב", "dog"], ["סוס", "horse"]], True),
]
judge = getattr(converter, "_is_table_by_position", lambda rows: True)
for name, rows, expected in GUESSES:
    check(f"{name} is {'' if expected else 'not '}a table", judge(rows) == expected)


def pdf(drawing: str) -> io.BytesIO:
    """One page, 400 by 300 points, with Helvetica as /F."""
    parts = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 300] /Contents 4 0 R"
        " /Resources << /Font << /F << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>",
        f"<< /Length {len(drawing)} >>\nstream\n{drawing}\nendstream",
    ]
    out, places = "%PDF-1.4\n", []
    for number, part in enumerate(parts, 1):
        places.append(len(out))
        out += f"{number} 0 obj\n{part}\nendobj\n"
    table = "".join(f"{place:010d} 00000 n \n" for place in places)
    out += f"xref\n0 5\n0000000000 65535 f \n{table}trailer << /Size 5 /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF"
    return io.BytesIO(out.encode("latin-1"))


def line(x0, y0, x1, y1):
    return f"{x0} {y0} m {x1} {y1} l S\n"


def text(x, y, words):
    return f"BT /F 9 Tf {x} {y} Td ({words}) Tj ET\n"


def grid(xs, ys):
    return "".join(line(xs[0], y, xs[-1], y) for y in ys) + "".join(line(x, ys[0], x, ys[-1]) for x in xs)


def rows_of(drawing):
    page = pdfplumber.open(pdf(drawing)).pages[0]
    shown = converter._resolve_deferred_tables(converter._extract_page_with_line_tables(page) or "")
    rows = [[" ".join(c.replace("<br>", " ").split()) for c in row.strip("|").split("|")]
            for row in shown.splitlines() if row.startswith("|") and "--" not in row]
    return rows, shown


# A form: titles above and beside, the rest empty; its first title in two rows.
XS, YS = [40, 110, 180, 250, 360], [30, 70, 110, 150, 190, 230, 260]
form = grid(XS, YS[:-1]) + "".join(line(x, 230, x, 260) for x in XS) + line(40, 260, 360, 260)
form += line(250, 245, 360, 245)
words = "".join(text(x + 8, 240, f"kind {i}") for i, x in enumerate(XS[:3], 1))
words += text(258, 250, "kinds") + text(258, 234, "traits")
labels = ["state", "colour", "smell", "taste", "texture"]
for y, label in zip(YS[4::-1], labels):
    words += "".join(text(258, y + 32 - 9 * i, f"{label} {i}") for i in range(3))
rows, shown = rows_of(form + words)
check("a form to fill in keeps its rows and columns",
      [len(row) for row in rows] == [4] * 6 and rows[0][:3] == ["kind 1", "kind 2", "kind 3"]
      and [row[3].split()[0] for row in rows[1:]] == labels, shown)

# A table inside a frame around the whole page.
frame = grid([5, 395], [5, 280, 295])
inner = grid([30, 200, 370], [30, 200, 230])
inside = text(40, 210, "step") + text(210, 210, "what to do") + text(40, 100, "opening") + text(210, 100, "talk")
rows, shown = rows_of(frame + inner + inside + text(20, 284, "Lesson 1"))
check("a frame around the page does not hide its table",
      rows == [["step", "what to do"], ["opening", "talk"]] and "Lesson 1" in shown, shown)

# Two empty boxes that touch at a corner; a row between two rules drawn as one.
boxes = grid([40, 160], [215, 235]) + grid([160, 300], [200, 215])
rows, shown = rows_of(boxes + text(40, 100, "text"))
check("an empty box is not a table", not rows, shown)
double = grid([40, 200, 360], [100, 150, 154, 180])
rows, shown = rows_of(double + text(50, 160, "question") + text(210, 160, "answer") + text(50, 120, "one") + text(210, 120, "two"))
check("a double rule is not a row", rows == [["question", "answer"], ["one", "two"]], shown)
# Shaded titles over rows without any rule; each row goes on over a few lines.
def shaded(x0, y0, x1, y1):
    return f"0.8 g {x0} {y0} {x1 - x0} {y1 - y0} re f 0 g\n"


EDGES = [20, 110, 210, 300, 380]
titles = "".join(shaded(a, 260, b, 285) for a, b in zip(EDGES, EDGES[1:]))
titles += "".join(text(a + 5, 268, w) for a, w in zip(EDGES, ("page", "topic", "aim", "name")))
body = text(115, 248, "end of the") + text(115, 236, "row before")
for i, y in enumerate((214, 178, 142)):
    body += "".join(text(a + 5, y, f"{w}{i}") for a, w in zip(EDGES, "ptan"))
    body += text(115, y - 12, "more") + text(215, y - 12, "again")
after = text(20, 100, "A sentence that runs across the whole page under the table, edge to edge.")
rows, shown = rows_of(titles + body + after)
check("a table with shaded titles only keeps its rows",
      rows == [["page", "topic", "aim", "name"], ["", "end of the row before", "", ""]]
      + [[f"p{i}", f"t{i} more", f"a{i} again", f"n{i}"] for i in range(3)]
      and shown.rstrip().endswith("edge to edge."), shown)
prose = "".join(text(20, y, "A sentence that runs across the whole page under the titles, edge to edge.") for y in (240, 226, 212, 198, 184))
rows, shown = rows_of(titles + prose)
check("text under shaded titles stays text", len(rows) <= 1 and shown.count("A sentence") == 5, shown)
sys.exit(bool(FAULTS))
