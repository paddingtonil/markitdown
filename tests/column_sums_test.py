#!/usr/bin/env python3
"""A sum written in columns becomes a table with one digit to a cell.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/column_sums_test.py"""
import sys

from markitdown.converters import _pdf_converter as pdf

failures = []


def check(name, got, want):
    print(("PASS" if got == want else "FAIL"), name, "" if got == want else f"got {got!r}, want {want!r}")
    if got != want:
        failures.append(name)


def char(text, x0, top, size=20.0, width=11.0, font="Math"):
    return {"object_type": "char", "text": text, "x0": x0, "x1": x0 + width, "top": top, "doctop": top,
            "bottom": top + size, "size": size, "fontname": font, "upright": True, "width": width, "adv": width}


def rule(x0, x1, y):
    return {"object_type": "rect", "x0": x0, "x1": x1, "top": y, "bottom": y + 0.6}


def upright(x, top, bottom):
    return {"object_type": "rect", "x0": x, "x1": x + 0.6, "top": top, "bottom": bottom}


class Page:
    def __init__(self, chars, rects):
        self.objects = {"char": chars, "rect": rects}

    @property
    def chars(self):
        return self.objects["char"]

    def flush_cache(self, names):
        pass


def rows(*lines, x=100, pitch=25.5, top=100, comma_width=5.0):
    """`+733 `: one column for each sign; a comma belongs to the digit before it."""
    chars = []
    for r, line in enumerate(lines):
        column = -1
        for sign in line:
            if sign == ",":
                chars.append(char(sign, x + pitch * column + 10, top + 23 * r, width=comma_width))
                continue
            column += 1
            if sign != " ":
                chars.append(char(sign, x + pitch * column, top + 23 * r))
    return chars


lift = getattr(pdf, "_lift_column_sums", lambda page: False)
put_back = getattr(pdf, "_write_column_sums", lambda text: text)


def tables(chars, rects, before="", after=""):
    pdf._column_sums.clear() if hasattr(pdf, "_column_sums") else None
    page = Page(chars, rects)
    found = lift(page)
    text = "".join(c["text"] for c in page.chars)
    return found, [line.replace(" ", "") for line in put_back(before + text + after).split("\n") if line.strip()]


# Measured on a lesson page: the pupil's mistake is the column 733 stands in.
cut_rule = [rule(120, 150, 144), rule(150, 151, 144), rule(151, 212, 144)]
found, lines = tables(rows("+733 ", " 1,246", " 8576"), cut_rule)
check("every digit keeps its column", (found, lines),
      (True, ["|+|7|3|3||", "|---|---|---|---|---|", "||1,|2|4|6|", "||8|5|7|6|"]))
_, lines = tables(rows("+2014", " 1892", "3,8106"), [rule(120, 212, 144)])
check("a digit may stand under the sign", lines[-1], "|3,|8|1|0|6|")
_, lines = tables(rows("+750", " 475", pitch=11), [rule(108, 146, 144)])
check("digits side by side, no answer yet", [lines[0], lines[-1]] if lines else [], ["|+|7|5|0|", "||4|7|5|"])

plain = rows(" 733", "1246", "8576")
check("numbers without a sign are left alone", tables(plain, [rule(98, 190, 144)])[0], False)
check("a table border is not the rule of a sum", tables(rows("+733 ", " 1246", " 8576"), [rule(20, 500, 144)])[0], False)
check("no rule, no sum", tables(rows("+733 ", " 1246", " 8576"), [])[0], False)
crooked = [char(d, 120 + (17 if r else 25.5) * i, 100 + 23 * r) for r, n in enumerate(("733", "1246")) for i, d in enumerate(n)]
check("digits that share no columns are left alone", tables([char("+", 95, 100)] + crooked, [rule(118, 200, 144)])[0], False)

check("a letter for a missing digit, the sign between the lines",
      tables(rows(" 31_", " ___", " 758") + [char("+", 100, 112)], [rule(122, 212, 144)])[1][2:],
      ["|+|_|_|_|", "||7|5|8|"])

# The axis of a graph and an operation table, both found in school books.
check("the marks of an axis are not a sum", tables(rows("-2 0 2 4", " -2"), [rule(98, 320, 144)])[0], False)
check("an operation table is not a sum", tables(rows("+321", "4   ", "5   ", "6   "), [rule(98, 205, 190)])[0], False)
check("two numbers with a gap are not one", tables(rows("  3 51", "+12345"), [rule(122, 262, 144)])[0], False)

