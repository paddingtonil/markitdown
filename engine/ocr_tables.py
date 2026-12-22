"""
Ruled tables in pages read by Indra OCR, run in the OCR worker.

Indra builds a table from its text lines alone: every line of text becomes a
table row, so a cell of twenty lines became twenty rows with one filled cell.
The rules drawn on the page say where the cells are. This module finds them in
the page image and puts each line of text into the closed cell it stands in.
A table without closed cells keeps Indra's own reading. A table drawn inside a
cell, which Markdown cannot hold, follows the outer table; its cell names it.
"""

import html
import re
import statistics
from dataclasses import dataclass

_HEBREW = re.compile(r"[א-ת]")
_LETTER = re.compile(r"[^\W\d_]")
# Explicit checked-box glyphs, and a CJK character Indra has emitted for a
# checked box in Hebrew material. `区` is also a real Chinese character, so it
# must never be rewritten solely from its text on a non-RTL page.
_TICKED = re.compile(r"^[☒⊠]$")
_RTL_MISREAD_TICK = re.compile(r"^区$")
_BULLET = re.compile(r"^\s*[•●▪◦]")
# Indra's table is replaced when at least this share of its lines is in cells.
_MIN_INSIDE = 0.8


@dataclass
class Cell:
    x0: float
    y0: float
    x1: float
    y1: float
    frame: int  # the connected drawing of rules it belongs to

    def contains(self, x: float, y: float) -> bool:
        return self.x0 <= x <= self.x1 and self.y0 <= y <= self.y1

    @property
    def area(self) -> float:
        return (self.x1 - self.x0) * (self.y1 - self.y0)


class Recorder:
    """Keeps the line boxes and texts behind every table Indra writes."""

    def __init__(self) -> None:
        self.tables: list[tuple[str, list, list[str]]] = []
        self._inside = False

    def install(self) -> None:
        from indra_ocr import layout_post

        original = layout_post.table_html

        def table_html(boxes, texts):
            # `original` calls itself for a table below a title line.
            if self._inside:
                return original(boxes, texts)
            self._inside = True
            try:
                written = original(boxes, texts)
            finally:
                self._inside = False
            self.tables.append((written, [[float(v) for v in b[:4]] for b in boxes], list(texts)))
            return written

        layout_post.table_html = table_html


