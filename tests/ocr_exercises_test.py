#!/usr/bin/env python3
"""Exercises on a page image are put together from the shapes of their numbers and
signs, and one that was not wholly read is left alone.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/ocr_exercises_test.py"""
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine"))
import ocr_exercises  # noqa: E402

SCALE = 200 / 72
failures = []


def check(name, got, want):
    print(("PASS" if got == want else "FAIL"), name, "" if got == want else f"got {got!r}, want {want!r}")
    if got != want:
        failures.append(name)


class Sheet:
    """A page that knows which number was drawn where, in place of the OCR."""

    def __init__(self):
        self.gray = np.full((900, 1100), 255, np.uint8)
        self.numbers = []
        # Letters all around: the size of the type is that of most shapes.
        for i in range(12):
            cv2.putText(self.gray, "H", (40 + 60 * i, 850), cv2.FONT_HERSHEY_SIMPLEX, 0.95, 0, 2)

    def number(self, text, x, y=300, read=None):
        (width, height), _ = cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.95, 2)
        cv2.putText(self.gray, text, (x, y), cv2.FONT_HERSHEY_SIMPLEX, 0.95, 0, 2)
        self.numbers.append(((x, y - height, x + width, y), text if read is None else read))

    def line(self, *ends):
        cv2.line(self.gray, ends[:2], ends[2:], 0, 2)

    def plus(self, x, y=290):
        self.line(x - 7, y, x + 7, y)
        self.line(x, y - 7, x, y + 7)

    def times(self, x, y=290):
        self.line(x - 6, y - 6, x + 6, y + 6)
        self.line(x - 6, y + 6, x + 6, y - 6)

    def equals(self, x, y=290):
        self.line(x - 8, y - 4, x + 8, y - 4)
        self.line(x - 8, y + 4, x + 8, y + 4)

    def point(self, x, y):
        cv2.rectangle(self.gray, (x - 1, y - 1), (x + 2, y + 2), 0, -1)

    def box(self, x, y=290, half=17):
        cv2.rectangle(self.gray, (x - half, y - half), (x + half, y + half), 0, 2)

    def fraction(self, upper, lower, x, y=290):
        self.number(upper, x + 4, y - 9)
        self.line(x, y, x + 26, y)
        self.number(lower, x + 4, y + 31)

    def read(self, _gray, boxes):
        out = []
        for x0, y0, x1, y1 in np.asarray(boxes)[:, :4]:
            inside = [t for (a, b, c, d), t in self.numbers if a < (x0 + x1) / 2 < c and b < (y0 + y1) / 2 < d]
            out.append((inside[0] if inside else "", 0.99, []))
        return out

    def exercises(self):
        page = ocr_exercises._Page(self.gray, SCALE, 180, self.read)
        return [text for _box, text, _atoms in page.expressions()], len(page.torn)


sheet = Sheet()
sheet.number("6", 300), sheet.plus(345), sheet.number("8", 365), sheet.times(410), sheet.number("25", 430)
check("numbers and signs along a line", sheet.exercises()[0], ["6 + 8 \u00d7 25"])

sheet = Sheet()
sheet.number("64", 300), sheet.box(370), sheet.number("32", 400), sheet.equals(465), sheet.number("96", 485)
check("a box to fill in", sheet.exercises()[0], ["64 \u2610 32 = 96"])

sheet = Sheet()
sheet.fraction("1", "4", 300), sheet.plus(350), sheet.fraction("3", "8", 370), sheet.equals(420)
check("fractions of an exercise", sheet.exercises()[0], ["1/4 + 3/8 ="])

sheet = Sheet()
sheet.number("13", 300), sheet.point(352, 290), sheet.number("25", 368), sheet.equals(430), sheet.number("325", 452)
check("a raised point multiplies", sheet.exercises()[0], ["13 \u00b7 25 = 325"])

sheet = Sheet()
sheet.number("7", 300, read=""), sheet.plus(345), sheet.number("25", 365), sheet.equals(430), sheet.number("32", 452)
found, torn = sheet.exercises()
check("half an exercise is left alone, and is news", (found, torn > 0), ([], True))

sheet = Sheet()
sheet.number("25", 365), sheet.equals(430), sheet.number("325", 452)
check("the end of an equation is no exercise", sheet.exercises()[0], [])

sheet = Sheet()
sheet.number("2", 300, read="211"), sheet.number("11", 320, 284, read="211"), sheet.equals(385), sheet.number("48", 405)
check("a power is not one number", sheet.exercises()[0], [])

grid = np.full((900, 900), 255, np.uint8)
for i in range(9):
    cv2.line(grid, (100 + 40 * i, 100), (100 + 40 * i, 420), 200, 1)
    cv2.line(grid, (100, 100 + 40 * i), (420, 100 + 40 * i), 200, 1)
check("squared paper is found", len(ocr_exercises.squared_paper(grid, SCALE)), 1)

found = ([((0, 0, 9, 9), "____ + 2 =", 0), ((0, 0, 9, 9), "1/4", 1)], [])
check(
    "marks become exercises again, and no heading",
    ocr_exercises.Reader.restore("# \u05d0. \U0001e800\n\n\u05d7\u05e9\u05d1\u05d5 \U0001e801 \u05de\u05d4\u05db\u05d9\u05ea\u05d4", found),
    "\u05d0. \\_\\_\\_\\_ + 2 =\n\n\u05d7\u05e9\u05d1\u05d5 1/4 \u05de\u05d4\u05db\u05d9\u05ea\u05d4",
)

# -- The rest of a line ----------------------------------------------------------
sheet = Sheet()
sheet.number("1", 300), sheet.plus(338), sheet.number("3", 356), sheet.plus(394)
for i in range(3):
    sheet.point(412 + 9 * i, 299)
