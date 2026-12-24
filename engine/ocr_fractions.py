"""
Fractions with one number above the other, for Indra OCR (used by ocr_pages.py).

Indra reads a line of text at a time, and a fraction is two lines high: it
returned `-` for a quarter, nothing at all, or 42 for four and a half, all with
high confidence, and a line of several fractions came out empty. Its reading of
one number cut out alone is right.

So each fraction is found on the page image and its two numbers are read apart.
On a copy of the page only the upper number is left, moved down to the level of
the line. Indra reads that as an ordinary line, and since it knows where on the
page each character stands, the number there is replaced by `1/4`. This happens
before the layout is worked out, so tables, lists and the order of Hebrew lines
need nothing of their own.
"""

import re

import numpy as np

_SURE = 0.8
_NUMBER = re.compile(r"\d{1,4}")
_NO_SPACE_BESIDE = set(" .,;:)(-")
_HEBREW = re.compile("[\u05d0-\u05ea]")
# "1. 1/6 of" on a Hebrew line, as it stands from left to right: `fo 1/6 .1`.
_NUMBERED = re.compile(r"((?<!\d)\. *)?((?:\d+ )?\d+/\d+) *([.()])(\d{1,2})(?![\d/]|[.,]\d)")


def find(gray, scale: float) -> tuple[list[tuple], int]:
    """
    (fractions, incomplete) on the page. A fraction is (bar, upper number, lower
    number), each a box in pixels. `incomplete` counts those with an empty frame
    for one of the numbers, which the reader is to fill in. `scale` is the pixels
    to a point. Two levels of ink are tried: a pale bar is missing from the dark
    one, and on a shaded ground blurred digits run into the bar in the pale one.
    """
    kept: list[tuple] = []
    for darkness in (200, 140):
        for whole, bar, *numbers in _find(gray, scale, darkness):
            x, y = (bar[0] + bar[2]) / 2, (bar[1] + bar[3]) / 2
            same = [
                i
                for i, (_whole, other, *_numbers) in enumerate(kept)
                if other[0] <= x <= other[2] and abs((other[1] + other[3]) / 2 - y) <= 3 * scale
            ]
            if not same:
                kept.append((whole, bar, *numbers))
            elif whole and not kept[same[0]][0]:
                kept[same[0]] = (whole, bar, *numbers)
    fractions = [found[1:] for found in kept if found[0]]
    return fractions, len(kept) - len(fractions)


def _find(gray, scale: float, darkness: int) -> list[tuple]:
    """(complete, bar, upper number, lower number) of the fractions at one level
    of ink. The numbers stand alone: over a dash in running text there are more
    letters."""
    import cv2

    ink = (gray < darkness).astype(np.uint8)
    _count, _labels, stats, _centres = cv2.connectedComponentsWithStats(ink, connectivity=8)
    boxes = stats[1:, :4].astype(float) / scale  # left, top, width, height
    left, top, width, height = boxes.T
    right, bottom = left + width, top + height
    middle, level = left + width / 2, top + height / 2
    digit = (height >= 4) & (height <= 14) & (width >= 1) & (width <= 12)
    frame = (height >= 10) & (height <= 30) & (width >= 12) & (width <= 30)

    def alone(number, bar) -> bool:
        beside = digit & (level > top[number].min()) & (level < bottom[number].max())
        near = (left < right[bar] + 3) & (right > left[bar] - 3)
        return not (beside & near & ~number).any()

    def outline(number) -> list[float]:
        return [
            scale * edge
            for edge in (left[number].min(), top[number].min(), right[number].max(), bottom[number].max())
        ]

    fractions = []
    for i in np.flatnonzero((height <= 2) & (width >= 4) & (width <= 24) & (width >= 3 * height)):
        within = (middle > left[i] - 1) & (middle < right[i] + 1)
        over = within & (bottom <= top[i] + 0.5) & (top[i] - bottom <= 6.5)
        under = within & (top >= bottom[i] - 0.5) & (top - bottom[i] <= 6.5)
        above, below = over & digit, under & digit
        upper = above.any() and alone(above, i)
        lower = below.any() and alone(below, i)
        bar = np.zeros(len(boxes), bool)
        bar[i] = True
        if upper and lower:
            fractions.append((True, outline(bar), outline(above), outline(below)))
        elif (upper and (under & frame).any()) or (lower and (over & frame).any()):
            fractions.append((False, outline(bar)))
    return fractions


