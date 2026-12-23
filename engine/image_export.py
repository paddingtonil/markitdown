"""
Export the pictures of a PDF to a folder, for a Markdown file that links to them.

A PDF repeats its decoration (a logo, a strip down the side) on page after page:
the same picture on a third of the pages of a long document is page furniture,
not content, and is left out; so are icons and whatever sits in a page's header
or footer band: only illustrations of the body of the text are kept. What remains is saved as PNG files named
`page-<n>-<k>.png` and listed in an "Images" section that the caller appends to
the Markdown, one `![](folder/file.png)` under a heading for its page.

Given the converted Markdown too, a picture goes into the text instead: after the
paragraph that holds the words printed just above it on the page (or before the
one that holds the words just below it). The paragraph is found by its words, not
by their order, because the converter has repaired visual-order Hebrew; a picture
whose neighbours cannot be found with confidence stays in the "Images" section.

Usage from the driver: `convert_driver.py --export-images <pdf> <folder>`.
"""
from __future__ import annotations

import hashlib
import re
from collections import defaultdict
from pathlib import Path
from typing import Any

import progress

# A picture smaller than this share of the page is an icon or a bullet.
_MIN_PAGE_SHARE = 0.004
# A picture whose shorter side is under this many points (about 2 cm) is an icon
# or a seal, not an illustration: a worksheet of small icons would drown the text.
_MIN_SHORT_SIDE = 60
# A picture whose middle lies in the top or bottom tenth of the page belongs to a
# running header or footer, not to the body of the text.
_HEADER_FOOTER_BAND = 0.10
# Pages are drawn at this scale before a picture is cut out: sharp enough to read.
_RENDER_SCALE = 2.0


# Drawings made of lines and shapes (a cube, squared paper, a diagram) are found on
# the page drawn without its text and pictures, at this scale.
_DRAWING_SCALE = 1.5
# The sides of a drawing, in points: smaller ones are bullets and icons.
_MIN_DRAWING_LONG = 40
_MIN_DRAWING_SHORT = 18
_MIN_LONE_DRAWING = 20
# Parts this close belong to one drawing; drawings side by side with no words
# between them (rabbits in a row) are one picture up to the second distance.
_PART_GAP = 7
_ROW_GAP = 40
_MAX_SHAPES = 3000
# Darker than this (0 black, 255 white) is ink.
_INK_BELOW = 205
# A shape without colour and nowhere darker than this is shading: the paper clips
# and tape of a designed page.
_SHADING_ABOVE = 90
# The same shape on this many pages is decoration.
_DECORATION_PAGES = 6


def _is_furniture(pages: set[int], total_pages: int, share: int) -> bool:
    """
    A picture that comes back on `share` or more pages of a long document.
    A short document (under 8 pages) has no furniture to tell from content.
    """
    return total_pages >= 8 and len(pages) >= share


def _slot(bbox: tuple[float, float, float, float]) -> tuple[int, int, int, int]:
    """Where and how large a picture is, to the nearest 4 points."""
    x0, top, x1, bottom = bbox
    return (round(x0 / 4), round(top / 4), round((x1 - x0) / 4), round((bottom - top) / 4))


def _gap(a, b) -> tuple[float, float]:
    """How far two boxes are apart, across and down; negative where they overlap."""
    return max(a[0], b[0]) - min(a[2], b[2]), max(a[1], b[1]) - min(a[3], b[3])


def _union(a, b) -> tuple[float, float, float, float]:
    return min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])


def _merge_boxes(boxes, belong) -> list[tuple[float, float, float, float]]:
    """Joins boxes for which `belong(a, b)` holds until none are left to join."""
    waiting = list(boxes)
    joined = True
    while joined:
        joined = False
        done = []
        while waiting:
            box = waiting.pop()
            grew = True
            while grew:
                grew = False
                rest = []
                for other in waiting:
                    if belong(box, other):
                        box = _union(box, other)
                        grew = joined = True
                    else:
                        rest.append(other)
                waiting = rest
            done.append(box)
        # A box that grew late can reach one that was finished before it.
        waiting = done
    return waiting


