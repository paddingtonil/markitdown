#!/usr/bin/env python3
"""Tests for worksheets made in Word with drawings: headings with a shadow, grids
that are pictures, signs of the Symbol font, ranges in a table, a table to fill in.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/drawn_worksheet_test.py"""
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "engine/vendor/markitdown/src"), str(ROOT / "engine")]
import convert_driver as cd  # noqa: E402
from markitdown.converters import _pdf_converter as pc  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


def char(text, x, top=100.0, size=48.0, color=(0, 0, 1), font="AAA+Arial", width=None):
    width = size * 0.5 if width is None else width
    return {
        "text": text, "x0": x, "x1": x + width, "top": top, "bottom": top + size,
        "doctop": top, "size": size, "fontname": font, "non_stroking_color": color,
        "object_type": "char",
    }


def page_of(chars):
    page = SimpleNamespace(objects={"char": chars})
    type_ = type("Page", (), {"chars": property(lambda self: self.objects["char"])})
    out = type_()
    out.objects = page.objects
    return out


def word(text, x, **kw):
    return [char(ch, x + 24 * i, **kw) for i, ch in enumerate(text)]


# --- a heading with a shadow
page = page_of(word("קלח 1", 100) + word("קלח 1", 102, top=102.0, color=(0.75,)))
pc._drop_letters_drawn_twice(page)
check("the shadow of a heading is dropped", "".join(c["text"] for c in page.chars) == "קלח 1",
      [c["text"] for c in page.chars])
page = page_of(word("קלח", 100) + [char(":", 200, font="AAA+Other")]
               + word("קלח", 102, top=102.0, color=(0.75,))
               + [char(":", 202, top=102.0, color=(0.75,), font="AAA+Other")])
pc._drop_letters_drawn_twice(page)
check("so is that of its colon, set in another font", len(page.chars) == 4)
# Letters that repeat are not a shadow: same colour, or not all moved alike.
double = [char("l", 100, size=20, width=2.1), char("l", 102.1, size=20, width=2.1)]
page = page_of(double)
pc._drop_letters_drawn_twice(page)
check("a double letter stays", len(page.chars) == 2)
page = page_of([char("1", 100, size=48), char("1", 103, top=103.0, color=(0.5,))])
pc._drop_letters_drawn_twice(page)
check("one letter near another of its kind is no shadow", len(page.chars) == 2)
page = page_of(word("אבג", 100) + word("אבג", 100, top=150.0, color=(0.5,)))
pc._drop_letters_drawn_twice(page)
check("the same word on the next line stays", len(page.chars) == 6)

# --- signs of the Symbol font
page = page_of([char("2", 100, size=11), char("\uf0b4", 107, size=11, font="AAA+SymbolMT"),
                char("4", 114, size=11)])
pc._name_symbol_font_signs(page)
check("a multiplication sign of the Symbol font is read", "".join(c["text"] for c in page.chars) == "2×4",
      [c["text"] for c in page.chars])
page = page_of([char("\uf0b7", 107, size=11, font="AAA+SymbolMT")])
pc._name_symbol_font_signs(page)
check("its bullet is left to the bullet rules", page.chars[0]["text"] == "\uf0b7")


# --- grids that are drawings
def grid(cols, rows, w, h):
    cells = [(c * w, r * h, (c + 1) * w, (r + 1) * h) for r in range(rows) for c in range(cols)]
    return SimpleNamespace(cells=cells, bbox=(0, 0, cols * w, rows * h))


empty = [[""] * 5 for _ in range(5)]
check("squared paper is a drawing", pc._is_drawn_grid(grid(5, 5, 14, 14), empty))
labelled = [row[:] for row in [[""] * 14 for _ in range(10)]]
labelled[0][11], labelled[2][6] = "2", "1"
check("with a few numbers on it too", pc._is_drawn_grid(grid(14, 10, 14, 14), labelled))
check("a form to write in is a table", not pc._is_drawn_grid(grid(3, 4, 150, 25), [[""] * 3] * 4))
check("a small table of numbers is a table",
      not pc._is_drawn_grid(grid(3, 3, 14, 14), [["1", "2", "3"]] * 3))
check("a square of numbers with gaps is a table",
      not pc._is_drawn_grid(grid(3, 3, 20, 20), [["1", "", "3"], ["", "5", ""], ["7", "", ""]]))
narrow = SimpleNamespace(cells=[(0, 0, 200, 20), (0, 20, 15, 40), (15, 20, 30, 40)], bbox=(0, 0, 200, 40))
cube = SimpleNamespace(cells=[(0, 0, 49, 25), (49, 0, 74, 44), (0, 25, 49, 62), (25, 25, 74, 62)], bbox=(0, 0, 74, 62))
check("an empty grid too small to write in is a drawing", pc._is_drawn_grid(cube, [["", ""], ["", ""]]))
check("with words in it, it is a table", not pc._is_drawn_grid(cube, [["כן", "לא"], ["", ""]]))
labels = "4. Which?\n" + pc._defer_table([["", "", "א", "", "", "ב"]]) + "\n"
drawn_page = SimpleNamespace(find_tables=lambda: [SimpleNamespace(**vars(cube), extract=lambda: [["", ""], ["", ""]])])
plain_page = SimpleNamespace(find_tables=lambda: [])
check("labels scattered around a drawing are no table", pc._is_scattered_labels(drawn_page, labels))
check("on a page without a drawing the table stays", not pc._is_scattered_labels(plain_page, labels))
check("a filled table beside a drawing stays",
      not pc._is_scattered_labels(drawn_page, pc._defer_table([["a", "b"], ["1", "2"]])))
check("a gappy table of numbers beside a drawing stays",
      not pc._is_scattered_labels(drawn_page, labels + pc._defer_table([["", "72", "", "", "25"], ["", "32", "", "", "180"]])))
check("text without a table stays", not pc._is_scattered_labels(drawn_page, "only text"))
check("a grid with one wide cell is a table", not pc._is_drawn_grid(narrow, [["", ""], ["", ""]]))

# --- ranges in a column of a right-to-left table
ages = ["גיל", "עד 3", "6 – 4", "10 – 7", "11 – 14 בנים"]
check("a chain of ranges is put in order", pc._order_range_column(ages) == ["גיל", "עד 3", "4 – 6", "7 – 10", "11 – 14 בנים"],
      pc._order_range_column(ages))
for name, column in {
    "subtractions stay": ["9 – 4", "8 – 3", "7 – 5"],
    "a single range stays": ["כיתה", "6 – 4"],
    "ranges in order stay": ["4 – 6", "7 – 10"],
    "scores stay": ["3 - 1", "2 - 0"],
}.items():
    check(name, pc._order_range_column(column) == column, pc._order_range_column(column))

# --- a table with one row to fill in
form = "| מספר אנשים | 3 | 4 | 5 |\n| --- | --- | --- | --- |\n| מספר לחיצות ידיים |  |  |  |"
check("one row to fill in under full titles is a form", cd._mostly_empty_table_rows(form) == [])
torn = "| מספר | 3 |  | 5 |\n| --- | --- | --- | --- |\n| לחיצות |  |  |  |"
check("under titles with a gap it is not", len(cd._mostly_empty_table_rows(torn)) == 1)

sys.exit(1 if failures else 0)
