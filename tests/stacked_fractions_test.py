#!/usr/bin/env python3
"""Tests for fractions drawn as number, rule, number, and for sums in columns.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/stacked_fractions_test.py"""
import sys

from markitdown.converters import _pdf_converter as pdf

failures = []


def check(name, got, want):
    print(("PASS" if got == want else "FAIL"), name, "" if got == want else f"got {got!r}, want {want!r}")
    if got != want:
        failures.append(name)


def char(text, x0, top, size=12.0, width=6.6, font="Math"):
    return {"text": text, "x0": x0, "x1": x0 + width, "top": top, "doctop": top,
            "bottom": top + size, "size": size, "fontname": font, "upright": True}


def rule(x0, x1, y):
    return {"object_type": "rect", "x0": x0, "x1": x1, "top": y, "bottom": y + 0.8}


class Page:
    def __init__(self, chars, rects):
        self.objects = {"char": chars, "rect": rects}

    @property
    def chars(self):
        return self.objects["char"]

    def flush_cache(self, names):
        pass


def fraction(x, top, over, under, size=12.0):
    """Measured on a lesson page: the rule 14.4 below the upper number's top."""
    width = 6.6 * max(len(over), len(under))
    chars = [char(d, x + 6.6 * i + (width - 6.6 * len(n)) / 2, top + y, size)
             for n, y in ((over, 0), (under, 17.2)) for i, d in enumerate(n)]
    return chars, rule(x, x + width, top + 14.4)


def folded(chars, rects):
    p = Page(chars, rects)
    found = pdf._fold_stacked_fractions(p)
    line = "".join(c["text"] for c in sorted(p.chars, key=lambda c: c["x0"]))
    return found, line.replace(pdf._FRACTION_SLASH, "/"), p


a, bar_a = fraction(100, 100, "1", "3")
b, bar_b = fraction(121, 100, "1", "12")
line = [char("+", 110.5, 108.5), char("=", 138, 108.5), char("1", 148, 108.5)]
found, text, p = folded(a + b + line, [bar_a, bar_b])
check("fractions join the line of their exercise", (found, text), (True, "1/3 + 1/12 =1"))
check("all on one height", {c["top"] for c in p.chars}, {108.5})
check("their rules are gone, or they would draw a table", p.objects["rect"], [])

mixed, bar = fraction(110, 100, "1", "2")
check("a whole number keeps its distance", folded(mixed + [char("7", 102, 108.5)], [bar])[1], "7 1/2")
check("a full stop does not", folded(mixed + [char(".", 117, 108.5, width=3)], [bar])[1], "1/2.")

column = [char(d, 100 + 6.6 * i, 100 + 14 * row) for row, n in enumerate(("750", "475", "275"))
          for i, d in enumerate(n)]
column = [c if c["top"] < 128 else {**c, "top": c["top"] + 3, "bottom": c["bottom"] + 3} for c in column]
check("a sum in columns is not a fraction", folded(column, [rule(100, 119.8, 127.5)])[0], False)
signed, bar = fraction(100, 100, "+15", "27")
check("nor with its sign inside the rule", folded(signed, [bar])[0], False)
cell, bar = fraction(100, 100, "1", "3")
check("a cell border is not a fraction bar",
      folded(cell, [bar, rule(bar["x1"], bar["x1"] + 30, bar["top"])])[0], False)
wide, bar = fraction(100, 100, "1", "3")
check("nor is a rule much wider than its numbers", folded(wide, [rule(90, 130, 114.4)])[0], False)
words, bar = fraction(100, 100, "אב", "גד")
check("nor an underlined Hebrew word", folded(words, [bar])[0], False)

S = pdf._FRACTION_SLASH
turned = lambda line: pdf._visual_to_logical(line, rtl_context=True).replace(S, "/")
check("an exercise reads left to right in a Hebrew line",
      turned(f"1{S}3 + 1{S}3 = 1 :לשמל"), "למשל: 1/3 + 1/3 = 1")
check("a mixed number stays whole", turned(f"ךירצש 7 1{S}2 לש תומכה"), "הכמות של 7 1/2 שצריך")
check("a list reads right to left", turned(f"3{S}9 ,2{S}6 ,1{S}3 םירבשה"), "השברים 1/3, 2/6, 3/9")
check("the sentence's bracket is not the exercise's",
      turned(f"1{S}2 = 18{S}36 :)תוצבשמ 18( ןבלמ"), "מלבן (18 משבצות): 1/2 = 18/36")

spaced = [char(d, 100 + 24 * i, 100 + 26 * r, 16, 9) for r, n in enumerate(("+733", "1246", "8576"))
          for i, d in enumerate(n)]
check("digits set apart in a sum are not columns of text", pdf._is_digit_grid(spaced), True)
numbers = [char(d, 100 + 60 * col + 9 * i, 100 + 26 * r, 16, 9)
           for r in range(4) for col in range(3) for i, d in enumerate("125")]
check("columns of whole numbers still are", pdf._is_digit_grid(numbers), False)

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
