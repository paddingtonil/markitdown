#!/usr/bin/env python3
"""Tests for building a document from a PDF's pages: turned pages, running side
labels and page numbers, reversed brackets, tilted notes, headings.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 tests/document_structure_test.py"""
import math
import sys

from markitdown.converters import _pdf_converter as pdf

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


def char(text, x, top, size=10.0, matrix=(1.0, 0.0, 0.0, 1.0, 0.0, 0.0), font="Regular"):
    return {
        "text": text, "x0": x, "x1": x + size * 0.5, "top": top, "bottom": top + size,
        "size": size, "matrix": matrix, "fontname": font, "upright": True,
    }


class page_of:
    """Like pdfplumber's page, `chars` is a view of `objects`."""
    bbox = (0, 0, 595, 842)
    width, height = 595, 842
    rects: list = []
    curves: list = []

    def __init__(self, chars):
        self.objects = {"char": chars}

    chars = property(lambda self: self.objects["char"])


# --- a page set on its side ---------------------------------------------------
up = (0.0, 1.0, -1.0, 0.0, 0.0, 0.0)
down = (0.0, -1.0, 1.0, 0.0, 0.0, 0.0)
check("text reading upwards needs a turn of 90",
      pdf._turned_page_degrees(page_of([char("a", i, 10, matrix=up) for i in range(60)])) == 90)
check("text reading downwards needs a turn of 270",
      pdf._turned_page_degrees(page_of([char("a", i, 10, matrix=down) for i in range(60)])) == 270)
check("an ordinary page is not turned",
      pdf._turned_page_degrees(page_of([char("a", i, 10) for i in range(60)])) is None)
check("a label on an ordinary page does not turn it",
      pdf._turned_page_degrees(page_of([char("a", i, 10) for i in range(200)]
                                       + [char("b", 20, i, matrix=up) for i in range(40)])) is None)
check("a few characters are never a turned page",
      pdf._turned_page_degrees(page_of([char("a", i, 10, matrix=up) for i in range(10)])) is None)

# --- side labels and page numbers ---------------------------------------------
labels = {n: ["שם המסמך"] for n in range(1, 21)}
check("a label on many pages is furniture", pdf._repeated_margin_labels(labels) == {"שם המסמך"})
check("a short document keeps its label",
      pdf._repeated_margin_labels({n: ["2016"] for n in range(1, 4)}) == set())
check("a label on a few pages of many is kept",
      pdf._repeated_margin_labels({**{n: [] for n in range(1, 21)}, 3: ["x"], 4: ["x"]}) == set())

pages = [(n, f"text {n}\n{150 + n}\nmore") for n in range(1, 11)]
kept = pdf._drop_page_numbers(pages)
check("a page number (page + 150) is removed", all(str(150 + n) not in c.split("\n") for n, c in kept))
check("the text around it stays", all(c == f"text {n}\nmore" for n, c in kept))
pages = [(n, f"text {n}\n7\nmore") for n in range(1, 11)]
check("a figure that is not the page number stays",
      pdf._drop_page_numbers(pages) == pages)
check("too few pages to tell a page number from a number",
      pdf._drop_page_numbers([(1, "a\n5"), (2, "b\n6")]) == [(1, "a\n5"), (2, "b\n6")])

chunk = "\n".join(["שם המסמך"] + [f"line {i}" for i in range(10)] + ["שם המסמך"])
dropped = pdf._drop_label_lines(chunk, {"שם המסמך"}, [])
check("a repeated label at the edge of a page is dropped", "שם המסמך" not in dropped.split("\n"))
check("the same words in the middle of a page stay",
      "שם המסמך" in pdf._drop_label_lines("\n".join(["a"] * 5 + ["שם המסמך"] + ["b"] * 5), {"שם המסמך"}, []).split("\n"))
check("on a title page the words are the title",
      pdf._drop_label_lines("שם המסמך\nתת כותרת", {"שם המסמך"}, []) == "שם המסמך\nתת כותרת")

# --- brackets -----------------------------------------------------------------
swap = pdf._swap_reversed_brackets
check("reversed brackets of a Latin reference are turned", swap("Smith, J. )2000(. Title") == "Smith, J. (2000). Title")
check("a nested pair next to a reversed one", swap("N. )2008(. The (SML): Evidence") == "N. (2008). The (SML): Evidence")
check("brackets in order are left", swap("(a) text (b)") == "(a) text (b)")
check("a list marker is left", swap("1) first") == "1) first")
check("a Hebrew line is left to the Hebrew rules", swap("שלום )2000(") == "שלום )2000(")

