#!/usr/bin/env python3
"""Fractions on a page image are found, read number by number and put back in their line.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/stacked_fraction_ocr_test.py"""
import sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine"))
import ocr_fractions  # noqa: E402
import ocr_pages as op  # noqa: E402

SCALE = 200 / 72
FAULTS = 0


def check(name, passed, detail=""):
    global FAULTS
    FAULTS += not passed
    print("PASS" if passed else "FAIL", name, "" if passed else detail)


def page():
    return np.full((900, 900), 255, np.uint8)


def write(gray, text, x, y):
    """Digits about 8 points high, with the left end of their base line at (x, y)."""
    cv2.putText(gray, text, (int(x * SCALE), int(y * SCALE)), cv2.FONT_HERSHEY_SIMPLEX, 0.95, 0, 2)


def bar(gray, x, y, width, ink=0):
    cv2.rectangle(gray, (int(x * SCALE), int(y * SCALE)), (int((x + width) * SCALE), int(y * SCALE) + 1), ink, -1)


def count_on(gray):
    return len(ocr_fractions.find(gray, SCALE)[0])


def fraction(gray, x, y, ink=0):
    write(gray, "1", x + 1, y - 4)
    bar(gray, x, y, 8, ink)
    write(gray, "4", x + 1, y + 13)


gray = page()
fraction(gray, 50, 50)
fraction(gray, 120, 50)
check("two fractions are found", count_on(gray) == 2, count_on(gray))
gray = page()
fraction(gray, 50, 50, ink=170)  # one row of pixels, blurred by enlarging
check("a pale bar is found", count_on(gray) == 1)

gray = page()
for x in range(20, 280, 40):
    write(gray, "7", x, 40)
    bar(gray, x + 12, 36, 8)  # a minus sign
    write(gray, "4", x, 100)
bar(gray, 20, 60, 200)  # an answer line
check("minus signs and answer lines are not fractions", count_on(gray) == 0)

count = lambda text: len(op._WRITTEN_FRACTION.findall(text))
check("written fractions are recognized", count("1/4 + \u00bd") == 2 and count("42 ק\"ג") == 0)


class Line:
    """An Indra pipeline that finds one line, and reads `tokens` in it when the
    lower numbers are off the page and the upper ones are level with the line."""

    math = None

    def __init__(self, tokens, numbers, sure=1.0):
        self.tokens, self.numbers, self.sure = tokens, numbers, sure
        self.vocab = type("Vocab", (), {"chars": []})
        self.read = None

    def detect_all(self, gray):
        self.read = gray
        return np.array([[0, 40 * SCALE, 899, 60 * SCALE]], np.float32), None

    def recognize(self, gray, boxes, *_args, **_options):
        if len(boxes) == len(self.numbers) and boxes[0][2] < 899:
            return [(n, self.sure, []) for n in self.numbers]
        assert gray is self.read, "the line is read on the page with the fractions laid flat"
        text = "".join(t for t, _x in self.tokens)
        return [(text, 0.9, [(t, x * SCALE) for t, x in self.tokens])] * len(boxes)


def line(gray, tokens, numbers=("1", "4"), sure=1.0):
    """(text of the line, was all of it certain) through the wrapped pipeline."""
    ocr = Line(tokens, numbers, sure)
    reader = ocr_fractions.Reader(ocr)
    reader.scale = SCALE
    boxes, _pictures = ocr.detect_all(gray)
    text = ocr.recognize(gray, boxes)[0][0]
    return text, not reader.reading.unsure and reader.reading.shown == text.count("/")


gray = page()
write(gray, "3", 42, 54)
fraction(gray, 50, 50)
check("a mixed number", line(gray, [("3", 45), ("1", 54), ("=", 80)]) == ("3 1/4 =", True), line(gray, [("3", 45), ("1", 54), ("=", 80)]))
# Places are off by up to half a digit: the 3 seems to be over the bar.
got = line(gray, [("3", 51), ("1", 59)])
check("the whole number is not taken for the upper one", got == ("3 1/4", True), got)
got = line(gray, [("1", 50), ("1", 60)])
check("of two equal digits the second is the upper one", got == ("1 1/4", True), got)
got = line(gray, [("3", 45), ("1", 54)], sure=0.5)
check("a number read without certainty is not used", got == ("31", False), got)

gray = page()
write(gray, "3", 20, 54)
write(gray, "x", 34, 54)
fraction(gray, 50, 50)
got = line(gray, [("3", 23), ("1", 54)])
check("a sign left out before a fraction is noticed", got == ("3 1/4", False), got)



class BarSpoils(Line):
    """Cannot read a number whose crop has the bar in it, as happened to `1 1/2`."""

    def recognize(self, gray, boxes, *args, **options):
        if boxes[0][2] >= 899:
            return super().recognize(gray, boxes, *args, **options)
        out = []
        for x0, y0, x1, y1 in boxes.astype(int):
            crop = gray[y0:y1, x0:x1] < 128
            spoiled = crop[:5].mean(axis=1).max() > 0.5  # not the bar of the 4 itself
            out.append(("", 0.4, []) if spoiled else ("1" if y1 < 50 * SCALE + 3 else "4", 1.0, []))
        return out


gray = page()
write(gray, "1", 51, 46)
bar(gray, 50, 50, 8)
write(gray, "4", 51, 58.6)
ocr = BarSpoils([("1", 54)], ("1", "4"))
reader = ocr_fractions.Reader(ocr)
reader.scale = SCALE
boxes, _pictures = ocr.detect_all(gray)
got = ocr.recognize(gray, boxes)[0][0]
check("a number too close to the bar is read again without it", got == "1/4", got)

# A page tried at other turns keeps the count of the turn that was chosen, and
# a column read again from an equal copy of the page keeps its fractions.
gray = page()
fraction(gray, 50, 50)
ocr = Line([("1", 54)], ("1", "4"))
reader = ocr_fractions.Reader(ocr)
reader.scale = SCALE
boxes, _pictures = ocr.detect_all(gray)
chosen = reader.reading
ocr.detect_all(page())
check("each reading has its own count", chosen.shown == 1 and reader.reading.shown == 0)
reader.reading, ocr.read = chosen, chosen.painted
got = ocr.recognize(op._turned(gray, 0), boxes)[0][0]
check("a copy of the page keeps its fractions", got == "1/4", got)

# From left to right, as the line stands on the page: `of 1/4 .2`.
gray = page()
fraction(gray, 50, 50)
hebrew = [("\u05dd", 20), ("\u05de", 30), (" ", 40), ("1", 54), (" ", 62), (".", 70), ("2", 74)]
got = line(gray, hebrew)
check("the number of an exercise stands before its fraction", got == ("\u05dd\u05de 2. 1/4", True), got)
got = line(gray, [(t, x) for t, x in zip("of 1 .2", (20, 30, 40, 54, 62, 70, 74))])
check("only on a Hebrew page", got == ("of 1/4 .2", True), got)

gray = page()
gray[:] = 215  # a shaded box; the blur runs the digits into the bar
fraction(gray, 50, 50)
cv2.rectangle(gray, (int(53 * SCALE), int(44 * SCALE)), (int(56 * SCALE), int(56 * SCALE)), 180, 3)
fraction(gray, 50, 50)
check("digits blurred into the bar", count_on(gray) == 1, count_on(gray))
sys.exit(bool(FAULTS))