# Measured on a worksheet: pale borders around each blank, black rules 2.2 thick.
PALE, BLACK = (0.835, 0.863, 0.894), 0.0


def square(x, y, side=24):
    line = lambda x0, x1, top, bottom: {"object_type": "rect", "x0": x0, "x1": x1, "top": top,
                                        "bottom": bottom, "non_stroking_color": PALE}
    return [line(x, x + 1.4, y, y + side), line(x + side, x + side + 1.4, y, y + side),
            line(x, x + side, y, y + 1.4), line(x, x + side, y + side, y + side + 1.4)]


def sheet(*lines, x=100, step=24, top=100):
    """`?` is an empty square; every line of digits is one square high."""
    chars, rects = [], []
    for r, line in enumerate(lines):
        for i, sign in enumerate(line):
            if sign == "?":
                rects += square(x + step * i, top + 25 * r)
            elif sign != " ":
                up = -12 if sign in "+×" else 0
                chars.append(char(sign, x + step * i + 7, top + 25 * r + 2 + up))
    return chars, rects


def black(x0, x1, y):
    return {**rule(x0, x1, y), "bottom": y + 2.2, "non_stroking_color": BLACK}


chars, rects = sheet("  24?", " × 64", "  98?", "+4?? ", "1?6?0")
found, lines = tables(chars, rects + [black(148, 220, 150), black(100, 220, 200)])
check("empty squares are digits, in a long multiplication too", [lines[0]] + lines[2:],
      ["|||2|4|_|", "||×||6|4|", "|||9|8|_|", "|+|4|_|_||", "|1|_|6|_|0|"])
left = getattr(pdf, "_left_sums", [0])
left[0] = 0
tables(*(lambda c, r: ([x for x in c if x["text"] != "×"], r + [black(148, 220, 150), black(100, 220, 200)]))(
    *sheet("  24?", " × 64", "  98?", "+4?? ", "1?6?0")))
check("a multiplication whose sign is a picture is reported", left[0] > 0, True)

paper, grid = sheet(" 23", "×47")
for r in range(5):
    for i in range(5):
        grid += square(76 + 24 * i, 100 + 25 * r)
# Its grid did not survive as a table, and the exercise was lost with it.
found, lines = tables(paper, grid + [black(124, 172, 150)])
check("a sum on squared paper, whose empty squares are paper", (found, [lines[0]] + lines[2:]), (True, ["||2|3|", "|×|4|7|"]))

left[0] = 0
steps = rows(" 13 ", " 12 ", "  18", "  18", "   0")
signs = [char("-", 100, 112), char("-", 112, 158)]
found, _ = tables(steps + signs, [rule(122, 172, 144), rule(147, 200, 190)])
check("a long division is left and reported", (found, left[0] > 0), (False, True))
# Both on one page of a book: the sign has a line of its own.
wide = rows(" 6214", pitch=11) + rows(" 1989", pitch=11, top=143)
check("a sign on a line of its own sets the numbers further apart",
      tables(wide + [char("-", 95, 121)], [rule(110, 156, 164)])[1][2:], ["|-|1|9|8|9|"])
left[0] = 0
centred = rows(" 3037", pitch=11) + rows(" 258", pitch=11, x=105.5, top=143)
found, lines = tables(centred + [char("-", 95, 121)], [rule(115, 150, 164)])
check("centred numbers are put under one another by their units", (found, lines[0:1] + lines[2:], left[0]),
      (True, ["||3|0|3|7|", "|-||2|5|8|"], 0))
left[0] = 0
askew = rows(" 3037", pitch=11) + rows(" 258", pitch=11, x=111 + 5.5, top=143)
found, _ = tables(askew + [char("-", 95, 121)], [rule(110, 165, 164)])
check("numbers half a column apart but not centred are left, and reported", (found, left[0] > 0), (False, True))

try:
    from PIL import Image, ImageDraw
    seen = getattr(pdf, "_sign_in_picture", lambda picture: "no such function")
    for sign, strokes in {"×": [(4, 4, 25, 25), (4, 25, 25, 4)], "+": [(15, 3, 15, 27), (3, 15, 27, 15)],
                          "\u2212": [(3, 15, 27, 15)], None: [(4, 4, 25, 25)]}.items():
        drawing = Image.new("L", (30, 30), 255)
        for stroke in strokes:
            ImageDraw.Draw(drawing).line(stroke, fill=0, width=4)
        check(f"a picture of {sign}", seen(drawing), sign)
    drawing = Image.new("L", (30, 30), 255)
    ImageDraw.Draw(drawing).ellipse((4, 4, 26, 26), outline=0, width=4)
    check("a picture of a circle is no sign", seen(drawing), None)