sheet.plus(450), sheet.number("9", 468), sheet.equals(508), sheet.number("25", 528)
check("three dots stand for the numbers between", sheet.exercises()[0], ["1 + 3 + ... + 9 = 25"])

sheet, x = Sheet(), 300
for text in ("1", "599", "501", "100"):
    if x > 300:
        sheet.line(x + 1, 291, x + 9, 291)
        x += 12
    sheet.number(text, x)
    x += cv2.getTextSize(text, cv2.FONT_HERSHEY_SIMPLEX, 0.95, 2)[0][0]
check("a telephone number is no exercise", sheet.exercises()[0], [])

sheet = Sheet()
sheet.number("16", 300), sheet.point(342, 284), sheet.point(342, 297), sheet.number("00", 352)
sheet.line(394, 291, 406, 291)
sheet.number("17", 414), sheet.point(456, 284), sheet.point(456, 297), sheet.number("00", 466)
check("the time of day is no exercise", sheet.exercises()[0], [])
sheet = Sheet()
sheet.number("16", 300), sheet.point(342, 284), sheet.point(342, 297), sheet.number("80", 352)
sheet.line(394, 291, 406, 291)
sheet.number("17", 414), sheet.point(456, 284), sheet.point(456, 297), sheet.number("80", 466)
check("the same signs between other numbers are one", len(sheet.exercises()[0]), 1)

# -- A list of data: `: 10 , 5 , 12` -------------------------------------------------
from types import SimpleNamespace  # noqa: E402


def mended(numbers, broken=False):
    sheet = Sheet()
    for j, text in enumerate(numbers):  # from the colon at x = 700 leftwards
        x = 640 - 70 * j
        sheet.number(text, x, read="" if broken and j == 1 else None)
        if j:
            cv2.line(sheet.gray, (x + 52, 298), (x + 50, 304), 0, 2)
    reader = ocr_exercises.Reader(SimpleNamespace(detect_all=None, recognize=sheet.read))
    reader.scale, reader.painted, reader.hebrew = SCALE, sheet.gray, True
    text = ", 15 , :\u05dd\u05d9\u05e0\u05d5\u05ea\u05e0"
    out = [(text, 0.78, [(c, 640 + 7.5 * i) for i, c in enumerate(text)])]
    reader._mend_lists(out, np.array([[600, 275, 900, 306]], np.float32))
    return out[0][0].split(" :")[0], len(reader.unsure)


check("the numbers of a list come back, from the right", mended(["10", "15", "12", "30"]), ("10, 15, 12, 30", 0))
check("a list that cannot be read is news", mended(["10", "15", "12", "30"], True)[1], 1)

# An alef has the strokes of a multiplication sign. Each one in a book had the
# words beside it read as numbers, which took fourteen times as long.
def alef(letters):
    sheet = Sheet()
    sheet.line(393, 282, 407, 298)
    sheet.line(407, 282, 407, 287), sheet.line(393, 298, 393, 293)  # its arms are hooked
    cv2.line(sheet.gray, (407, 287), (401, 290), 0, 1), cv2.line(sheet.gray, (393, 293), (399, 290), 0, 1)
    if letters:
        cv2.putText(sheet.gray, "H", (411, 300), cv2.FONT_HERSHEY_SIMPLEX, 0.95, 0, 2)
    page = ocr_exercises._Page(sheet.gray, SCALE, 180, sheet.read)
    j = next(j for j, b in enumerate(page.box) if b[0] < 400 < b[2] and b[1] < 290 < b[3])
    x0, y0, x1, y1 = page.box[j].astype(int)
    assert ocr_exercises._sign(sheet.gray[y0:y1, x0:x1]) == "\u00d7", "not drawn like a sign"
    return page._sign_of(j)


check("an alef in a word is no sign", alef(True), None)
check("a crooked sign by itself is one", alef(False), "\u00d7")

# -- What the layout made of them --------------------------------------------------
apart, holds = ocr_exercises.apart, ocr_exercises._holds
check("two exercises on one line", apart("5 = 7 - 2 6 = 11 - 5", "|"), "5 = 7 - 2|6 = 11 - 5")
check("sides that are not equal", apart("9 \u00d7 632 = 612 \u00d7 5 =", "|"), "9 \u00d7 632 =|612 \u00d7 5 =")
check("a chain of equal sides stays", apart("9 \u00d7 6 = 27 \u00d7 2 =", "|"), "9 \u00d7 6 = 27 \u00d7 2 =")
check("a true equation", holds("(1 \u00d7 2 + 3) \u2212 4 = 1"), True)
check("a minus read as an equals sign", holds("(1 \u00d7 2 + 3) = 4 = 1"), False)
check("a blank cannot be judged", holds("3 + 4 = ____"), None)
check("a blank between two numbers that differ", holds("6,843 = \u2610 = 1,959"), False)
check("and one that says nothing yet", holds("6,843 \u2212 \u2610 = 1,959"), None)
check("a fraction to fill in cannot be judged", holds("____/10 + ____/10 = 2/5"), None)
check("two signs together are no power", holds("9 \u00d7\u00d7 9 = 81"), None)

pair = ([((0, 0, 9, 9), "2 + 2", 0), ((0, 0, 9, 9), "3 + 3", 1)], [])
check("two calculations side by side are two", ocr_exercises.Reader.restore("\U0001e800 \U0001e801", pair), "2 + 2\n\n3 + 3")
check("one that the layout dropped comes back", ocr_exercises.Reader.restore("\U0001e800", pair), "2 + 2\n\n3 + 3")

if failures:
    print(f"FAILED: {', '.join(failures)}")
    sys.exit(1)
print("ALL PASSED")
