"""
Finds the pages of a PDF whose text stands inside pictures.

A worksheet can be one picture under a typeset header, or several strips of a
scan on a page without text. Its few typeset words made such a page look read:
the result was the header alone, or nothing at all, and said nothing about it.

The letters the PDF itself holds are painted over in the page's image. Rows of
shapes the size of letters that are still there, inside a picture, are text that
only an OCR can give.
"""

from __future__ import annotations

from typing import Any

import numpy as np

_DPI = 110
# A picture smaller than this share of the page is an icon or a logo.
_PICTURE_SHARE = 0.02
# The heights of printed letters without their stems, in points.
_LETTER_HEIGHTS = (3.0, 16.0)
# Letters of one row, and rows (or letters in all) that make a text of it.
# A diagram has labels; a text has lines.
_ROW_LETTERS = 14
_ROWS = 3


def _on_image(page: Any, left: float, bottom: float, right: float, top: float) -> tuple:
    """
    A box of the PDF as (x0, y0, x1, y1) in points from the top left of the page
    as it is drawn. The page may be turned, and what is shown of it may begin
    anywhere: a textbook whose crop box starts at (28, 28) had its text painted
    over beside the letters, and the letters were read again as a picture.
    """
    import ctypes

    import pypdfium2.raw as raw

    width, height = page.get_size()
    fine = 100
    points = []
    for x, y in ((left, bottom), (right, top)):
        across, down = ctypes.c_int(), ctypes.c_int()
        raw.FPDF_PageToDevice(
            page, 0, 0, round(width * fine), round(height * fine), 0, x, y, across, down
        )
        points.append((across.value / fine, down.value / fine))
    (x0, y0), (x1, y1) = points
    return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)


def blank_own_text(page: Any, image: np.ndarray, scale: float) -> None:
    """Paints over the letters that the PDF holds as text, in place."""
    text = page.get_textpage()
    try:
        for i in range(text.count_chars()):
            # By what is drawn, not by the character: a font with a wrong map
            # has letters that the file calls spaces.
            left, bottom, right, top = text.get_charbox(i)
            if right - left < 0.05 and top - bottom < 0.05:
                continue
            left, top, right, bottom = _on_image(page, *text.get_charbox(i, loose=True))
            x0, x1 = int(left * scale) - 1, int(right * scale) + 2
            y0, y1 = int(top * scale) - 1, int(bottom * scale) + 2
            image[max(y0, 0):max(y1, 0), max(x0, 0):max(x1, 0)] = 255
    finally:
        text.close()


def _pictures(page: Any) -> list[tuple[float, float, float, float]]:
    """The pictures of the page as (x0, y0, x1, y1) in points from its top left."""
    import pypdfium2.raw as raw

    width, height = page.get_size()
    found = []
    for item in page.get_objects(filter=[raw.FPDF_PAGEOBJ_IMAGE], max_depth=4):
        left, top, right, bottom = _on_image(page, *(getattr(item, "get_bounds", None) or item.get_pos)())
        x0, x1 = max(left, 0), min(right, width)
        y0, y1 = max(top, 0), min(bottom, height)
        if x1 > x0 and y1 > y0 and (x1 - x0) * (y1 - y0) >= _PICTURE_SHARE * width * height:
            found.append((x0, y0, x1, y1))
    return found


def only_pictures(page: Any, image: np.ndarray, scale: float) -> np.ndarray:
    """The page's image with nothing left on it but its pictures."""
    image = np.array(image)
    blank_own_text(page, image, scale)
    inside = np.zeros(image.shape[:2], bool)
    for x0, y0, x1, y1 in _pictures(page):
        inside[int(y0 * scale):int(y1 * scale) + 1, int(x0 * scale):int(x1 * scale) + 1] = True
    image[~inside] = 255
    return image


def rows_in_pictures(page: Any) -> list[int]:
    """The number of letters in each row of text that stands in a picture."""
    import cv2

    if not _pictures(page):
        return []
    scale = _DPI / 72
    gray = page.render(scale=scale, grayscale=True).to_numpy()
    gray = np.array(gray[..., 0] if gray.ndim == 3 else gray)
    gray = only_pictures(page, gray, scale)
    # Darker than what is around it: text on a tinted panel counts too.
    around = cv2.blur(gray, (31, 31))
    ink = ((gray.astype(int) < around.astype(int) - 25) & (gray < 170)).astype(np.uint8)
    _n, _labels, stats, middles = cv2.connectedComponentsWithStats(ink, connectivity=8)
    low, high = (h * scale for h in _LETTER_HEIGHTS)
    letters = [
        (middle[1], x, x + w, h)
        for (x, _y, w, h, area), middle in list(zip(stats, middles))[1:]
        if low <= h <= high and 0.15 * h < w < 2.5 * h and area > 0.12 * w * h
    ]
    letters.sort()
    rows: list[list[tuple]] = []
    for letter in letters:
        for row in rows[-4:]:
            if abs(row[-1][0] - letter[0]) < 0.35 * min(row[-1][3], letter[3]):
                row.append(letter)
                break
        else:
            rows.append([letter])
    counts = []
    for row in rows:
        row.sort(key=lambda c: c[1])
        size = float(np.median([c[3] for c in row]))
        # A piece of the row without a gap wider than a few letters.
        run, best = 1, 1
        for a, b in zip(row, row[1:]):
            run = run + 1 if b[1] - a[2] < 2.5 * size else 1
            best = max(best, run)
        if best >= _ROW_LETTERS:
            counts.append(best)
    return counts


def is_text(rows: list[int]) -> bool:
    return len(rows) >= _ROWS


def written_pages(path: str, numbers: list[int] | None = None) -> list[int]:
    """The pages (all, or of `numbers`) with a text inside their pictures."""
    import pypdfium2

    document = pypdfium2.PdfDocument(path)
    found = []
    try:
        for number in numbers or range(1, len(document) + 1):
            page = document[number - 1]
            try:
                if is_text(rows_in_pictures(page)):
                    found.append(number)
            finally:
                page.close()
    finally:
        document.close()
    return found