except ImportError:
    print("SKIP pictures of signs: no Pillow")
left[0] = 0
tables(rows("+321", "10__", "8___"), [rule(98, 205, 167)])
tables([char("+", 100, 100)] + rows("1 2 3", x=125, pitch=17) + rows("10", x=118, pitch=11, top=123), [rule(98, 205, 144)])
check("nor for an operation table", left[0], 0)
signless = getattr(pdf, "_sums_without_sign", lambda page: 0)
ruleless = lambda page: pdf._unaligned_sums(page, False) if hasattr(pdf, "_sums_without_sign") else 0
two = rows(" 733", "1246", pitch=11)
check("two numbers over a rule, without a sign, may be a sum", signless(Page(two, [rule(98, 146, 144)])), 1)
check("not over the border of a table",
      signless(Page(two, [rule(98, 146, 144), rule(98, 146, 98), upright(98, 98, 144)])), 0)
check("nor numbers beside a word", signless(Page(two + [char("א", 160, 123)], [rule(98, 146, 144)])), 0)
bare = rows(" 733", "+246", pitch=11)
check("a sum without a rule may be a sum", ruleless(Page(bare, [])), 1)
check("nor is one beside a bullet", ruleless(Page(bare + [char("•", 170, 100)], [])), 0)
check("a column of negative numbers is none", ruleless(Page(rows("-733", "-246", pitch=11), [])), 0)
left[0] = 0
tables(rows("+733 ", " 1246", " 8576"), [rule(20, 500, 144)])
check("nothing to report without a rule of its own", left[0], 0)

# Long division, measured on a worksheet: the corner is a rule and an upright.
lift_sums, divide = lift, getattr(pdf, "_lift_long_divisions", lambda page: False)


def division(chars, rects):
    global lift
    lift, left[0] = divide, 0
    try:
        return tables(chars, rects)
    finally:
        lift = lift_sums


corner = [rule(98, 199, 97), upright(199, 97, 140)]
found, lines = division(rows("71526"), corner)
check("the corner parts the dividend from the divisor", (found, lines[0]), (True, "|7|1|5|2|:|6|"))
solved = rows(" 133 ", " 5324", " 4   ", " 13  ", " 12  ", "  12 ", "  12 ", "   0 ")
minus = [char("-", 108, 134, width=8), char("-", 108, 180, width=8), char("-", 134, 226, width=8)]
lines = division(solved + minus, [rule(123, 200, 121), upright(200, 121, 145), rule(123, 150, 167)])[1]
check("every step of a long division keeps its columns", lines[:1] + lines[2:],
      ["||1|3|3|||", "||5|3|2|:|4|", "|-|4|||||", "||1|3||||", "|-|1|2||||", "|||1|2|||", "||-|1|2|||", "||||0|||"])
found, _ = division(rows("71526") + [char("3", 112, 125), char("8", 137, 125)], corner)
check("a digit between two columns leaves the exercise, and reports it", (found, left[0]), (False, 1))
check("the corner of a table is not a division", division(rows("71526"), corner + [rule(98, 199, 140)])[0], False)
header = [char(d, x, 100) for d, x in zip("12345", (100, 170, 240, 310, 420))]
check("nor the numbers along the top of an open table", (division(header, [rule(98, 450, 97), upright(450, 97, 140)])[0], left[0]), (False, 0))
check("nor a rule that goes on", division(rows("71526"), [rule(98, 260, 97), upright(199, 97, 140)])[0], False)
grid = [["", "5", "8", "", ""], ["", "", "", "", ""], ["×", "2", "6", "", ""]]
check("digits on squared paper are not turned round", pdf._table_reads_rtl(grid, (90, 90), (90, 90)), False)
check("a table of numbers still follows its page", pdf._table_reads_rtl([["12", "5"], ["7", "30"]], (90, 90), (90, 90)), True)

# A sum in a cell cannot be a table there: it follows the table.
found, lines = tables(rows("+73", " 24"), [rule(120, 170, 144)], "| נושא | מצאו את הטעות: ", " |\n| --- | --- |\n| ב | ג |\n\nהמשך")
check("a sum in a cell follows its table", (lines[0], lines[3], lines[-1]), ("|נושא|מצאואתהטעות:|", "|+|7|3|", "המשך"))

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
