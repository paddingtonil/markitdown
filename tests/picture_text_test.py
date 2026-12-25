#!/usr/bin/env python3
"""A text inside a picture is noticed; a page of its own text, and a drawing, are not.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/picture_text_test.py"""
import ctypes
import sys
import tempfile
from pathlib import Path

import cv2
import numpy as np
import pypdfium2
import pypdfium2.raw as raw

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine"))
import picture_text  # noqa: E402


def picture(rows: int):
    image = np.full((900, 1200, 3), 255, np.uint8)
    for i in range(rows):
        cv2.putText(image, "a letter for the parents of the class", (40, 80 + 60 * i), cv2.FONT_HERSHEY_SIMPLEX, 1.2, (0, 0, 0), 3)
    return image


def pages(image, box=None, turn=0, typed=False) -> list[int]:
    from PIL import Image

    document = pypdfium2.PdfDocument.new()
    page = document.new_page(400, 600)
    bitmap = pypdfium2.PdfBitmap.from_pil(Image.fromarray(image))
    item = pypdfium2.PdfImage.new(document)
    item.set_bitmap(bitmap)
    item.set_matrix(pypdfium2.PdfMatrix().scale(360, 270).translate(20, 150))
    page.insert_obj(item)
    if typed:  # the same letters again, as text of the PDF, over an empty picture
        font = raw.FPDFText_LoadStandardFont(document, b"Helvetica")
        for i in range(8):
            line = raw.FPDFPageObj_CreateTextObj(document, font, 11)
            letters = ctypes.create_string_buffer("a letter for the parents of the class\0".encode("utf-16-le"))
            raw.FPDFText_SetText(line, ctypes.cast(letters, raw.FPDF_WIDESTRING))
            raw.FPDFPageObj_Transform(line, 1, 0, 0, 1, 60, 380 - 24 * i)
            raw.FPDFPage_InsertObject(page, line)
    page.gen_content()
    if box:
        page.set_cropbox(*box)
    page.set_rotation(turn)
    with tempfile.TemporaryDirectory() as folder:
        path = str(Path(folder) / "page.pdf")
        document.save(path)
        return picture_text.written_pages(path)


failures = []
CROP = (45, 60, 390, 560)
for name, image, want, options in (
    ("a letter inside a picture", picture(8), [1], {}),
    ("a caption is no text", picture(1), [], {}),
    ("an empty picture", picture(0), [], {}),
    ("the page's own text over a picture", picture(0), [], {"typed": True}),
    ("the same on a page that is cropped", picture(0), [], {"typed": True, "box": CROP}),
    ("and on one that is turned", picture(0), [], {"typed": True, "turn": 90}),
    ("a letter on a cropped page", picture(8), [1], {"box": (10, 60, 390, 560)}),
):
    got = pages(image, **options)
    print("PASS" if got == want else "FAIL", name, "" if got == want else got)
    failures += [name] * (got != want)

if failures:
    print(f"FAILED: {', '.join(failures)}")
    sys.exit(1)
print("ALL PASSED")
