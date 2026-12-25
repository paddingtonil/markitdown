#!/usr/bin/env python3
"""Typeset exercises: powers, signs of formula fonts, blanks, brackets and the Hebrew lines around them.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/exercise_lines_test.py"""
import math
import sys

from markitdown.converters import _pdf_converter as pdf

failures = []


def check(name, got, want):
    print(("PASS" if got == want else "FAIL"), name, "" if got == want else f"got {got!r}, want {want!r}")
    if got != want:
        failures.append(name)


def char(text, x0, bottom=112.0, size=12.0, width=6.0, font="Math", angle=0.0):
    turn = math.radians(angle)
    return {"object_type": "char", "text": text, "x0": x0, "x1": x0 + width, "top": bottom - size,
            "doctop": bottom - size, "bottom": bottom, "size": size, "fontname": font, "upright": True,
            "width": width, "adv": width,
            "matrix": (math.cos(turn), math.sin(turn), -math.sin(turn), math.cos(turn), x0, bottom)}


def rule(x0, x1, y):
    return {"object_type": "rect", "x0": x0, "x1": x1, "top": y, "bottom": y + 0.8, "width": x1 - x0, "height": 0.8,
            "stroke": False, "fill": True, "stroking_color": 0, "non_stroking_color": 0}


class Page:
    def __init__(self, chars, rects=()):
        self.objects = {"char": chars, "rect": list(rects), "line": [], "curve": []}
        self.width, self.height = 600, 800

    @property
    def chars(self):
        return self.objects["char"]

    def flush_cache(self, names):
        pass


def text(page):
    return "".join(c["text"] for c in sorted(page.chars, key=lambda c: c["x0"]))


def row(letters, x0=10.0, **more):
    """Characters side by side; `^` in front of one raises it, small."""
    out, x, up = [], x0, False
    for letter in letters:
        if letter == "^":
            up = True
            continue
        out.append(char(letter, x, 106.0, 7.0, 3.5) if up else char(letter, x, **more))
        x += 3.5 if up else 6.0
        up = False
    return out


def powers(letters, rects=()):
    page = Page(row(letters), rects)
    pdf._write_powers(page)
    return text(page)


# -- Powers -------------------------------------------------------------------
check("a raised number is a power", powers("5^2=25"), "5²=25")
check("on a bracket", powers("(a+1)^2=9"), "(a+1)²=9")
check("a power of two digits, and an unknown", powers("2^1^0+3^n"), "2¹⁰+3ⁿ")
check("the number of a footnote stands on a word", powers("word^2=1"), "word2=1")
check("1st is no power", powers("1^s^t+2"), "1st+2")
check("the dash after a page number is no power", powers("127^-"), "127-")
# 5 3/4: a small 3 over a rule over a small 4.
mixed = Page([char("5", 10), char("3", 17, 105.0, 7.0, 3.5), char("4", 17, 114.0, 7.0, 3.5)], [rule(16.5, 21, 106)])
pdf._write_powers(mixed)
check("the upper number of a fraction is no power", text(mixed)[0:2] in ("53", "54"), True)
# (3/5)²: nothing stands between the brackets on their own level.
tall = Page([char("(", 10), char("3", 17, 104.0, 7.0, 3.5), char("5", 17, 116.0, 7.0, 3.5), char(")", 22),
             char("2", 28.5, 100.0, 7.0, 3.5)], [rule(16.5, 21, 105.5)])
pdf._write_powers(tall)
check("a fraction in brackets, squared", "²" in text(tall), True)

# -- Signs of formula fonts ----------------------------------------------------
check("MathMagic keeps × under #", pdf._symbol_font_sign("mmbinary", "#"), "×")
check("and ∢ under ]", pdf._symbol_font_sign("mmaetc", "]"), "∢")
check("the same letters in another font are themselves", pdf._symbol_font_sign("arial", "#"), None)
italic = Page([char("\U0001d465", 10), char("=", 16), char("5", 22)])
pdf._name_symbol_font_signs(italic)
check("Word's italic letters are letters", text(italic), "x=5")
leaning = {**char("5", 10), "upright": False}
leaning["matrix"] = (1.0, 1e-6, -1e-6, 1.0, 0, 0)
nearly = Page([leaning])
pdf._name_symbol_font_signs(nearly)
check("a millionth of a degree is level", nearly.chars[0]["upright"], True)

# -- Lines to fill in ----------------------------------------------------------
def blanks(rects, letters="5x=", then="+2", at=60.0):
    page = Page(row(letters) + row(then, x0=at), rects)
    pdf._write_blank_rules(page)
    return text(page)