def _shapes_on_page(page: Any) -> list[tuple[tuple[float, float, float, float], bool, Any]]:
    """
    The connected shapes of a page without its text and pictures: a box in points,
    whether it is hollow (a frame: all its ink lies along its edges), and its look,
    to find the same shape elsewhere: None for a small one or for squared paper,
    which may well be on many pages without being decoration. `page` is a pypdfium2
    page and loses its text and pictures (in memory only).
    """
    import cv2
    import numpy as np
    import pypdfium2.raw as raw

    drawn = 0
    for item in list(page.get_objects(max_depth=1)):
        if item.type in (raw.FPDF_PAGEOBJ_TEXT, raw.FPDF_PAGEOBJ_IMAGE):
            page.remove_obj(item)
            item.close()  # no longer the page's: it must go before the document does
        else:
            drawn += 1
    if not drawn:
        return []
    image = page.render(scale=_DRAWING_SCALE).to_pil().convert("RGB")
    picture, colours = np.asarray(image.convert("L")), np.asarray(image).astype("int16")
    ink = (picture < _INK_BELOW).astype("uint8")
    count, labels, stats, _centres = cv2.connectedComponentsWithStats(ink, connectivity=8)
    shapes = []
    for number in range(1, count):
        left, top, width, height, area = (int(v) for v in stats[number])
        if area < 3:
            continue
        place = (slice(top, top + height), slice(left, left + width))
        if area > 60:
            own = labels[place] == number
            darkest = picture[place][own].min()
            colour = np.ptp(colours[place][own], axis=1).max() if darkest > _SHADING_ABOVE else 0
            if darkest > _SHADING_ABOVE and colour < 40:
                continue
        rim = max(4, round(0.08 * min(width, height)))
        inner = labels[top + rim : top + height - rim, left + rim : left + width - rim]
        hollow = inner.size > 0 and not (inner == number).any()
        box = tuple(v / _DRAWING_SCALE for v in (left, top, left + width, top + height))
        look = None
        if min(width, height) >= 12 * _DRAWING_SCALE:
            own = labels[place] == number
            if not _is_squared_paper(own):
                look = _look(own)
        shapes.append((box, hollow, look))
    return shapes


def _covered(box, other) -> float:
    """The share of `box` that lies in `other`."""
    across, down = _gap(box, other)
    return max(0.0, -across) * max(0.0, -down) / max(1.0, (box[2] - box[0]) * (box[3] - box[1]))


def _look(ink: Any) -> tuple[int, int, Any]:
    """What a shape looks like: its size in pixels and a small picture of it."""
    import cv2

    height, width = ink.shape
    return width, height, cv2.resize(ink.astype("float32"), (8, 8), interpolation=cv2.INTER_AREA)


def _same_look(a, b) -> bool:
    """The same shape, perhaps a fraction of a pixel away."""
    return (
        abs(a[0] - b[0]) <= 2
        and abs(a[1] - b[1]) <= 2
        and float(abs(a[2] - b[2]).mean()) < 0.06
    )


def _is_rule(box) -> bool:
    """A line to write on, a rule under a heading: long and thin."""
    width, height = box[2] - box[0], box[3] - box[1]
    return min(width, height) <= 2.5 and max(width, height) > 25


