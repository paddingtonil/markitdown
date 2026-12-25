"""
Tilted lettering and drawn noise on slides that are pictures.

A slide is not a page of a book: notes are pinned at an angle, a stamp leans,
and a drawing of a newspaper holds rows of strokes that only look like letters.
Indra straightens a page by one angle, so whatever leans another way was read as
nonsense or not at all, and the drawn rows came out as Latin "words".

`Reader` stands directly on Indra's line finder and line reader. It reads the
slide at several angles, keeps for each place the reading that is surest, and
leaves out what no angle reads with confidence. The lines are handed on as if
they had been level, so that reading order and layout work on them as usual.
"""

from __future__ import annotations

import math
import re

import numpy as np

import ocr_marks

_ANGLES = (-9, -6, -3, 3, 6, 9)
# A line read this surely as it stands is not tried at other angles.
_SETTLED = 0.97
# Below this a line is left out. On the slides measured, drawn rows of strokes
# reached 0.71 and always came out Latin; Hebrew that was right started at 0.72.
_KEEP = 0.8
_KEEP_HEBREW = 0.66
# One or two characters are more often a piece of a drawing than text, unless they
# are a number on a slide without drawn rows, or stand right beside a line of
# their own height (the `ii` of an answer).
_KEEP_SHORT = 0.97
_KEEP_NUMBER = 0.7
_KEEP_BESIDE = 0.5
# Two readings are of the same place when they share this much of the shorter one,
# and their middles are less than this part of a line apart. The lines of a stamp
# stand 0.8 of their height apart.
_SAME_PLACE = 0.4
_SAME_ROW = 0.45
# How much the reading of the level slide is preferred.
_AS_IT_STANDS = 1.08
# This many left-out lines that look like words are lettering, not a drawing.
_LETTERING = 3
_TICKS = 2
# Ticks and crosses, as the line reader sees them. As many as `_TICKS` are
# a table that says what it says in its marks, which are lost.
_TICK = re.compile(r"[XxVvYy✓✗√]")

# Stands for the table of marks while the layout is made.
_TABLE = "\U0001e8d0"
# A mark before a line, while the layout is made: a bullet and which mark it is.
# The order model knows a bullet as the start of an item; ticks it does not know,
# and it put the lines of a list out of order.
_ITEMS = {"\ue0d1": ocr_marks.TICK, "\ue0d2": ocr_marks.CROSS}
_ITEM = re.compile("(?:• ?)?([" + "".join(_ITEMS) + "])(?: ?•)?")

# How far a line of text may stand from its mark, in heights of the mark.
_MARK_GAP = 2.5
_HAS_LETTER = re.compile(r"[^\W\d_]")
_HEBREW = re.compile(r"[א-ת]")
_CHARACTER = re.compile(r"[^\W_]")

Line = tuple  # (box, (text, confidence, tokens), the angle it was read at)


def _worth(text: str, sure: float) -> float:
    """How much a reading says and how surely: a long line read well beats both
    a piece of it and the same line with a stroke of the drawing in it. `!` counts
    as a letter does, or its misreading as `ן` would be worth more."""
    return len(re.findall(r"[^\W_]|[!?]", text)) * max(0.0, sure - 0.6) ** 2


def is_text(text: str, sure: float) -> bool:
    size = len(_CHARACTER.findall(text))
    if size <= 2:
        return size > 0 and sure >= _KEEP_SHORT
    return sure >= (_KEEP_HEBREW if _HEBREW.search(text) else _KEEP)


def _is_settled(text: str, sure: float) -> bool:
    """One digit of a leaning title can be read very surely, and nothing else of it."""
    return sure >= _SETTLED and len(_CHARACTER.findall(text)) > 2


def _same_place(box, line: Line) -> bool:
    """Whether `box` stands on the line, followed along its own slope: the end of
    a long leaning line is as far from its middle row as the next line is."""
    other, _reading, degrees = line
    slope = math.radians(degrees)
    x = (box[0] + box[2] - other[0] - other[2]) / 2
    y = (box[1] + box[3] - other[1] - other[3]) / 2
    along, off = x * math.cos(slope) + y * math.sin(slope), y * math.cos(slope) - x * math.sin(slope)
    widths = box[2] - box[0], other[2] - other[0]
    return (
        abs(off) < _SAME_ROW * max(box[3] - box[1], other[3] - other[1])
        and sum(widths) / 2 - abs(along) > _SAME_PLACE * min(widths)
    )


