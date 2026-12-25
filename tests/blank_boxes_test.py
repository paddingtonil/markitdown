#!/usr/bin/env python3
"""The empty boxes of typeset exercises are written, and those of other things are not.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/blank_boxes_test.py"""
import sys

from markitdown.converters import _pdf_converter as pdf

failures = []


def check(name, got, want):
    print(("PASS" if got == want else "FAIL"), name, "" if got == want else f"got {got!r}, want {want!r}")
    if got != want:
        failures.append(name)


def char(text, x0, top=100.0, size=20.0, width=10.0):
    return {"object_type": "char", "text": text, "x0": x0, "x1": x0 + width, "top": top, "doctop": top,
            "bottom": top + size, "size": size, "fontname": "Math", "upright": True, "width": width, "adv": width}


def box(x0, top=94.0, width=32.0, height=32.0, ink=0, fill=1.0):
    return {"object_type": "rect", "x0": x0, "x1": x0 + width, "top": top, "bottom": top + height,
            "stroke": ink is not None, "fill": True, "stroking_color": ink, "non_stroking_color": fill}


def circle(x0, top=96.0, size=26.0):
    middle = size / 2
    points = [(x0 + middle, top), (x0 + size, top + middle), (x0 + middle, top + size), (x0, top + middle)]
    return {**box(x0, top, size, size), "object_type": "curve", "pts": points}


class Page:
    def __init__(self, chars, rects, curves=()):
        self.objects = {"char": chars, "rect": rects, "curve": list(curves)}

    @property
    def chars(self):
        return self.objects["char"]

    def flush_cache(self, names):
        pass


def text(page):
    pdf._left_sums[0] = 0
    pdf._write_blank_boxes(page)
    return "".join(c["text"] for c in sorted(page.chars, key=lambda c: c["x0"]))


# 8 = [ ] x 3 + [ ], its pieces placed by hand and not quite level.
page = Page(
    [char("8", 10), char("=", 24), char("\u00d7", 84, 97), char("3", 98, 97), char("+", 112, 97)],
    [box(44), box(130, 92)],
)
check("the blanks of an exercise are written", text(page), "8=\u2610\u00d73+\u2610")
check("its pieces stand on one level", len({c["bottom"] for c in page.chars}), 1)
line = sorted(page.chars, key=lambda c: c["x0"])
check("no gap is left for two columns", max(b["x0"] - a["x1"] for a, b in zip(line, line[1:])) < 8, True)
check("the boxes are off the page", page.objects["rect"], [])

check("a number on both sides", text(Page([char("9", 10), char("7", 66)], [box(27)])), "9\u26107")
chain = Page([char("=", 150), char("3", 166)], [box(10, width=26), box(110, width=26)], [circle(60)])
check("a chain of boxes and circles", text(chain), "\u2610\u25ef\u2610=3")

check("the side of a rectangle", text(Page([char("4", 10), char("2", 40, 130)], [box(27)])), "42")
check("a box nobody sees", text(Page([char("6", 10), char("=", 24)], [box(44, ink=None)])), "6=")
grid = [box(44 + 32 * i, 94 + 32 * j) for i in range(4) for j in range(3)]
check("the cells of a table", text(Page([char("6", 10), char("=", 24)], grid)), "6=")
check("a box with an answer", text(Page([char("6", 10), char("=", 24), char("5", 55)], [box(44)])), "6=5")
leaf = {**box(44), "object_type": "curve", "pts": [(44, 94), (60, 108), (76, 126), (58, 112)]}
check("a leaf of a watermark", text(Page([char("6", 10), char("=", 24)], [], [leaf])), "6=")

# 6/8 = [ ]/[ ]: not written yet, so the page is named.
bar = {**box(44, 109, 32, 1.0, fill=0)}
half = Page([char("=", 24)], [box(46, 84, 28, 22), box(46, 113, 28, 22), bar])
check("a fraction of boxes is news", (text(half), pdf._left_sums[0] > 0), ("=", True))

if failures:
    print(f"FAILED: {', '.join(failures)}")
    sys.exit(1)
print("ALL PASSED")