def _drawings(shapes, words, width: float, height: float) -> list[tuple[float, float, float, float]]:
    """
    The drawings among the shapes of a page. `words` are the words of the page as
    `(box, text)`. What holds words is a table, a frame or a coloured background,
    which the text already gives; a drawing has a few labels at most.
    """

    def middle_in(inner, outer) -> bool:
        x, y = (inner[0] + inner[2]) / 2, (inner[1] + inner[3]) / 2
        return outer[0] <= x <= outer[2] and outer[1] <= y <= outer[3]

    real = [box for box, text in words if sum(ch.isalpha() for ch in text) >= 2]
    heights = sorted(box[3] - box[1] for box in real)
    # Text this tall is a heading, and what is drawn around it is its banner.
    heading_height = 1.4 * heights[len(heights) // 2] if heights else 0.0

    def holds_text(box) -> bool:
        inside = [w for w in real if middle_in(w, box)]
        if not inside:
            return False
        area = max(1.0, (box[2] - box[0]) * (box[3] - box[1]))
        covered = sum((w[2] - w[0]) * (w[3] - w[1]) for w in inside) / area
        return (
            len(inside) >= 3
            or covered > 0.25
            or any(w[3] - w[1] >= heading_height for w in inside)
        )

    parts, frames = [], []
    for box, hollow, _look_key in shapes:
        w, h = box[2] - box[0], box[3] - box[1]
        # What runs off the page is its design.
        if box[0] <= 6 or box[1] <= 6 or box[2] >= width - 6 or box[3] >= height - 6:
            continue
        if _is_rule(box) or holds_text(box) or w > 0.9 * width or h > 0.8 * height:
            continue
        # A line down the margin.
        if h > 0.4 * height and w < 0.1 * width:
            continue
        (frames if hollow and w > 60 and h > 25 else parts).append(box)
    # A frame around part of a drawing is one of its lines (a square in a
    # pattern); an empty one is a place to write or draw in.
    parts += [f for f in frames if any(middle_in(p, f) for p in parts)]

    def near(a, b) -> bool:
        across, down = _gap(a, b)
        return across < _PART_GAP and down < _PART_GAP

    # The dashes of a dashed frame, straight, rounded or oval: small pieces that
    # together go round an empty middle.
    dashes = [p for p in parts if max(p[2] - p[0], p[3] - p[1]) <= 12]
    for ring in _merge_boxes(dashes, near):
        w, h = ring[2] - ring[0], ring[3] - ring[1]
        own = [p for p in dashes if middle_in(p, ring)]
        core = (ring[0] + 0.25 * w, ring[1] + 0.25 * h, ring[2] - 0.25 * w, ring[3] - 0.25 * h)
        if w > 40 and h > 18 and len(own) >= 12 and not any(middle_in(p, core) for p in own):
            parts = [p for p in parts if p not in own]

    def words_between(a, b) -> bool:
        both = _union(a, b)
        return any(
            middle_in(w, both) and not middle_in(w, a) and not middle_in(w, b) for w in real
        )

    found = _merge_boxes(parts, lambda a, b: near(a, b) and not words_between(a, b))
    found = [
        b
        for b in found
        if min(b[2] - b[0], b[3] - b[1]) >= 8 and not holds_text(b)
    ]

    def in_a_row(a, b) -> bool:
        across, down = _gap(a, b)
        shorter, taller = sorted((a[3] - a[1], b[3] - b[1]))
        return (
            across < _ROW_GAP
            and -down >= 0.5 * shorter
            and shorter >= 0.5 * taller
            and not words_between(a, b)
        )

    found = _merge_boxes(found, in_a_row)
    out = []
    for box in found:
        sides = sorted((box[2] - box[0], box[3] - box[1]))
        if sides[0] < _MIN_DRAWING_SHORT or sides[1] < _MIN_DRAWING_LONG:
            # A small one counts when it stands alone: a bullet has a number in it
            # or text right beside it.
            if sides[0] < _MIN_LONE_DRAWING or any(
                max(_gap(box, word_box)) < 14 for word_box, _text in words
            ):
                continue
        middle = (box[1] + box[3]) / 2
        if not _HEADER_FOOTER_BAND * height < middle < (1 - _HEADER_FOOTER_BAND) * height:
            continue
        # Its labels: a letter or a number beside it.
        for word_box, text in words:
            if len(text.strip(".():")) <= 2 and text.strip():
                across, down = _gap(box, word_box)
                if across < 14 and down < 14:
                    box = _union(box, word_box)
        out.append(tuple(box))
    return sorted(out, key=lambda box: (round(box[1]), -box[2]))


def find_content_images(pdf_path: str) -> list[dict[str, Any]]:
    """
    The pictures of a PDF that are content: `{"page", "index", "bbox", "hash"}`
    in page order, the page numbered from 1. Furniture, icons and
    pictures in a page's header or footer are left out.
    """
    import pdfplumber

    found: list[dict[str, Any]] = []
    pages_of: dict[str, set[int]] = defaultdict(set)
    with pdfplumber.open(pdf_path) as pdf:
        total = len(pdf.pages)
        for number, page in enumerate(progress.track("pictures", pdf.pages), start=1):
            page_area = page.width * page.height
            index = 0
            for image in page.images:
                width = image["x1"] - image["x0"]
                height = image["bottom"] - image["top"]
                if page_area <= 0 or width * height < _MIN_PAGE_SHARE * page_area:
                    continue
                if min(width, height) < _MIN_SHORT_SIDE:
                    continue
                middle = (image["top"] + image["bottom"]) / 2
                if not _HEADER_FOOTER_BAND * page.height < middle < (1 - _HEADER_FOOTER_BAND) * page.height:
                    continue
                # Placed off the page (a leftover of the layout program): nobody sees it.
                seen_w = min(image["x1"], page.width) - max(image["x0"], 0)
                seen_h = min(image["bottom"], page.height) - max(image["top"], 0)
                if seen_w <= 0 or seen_h <= 0 or seen_w * seen_h < 0.5 * width * height:
                    continue
                try:
                    digest = hashlib.md5(image["stream"].get_data()).hexdigest()
                except Exception:
                    digest = f"p{number}-{image['x0']:.0f}-{image['top']:.0f}"
                index += 1
                pages_of[digest].add(number)
                found.append(
                    {
                        "page": number,
                        "index": index,
                        "bbox": (image["x0"], image["top"], image["x1"], image["bottom"]),
                        "hash": digest,
                    }
                )
    # The same file on 4 or more pages, or a picture of the same size in the same
    # place on a third of the pages (a strip that is redrawn a little differently
    # on each page): decoration.
    slots: dict[tuple[int, int, int, int], set[int]] = defaultdict(set)
    for item in found:
        slots[_slot(item["bbox"])].add(item["page"])
    kept = [
        item
        for item in found
        if not _is_furniture(pages_of[item["hash"]], total, 4)
        and not _is_furniture(slots[_slot(item["bbox"])], total, max(4, total // 3))
    ]
    # Among all the pictures, not only those kept: a drawing on top of a strip that
    # was left out belongs to the strip.
    kept += _find_drawings(pdf_path, found)
    kept.sort(key=lambda item: (item["page"], item["index"]))
    return kept


def _is_squared_paper(ink: Any) -> bool:
    """Whether a cut-out holds only ruled lines, three or more each way."""
    rows, columns = ink.mean(axis=1) > 0.9, ink.mean(axis=0) > 0.9
    if min(rows.sum(), columns.sum()) < 3:
        return False
    between = ink[~rows][:, ~columns]
    return between.size > 0 and between.mean() < 0.02


def _find_drawings(pdf_path: str, images: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """
    The drawings of a PDF as items like those of its pictures. A drawing on top of
    a picture belongs to it and is not listed again.
    """
    import pdfplumber
    import pypdfium2 as pdfium

    shapes_of: dict[int, list] = {}
    document = pdfium.PdfDocument(pdf_path)
    try:
        total = len(document)
        for number in range(1, total + 1):
            page = document[number - 1]
            try:
                shapes = _shapes_on_page(page)
            finally:
                page.close()
            # Thousands of loose shapes are a map or a pattern behind the text.
            if shapes and len(shapes) <= _MAX_SHAPES:
                shapes_of[number] = shapes
    finally:
        document.close()

    # The pencil beside every exercise is decoration, like a picture that repeats.
    looks: list[tuple[Any, set[int]]] = []
    decoration: dict[int, set[int]] = {}
    for number, shapes in shapes_of.items():
        for _box, _hollow, look in shapes:
            if look:
                pages = next((pages for known, pages in looks if _same_look(known, look)), None)
                if pages is None:
                    pages = set()
                    looks.append((look, pages))
                pages.add(number)
                decoration[id(look)] = pages
    out: list[dict[str, Any]] = []
    with pdfplumber.open(pdf_path) as pdf:
        for number, shapes in shapes_of.items():
            shapes = [
                shape
                for shape in shapes
                if not (shape[2] and _is_furniture(decoration[id(shape[2])], total, _DECORATION_PAGES))
            ]
            # The two libraries can disagree on the pages of a damaged file.
            if not shapes or number > len(pdf.pages):
                continue
            page = pdf.pages[number - 1]
            words = [
                ((w["x0"], w["top"], w["x1"], w["bottom"]), w["text"])
                for w in page.extract_words()
            ]
            boxes = _drawings(shapes, words, float(page.width), float(page.height))
            page.close()
            pictures = [item["bbox"] for item in images if item["page"] == number]
            index = len(pictures)
            for box in boxes:
                if any(_covered(box, other) > 0.5 for other in pictures):
                    continue
                index += 1
                out.append(
                    {"page": number, "index": index, "bbox": box, "hash": f"p{number}-{index}", "drawing": True}
                )
    return out


def count_content_images(pdf_path: str) -> int:
    """How many pictures `export_images` would save."""
    try:
        return len(find_content_images(pdf_path))
    except Exception:
        return 0


def export_images(pdf_path: str, folder: str, markdown: str | None = None) -> dict[str, Any]:
    """
    Saves the content pictures of `pdf_path` into `folder` (made if missing) and
    returns `{"count": n, "section": "<Markdown>"}`. The section links each file
    by `<folder name>/<file>`, so it works beside the Markdown file in the
    folder that holds both.

    With `markdown`, the pictures that can be placed are put into it, and the
    result also has `"markdown"`: the whole text, and `"section"` holds only the
    pictures that found no place.
    """
    import pypdfium2 as pdfium

    images = find_content_images(pdf_path)
    out = Path(folder)
    if not images:
        return {"count": 0, "section": ""}
    out.mkdir(parents=True, exist_ok=True)

    document = pdfium.PdfDocument(pdf_path)
    by_page: dict[int, list[dict[str, Any]]] = defaultdict(list)
    for item in images:
        by_page[item["page"]].append(item)

    entries: list[tuple[dict[str, Any], str]] = []
    saved = 0
    for number in sorted(by_page):
        page = document[number - 1]
        bitmap = page.render(scale=_RENDER_SCALE).to_pil()
        for item in by_page[number]:
            x0, top, x1, bottom = (v * _RENDER_SCALE for v in item["bbox"])
            box = (
                max(0, int(x0)),
                max(0, int(top)),
                min(bitmap.width, int(x1) + 1),
                min(bitmap.height, int(bottom) + 1),
            )
            if box[2] <= box[0] or box[3] <= box[1]:
                continue
            name = f"page-{number}-{item['index']}.png"
            bitmap.crop(box).save(out / name)
            entries.append(
                (item, f"![Page {number}, picture {item['index']}]({_link(out.name)}/{name})")
            )
            saved += 1
    document.close()
    if not saved:
        return {"count": 0, "section": ""}

    result: dict[str, Any] = {"count": saved}
    left = entries
    if markdown is not None:
        markdown, left = _place_in_text(pdf_path, markdown, entries)
        result["markdown"] = markdown
    result["section"] = _section(left)
    return result


def _section(entries: list[tuple[dict[str, Any], str]]) -> str:
    """The "Images" section for pictures that have no place in the text."""
    if not entries:
        return ""
    lines = ["## Images", ""]
    page = None
    for item, link in entries:
        if item["page"] != page:
            page = item["page"]
            lines += [f"### Page {page}", ""]
        lines += [link, ""]
    return "\n".join(lines).rstrip() + "\n"


def _word_key(word: str) -> str | None:
    """
    A word as a key that survives the repairs of Hebrew: its letters sorted, so a
    word read in visual order (reversed) or with its points moved matches its
    repaired form. None for a word of one letter, which says nothing.
    """
    letters = re.sub(r"[\u0591-\u05c7]", "", word.lower())
    letters = re.sub(r"[\W_]", "", letters)
    return "".join(sorted(letters)) if len(letters) >= 2 else None


# Words read from the page next to a picture, and how much of them a paragraph
# must hold to be taken as its neighbour.
_NEIGHBOUR_WORDS = 25
_MIN_NEIGHBOUR_KEYS = 3
_MIN_NEIGHBOUR_SHARE = 0.5


def _best_block(keys: list[set[str]], wanted: set[str], allowed=lambda i: True) -> int | None:
    """
    The block that holds the most of `wanted`: at least half of it, or at least
    two fifths when no other block comes within a twentieth of it (blocks of one
    chapter share many words, so a near tie is not an answer).
    """
    scores = sorted(
        ((len(wanted & held) / len(wanted), -i) for i, held in enumerate(keys) if allowed(i)),
        reverse=True,
    )
    if not scores:
        return None
    top, runner_up = scores[0][0], scores[1][0] if len(scores) > 1 else 0.0
    if top >= _MIN_NEIGHBOUR_SHARE or (top >= 0.4 and top - runner_up >= 0.05):
        return -scores[0][1]
    return None


def _in_page_order(places: list[tuple[int, int]]) -> set[int]:
    """
    Which of `places`, each `(page, block)`, keep the order of the pages:
    the largest set in which no later page comes earlier in the text. The rest
    were put beside a paragraph of another chapter that has the same words.
    """
    order = sorted(range(len(places)), key=lambda k: places[k])
    best: list[tuple[int, int]] = []  # (length of the longest run ending here, the one before)
    for i, k in enumerate(order):
        run = max(
            ((best[j][0], j) for j in range(i) if places[order[j]][1] <= places[k][1]),
            default=(0, -1),
        )
        best.append((run[0] + 1, run[1]))
    kept: set[int] = set()
    i = max(range(len(best)), key=lambda k: best[k][0], default=-1)
    while i >= 0:
        kept.add(order[i])
        i = best[i][1]
    return kept


def _place_in_text(
    pdf_path: str, markdown: str, entries: list[tuple[dict[str, Any], str]]
) -> tuple[str, list[tuple[dict[str, Any], str]]]:
    """Puts each picture beside its neighbour paragraph; returns the text and the unplaced."""
    import pdfplumber

    blocks = markdown.split("\n\n")
    keys = [{k for k in map(_word_key, re.split(r"\s+", b)) if k} for b in blocks]
    # A paragraph inside a code fence is no place for a picture.
    fences_before = []
    count = 0
    for block in blocks:
        fences_before.append(count)
        count += sum(1 for line in block.splitlines() if line.lstrip().startswith("```"))
    fences_after = fences_before[1:] + [count]

    def best(wanted: set[str], allowed) -> int | None:
        return _best_block(keys, wanted, allowed)

    after: dict[int, list[str]] = defaultdict(list)
    before: dict[int, list[str]] = defaultdict(list)
    left: list[tuple[dict[str, Any], str]] = []
    wanted_of: list[tuple[set[str], set[str]]] = []

    def spot_for(number: int, first: int, last: int) -> tuple[int, bool] | None:
        """The block of a picture between two blocks, and whether it goes after it."""
        above_keys, below_keys = wanted_of[number]
        if len(above_keys) >= _MIN_NEIGHBOUR_KEYS:
            spot = best(above_keys, lambda i: first <= i <= last and fences_after[i] % 2 == 0)
            if spot is not None:
                return spot, True
        if len(below_keys) >= _MIN_NEIGHBOUR_KEYS:
            spot = best(below_keys, lambda i: first <= i <= last and fences_before[i] % 2 == 0)
            if spot is not None:
                return spot, False
        return None

    words_of: dict[int, list[dict[str, Any]]] = {}
    with pdfplumber.open(pdf_path) as pdf:
        for item, link in entries:
            if item["page"] not in words_of:
                words_of[item["page"]] = pdf.pages[item["page"] - 1].extract_words()
            words = words_of[item["page"]]
            _x0, top, _x1, bottom = item["bbox"]
            above = sorted((w for w in words if w["bottom"] <= top + 2), key=lambda w: -w["bottom"])
            below = sorted((w for w in words if w["top"] >= bottom - 2), key=lambda w: w["top"])

            def neighbours(found) -> set[str]:
                return {k for k in (_word_key(w["text"]) for w in found[:_NEIGHBOUR_WORDS]) if k}

            wanted_of.append((neighbours(above), neighbours(below)))

    spots = [spot_for(i, 0, len(blocks) - 1) for i in range(len(entries))]
    placed = [i for i, spot in enumerate(spots) if spot]
    kept = _in_page_order([(entries[i][0]["page"], spots[i][0]) for i in placed])
    sure = {placed[k] for k in kept}
    for i, (item, link) in enumerate(entries):
        spot = spots[i]
        if i not in sure:
            # Look again, only between the pictures of the pages before and after.
            page = item["page"]
            first = max((spots[k][0] for k in sure if entries[k][0]["page"] < page), default=0)
            last = min(
                (spots[k][0] for k in sure if entries[k][0]["page"] > page), default=len(blocks) - 1
            )
            spot = spot_for(i, first, last)
        if spot is None:
            left.append((item, link))
        else:
            (after if spot[1] else before)[spot[0]].append(link)

    if not after and not before:
        return markdown, left
    out: list[str] = []
    for i, block in enumerate(blocks):
        out.extend(before.get(i, []))
        out.append(block)
        out.extend(after.get(i, []))
    return "\n\n".join(out), left


def _link(folder_name: str) -> str:
    """A folder name as it goes into a Markdown link: spaces and brackets escaped."""
    return re.sub(r"[ ()\[\]]", lambda m: f"%{ord(m.group()):02X}", folder_name)