check("a line to fill in", blanks([rule(30, 58, 111)]), "5x=____+2")
check("an underlined word is none", blanks([rule(10, 27, 111)]), "5x=+2")
over = Page(row("5x=") + row("73", x0=36) + row("+2", x0=60), [rule(30, 58, 111)])
pdf._write_blank_rules(over)
check("an answer on the line", text(over), "5x=73+2")
grid = [rule(30, 58, 111), {**rule(30, 30.8, 90), "bottom": 112.0}]
check("the side of a table's cell", blanks(grid), "5x=+2")

# -- Brackets and fractions ------------------------------------------------------
check("an exercise stored with its brackets mirrored", pdf._swap_reversed_brackets("3)4x–5(–)2x–1(=6x"), "3(4x–5)–(2x–1)=6x")
check("a right one stays", pdf._swap_reversed_brackets("3(4x–5)–(2x–1)=6x"), "3(4x–5)–(2x–1)=6x")
check("a term whose sign stands higher", pdf._fraction_term([char("2", 10), char("⋅", 16, 109.5), char("A", 22)]), "(2⋅A)")
check("two rows are no term", pdf._fraction_term([char("2", 10), char("3", 16, 122.0)]), None)
half = Page(row("36=") + [char("5", 40, 118.0)], [rule(36, 50, 105.8)])
pdf._write_blank_fraction_terms(half)
check("a blank above the rule of a fraction", "☐" in text(half), True)

# -- Equations in one cell -------------------------------------------------------
check("equations below each other in a cell", pdf._join_cell_lines(["10x–14=6x", "4x=14"], [False, False]), "10x–14=6x<br>4x=14")
check("words are joined", pdf._join_cell_lines(["הכפלה", "במכנה = 5"], [False, False]), "הכפלה במכנה = 5")

# -- In a Hebrew line -------------------------------------------------------------
check("a power keeps its place in a Hebrew line", pdf._visual_to_logical("5² + 3 = 28 :ובשח"), "חשבו: 5² + 3 = 28")
check(
    "exercises follow each other from the right",
    pdf._visual_to_logical("4 + 5 = .ב   2 · 3 = .א"), "א. 2 · 3 =   ב. 4 + 5 =",
)

# -- Boxes, gaps and the letters of the items --------------------------------------
def edge(x0, top, x1, bottom):
    return {**rule(x0, x1, top), "object_type": "line", "bottom": bottom, "stroke": True}


def four_lines(x0, top, side):
    return [edge(x0, top, x0 + 0.4, top + side), edge(x0 + side, top, x0 + side + 0.4, top + side),
            edge(x0, top, x0 + side, top + 0.4), edge(x0, top + side, x0 + side, top + side + 0.4)]


page = Page(row("6+=9"))
for c in page.chars[2:]:
    c["x0"], c["x1"] = c["x0"] + 20, c["x1"] + 20
page.objects["line"] = four_lines(25, 98, 14)
pdf._write_blank_boxes(page)
check("a box drawn as four lines", text(page), "6+☐=9")
page = Page(row("4^3=2"))
page.objects["line"] = four_lines(32.5, 94, 8)
pdf._write_blank_boxes(page)
pdf._write_powers(page)
check("a power to fill in", text(page), "4³=2^☐")

page = Page([char("5", 10), char("²", 16), char("=", 38), char("3", 60)])
pdf._close_exercise_gaps(page)
signs = [(round(c["x0"]), round(c["x1"])) for c in page.chars]
check("the room around = is no space between columns", (signs[2][0] < 28, signs[2][1] > 54), (True, True))
wall = Page([char("5", 10), char("=", 38), char("3", 60)], [{**rule(29, 29.8, 80), "bottom": 130.0}])
pdf._close_exercise_gaps(wall)
check("a column of signs in a ruled table stays", wall.chars[1]["x0"], 38)

page = Page(row("5²=25") + [char(".", 60, 115.0, width=3), char("א", 63, 115.0)])
pdf._level_item_letters(page)
check("the letter of an item stands on its exercise's level", {c["bottom"] for c in page.chars}, {112.0})

# -- A watermark across the page --------------------------------------------------
pdf._slanted_texts.clear()
mark = [char(c, 100 + 8 * i, 300 - 8 * i, angle=45) for i, c in enumerate("ALLRIGHTSRESERVED")]
page = Page(row("5+3=8") + mark)
first = pdf._once(pdf._lift_slanted_text(page))
check("a watermark leaves the page", text(page), "5+3=8")
check("and is written once", (len(first), pdf._once(list(first))), (1, []))
labels = Page([char(c, 100 + 8 * i, 300 - 8 * i, angle=45) for i, c in enumerate("5cm")])
pdf._lift_slanted_text(labels)
check("the label of a drawing stays", text(labels), "5cm")

if failures:
    print(f"FAILED: {', '.join(failures)}")
    sys.exit(1)
print("ALL PASSED")
