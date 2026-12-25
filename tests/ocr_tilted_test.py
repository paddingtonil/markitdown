#!/usr/bin/env python3
"""
Leaning lettering and drawn noise on slides that are pictures (ocr_tilted.py).

    PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/ocr_tilted_test.py
"""
import math
import os
import sys
import tempfile
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, os.environ.get("ENGINE_DIR") or str(Path(__file__).resolve().parent.parent / "engine"))

import numpy as np

import ocr_tilted


def line(box, text, sure, degrees=0):
    return (box, (text, sure, []), degrees)


def texts(lines):
    return [found[1][0] for found in lines]


def test_the_surest_reading_of_a_place_is_kept():
    kept, _ = ocr_tilted.choose([
        line([100, 100, 500, 180], "ביטוי הדרכה", 0.72),
        line([110, 105, 490, 170], "ביטויי הדרכה", 0.99, -6),
        line([110, 105, 200, 170], "הדר", 1.0, -9),  # a piece of it, however sure
    ], 1)
    assert texts(kept) == ["ביטויי הדרכה"], kept


def test_the_level_slide_wins_a_near_tie():
    level = line([100, 100, 500, 180], "רגשות ותחושות!", 0.97)
    turned = line([100, 100, 500, 180], "רגשות ותחושותן", 0.98, 3)
    assert texts(ocr_tilted.choose([level, turned], 1)[0]) == ["רגשות ותחושות!"]


def test_the_lines_of_a_stamp_stay_apart():
    # Measured on a stamp that leans by 6 degrees: 71 dots apart, 85 to 95 high.
    kept, _ = ocr_tilted.choose([
        line([450, 205, 998, 300], "תיק חקירה 3:", 0.98, -6),
        line([444, 276, 1038, 371], "הטקסט המגמתי", 0.97, -6),
    ])
    assert len(kept) == 2, kept


def test_the_end_of_a_leaning_line_is_the_same_place():
    # 300 dots along a line that leans by 9 degrees, its row is 47 lower.
    x, y = 300 * math.cos(math.radians(9)), 300 * math.sin(math.radians(9))
    kept, _ = ocr_tilted.choose([
        line([0, 100, 800, 180], "מילות קריאה וציווי ועוד", 0.99, 9),
        line([350 + x, 100 + y, 450 + x, 180 + y], "וציווי", 0.98, 9),
    ])
    assert len(kept) == 1, kept


def test_drawn_rows_are_left_out_and_told():
    rows = [line([1300, 300 + 20 * n, 1500, 314 + 20 * n], "untien than sat voorth", 0.7) for n in range(4)]
    kept, left = ocr_tilted.choose([line([500, 100, 1100, 160], "להציג עמדה", 0.95), *rows], 5)
    assert texts(kept) == ["להציג עמדה"] and len(left) == 4, (kept, left)
    assert ocr_tilted.lost_lettering(texts(left))
    assert ocr_tilted.lost_lettering(["X", "✓"]), "the marks of a table are lost"
    assert not ocr_tilted.lost_lettering(["C", "(6)", "nor"]), "a drawing is not lettering"


def test_labels_and_numbers_are_kept():
    answer = line([965, 1290, 1767, 1332], "היא חיברה את אחד המחירים", 0.99)
    label = line([1841, 1288, 1881, 1330], "i", 0.6)
    price = line([1526, 561, 1652, 590], "86", 0.71)
    target = line([329, 483, 424, 580], "(C)", 0.69)
    question_mark = line([955, 520, 1062, 680], "3", 0.9)
    kept, _ = ocr_tilted.choose([answer, label, price, target, question_mark], 5)
    assert set(texts(kept)) == {"היא חיברה את אחד המחירים", "i", "86"}, kept
    rows = [line([1300, 300 + 20 * n, 1500, 314 + 20 * n], "untien than sat voorth", 0.7) for n in range(4)]
    kept, _ = ocr_tilted.choose([answer, price, line([1800, 1290, 1830, 1332], "3", 0.69), *rows], 7)
    assert texts(kept) == ["היא חיברה את אחד המחירים"], "digits among drawn rows are drawn too"