def find_cells(gray, line_height: float) -> list[Cell]:
    """The closed cells drawn on the page, of every table and frame."""
    import cv2
    import numpy as np

    dark = (gray < 170).astype(np.uint8)
    length = max(20, int(2 * line_height))

    def rules(across: tuple[int, int], along: tuple[int, int]):
        # Thickened first: the rule of a slightly tilted scan is a staircase.
        thick = cv2.dilate(dark, np.ones(across, np.uint8))
        return cv2.morphologyEx(thick, cv2.MORPH_OPEN, np.ones(along, np.uint8))

    horizontal = rules((3, 1), (1, length))
    vertical = rules((1, 3), (length, 1))
    # A black picture or a banner is not a rule.
    solid = cv2.morphologyEx(dark, cv2.MORPH_OPEN, np.ones((9, 9), np.uint8))
    mask = cv2.dilate(
        ((horizontal | vertical) & (1 - cv2.dilate(solid, np.ones((3, 3), np.uint8)))),
        np.ones((3, 3), np.uint8),
    )
    _, frame_of = cv2.connectedComponents(mask, connectivity=8)
    count, region_of, stats, _ = cv2.connectedComponentsWithStats(1 - mask, connectivity=4)
    page_height, page_width = gray.shape[:2]
    cells = []
    for index in range(1, count):
        x, y, width, height, area = (int(v) for v in stats[index])
        if width < line_height or height < 0.6 * line_height:
            continue
        if x == 0 or y == 0 or x + width == page_width or y + height == page_height:
            continue  # the page around the tables
        if area < 0.5 * width * height:
            # Not a rectangle, or a cell mostly covered by a table drawn inside it.
            region = (region_of[y : y + height, x : x + width] == index).astype(np.uint8)
            outlines, _ = cv2.findContours(region, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
            if sum(cv2.contourArea(line) for line in outlines) < 0.8 * width * height:
                continue
        frame = int(frame_of[y + height // 2, x - 1]) or int(frame_of[y - 1, x + width // 2])
        if frame:
            cells.append(Cell(x, y, x + width, y + height, frame))
    return cells


def _levels(values: list[float], tolerance: float) -> list[float]:
    """The distinct positions among `values`, in ascending order."""
    levels: list[float] = []
    for value in sorted(values):
        if not levels or value - levels[-1] > tolerance:
            levels.append(value)
    return levels


def _nearest(levels: list[float], value: float) -> int:
    return min(range(len(levels)), key=lambda i: abs(levels[i] - value))


def cell_text(cell: Cell, items: list[tuple[list[float], str]], rtl: bool) -> str:
    """
    The text of one cell. Lines that were wrapped are joined; a line that left
    room for the next one's first word ended there on purpose, and the next
    starts a line of its own (`<br>`).
    """
    height = statistics.median(box[3] - box[1] for box, _ in items)
    rows: list[list[tuple[list[float], str]]] = []
    for item in sorted(items, key=lambda i: i[0][1] + i[0][3]):
        middle = (item[0][1] + item[0][3]) / 2
        if rows and middle - (rows[-1][0][0][1] + rows[-1][0][0][3]) / 2 < 0.5 * height:
            rows[-1].append(item)
        else:
            rows.append([item])
    left = min(box[0] for box, _ in items)
    right = max(box[2] for box, _ in items)
    # A column narrower than its cell's padding suggests still has this room.
    room = max(right - left, (cell.x1 - cell.x0) - height)
    out = ""
    free = 0.0
    for row in rows:
        row.sort(key=lambda i: -i[0][2] if rtl else i[0][0])
        text = " ".join(t.strip() for _, t in row)
        start, end = min(b[0] for b, _ in row), max(b[2] for b, _ in row)
        first_word = (end - start) * (len(text.split(" ")[0]) + 1) / max(1, len(text))
        if out:
            own_line = free > 1.25 * first_word or _BULLET.match(text)
            out += "<br>" if own_line else " "
        out += html.escape(text, quote=False)
        # What is indented is not free: measured from the line's own start.
        free = room - (right - start if rtl else end - left)
    return out


def _table(cells: list[Cell], content: dict[int, list], rtl: bool, line_height: float) -> str:
    """HTML of one frame. `content`: cell index -> its (box, text) items."""
    tolerance = 0.5 * line_height
    tops = _levels([c.y0 for c in cells], tolerance)
    starts = _levels([-c.x1 if rtl else c.x0 for c in cells], tolerance)
    ends = _levels([-c.x0 if rtl else c.x1 for c in cells], tolerance)
    grid: dict[tuple[int, int], str] = {}
    title = ""
    for index, items in sorted(content.items()):
        cell = cells[index]
        row = _nearest(tops, cell.y0)
        column = _nearest(starts, -cell.x1 if rtl else cell.x0)
        text = cell_text(cell, items, rtl)
        if _TICKED.fullmatch(text) or (rtl and _RTL_MISREAD_TICK.fullmatch(text)):
            text = "X"
        last = _nearest(ends, -cell.x0 if rtl else cell.x1)
        if row == 0 and column == 0 and last == len(ends) - 1 and len(tops) > 2:
            title = text.replace("<br>", " ")  # one cell over the whole table
            continue
        if row <= 1 and last > column:
            # A heading over several columns stands over the one it names.
            middle = statistics.mean((box[0] + box[2]) / 2 for box, _ in items)
            middle = -middle if rtl else middle
            column = max(i for i, start in enumerate(starts) if i == column or start <= middle)
        grid[row, column] = f"{grid[row, column]} {text}" if (row, column) in grid else text
    rows = [r for r in range(len(tops)) if any((r, c) in grid for c in range(len(starts)))]
    out = [
        "<tr>" + "".join(f"<td>{grid.get((r, c), '')}</td>" for c in range(len(starts))) + "</tr>"
        for r in rows
    ]
    table = "<table>\n" + "\n".join(out) + "\n</table>" if out else ""
    return "\n\n".join(part for part in (html.unescape(title), table) if part)


def _on_page(boxes: list[list[float]], lines, width: float) -> list[list[float]]:
    """Indra mirrors the boxes of a right-to-left page before it builds its
    tables; here they are back where they stand on the page."""

    def hits(candidates: list[list[float]]) -> int:
        return sum(
            any(
                line.box[0] - 3 <= (b[0] + b[2]) / 2 <= line.box[2] + 3
                and abs((line.box[1] + line.box[3]) - (b[1] + b[3])) <= 4
                and line.box[0] - 3 <= b[0]
                and b[2] <= line.box[2] + 3
                for line in lines
            )
            for b in candidates
        )

    mirrored = [[width - b[2], b[1], width - b[0], b[3]] for b in boxes]
    return mirrored if hits(mirrored) > hits(boxes) else boxes


def _rule_missed(placed: list[tuple[int, int, list[float], str]], line_height: float) -> bool:
    """True when a cell holds two texts on one line, far apart: columns whose rule
    is too faint to be found."""
    by_cell: dict[tuple[int, int], list[list[float]]] = {}
    for frame, index, box, _ in placed:
        by_cell.setdefault((frame, index), []).append(box)
    for boxes in by_cell.values():
        boxes.sort()
        if any(
            b[0] - a[2] > 3 * line_height
            and abs((a[1] + a[3]) - (b[1] + b[3])) < line_height
            for i, a in enumerate(boxes)
            for b in boxes[i + 1 :]
            if not any(
                c is not a and c is not b and a[2] <= c[0] and c[2] <= b[0]
                and abs((a[1] + a[3]) - (c[1] + c[3])) < line_height
                for c in boxes
            )
        ):
            return True
    return False


def rebuild(gray, page, tables: list[tuple[str, list, list[str]]], markdown: str) -> str:
    """`markdown` with each of Indra's `tables` that is drawn with rules written
    cell by cell."""
    if not tables:
        return markdown
    heights = [line.box[3] - line.box[1] for line in page.lines]
    line_height = statistics.median(heights) if heights else 0
    if line_height <= 0:
        return markdown
    cells = find_cells(gray, line_height)
    frames: dict[int, list[Cell]] = {}
    for cell in cells:
        frames.setdefault(cell.frame, []).append(cell)
    tolerance = 0.5 * line_height
    # A frame of one column or one row is a box around text, not a table.
    frames = {
        frame: own
        for frame, own in frames.items()
        if len(_levels([c.x0 for c in own], tolerance)) >= 2
        and len(_levels([c.y0 for c in own], tolerance)) >= 2
    }
    if not frames:
        return markdown

    everything = " ".join(text for _, _, texts in tables for text in texts)
    rtl = len(_HEBREW.findall(everything)) > 0.5 * len(_LETTER.findall(everything))

    def cells_at(x: float, y: float) -> list[tuple[float, int, int]]:
        """(area, frame, index) of the cells around a point: more than one
        where a table is drawn inside a cell."""
        return [
            (own[i].area, frame, i)
            for frame, own in frames.items()
            for i in range(len(own))
            if own[i].contains(x, y)
        ]

    # Inner frame -> the frame and cell it is drawn in.
    parent: dict[int, tuple[int, int]] = {}
    for frame, own in frames.items():
        around = [
            found
            for found in cells_at((own[0].x0 + own[0].x1) / 2, (own[0].y0 + own[0].y1) / 2)
            if found[1] != frame and found[0] > own[0].area
        ]
        if around:
            parent[frame] = min(around)[1:]

    content: dict[int, dict[int, list]] = {}
    first_seen: dict[int, int] = {}
    outside: dict[int, list[str]] = {}
    for number, (_, boxes, texts) in enumerate(tables):
        placed, left_over = [], []
        for box, text in zip(_on_page(boxes, page.lines, gray.shape[1]), texts):
            if not text.strip():
                continue
            x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
            found = cells_at(x, y)
            if found:
                cell = frames[min(found)[1]][min(found)[2]]
                if box[0] < cell.x0 - line_height or box[2] > cell.x1 + line_height:
                    # Read across a rule: it belongs where it begins.
                    start = box[2] - tolerance if rtl else box[0] + tolerance
                    found = cells_at(start, y) or found
            if found:
                placed.append((*min(found)[1:], box, text))
            else:
                left_over.append(text)
        if not placed or len(placed) < _MIN_INSIDE * (len(placed) + len(left_over)):
            continue
        if _rule_missed(placed, line_height):
            continue
        outside[number] = left_over
        for frame, index, box, text in placed:
            content.setdefault(frame, {}).setdefault(index, []).append((box, text))
            first_seen.setdefault(frame, number)

    def position(frame: int) -> tuple[float, float]:
        own = frames[frame]
        return (
            round(min(c.y0 for c in own) / (2 * line_height)),
            -max(c.x1 for c in own) if rtl else min(c.x0 for c in own),
        )

    inner = sorted((f for f in content if f in parent and parent[f][0] in content), key=position)
    names = {
        frame: f"טבלה פנימית {n}" if rtl else f"Inner table {n}"
        for n, frame in enumerate(inner, start=1)
    }
    for frame in inner:
        outer, index = parent[frame]
        cell = frames[outer][index]
        middle = statistics.mean((min(c.y0 for c in frames[frame]), max(c.y1 for c in frames[frame])))
        left = cell.x1 - 4 * line_height if rtl else cell.x0
        box = [left, middle - line_height / 2, left + 4 * line_height, middle + line_height / 2]
        content[outer].setdefault(index, []).append((box, f"[{names[frame]}]"))

    def written(frame: int) -> list[str]:
        """The table, then those drawn inside its cells."""
        out = [f"[{names[frame]}]"] if frame in names else []
        out.append(_table(frames[frame], content[frame], rtl, line_height))
        for other in inner:
            if parent[other][0] == frame:
                out += written(other)
        return out

    for number, left_over in outside.items():
        parts = [text.strip() for text in left_over]
        for frame in sorted(
            (f for f in content if f not in names and first_seen[f] == number), key=position
        ):
            parts += written(frame)
        markdown = markdown.replace(tables[number][0], "\n\n".join(parts), 1)
    return re.sub(r"\n{3,}", "\n\n", markdown).strip()
