"""
Text of presentation slides that are pictures.

A deck saved as pictures (or a screenshot on a slide) has no text of its own, so
the result was a list of image links that looked like a finished conversion.
Such slides are drawn into a PDF, one page each, which the offline OCR reads like
any scan; what it finds is put under the picture of its slide.

The slides are numbered in the order of the presentation, as the converter's
`<!-- Slide number: n -->` lines are.
"""

from __future__ import annotations

import io
import re
from typing import Any

# A slide with fewer words of its own than this says what it says in its pictures.
_OWN_WORDS = 3
# Pictures that all stand within less of the slide than this are an icon or a logo.
# Taken together: in handwriting every stroke is a small picture of its own.
_MIN_COVER = 0.03
# The width of a drawn slide, and dots to an inch. The OCR draws pages at the same
# density, so it sees these very dots: drawn anew at another, small letters blur.
_WIDTH = 2400
_DENSITY = 200
_WORD = re.compile(r"[^\W\d_]{2,}")
_WORD_OR_NUMBER = re.compile(r"[^\W\d_]{2,}|\d+")
_EXERCISE = re.compile(r"\d\s*[-+=×÷·:*/\u2212\u2013]")
_EMBED = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}embed"
_BLIP = "{http://schemas.openxmlformats.org/drawingml/2006/main}blip"

Box = tuple[float, float, float, float]  # left, top, width, height


def _own_text(shapes: Any) -> str:
    """Everything written on the slide, tables and charts' titles included."""
    return " ".join(
        node.text or "" for shape in shapes for node in shape._element.iter("{*}t")
    )


def _pictures(shapes: Any, place: Any = lambda box: box) -> list[tuple[Any, Box]]:
    """The shapes that hold a picture and where they stand, those in groups too."""
    found = []
    for shape in shapes:
        if None in (shape.left, shape.top, shape.width, shape.height):
            continue
        box = place((shape.left, shape.top, shape.width, shape.height))
        if hasattr(shape, "shapes"):
            # The shapes of a group are placed on a grid of the group's own.
            frame = shape._element.grpSpPr.find("{*}xfrm")
            origin = frame.find("{*}chOff") if frame is not None else None
            extent = frame.find("{*}chExt") if frame is not None else None
            if origin is None or extent is None:
                continue
            x, y = int(origin.get("x")), int(origin.get("y"))
            across = box[2] / (int(extent.get("cx")) or 1)
            down = box[3] / (int(extent.get("cy")) or 1)

            def inside(b, box=box, x=x, y=y, across=across, down=down):
                return (box[0] + (b[0] - x) * across, box[1] + (b[1] - y) * down,
                        b[2] * across, b[3] * down)

            found += _pictures(shape.shapes, inside)
        elif next(shape._element.iter(_BLIP), None) is not None:
            found.append((shape, box))
    return found


def _image(shape: Any) -> Any | None:
    """The picture of a shape as it is shown: cropped and turned. None for a
    format that cannot be drawn here (EMF, SVG)."""
    from PIL import Image

    blip = next(shape._element.iter(_BLIP))
    try:
        part = shape.part.related_part(blip.get(_EMBED))
        image = Image.open(io.BytesIO(part.blob)).convert("RGBA")
    except Exception:
        return None
    crop = [getattr(shape, f"crop_{side}", 0) or 0 for side in ("left", "top", "right", "bottom")]
    if any(crop) and all(0 <= c < 1 for c in crop) and crop[0] + crop[2] < 1 and crop[1] + crop[3] < 1:
        w, h = image.size
        image = image.crop((int(w * crop[0]), int(h * crop[1]),
                            max(int(w * (1 - crop[2])), 1 + int(w * crop[0])),
                            max(int(h * (1 - crop[3])), 1 + int(h * crop[1]))))
    return image


def draw(path: str, target: str) -> dict[int, bool]:
    """
    Draws the slides of `path` that are pictures into the PDF `target`, a page
    each. Returns their numbers, in the order of the pages, and for each whether
    the slide has next to nothing of its own: a slide with an exercise in digits
    may hold its question in a picture, but is not empty without it. No file is
    written when there are none.
    """
    import pptx
    from PIL import Image
    from markitdown.converters._pptx_converter import unwrap_alternate_content

    presentation = pptx.Presentation(path)
    width, height = presentation.slide_width, presentation.slide_height
    if not width or not height:
        return {}
    scale = _WIDTH / width
    slides, pages = {}, []
    for number, slide in enumerate(presentation.slides, start=1):
        unwrap_alternate_content(slide._element)
        own = _own_text(slide.shapes)
        if len(_WORD.findall(own)) >= _OWN_WORDS:
            continue
        page = Image.new("RGB", (_WIDTH, max(1, round(height * scale))), "white")
        boxes = []
        for shape, box in _pictures(slide.shapes):
            boxes.append(box)  # also of a picture that cannot be drawn: it is not read
            image = _image(shape)
            size = max(1, round(box[2] * scale)), max(1, round(box[3] * scale))
            if image is None or max(size) > 4 * _WIDTH:
                continue
            image = image.resize(size)
            middle = (box[0] + box[2] / 2) * scale, (box[1] + box[3] / 2) * scale
            if getattr(shape, "rotation", 0):
                image = image.rotate(-shape.rotation, expand=True)
            page.paste(
                image,
                (round(middle[0] - image.width / 2), round(middle[1] - image.height / 2)),
                image,
            )
        if not boxes:
            continue
        across = max(b[0] + b[2] for b in boxes) - min(b[0] for b in boxes)
        down = max(b[1] + b[3] for b in boxes) - min(b[1] for b in boxes)
        if across * down >= _MIN_COVER * width * height:
            slides[number] = (
                len(_WORD_OR_NUMBER.findall(own)) < _OWN_WORDS and not _EXERCISE.search(own)
            )
            pages.append(page)
    if pages:
        pages[0].save(
            target, "PDF", save_all=True, append_images=pages[1:],
            resolution=_DENSITY, quality=95, subsampling=0,
        )
    return slides


def insert(markdown: str, readings: dict[int, str]) -> str:
    """`markdown` with the text of each slide in `readings` after what the slide
    already has, and before its notes."""
    parts = re.split(r"(<!-- Slide number: (\d+) -->)", markdown)
    # [before, marker, number, body, marker, number, body, ...]
    out = [parts[0]]
    for marker, number, body in zip(parts[1::3], parts[2::3], parts[3::3]):
        text = readings.get(int(number), "").strip()
        if text:
            shown, notes, rest = body.partition("\n### Notes:\n")
            body = f"{shown.rstrip()}\n\n{text}\n\n{notes}{rest}"
        out += [marker, body]
    return "".join(out).strip()