def _is_number(text: str) -> bool:
    return re.fullmatch(r"[\d\s.,]*\d[\d\s.,]*", text) is not None


def _is_label(line: Line, kept: list[Line]) -> bool:
    (x0, y0, x1, y1), (text, sure, _tokens), degrees = line
    height = y1 - y0
    if not 0 < len(_CHARACTER.findall(text)) <= 3 or sure < _KEEP_BESIDE:
        return False
    return any(
        abs(y0 + y1 - box[1] - box[3]) < 0.5 * height
        and 0.5 < height / max(1.0, box[3] - box[1]) < 1.2
        and max(x0 - box[2], box[0] - x1) < 2.5 * height
        and abs(degrees - other) <= 3
        for box, _reading, other in kept
    )


def choose(lines: list[Line], level: int = 0) -> tuple[list[Line], list[Line]]:
    """(the best reading of each place, the lines left out). The first `level`
    lines were read on the slide as it stands; turning it blurs the small marks,
    so another reading has to be clearly surer."""
    kept: list[Line] = []
    left: list[Line] = []
    worth = [_worth(text, sure) * (_AS_IT_STANDS if i < level else 1) for i, (_box, (text, sure, _), _) in enumerate(lines)]
    for i in sorted(range(len(lines)), key=lambda i: -worth[i]):
        line = lines[i]
        if any(_same_place(line[0], other) for other in kept):
            continue
        if is_text(line[1][0], line[1][1]):
            kept.append(line)
        elif not any(_same_place(line[0], other) for other in left):
            left.append(line)
    noisy = lost_lettering([line[1][0] for line in left])
    # A number much higher than the lines is a drawing: a big `?` was read as 3.
    highest = 1.5 * float(np.median([line[0][3] - line[0][1] for line in kept])) if kept else math.inf
    small = [
        line for line in left
        if (
            not noisy and line[1][1] >= _KEEP_NUMBER and line[0][3] - line[0][1] <= highest
            if _is_number(line[1][0])
            else _is_label(line, kept)
        )
    ]
    for line in small:
        left.remove(line)
        kept.append(line)
    return kept, left


def with_marks(gray, kept: list[Line], left: list[Line], chars) -> tuple[list[Line], list[Line], bool]:
    """The lines with the ticks and crosses of the slide (ocr_marks.py) as lines
    of their own, in place of what the line reader made of them, and whether a
    table may have marks that are neither. `chars`: the reader's alphabet."""
    if not kept:
        return kept, left, False
    words = [line[0] for line in kept if len(_CHARACTER.findall(line[1][0])) > 2]
    height = float(np.median([line[0][3] - line[0][1] for line in kept]))
    found, others = ocr_marks.find(gray, height, words)
    if not any(kind == ocr_marks.TICK for _box, kind in found):
        # Beside a number it is the sign of multiplication.
        numbers = [line[0] for line in kept if _is_number(line[1][0])]
        found = [
            (box, "×" if any(n[1] < (box[1] + box[3]) / 2 < n[3] for n in numbers) else kind)
            for box, kind in found
        ]
    marks = [
        ([float(v) for v in box], (kind, 1.0, [(kind, (box[0] + box[2]) / 2)]), 0)
        for box, kind in found
    ]

    def is_mark(line: Line) -> bool:
        return len(_CHARACTER.findall(line[1][0])) <= 2 and any(_same_place(line[0], mark) for mark in marks)

    lines = [_without(line, marks, chars) for line in kept if not is_mark(line)]
    return lines + marks, [line for line in left if not is_mark(line)], others


def _characters(tokens: list, chars) -> list[tuple[str, float]]:
    return [(t if isinstance(t, str) else chars[t - 1], x) for t, x, *_ in tokens]


