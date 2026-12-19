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
        for number, page in enumerate(pdf.pages, start=1):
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
    return [
        item
        for item in found
        if not _is_furniture(pages_of[item["hash"]], total, 4)
        and not _is_furniture(slots[_slot(item["bbox"])], total, max(4, total // 3))
    ]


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
    with pdfplumber.open(pdf_path) as pdf:
        for item, link in entries:
            words = pdf.pages[item["page"] - 1].extract_words()
            _x0, top, _x1, bottom = item["bbox"]
            above = sorted((w for w in words if w["bottom"] <= top + 2), key=lambda w: -w["bottom"])
            below = sorted((w for w in words if w["top"] >= bottom - 2), key=lambda w: w["top"])

            def neighbours(found) -> set[str]:
                return {k for k in (_word_key(w["text"]) for w in found[:_NEIGHBOUR_WORDS]) if k}

            above_keys, below_keys = neighbours(above), neighbours(below)
            spot = None
            if len(above_keys) >= _MIN_NEIGHBOUR_KEYS:
                spot = best(above_keys, lambda i: fences_after[i] % 2 == 0)
                if spot is not None:
                    after[spot].append(link)
            if spot is None and len(below_keys) >= _MIN_NEIGHBOUR_KEYS:
                spot = best(below_keys, lambda i: fences_before[i] % 2 == 0)
                if spot is not None:
                    before[spot].append(link)
            if spot is None:
                left.append((item, link))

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