# --- tilted notes -------------------------------------------------------------
theta = math.radians(4)
c, s = math.cos(theta), math.sin(theta)
def tilted(text, x, y):
    ch = char(text, x, y, matrix=(c, s, -s, c, 0.0, 0.0))
    ch["upright"] = True
    return ch
note = []
for row, line in enumerate(["note title here", "first line of the note body", "second line of the note body"]):
    for i, letter in enumerate(line):
        # laid along the 4-degree baseline
        x0, y0 = 100 + i * 6, 300 + row * 14
        note.append(tilted(letter, x0 * c - y0 * s * 0 + 0, y0 + (x0 - 100) * -s))
page = page_of([char("a", 50 + i, 100) for i in range(80)] + note)
blocks = pdf._lift_tilted_notes(page)
check("a tilted note comes out as one quoted block", len(blocks) == 1 and blocks[0].startswith("> "), blocks)
check("and leaves the page", len(page.chars) == 80, len(page.chars))
check("an upright page has no notes", pdf._lift_tilted_notes(page_of([char("a", i, 10) for i in range(100)])) == [])

# --- headings -----------------------------------------------------------------
many = [f"### label {i}" for i in range(10)]
check("a page of mostly headings is a diagram: none is a heading",
      all(not l.startswith("#") for l in pdf._tidy_headings(many)))
check("a title over two lines is one heading",
      pdf._tidy_headings(["# one two", "# three four", "text"]) == ["# one two three four", "text"])
check("separate headings stay separate",
      pdf._tidy_headings(["# one two", "text", "# three four"]) == ["# one two", "text", "# three four"])
check("headings of a page of text are kept",
      pdf._tidy_headings(["### a b", "text"] + ["body"] * 8) == ["### a b", "text"] + ["body"] * 8)

# --- footnotes ------------------------------------------------------------------
def fn_char(text, x, top, size):
    return char(text, x, top, size=size)


def fn_line(text, top, size=8.0, marker=None, start=60.0):
    chars = [fn_char(c, start + i * size * 0.5, top, size) for i, c in enumerate(text)]
    if marker:
        # a raised mark beside the line, to its right, set smaller and higher
        chars.append(fn_char(marker, start + (len(text) + 1) * size * 0.5, top - 3, size * 0.6))
    return chars


body = [char("a", 50 + i, 100 + (i // 60) * 14) for i in range(300)]
page = page_of(body + fn_line("the first note text", 700, marker="4") + fn_line("and it goes on", 710))
notes = pdf._lift_footnotes(page)
check("a small line at the foot is a footnote, its raised number the label",
      len(notes) == 1 and notes[0].startswith("[^4]: ") and "first note text" in notes[0], notes)
check("a line under it without a number goes on the same note",
      len(notes) == 1 and notes[0].endswith("and it goes on"), notes)
check("the footnote leaves the page", len(page.chars) == len(body), len(page.chars))
page = page_of(body + fn_line("the first note text", 700, marker="1") + fn_line("a second note text", 712, marker="2"))
notes = pdf._lift_footnotes(page)
check("two numbered footnotes are two notes", [n[:5] for n in notes] == ["[^1]:", "[^2]:"], notes)
page = page_of(body + fn_line("text as large as the body", 700, size=10.0))
check("a line as large as the body text is not a footnote", pdf._lift_footnotes(page) == [])
page = page_of(body + fn_line("a small line high up the page", 300))
check("a small line high on the page is not a footnote", pdf._lift_footnotes(page) == [])
check("a page with little text has no footnotes",
      pdf._lift_footnotes(page_of([char("a", i, 100) for i in range(20)] + fn_line("small foot text", 700))) == [])
page = page_of(body + fn_line("page furniture", 800))
check("small text in the bottom margin is furniture, not a footnote",
      pdf._lift_footnotes(page) == [])

# --- the warning for tables that are mostly empty ------------------------------
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import convert_driver as cd  # noqa: E402

empty = "\n".join(["| a |   |   |   |", "| --- | --- | --- | --- |"] + ["|   | x |   |   |"] * 3)
check("rows with one cell of four filled are counted", len(cd._mostly_empty_table_rows(empty)) == 4)
check("the separator row is not an empty row", cd._mostly_empty_table_rows("| --- | --- | --- | --- |\n|:--|:--|:--|:--|") == [])
full = "\n".join(["| a | b | c |", "| --- | --- | --- |", "| 1 | 2 | 3 |", "| 4 |   | 6 |"])
check("a table with its cells filled has none", cd._mostly_empty_table_rows(full) == [])
warnings, _needs = cd._validate(empty * 2)
check("three empty rows raise a layout warning", any("almost empty" in w for w in warnings), warnings)

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