def _without(line: Line, marks: list[Line], chars) -> Line:
    """The line without what was read where a mark stands."""
    box, (text, sure, tokens), degrees = line
    inside = [
        mark for mark, _reading, _ in marks
        if box[1] < (mark[1] + mark[3]) / 2 < box[3] and mark[0] < box[2] and mark[2] > box[0]
    ]
    if not inside or not tokens:
        return line
    left, right = box[0], box[2]
    for mark in inside:
        if mark[0] + mark[2] < box[0] + box[2]:
            left = max(left, mark[2])
        else:
            right = min(right, mark[0])
    own = [token for token in _characters(tokens, chars) if left < token[1] < right]
    text = "".join(character for character, _x in own).strip()
    return (box, (text, sure, own), degrees) if text else line


def join_marks(lines: list[Line], chars) -> list[Line]:
    """The marks of a list, each written into the line of text it stands before."""
    marks = [line for line in lines if line[1][0] in (ocr_marks.TICK, ocr_marks.CROSS)]
    out = [line for line in lines if not any(line is mark for mark in marks)]
    for mark in marks:
        (x0, y0, x1, y1), (kind, *_), _ = mark

        def gap(line: Line) -> float:
            box = line[0]
            if not box[1] < (y0 + y1) / 2 < box[3] or not line[1][2] or not _HAS_LETTER.search(line[1][0]):
                return math.inf
            # Hebrew has its mark on the right, and other text on the left.
            away = x0 - box[2] if _HEBREW.search(line[1][0]) else box[0] - x1
            return away if away > -1.5 * (y1 - y0) else math.inf  # the mark may be in its box

        nearest = min(range(len(out)), key=lambda i: gap(out[i]), default=None)
        if nearest is None or gap(out[nearest]) > _MARK_GAP * (y1 - y0):
            out.append(mark)
            continue
        box, (text, sure, tokens), degrees = out[nearest]
        after = _HEBREW.search(text) is not None  # lines are in the order they are seen
        tokens = _characters(tokens, chars)
        # Right beside the text, wherever it is drawn: a gap is where lines are cut.
        step = 0.3 * (box[3] - box[1])
        edge, way = (tokens[-1][1], step) if after else (tokens[0][1], -step)
        sign = next(sign for sign, mark_kind in _ITEMS.items() if mark_kind == kind)
        joined = [(c, edge + (i + 1) * way) for i, c in enumerate(f" {sign} •")]
        item = "".join(c for c, _x in joined)
        out[nearest] = (
            [min(box[0], x0), box[1], max(box[2], x1), box[3]],
            (text + item if after else item[::-1] + text, sure, tokens + joined if after else joined[::-1] + tokens),
            degrees,
        )
    return out


def lost_lettering(texts: list[str]) -> bool:
    """Whether the lines left out are worth a warning: a single stroke is not."""
    words = sum(len(_CHARACTER.findall(text)) > 3 for text in texts)
    ticks = sum(bool(_TICK.fullmatch(text.strip())) for text in texts)
    return words >= _LETTERING or ticks >= _TICKS


def keep_titles(markdown: str, blocks: list[dict]) -> str:
    """The layout takes a title at the top of a slide for the running header of a
    book, and leaves those out."""
    lost = [
        " ".join(block["text"].split())
        for block in blocks
        if block["label"] == "Page-Header" and _HEBREW.search(block.get("text") or "")
    ]
    lost = [title for title in lost if title not in " ".join(markdown.split())]
    return "\n\n".join([f"## {title}" for title in lost] + [markdown]).strip()


def _level(box, degrees: float, shape) -> list[float]:
    """The box of a line found on the slide turned by `degrees`, on the slide
    itself: about the same middle, and as wide and high as the level line."""
    import cv2

    height, width = shape[:2]
    back = cv2.getRotationMatrix2D((width / 2, height / 2), -degrees, 1.0)
    x, y = back @ np.array([(box[0] + box[2]) / 2, (box[1] + box[3]) / 2, 1.0])
    across, down = (box[2] - box[0]) / 2, (box[3] - box[1]) / 2
    return [float(x - across), float(y - down), float(x + across), float(y + down)]


