"""
Ticks and crosses drawn on slides that are pictures.

A comparison table says what it says with ✓ and ✗, and the line reader does not
know them: at best a cross came out as X and a tick as 7, and most were not found
at all. They are found here by their shape, for ocr_tilted.py, which hands them
to the layout as lines of one character.
"""

from __future__ import annotations

import numpy as np

TICK, CROSS = "✓", "✗"
Mark = tuple  # (box, TICK or CROSS)

# Darkness levels tried: a pale green is lighter than the ink of the text.
_LEVELS = (100, 140, 180)
# On a dark slide: how much lighter than the slide. Red on navy is 45 lighter.
_DARK_SLIDE = 110
_LIGHTER = (100, 50, 25)
_GRID = 24  # a shape is compared at this many points across and down
# A mark is this many times as high as a line of text, at the least and most.
_LOWEST, _HIGHEST = 0.5, 4.0
# Fewer marks than this may be a letter x or a stroke of a drawing.
_FEWEST = 2
# So many unknown shapes in rows and columns may be a table of other marks.
_GRID_OF = 6
# A mark has nothing beside it this near, in widths of its own. The letter alef is
# drawn much like a cross, but stands in a word.
_APART = 0.35
# Marks of one slide are drawn alike: this far from the usual size is another thing.
_ALIKE = 1.8


