#!/usr/bin/env python3
"""
Ticks and crosses drawn on slides that are pictures (ocr_marks.py, ocr_tilted.py).

    PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/ocr_marks_test.py
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, os.environ.get("ENGINE_DIR") or str(Path(__file__).resolve().parent.parent / "engine"))

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import ocr_marks
import ocr_tilted
from ocr_marks import CROSS, TICK

_SIGNS = "/System/Library/Fonts/ZapfDingbats.ttf"
_LETTERS = "/System/Library/Fonts/Supplemental/Arial.ttf"
_COLUMNS, _ROWS = (900, 1300, 1700), (400, 550, 700, 850)


def slide(*drawn, paper=250):
    """A slide with (text, x, y, size, shade) drawn on it."""
    image = Image.new("L", (2400, 1350), paper)
    pen = ImageDraw.Draw(image)
    for text, x, y, size, shade in drawn:
        font = ImageFont.truetype(_SIGNS if text in "✓✔✗✘✖●★" else _LETTERS, size)
        pen.text((x, y), text, font=font, fill=shade, anchor="mm")
    return np.array(image)


def grid(rows, size=100, shade=110):
    signs = {"v": "✓", "x": "✗", "s": "★"}
    return [
        (signs[sign], x, y, size, shade)
        for y, row in zip(_ROWS, rows) for x, sign in zip(_COLUMNS, row) if sign != " "
    ]


def kinds(found):
    return "".join("v" if kind == TICK else "x" for _box, kind in sorted(found, key=lambda m: (round(m[0][1], -2), m[0][0])))


def line(text, x0, y, x1, height=60, tokens=None):
    tokens = tokens or [(c, x0 + (i + 0.5) * (x1 - x0) / len(text)) for i, c in enumerate(text)]
    return ([x0, y - height / 2, x1, y + height / 2], (text, 0.99, tokens), 0)


def marks(rows):
    return [
        ([x - 50, y - 50, x + 50, y + 50], ({"v": TICK, "x": CROSS}[sign], 1.0, [(sign, x)]), 0)
        for y, row in zip(_ROWS, rows) for x, sign in zip(_COLUMNS, row) if sign in "vx"
    ]


def lay_out(lines):
    return ocr_marks.lay_out(lines, lambda tokens: "".join(t[0] for t in tokens), lambda one: one[1][0])


def cells(html):
    return [row.replace("</td>", "").split("<td>")[1:] for row in html.split("</tr>")[:-1]]


HEADINGS = [line("Basic", 850, 280, 950), line("Standard", 1220, 280, 1380), line("Premium", 1620, 280, 1780)]
LABELS = [line(f"Label {c}", 300, y, 500) for c, y in zip("abcd", _ROWS)]


def test_marks_are_found_on_every_kind_of_slide():
    rows = ["vxv", "xvv"]
    for shade, paper in ((110, 250), (170, 250), (95, 45)):
        found, _ = ocr_marks.find(slide(*grid(rows, shade=shade), paper=paper), 50)
        assert kinds(found) == "vxvxvv", (shade, paper, kinds(found))


def test_white_marks_on_discs_are_found():
    discs = [("●", x, y, 130, 90) for y in _ROWS[:2] for x in _COLUMNS]
    heavy = [({"✓": "✔", "✗": "✖"}[s], x, y, 60, 255) for s, x, y, *_ in grid(["vxv", "xvv"])]
    assert kinds(ocr_marks.find(slide(*discs, *heavy), 50)[0]) == "vxvxvv"


def test_letters_and_digits_are_not_marks():
    for sign in "אבגדהוזחטיכלמנסעפצקרשתךםןףץVLJKNYZvykz0123456789+=*%?√":
        drawn = slide((sign, 1200, 700, 160, 30))
        rows, columns = np.where(drawn < 140)
        shape = drawn[rows.min() : rows.max() + 1, columns.min() : columns.max() + 1] < 140
        assert ocr_marks.classify(shape) is None, sign


def test_a_letter_inside_a_word_is_not_a_cross():
    # Alone, this letter has the shape of a cross.
    assert ocr_marks.find(slide(("x", 800, 400, 120, 30), ("x", 800, 700, 120, 30)), 50)[0]
    assert ocr_marks.find(slide(("oxo", 800, 400, 120, 30), ("oxo", 800, 700, 120, 30)), 50)[0] == []


def test_a_multiplication_sign_is_not_a_cross():
    drawn = slide(*[(s, x, y, 150, 0) for y in _ROWS[:3] for s, x in (("34", 600), ("×", 900), ("25", 1200))])
    kept = [line(n, x - 80, y, x + 80, 110) for y in _ROWS[:3] for n, x in (("34", 600), ("25", 1200))]
    lines, _, _ = ocr_tilted.with_marks(drawn, kept, [], [])
    assert [one[1][0] for one in lines].count("×") == 3 and CROSS not in [one[1][0] for one in lines], lines


def test_unknown_marks_in_a_table_are_reported():
    assert ocr_marks.find(slide(*grid(["sss", "sss", "sss"])), 50)[1]


def test_digits_of_fractions_and_stripes_are_not_reported():
    fractions = [(d, x, y, 75, 30) for d, y in (("1", 400), ("8", 520)) for x in (900, 1015, 1130, 1245)]
    assert not ocr_marks.find(slide(*fractions), 50)[1]
    assert not ocr_marks.find(slide(*grid(["ss", "ss"])), 50)[1]  # four shapes of a drawing
    striped = slide()
    for y in range(60, 1200, 190):
        striped[y : y + 80, :70] = striped[y : y + 80, -70:] = 20
    assert not ocr_marks.find(striped, 50)[1]


def test_the_table_is_written_with_its_labels_and_headings():
    lines = [*HEADINGS, *LABELS, *marks(["vxv", "xvv", "vvx", "xxv"])]
    own, html, _box, missing = lay_out(lines)
    assert not missing and len(own) == len(lines)
    assert cells(html) == [
        ["", "Basic", "Standard", "Premium"],
        ["Label a", TICK, CROSS, TICK], ["Label b", CROSS, TICK, TICK],
        ["Label c", TICK, TICK, CROSS], ["Label d", CROSS, CROSS, TICK],
    ], cells(html)


def test_headings_read_as_one_line_are_cut():
    tokens = [(c, x + 20 * i) for word, x in (("Basic", 860), ("Large", 1260), ("Extra", 1660)) for i, c in enumerate(word)]
    lines = [line("BasicLargeExtra", 850, 280, 1760, tokens=tokens), *marks(["vxv", "xvv", "vvx"])]
    assert cells(lay_out(lines)[1])[0] == ["Basic", "Large", "Extra"]


def test_a_hebrew_table_starts_on_the_right():
    lines = [*[line("תיוות", 1900, y, 2100) for y in _ROWS[:2]], *marks(["vvx", "xvx"])]
    assert cells(lay_out(lines)[1])[0] == ["תיוות", CROSS, TICK, TICK]


def test_marks_that_were_not_found_are_reported():
    whole = ["vxv", "xvv", "vvx", "xxv"]
    assert not lay_out([*HEADINGS, *LABELS, *marks(whole)])[3]
    for name, rows in {
        "a cell": ["vxv", "x v", "vvx", "xxv"],
        "the last row": whole[:3],
        "a row between": ["vxv", "xvv", "   ", "xxv"],
        "a column between": ["v v", "x v", "v x", "x v"],
        "the last column": [row[:2] for row in whole],
    }.items():
        assert lay_out([*HEADINGS, *LABELS, *marks(rows)])[3], name


def test_scattered_marks_are_not_a_table():
    apart = [([x, y, x + 90, y + 90], (TICK, 1.0, []), 0) for x, y in ((100, 100), (700, 350), (1300, 600), (1900, 850))]
    assert lay_out(apart) is None


def test_the_marks_of_a_list_stand_before_their_lines():
    def mark(kind, x, y):
        return ([x - 45, y - 45, x + 45, y + 45], (kind, 1.0, [(kind, x)]), 0)

    hebrew, english = ocr_tilted.join_marks(
        [line("תרתוכ יתבתכ", 1500, 400, 1850), line("Do not copy", 420, 700, 800), mark(TICK, 1930, 400), mark(CROSS, 340, 700)], []
    )
    # As a bullet, which the order model knows; lines are in the order they are seen.
    assert hebrew[1][0].endswith("•") and english[1][0].startswith("•"), (hebrew, english)
    assert ocr_tilted.Reader.show_marks(english[1][0]) == f"{CROSS} Do not copy"
    assert "".join(token[0] for token in english[1][2]) == english[1][0]


def test_what_was_read_for_a_mark_is_taken_out_of_its_line():
    tokens = [("7", 340), (" ", 390)] + [(c, 420 + 30 * i) for i, c in enumerate("Write")]
    found = ([290, 350, 385, 450], (TICK, 1.0, []), 0)
    assert ocr_tilted._without(line("7 Write", 300, 400, 580, tokens=tokens), [found], [])[1][0] == "Write"


if __name__ == "__main__":
    failed = 0
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            try:
                test()
                print("PASS", name)
            except Exception as error:
                failed += 1
                print("FAIL", name, "--", type(error).__name__, str(error)[:300])
    sys.exit(1 if failed else 0)