class Reading:
    """What was found on one page image."""

    def __init__(self, gray=None) -> None:
        self.page = self.painted = gray
        self.written: list[tuple] = []  # (left, top, right, bottom, "1/4")
        self.shown = 0  # fractions on the page, complete or not
        self.unsure = 0  # of those written, how many stand on a doubtful spot


class Reader:
    """Wraps the line finder and the line reader of an Indra pipeline. `reading`
    belongs to the last page image; a page tried at several turns has several."""

    def __init__(self, ocr) -> None:
        self.scale: float | None = None  # pixels to a point; None: not in use
        self.reading = Reading()
        self._ocr = ocr
        self._detect_all, self._recognize = ocr.detect_all, ocr.recognize
        ocr.detect_all, ocr.recognize, ocr.fractions = self.detect_all, self.recognize, self

    def detect_all(self, gray):
        self.reading = Reading(gray)
        if self.scale:
            self._prepare(gray)
        if not self.reading.written:
            return self._detect_all(gray)
        boxes, pictures = self._detect_all(self.reading.painted)
        missed = [f[:4] for f in self.reading.written if not any(self._holds(box, f) for box in boxes)]
        if missed:
            wide = np.zeros((len(missed), boxes.shape[1]), np.float32)
            wide[:, :4] = missed
            boxes = np.concatenate([boxes, wide]).astype(np.float32)
        return boxes, pictures

    @staticmethod
    def _holds(line, box) -> bool:
        x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
        return line[0] <= x <= line[2] and line[1] <= y <= line[3]

    def _prepare(self, gray) -> None:
        fractions, incomplete = find(gray, self.scale)
        self.reading.shown = len(fractions) + incomplete
        if not fractions:
            return
        pad = np.array([-2, -1.5, 2, 1.5]) * self.scale
        numbers = np.array([number for _bar, *pair in fractions for number in pair])
        crops = (numbers + pad).astype(np.float32)
        found = self._recognize(gray, crops)
        # A bar that touches the crop can spoil the number beside it. Those not
        # read are tried again without the bars; for all, that reads some worse.
        again = [i for i, (text, sure, _) in enumerate(found) if sure < _SURE or not _NUMBER.fullmatch(text.strip())]
        if again:
            bare = gray.copy()
            for (x0, y0, x1, y1), *_pair in fractions:
                x0, y0, x1, y1 = max(0, int(x0) - 1), max(0, int(y0) - 1), int(x1) + 2, int(y1) + 1
                bare[y0:y1, x0:x1] = np.median(gray[max(0, y0 - 20):y1 + 20, max(0, x0 - 20):x1 + 20])
            for i, line in zip(again, self._recognize(bare, crops[again])):
                found[i] = line
        painted = gray.copy()
        height, width = gray.shape[:2]
        for i, (bar, upper, lower) in enumerate(fractions):
            (top_text, top_sure, _), (low_text, low_sure, _) = found[2 * i : 2 * i + 2]
            top_text, low_text = top_text.strip(), low_text.strip()
            if (
                min(top_sure, low_sure) < _SURE
                or not _NUMBER.fullmatch(top_text)
                or not _NUMBER.fullmatch(low_text)
                or int(low_text) < 2
            ):
                continue  # stays as it is, and is counted as lost
            u0, v0 = max(0, int(upper[0]) - 1), max(0, int(upper[1]) - 1)
            number = gray[v0 : int(upper[3]) + 2, u0 : int(upper[2]) + 2].copy()
            x0 = max(0, int(min(bar[0], upper[0], lower[0])) - 2)
            x1 = min(width, int(max(bar[2], upper[2], lower[2])) + 3)
            painted[max(0, int(upper[1]) - 2) : int(lower[3]) + 3, x0:x1] = 255
            y0 = int((bar[1] + bar[3]) / 2 - number.shape[0] / 2)
            y0 = min(max(0, y0), height - number.shape[0])
            painted[y0 : y0 + number.shape[0], u0 : u0 + number.shape[1]] = number
            self.reading.written.append((x0, y0, x1, y0 + number.shape[0], f"{top_text}/{low_text}"))
        self.reading.painted = painted

    def recognize(self, gray, boxes, *args, **options):
        same = gray is self.reading.page or (
            bool(self.reading.written) and np.array_equal(gray, self.reading.page)
        )
        if not same or not self.reading.written or not len(boxes):
            return self._recognize(gray, boxes, *args, **options)
        inside = [[f for f in self.reading.written if self._holds(box, f)] for box in boxes]
        out = self._recognize(self.reading.painted, boxes, *args, **options)
        chosen = [i for i, found in enumerate(inside) if found]
        if chosen:
            # A formula reader returns the whole line as one piece, without places.
            formulas, self._ocr.math = getattr(self._ocr, "math", None), None
            try:
                lines = self._recognize(self.reading.painted, boxes[chosen], *args, **options)
            finally:
                self._ocr.math = formulas
            letters = [c for text, *_ in out for c in text if c.isalpha()]
            hebrew = 2 * sum(bool(_HEBREW.match(c)) for c in letters) > len(letters)
            for i, line in zip(chosen, lines):
                out[i] = self._insert(line, inside[i], hebrew)
        return out

    def _insert(self, line, fractions, hebrew: bool) -> tuple[str, float, list]:
        _text, sure, tokens = line
        chars = self._ocr.vocab.chars
        tokens = [(t if isinstance(t, str) else chars[t - 1], x) for t, x, *_ in tokens]
        for x0, y0, x1, y1, fraction in fractions:
            place = self._place(tokens, fraction.split("/")[0], (x0 + x1) / 2)
            if place:
                before, after = tokens[: place[0]], tokens[place[1] :]
            else:
                self.reading.unsure += 1
                before = [token for token in tokens if token[1] < x0]
                after = [token for token in tokens if token[1] > x1]
            if self._unread_mark(before, x0, y0, y1):
                self.reading.unsure += 1
            step = (x1 - x0) / len(fraction)
            new = [(c, x0 + (i + 0.5) * step) for i, c in enumerate(fraction)]
            if before and before[-1][0] not in _NO_SPACE_BESIDE:
                new.insert(0, (" ", x0))
            if after and after[0][0] not in _NO_SPACE_BESIDE:
                new.append((" ", x1))
            tokens = before + new + after
        if hebrew:
            tokens = _number_first(tokens)
        # The numbers are sure even where the rest of the line is not.
        return "".join(t for t, _x in tokens), max(sure, _SURE), tokens

    def _place(self, tokens, number: str, middle: float) -> tuple[int, int] | None:
        """Where in the line the upper number was read. A digit's place is known
        to about half a digit, and in `3 1/6` the 3 can seem to be over the bar,
        so the number itself is looked for. No digit follows a fraction directly."""
        text = "".join(t if len(t) == 1 else "?" for t, _x in tokens)
        found = []
        for match in re.finditer(f"(?={number}(?!\\d))", text):
            a, b = match.start(), match.start() + len(number)
            away = abs(sum(x for _t, x in tokens[a:b]) / len(number) - middle)
            if away <= 7 * self.scale:
                found.append((away, a, b))
        return min(found)[1:] if found else None

    def _unread_mark(self, before, x0: int, y0: int, y1: int) -> bool:
        """Is there a mark between a whole number and the fraction that Indra
        left out? `3 × 1/7` without its sign reads as three and a seventh."""
        read = [token for token in before if token[0] != " "]
        if not read or not read[-1][0].isdigit():
            return False
        start = int(read[-1][1])
        inked = (self.reading.painted[y0:y1, start:x0] < 160).any(axis=0)
        begins = np.flatnonzero(inked[1:] & ~inked[:-1]) + 1
        return bool((begins > 3 * self.scale).any())


def _number_first(tokens: list) -> list:
    """
    Puts the number of an exercise before the fraction that opens it. Turning a
    Hebrew line around keeps digits that touch in their order, so `1. 1/6` came
    out as `1/6.1`.
    """
    text = "".join(t for t, _x in tokens)
    if len(text) != len(tokens):
        return tokens
    for match in reversed(list(_NUMBERED.finditer(text))):
        stop, fraction, mark, number = match.groups()
        new = f"{number}{')' if mark in '()' else mark} {fraction}{'.' if stop else ''}"
        a, b = match.span()
        x0, step = tokens[a][1], (tokens[b - 1][1] - tokens[a][1]) / max(1, len(new) - 1)
        tokens = tokens[:a] + [(c, x0 + i * step) for i, c in enumerate(new)] + tokens[b:]
    return tokens