class Reader:
    def __init__(self, ocr) -> None:
        self._detect_all, self._recognize = ocr.detect_all, ocr.recognize
        self._ocr = ocr
        self._read: dict[tuple, tuple] = {}
        self.table = ""  # the table of ticks and crosses on the last slide
        self.left_out = False  # whether the last slide has lettering nobody could read
        ocr.detect_all, ocr.recognize, ocr.tilted = self.detect_all, self.recognize, self

    @staticmethod
    def _key(box) -> tuple:
        return tuple(round(float(v), 1) for v in box[:4])

    def detect_all(self, gray):
        from indra_ocr.pipeline import rotate_page

        boxes, pictures = self._detect_all(gray)
        self._read, self.left_out = {}, False
        lines = [
            ([float(v) for v in box[:4]], reading, 0)
            for box, reading in zip(boxes, self._recognize(gray, boxes) if len(boxes) else [])
        ]
        as_it_stands = len(lines)
        settled = [line for line in lines if _is_settled(*line[1][:2])]
        if len(settled) < len(lines) or not lines:
            for degrees in _ANGLES:
                turned = rotate_page(gray, degrees)
                found, _ = self._detect_all(turned)
                level = [_level(box, degrees, gray.shape) for box in found]
                open_ = [i for i, box in enumerate(level) if not any(_same_place(box, line) for line in settled)]
                if not open_:
                    continue
                for i, (text, sure, tokens) in zip(open_, self._recognize(turned, found[open_])):
                    # Lines are cut into cells by where their characters stand.
                    moved = (level[i][0] + level[i][2] - float(found[i][0]) - float(found[i][2])) / 2
                    lines.append((level[i], (text, sure, [(t[0], t[1] + moved, *t[2:]) for t in tokens]), degrees))
        kept, left = choose(lines, as_it_stands)
        kept, left, others = with_marks(gray, kept, left, self._ocr.vocab.chars)
        self.left_out = others or lost_lettering([line[1][0] for line in left])
        self.table = ""
        found = ocr_marks.lay_out(kept, self._decode, self._write)
        if found:
            own, self.table, (x0, y0, x1, _y1), missing = found
            self.left_out = self.left_out or missing
            taken = {id(line) for line in own}
            height = float(np.median([line[0][3] - line[0][1] for line in kept]))
            place = ([x0, y0, x1, y0 + height], (_TABLE, 1.0, [(_TABLE, (x0 + x1) / 2)]), 0)
            kept = [line for line in kept if id(line) not in taken] + [place]
        else:
            kept = join_marks(kept, self._ocr.vocab.chars)
        out = np.zeros((len(kept), boxes.shape[1] if boxes.ndim == 2 else 4), np.float32)
        for row, (box, reading, _degrees) in zip(out, kept):
            row[:4] = box
            self._read[self._key(row)] = reading
        return out, pictures

    def _decode(self, tokens: list) -> str:
        if tokens and isinstance(tokens[0][0], str):
            return "".join(token[0] for token in tokens)
        return self._ocr.vocab.decode([token[0] for token in tokens])

    @staticmethod
    def _write(line: Line) -> str:
        """The text of a line as it is read: Hebrew comes in the order it is seen."""
        from indra_ocr.rtl import flip

        _box, (text, _sure, _tokens), _degrees = line
        return flip(text).strip() if _HEBREW.search(text) else text.strip()

    def restore(self, markdown: str, table: str) -> str:
        """`markdown` with the table of the slide in its place."""
        if not table:
            return markdown
        if _TABLE not in markdown:
            return f"{markdown}\n\n{table}".strip()
        before, _, after = markdown.partition(_TABLE)
        before = re.sub(r"(?:^|\n)#+ *$", "", before)
        return "\n\n".join(part.strip() for part in (before, table, after) if part.strip())

    @staticmethod
    def show_marks(markdown: str) -> str:
        return _ITEM.sub(lambda found: _ITEMS[found.group(1)], markdown)

    def recognize(self, gray, boxes, *args, **options):
        known = [self._read.get(self._key(box)) for box in boxes]
        unknown = [i for i, reading in enumerate(known) if reading is None]
        if unknown:
            for i, reading in zip(unknown, self._recognize(gray, boxes[unknown], *args, **options)):
                known[i] = reading
        return known