def classify(shape: np.ndarray) -> str | None:
    """What the shape (true where there is ink, cut to its own box) is, if it is
    a mark. Both are told by where there is no ink as much as by where there is."""
    import cv2

    height, width = shape.shape
    if not 0.6 < width / height < 1.8:
        return None
    size = _GRID
    grid = cv2.resize(shape.astype(np.float32), (size, size), interpolation=cv2.INTER_AREA) > 0.4
    third = size // 3

    def ink(rows: slice, columns: slice) -> float:
        return float(grid[rows, columns].mean())

    first, middle, last = slice(0, third), slice(third, 2 * third), slice(2 * third, size)
    corners = [ink(r, c) for r in (first, last) for c in (first, last)]
    # The ends of a cross drawn by hand curve away from its corners.
    if ink(middle, middle) > 0.6 and min(corners) > 0.08 and sum(corners) > 1.2:
        edge = max(2, size // 8)
        centre = slice(size // 2 - edge // 2 - 1, size // 2 + edge // 2 + 1)
        ends = slice(0, edge), slice(size - edge, size)
        gaps = [ink(e, centre) for e in ends] + [ink(centre, e) for e in ends]
        return CROSS if gaps[0] < 0.3 and max(gaps[1:]) < 0.2 else None  # the letter alef: 0.25 and more

    # A tick: down from the left to its foot, then up to the far right, higher
    # than it began. A V begins as high as it ends.
    inked = [np.flatnonzero(column) for column in grid.T]
    if any(len(rows) == 0 for rows in inked):
        return None
    if max(rows[-1] - rows[0] + 1 - len(rows) for rows in inked) > 2:
        return None  # two strokes above each other
    level = np.array([rows.mean() for rows in inked]) / size
    foot = int(level.argmax())
    if not 0.12 * size <= foot <= 0.55 * size:
        return None
    rise = level[foot:]
    if (
        level[foot] > 0.65
        and level[-1] < 0.22
        and 0.25 < level[0] < level[foot] - 0.08
        and (np.diff(rise) < 0.06).all()
        and ink(last, last) < 0.1
        and ink(first, first) < 0.1
    ):
        return TICK
    return None


def find(gray: np.ndarray, line_height: float, words: list | None = None) -> tuple[list[Mark], bool]:
    """The ticks and crosses on a slide whose lines of text are `line_height`
    high, and whether other small shapes stand in rows and columns as marks do.
    `words`: boxes of lines that were read; what stands in them is a letter, but
    for a tick at the end of a line (no letter has its shape) and a cross at the
    end of one that stands right above or below a tick."""
    import cv2

    found: list[Mark] = []
    strange: list = []
    beside_text: list = []
    slide = float(np.median(gray))
    if slide < _DARK_SLIDE:
        masks = [gray > slide + more for more in _LIGHTER]
    else:
        masks = [gray < level for level in _LEVELS] + [gray > 155]  # the last: white on a coloured disc
    for mask in masks:
        count, labels, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
        for index in range(1, count):
            x, y, width, height, area = (int(v) for v in stats[index])
            if not _LOWEST * line_height <= height <= _HIGHEST * line_height or area < 0.12 * width * height:
                continue
            if any(_covers(box, x + width / 2, y + height / 2) for box, _ in found):
                continue
            around = [box for box in words or () if _covers(box, x + width / 2, y + height / 2)]
            if any(min(x + width / 2 - box[0], box[2] - x - width / 2) > height for box in around):
                continue
            if not _stands_apart(mask, x, y, width, height):
                continue
            kind = classify(labels[y : y + height, x : x + width] == index)
            if around and kind != TICK:
                if kind:
                    beside_text.append([x, y, x + width, y + height])
                continue
            if kind:
                found.append(([x, y, x + width, y + height], kind))
            elif (
                0.75 < width / height < 1.8  # a digit is narrower
                and x > 0 and y > 0 and x + width < gray.shape[1] and y + height < gray.shape[0]
                and not any(_covers(box, x + width / 2, y + height / 2) for box in strange)
            ):
                strange.append([x, y, x + width, y + height])
    ticks = [box for box, kind in found if kind == TICK]
    for box in beside_text:
        in_line = any(abs(_middle(box)[0] - _middle(tick)[0]) < 0.5 * (tick[3] - tick[1]) for tick in ticks)
        if in_line and not any(_covers(other, *_middle(box)) for other, _ in found):
            found.append((box, CROSS))
    if found:
        usual = float(np.median([box[3] - box[1] for box, _ in found]))
        found = [m for m in found if usual / _ALIKE < m[0][3] - m[0][1] < usual * _ALIKE]
    strange = [box for box in strange if not any(_covers(box, *_middle(m[0])) or _covers(m[0], *_middle(box)) for m in found)]
    return found if len(found) >= _FEWEST else [], _in_a_grid(strange)


def _middle(box) -> tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def _in_a_grid(boxes: list) -> bool:
    """Whether at least `_GRID_OF` of the shapes, of about one size, fill rows and
    columns. Four are as often the digits of two fractions."""
    for box in boxes:
        height = box[3] - box[1]
        alike = [b for b in boxes if 0.75 < (b[3] - b[1]) / height < 1.33 and 0.6 < (b[2] - b[0]) / (box[2] - box[0]) < 1.67]
        if len(alike) < _GRID_OF:
            continue
        rows = _groups([_middle(b)[1] for b in alike], 0.5 * height)
        columns = _groups([_middle(b)[0] for b in alike], 0.5 * height)
        if len(rows) >= 2 and len(columns) >= 2 and len(alike) >= 0.7 * len(rows) * len(columns):
            return True
    return False


def _stands_apart(mask: np.ndarray, x: int, y: int, width: int, height: int) -> bool:
    room = max(2, int(_APART * width))
    left, right = mask[y : y + height, max(0, x - room) : x], mask[y : y + height, x + width : x + width + room]
    return left.sum() + right.sum() < 0.04 * room * height


def _covers(box, x: float, y: float) -> bool:
    return box[0] <= x <= box[2] and box[1] <= y <= box[3]


# --- the table the marks stand in ---

# The gap between two headings, in line heights between the middles of letters:
# about 0.7 inside a phrase, 1.3 and more between headings read as one line.
_HEADING_GAP = 1.0


def _groups(values: list[float], apart: float) -> list[float]:
    """The middles of the rows (or columns) that `values` fall into."""
    groups: list[list[float]] = []
    for value in sorted(values):
        if groups and value - sum(groups[-1]) / len(groups[-1]) <= apart:
            groups[-1].append(value)
        else:
            groups.append([value])
    return [sum(group) / len(group) for group in groups]


def _bands(middles: list[float]) -> list[tuple[float, float]]:
    """From where to where each row (or column) goes: halfway to the next."""
    edges = [(a + b) / 2 for a, b in zip(middles, middles[1:])]
    first, last = 2 * middles[0] - edges[0], 2 * middles[-1] - edges[-1]
    edges = [first, *edges, last]
    return list(zip(edges, edges[1:]))


def _band_of(bands: list[tuple[float, float]], value: float) -> int | None:
    return next((i for i, (start, end) in enumerate(bands) if start <= value < end), None)


def _cut(line: tuple, edges: list[float], decode) -> list[tuple]:
    """A line that runs over several columns, cut at the wide gaps near `edges`."""
    box, (_text, sure, tokens), degrees = line
    height = box[3] - box[1]
    places = [token[1] for token in tokens if token[0] != " " and decode([token]).strip()]
    cuts = [
        (a + b) / 2
        for a, b in zip(sorted(places), sorted(places)[1:])
        if b - a > _HEADING_GAP * height
        and any(a - height < edge < b + height for edge in edges)
    ]
    if not cuts:
        return [line]
    pieces = []
    for start, end in zip([-np.inf, *cuts], [*cuts, np.inf]):
        own = [token for token in tokens if start <= token[1] < end]
        at = [place for place in places if start <= place < end]
        text = decode(own).strip()
        pieces.append((
            [min(at) - 0.3 * height, box[1], max(at) + 0.3 * height, box[3]], (text, sure, own), degrees
        ))
    return pieces


def _skipped(middles: list[float], labels: list[float]) -> bool:
    """Whether a label stands halfway between two rows (or columns) that are
    further apart than the others, or the only two."""
    gaps = np.diff(middles)
    return any(
        (len(gaps) == 1 or gap > 1.6 * gaps.min()) and any(abs(label - start - gap / 2) < 0.2 * gap for label in labels)
        for start, gap in zip(middles, gaps)
    )


def lay_out(lines: list[tuple], decode, write) -> tuple[list[tuple], str, list[float], bool] | None:
    """
    The table that the marks among `lines` form: (its lines, its HTML, its box,
    whether a place for a mark is empty). None when they do not stand in rows and
    columns. The marks alone say where the cells are, so the table needs no rules.
    `decode` gives the text of tokens, and `write` that text as it is read.
    """
    import ocr_tables

    marks = [line for line in lines if line[1][0] in (TICK, CROSS)]
    if len(marks) < 4:
        return None
    size = float(np.median([box[3] - box[1] for box, *_ in marks]))

    rows = _groups([_middle(m[0])[1] for m in marks], 0.5 * size)
    columns = _groups([_middle(m[0])[0] for m in marks], 0.5 * size)
    if len(rows) < 2 or len(columns) < 2 or len(marks) < 0.5 * len(rows) * len(columns):
        return None
    down, across = _bands(rows), _bands(columns)
    taken = [(_band_of(down, _middle(m[0])[1]), _band_of(across, _middle(m[0])[0])) for m in marks]
    if len(set(taken)) < len(taken):
        return None
    top, left, right = down[0][0], across[0][0], across[-1][1]
    pitch = float(np.median([end - start for start, end in down]))

    grid: dict[tuple[int, int], list] = {}  # row -1: headings; column -1, len(columns): beside
    beside: dict[int, list] = {-1: [], len(columns): []}
    for line in lines:
        x, y = _middle(line[0])
        row = _band_of(down, y)
        if row is None:
            continue
        column = _band_of(across, x)
        if column is not None:
            grid.setdefault((row, column), []).append(line)
        else:
            beside[-1 if x < left else len(columns)].append((row, line))
    spans = {i: band for i, band in enumerate(across)}
    for side, found in beside.items():
        # Labels: beside most rows. A note next to the table is beside one or two.
        if len({row for row, _ in found}) >= 0.6 * len(rows):
            for row, line in found:
                grid.setdefault((row, side), []).append(line)
            edges = [line[0] for _, line in found]
            spans[side] = (min(b[0] for b in edges), left) if side < 0 else (right, max(b[2] for b in edges))

    above = [line for line in lines if top - pitch < _middle(line[0])[1] < top]
    inner = [start for start, _ in across] + [right]
    pieces = [(line, piece) for line in above for piece in _cut(line, inner, decode)]
    placed = [
        (line, piece, next((c for c, (a, b) in spans.items() if a <= _middle(piece[0])[0] < b), None))
        for line, piece in pieces
    ]
    headed = {c for _, _, c in placed if c is not None and 0 <= c < len(columns)}
    if len(headed) == len(columns) and all(c is not None for _, _, c in placed):
        for _line, piece, column in placed:
            grid.setdefault((-1, column), []).append(piece)
        used = {id(line) for line in above}
    else:
        used = set()

    used |= {id(line) for (row, _), own in grid.items() if row >= 0 for line in own}
    own_lines = [line for line in lines if id(line) in used]
    text = " ".join(line[1][0] for line in own_lines)
    rtl = len(ocr_tables._HEBREW.findall(text)) > 0.5 * len(ocr_tables._LETTER.findall(text))
    order = sorted(spans, reverse=rtl)
    heading = any(row < 0 for row, _ in grid)
    out = []
    for row in range(-1 if heading else 0, len(rows)):
        cells = []
        for column in order:
            items = [(line[0], write(line)) for line in grid.get((row, column), [])]
            cell = ocr_tables.Cell(spans[column][0], 0, spans[column][1], 0, 1)
            cells.append(ocr_tables.cell_text(cell, items, rtl) if items else "")
        out.append("<tr>" + "".join(f"<td>{cell}</td>" for cell in cells) + "</tr>")
    boxes = np.array([line[0] for line in own_lines])
    box = [float(v) for v in (*boxes[:, :2].min(0), *boxes[:, 2:].max(0))]
    # Rows and columns whose marks were not found: a label in a wide gap or one row
    # above or below the table, a heading beside it.
    outside = [
        line for line in lines
        if id(line) not in used
        and any(side in spans and spans[side][0] <= _middle(line[0])[0] < spans[side][1] for side in beside)
        and 0.8 * pitch < min(abs(_middle(line[0])[1] - rows[0]), abs(_middle(line[0])[1] - rows[-1])) < 1.2 * pitch
    ]
    missing = (
        any((r, c) not in grid for r in range(len(rows)) for c in range(len(columns)))
        or _skipped(rows, [_middle(line[0])[1] for (_r, c), own in grid.items() if c in beside for line in own])
        or _skipped(columns, [_middle(piece[0])[0] for _line, piece, _c in placed])
        or bool(outside)
        or (len(headed) == len(columns) and any(c is None for _, _, c in placed))
    )
    return own_lines, "<table>\n" + "\n".join(out) + "\n</table>", box, missing