def test_a_title_taken_for_a_running_header_is_kept():
    blocks = [
        {"label": "Page-Header", "text": "תיק חקירה 3:\nהטקסט המגמתי"},
        {"label": "Page-Footer", "text": "NotebookLM"},
    ]
    assert ocr_tilted.keep_titles("גוף", blocks) == "## תיק חקירה 3: הטקסט המגמתי\n\nגוף"
    whole = "## תיק חקירה 3: הטקסט המגמתי\n\nגוף"
    assert ocr_tilted.keep_titles(whole, blocks) == whole


def test_a_leaning_line_is_read_at_its_own_angle():
    """The whole reader, over an OCR that can read a line only when it is level."""
    from indra_ocr.pipeline import rotate_page

    page = np.full((800, 1200), 255, np.uint8)
    page[130:170, 700:1000] = 0
    leaning = rotate_page(page, 6)  # read again when turned by -6

    def detect(gray):
        rows, columns = np.nonzero(gray < 128)
        return np.array([[columns.min(), rows.min(), columns.max(), rows.max(), 1.0]], np.float32), []

    def recognize(gray, boxes, *_a, **_k):
        level = boxes[0][3] - boxes[0][1] < 45
        middle = float(boxes[0][0] + boxes[0][2]) / 2
        return [("משפטים קצרים" if level else "D10", 0.99 if level else 0.58, [(5, middle)])]

    ocr = SimpleNamespace(vocab=SimpleNamespace(chars=[]), detect_all=detect, recognize=recognize)
    ocr_tilted.Reader(ocr)
    boxes, _ = ocr.detect_all(leaning)
    (text, _sure, tokens), = ocr.recognize(leaning, boxes)
    assert text == "משפטים קצרים", text
    rows, columns = np.nonzero(leaning < 128)
    middle = (columns.min() + columns.max()) / 2, (rows.min() + rows.max()) / 2
    assert abs((boxes[0][0] + boxes[0][2]) / 2 - middle[0]) < 5, boxes
    assert abs((boxes[0][1] + boxes[0][3]) / 2 - middle[1]) < 5, boxes
    assert abs(tokens[0][1] - middle[0]) < 5, "characters are placed on the slide, not on the turned one"


def test_one_sure_digit_does_not_settle_a_title():
    assert not ocr_tilted._is_settled("3", 0.99)
    assert ocr_tilted._is_settled("משפטים", 0.99)


def test_a_slide_reaches_the_ocr_dot_for_dot():
    import pptx
    import pypdfium2
    from PIL import Image
    import slide_pictures

    with tempfile.TemporaryDirectory() as folder:
        deck, drawn, dots = (os.path.join(folder, name) for name in ("d.pptx", "d.pdf", "p.png"))
        fine = np.indices((675, 1200)).sum(0) % 2 * 255
        Image.fromarray(fine.astype(np.uint8)).save(dots)
        presentation = pptx.Presentation()
        presentation.slide_width, presentation.slide_height = 16256000, 9144000
        slide = presentation.slides.add_slide(presentation.slide_layouts[6])
        slide.shapes.add_picture(dots, 0, 0, 16256000, 9144000)
        presentation.save(deck)
        slide_pictures.draw(deck, drawn)
        document = pypdfium2.PdfDocument(drawn)
        size = document[0].render(scale=200 / 72).to_pil().size
        document.close()
    assert size == (2400, 1350), size


if __name__ == "__main__":
    failed = 0
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            try:
                test()
                print("PASS", name)
            except Exception as error:
                failed += 1
                print("FAIL", name, "--", type(error).__name__, str(error)[:200])
    sys.exit(1 if failed else 0)
