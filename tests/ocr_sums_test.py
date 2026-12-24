"""
Exercises in columns on scanned pages (engine/ocr_sums.py), on drawn pictures:

    PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/ocr_sums_test.py
"""

import sys
from pathlib import Path
from types import SimpleNamespace

import numpy as np
from PIL import Image, ImageDraw, ImageFont

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine"))
import ocr_sums  # noqa: E402

failed = 0
FONT = ImageFont.load_default(40)
STEP = 40


def check(name: str, got, wanted) -> None:
    global failed
    ok = got == wanted
    failed += not ok
    print("PASS" if ok else "FAIL", name, "" if ok else f"\n  got    {got!r}\n  wanted {wanted!r}")


class Drawing:
    """A page, and the lines Indra would return for it."""

    def __init__(self) -> None:
        self.image = Image.new("L", (1600, 1200), 255)
        self.draw = ImageDraw.Draw(self.image)
        self.lines: list = []

    def number(self, x: int, y: int, text: str, read: str | None = None, step: int = STEP) -> None:
        """`text` with a digit every `step` pixels, read as `read` ("" for not
        at all). A space is an empty place."""
        for i, c in enumerate(text):
            self.draw.text((x + i * step, y), c, fill=0, font=FONT, anchor="ms")
        read = text if read is None else read
        if read.strip():
            first = len(text) - len(text.lstrip())
            self.lines.append(SimpleNamespace(
                box=(x + (first - 0.4) * step, y - 34, x + (len(text) - 0.6) * step, y + 5),
                text=read.strip(), conf=0.99,
            ))

    def rule(self, x0: int, y0: int, x1: int, y1: int) -> None:
        self.draw.rectangle((x0, y0, x1, y1), fill=0)

    def lift(self):
        return ocr_sums.lift(np.array(self.image), self.lines)

    def rows(self) -> tuple[list[list[str]], bool]:
        """(the rows of every table, whether something was left)."""
        found, _clean, left = self.lift()
        return [
            [
                "".join(cell.strip() or "." for cell in row.strip("|").split("|"))
                for row in table.splitlines() if row.strip() and "---" not in row
            ]
            for _box, table in found
        ], left


def subtraction(page: Drawing, x: int = 400, y: int = 300, unread: str = "", **options) -> None:
    page.number(x, y, "503", **options)
    page.number(x, y + 70, "268", **options)
    page.rule(x - 70, y + 40, x - 50, y + 43)  # The minus, which Indra never reads.
    page.rule(x - 80, y + 90, x + 100, y + 93)
    page.number(x, y + 150, "235", **options)


page = Drawing()
subtraction(page)
check("a minus nobody read is found in the picture", page.rows(), ([[".503", "\u2212268", ".235"]], False))
found, clean, _ = page.lift()
check("the exercise is gone from the page that is read again", int((clean < 150).sum()), 0)

page = Drawing()
subtraction(page)
subtraction(page, x=900)
check("two exercises side by side", len(page.rows()[0]), 2)

page = Drawing()
page.number(400, 300, "503")
page.number(400, 370, "268", read="28")
page.rule(330, 340, 350, 343)
page.rule(320, 390, 500, 393)
page.number(400, 450, "235")
check("a digit that was not read: no table, a warning", page.rows(), ([], True))

# The digits of the last number touch, and part of them passes for the rule.
page = Drawing()
page.number(400, 300, "100")
page.number(400, 370, "005")
page.number(320, 370, "+")
page.number(400, 440, "007")
page.number(400, 510, "999")
page.rule(395, 494, 485, 499)
page.rule(385, 530, 495, 533)
page.number(360, 590, "1111")
check("a row whose digits touch does not cut the exercise short", page.rows(), ([], True))

# A long division: 532 : 4, with the first step.
page = Drawing()
page.number(400, 230, "133")
page.rule(380, 250, 520, 253)
page.rule(517, 250, 520, 310)
page.number(400, 300, "532")
page.number(550, 300, "4")
page.number(400, 370, "4")
page.rule(350, 353, 370, 356)
page.rule(380, 385, 425, 388)
page.number(400, 440, "13")
rows, left = page.rows()
check("a long division", (rows, left), ([[".133..", ".532:4", "\u22124....", ".13..."]], False))

# Tables and fractions have signs, rules and digits too.
page = Drawing()
for i in range(5):
    page.rule(300, 200 + 80 * i, 700, 203 + 80 * i)
    page.rule(300 + 100 * i, 200, 303 + 100 * i, 520)
for r in range(4):
    for c in range(4):
        page.number(350 + 100 * c, 255 + 80 * r, "1207"[c])
check("a table of numbers is no exercise and no news", page.rows(), ([], False))

page = Drawing()
for i in range(4):
    page.rule(300, 200 + 80 * i, 700, 203 + 80 * i)
    page.rule(300 + 133 * i, 200, 303 + 133 * i, 440)
page.number(340, 255, "32")
page.number(320, 335, "+5")
page.number(470, 335, "28")
check("nor is a sign in a table", page.rows(), ([], False))

page = Drawing()
for i, (upper, lower) in enumerate((("4", "7"), ("5", "12"), ("3", "10"), ("1", "2"))):
    x = 300 + 150 * i
    page.number(x, 300, upper)
    page.rule(x - 14, 312, x + 14 + 24 * (len(lower) - 1), 315)
    page.number(x, 352, lower, step=24)
check("fractions are no exercise and no news", page.rows(), ([], False))

page = Drawing()
page.lines.append(SimpleNamespace(box=(300, 200, 600, 240), text="שלום", conf=0.9))
check("a page of words", page.lift(), ([], None, False))

# Putting the tables back.
lines = [
    SimpleNamespace(box=(100, 100, 500, 130), text="First question", conf=0.9),
    SimpleNamespace(box=(100, 600, 500, 630), text="Second question", conf=0.9),
]
check(
    "each table follows the text above it",
    ocr_sums.insert(
        "First question\n\nSecond question", SimpleNamespace(lines=lines),
        [((200, 200, 400, 400), "|A|"), ((200, 700, 400, 900), "|B|")],
    ),
    "First question\n\n|A|\n\nSecond question\n\n|B|",
)

print("\nall passed" if not failed else f"\n{failed} failed")
sys.exit(bool(failed))
