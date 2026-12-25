"""
Exercises written along a line, for Indra OCR (used by ocr_pages.py).

Indra is trained on lines of text. In a line of an exercise it leaves out signs
and whole numbers (`6 + 8 : 2 × 3` came back as `2 x 3: +`), and turning a
Hebrew line around tears what is left. What it does read well is one number cut
out alone. So an exercise is taken apart here: signs, fraction bars and blanks
to fill in are told by their shape, and only the numbers are read.

The exercise is then painted out of the page and one character stands for it, so
neither the direction of the line nor the layout can break it. `restore` puts
the exercise in the finished Markdown.
"""

import re
from fractions import Fraction

import numpy as np

_SURE = 0.6
# Levels of ink. Two of them have to give the same exercise for it to be sure.
_LEVELS = (205, 180, 150)
_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_HEBREW = re.compile("[\u05d0-\u05ea]")
# One character stands for each exercise of a page: letters of a script written
# from right to left (Mende Kikakui), so that `1.` before it is turned around on
# a Hebrew page as before a Hebrew word; private use ones elsewhere.
_FIRST_RTL, _FIRST_LTR, _MOST = 0x1E800, 0xE100, 190
_MARK = re.compile("[\U0001e800-\U0001e8c4\ue100-\ue1ff]")
_PAIR = re.compile("([\U0001e800-\U0001e8c4\ue100-\ue1ff]) +(?=([\U0001e800-\U0001e8c4\ue100-\ue1ff]))")
_SIGNS = set("+-×:=")


class Atom:
    """One sign, number, fraction or blank. Edges in pixels."""

    __slots__ = ("x0", "y0", "x1", "y1", "kind", "text", "parts")

    def __init__(self, box, kind: str, text: str = "", parts=()) -> None:
        self.x0, self.y0, self.x1, self.y1 = map(float, box)
        self.kind, self.text, self.parts = kind, text, list(parts)

    @property
    def middle(self) -> float:
        return (self.y0 + self.y1) / 2


def _outline(boxes) -> tuple:
    boxes = np.asarray(boxes, float).reshape(-1, 4)
    return (*boxes[:, :2].min(axis=0), *boxes[:, 2:].max(axis=0))


def squared_paper(gray, scale: float) -> list[tuple]:
    """Boxes of empty squared paper: at least five by five equal cells with
    nothing in them. It was taken for a table, and tore the page around it."""
    import cv2

    # The lines may be dotted and hardly darker than the shading between them.
    ground = cv2.medianBlur(gray, 2 * int(3 * scale) + 1).astype(int)
    ink = (gray < ground - 7).astype(np.uint8)
    join, long = max(3, int(5 * scale)), int(50 * scale)

    def lines(across: bool):
        def kernel(length: int):
            return np.ones((1, length) if across else (length, 1), np.uint8)

        closed = cv2.morphologyEx(ink, cv2.MORPH_CLOSE, kernel(join))
        return cv2.morphologyEx(closed, cv2.MORPH_OPEN, kernel(long))

    rows, columns = lines(True), lines(False)
    lattice = cv2.dilate(rows | columns, np.ones((3, 3), np.uint8))
    _n, _labels, stats, _ = cv2.connectedComponentsWithStats(lattice, connectivity=8)

    def levels(mask, axis: int) -> list[float]:
        on = np.flatnonzero(mask.mean(axis=axis) > 0.6)
        groups = np.split(on, np.flatnonzero(np.diff(on) > scale) + 1) if len(on) else []
        return [float(g.mean()) for g in groups]

    found = []
    for x, y, w, h, _area in stats[1:]:
        if min(w, h) < 60 * scale:
            continue
        part = np.s_[y : y + h, x : x + w]
        across, down = levels(rows[part], 1), levels(columns[part], 0)
        if min(len(across), len(down)) < 6:
            continue
        steps = np.concatenate([np.diff(across), np.diff(down)])
        step = float(np.median(steps))
        if step > 40 * scale or (abs(steps - step) > 0.25 * step).mean() > 0.1:
            continue
        rest = (gray[part] < 150).astype(np.uint8)
        near = max(2, int(1.2 * scale))
        for level in across:
            rest[max(0, int(level) - near) : int(level) + near + 1] = 0
        for level in down:
            rest[:, max(0, int(level) - near) : int(level) + near + 1] = 0
        if rest.mean() < 0.004:
            found.append((x, y, x + w, y + h))
    return found


def _sign(crop) -> str | None:
    """`+` or `×` when that is what the picture of one mark shows. Weighed by how
    dark each point is: the strokes of a small screenshot are blurred."""
    height, width = crop.shape
    if not 0.7 <= width / max(1, height) <= 1.45 or min(height, width) < 6:
        return None
    dark = np.clip(crop.max() - crop.astype(float) - 25, 0, None)
    if dark.max() < 40:
        return None
    dark /= dark.sum()
    y, x = np.mgrid[0:height, 0:width]
    x, y = abs((x + 0.5) / width - 0.5), abs((y + 0.5) / height - 0.5)
    axes = dark[(x < 0.17) | (y < 0.17)].sum()
    diagonals = dark[abs(x - y) < 0.17].sum()
    corners = [
        dark[:height // 3, :width // 3].sum(), dark[:height // 3, -(width // 3):].sum(),
        dark[-(height // 3):, :width // 3].sum(), dark[-(height // 3):, -(width // 3):].sum(),
    ]
    third, cross = height // 3, width // 3
    sides = [
        dark[:third, cross:-cross].sum(), dark[-third:, cross:-cross].sum(),
        dark[third:-third, :cross].sum(), dark[third:-third, -cross:].sum(),
    ]
    if axes > 0.88 and max(corners) < 0.05 and min(sides) > 0.08:
        return "+"
    if diagonals > 0.8 and min(corners) > 0.065 and max(sides) < 0.15:
        return "×"
    return None


class _Page:
    """The marks of a page at one level of ink."""

    def __init__(self, gray, scale: float, darkness: int, read) -> None:
        import cv2

        self.gray, self.scale, self._read = gray, scale, read
        ink = (gray < darkness).astype(np.uint8)
        _n, labels, stats, _ = cv2.connectedComponentsWithStats(ink, connectivity=8)
        x, y, w, h, area = stats[1:].T
        self.box = np.stack([x, y, x + w, y + h], axis=1).astype(float)
        self.labels, self.area = labels, area
        self.w, self.h = w / scale, h / scale
        letters = self.h[(self.h >= 4.5) & (self.h <= 14) & (self.w >= 1.5) & (self.w <= 14)]
        self.size = float(np.median(letters)) if len(letters) else 7.0  # points
        self.unit = self.size * scale  # pixels
        self._cache: dict = {}
        self._signs: dict = {}
        self.torn: list[tuple] = []  # exercises left as they are: not all was read
        self._kinds()

    def _kinds(self) -> None:
        s, w, h = self.size, self.w, self.h
        fill = self.area / np.maximum(1, w * h * self.scale**2)
        self.bar = (h <= max(1.9, 0.27 * s)) & (w >= 0.33 * s) & (w >= 1.7 * h)
        self.dot = (h <= 0.52 * s) & (w <= 0.36 * s) & ~self.bar & (self.area >= 3)
        self.frame = (h >= 1.3 * s) & (h <= 5 * s) & (w >= 1.3 * s) & (w <= 9 * s) & (fill < 0.4)
        self.circle = np.zeros(len(w), bool)
        for i in np.flatnonzero(self.frame):
            x0, y0, x1, y1 = self.box[i].astype(int)
            edge = int(max(2, 0.18 * self.unit))
            dx, dy = (x1 - x0) // 5, (y1 - y0) // 5
            inner = self.gray[y0 + dy : y1 - dy, x0 + dx : x1 - dx]
            outer = self.labels[y0:y1, x0:x1] == i + 1
            closed = outer.any(axis=0).mean() > 0.97 and outer.any(axis=1).mean() > 0.97
            # A circle or a rectangle: ink at the middle of all four sides.
            my, mx = (y1 - y0) // 2, (x1 - x0) // 2
            sides = (
                outer[my, :edge].any() and outer[my, -edge:].any()
                and outer[:edge, mx].any() and outer[-edge:, mx].any()
            )
            empty = inner.size and (inner < 160).mean() < 0.01
            self.frame[i] = bool(closed and sides and empty)
            corner = max(2, int(0.12 * min(x1 - x0, y1 - y0)))
            self.circle[i] = self.frame[i] and not (
                outer[:corner, :corner].any() or outer[-corner:, -corner:].any()
            )
        # On a coarse scan the two strokes of `=` run together: a solid mark,
        # thicker than any dash and lower than any digit.
        self.thick = (
            (h > 0.27 * s) & (h <= 0.62 * s) & (w >= 0.45 * s) & (w <= 1.3 * s) & (w >= 1.15 * h)
            & (fill > 0.72) & ~self.bar & ~self.dot
        )
        tall = (h <= 3 * s) & (w <= 0.45 * h)  # brackets
        self.glyph = (h >= 0.45 * s) & ((h <= 1.9 * s) | tall) & (w <= 4.5 * s) & ~self.bar & ~self.dot & ~self.frame & ~self.thick

    def _sign_of(self, j: int) -> str | None:
        """The `+` or `×` that glyph j shows. An alef has the strokes of a `×`, and
        every one in a book had the words beside it read as numbers. A `×` is the
        same from both sides; one that is not must stand free of its neighbours."""
        if j not in self._signs:
            x0, y0, x1, y1 = self.box[j].astype(int)
            crop = self.gray[y0:y1, x0:x1]
            sign = _sign(crop) if self.h[j] < 1.05 * self.size else None
            if sign == "×":
                dark = np.clip(0.75 * (255.0 - crop.min()) - crop.astype(float) + crop.min(), 0, None)
                alike = min(
                    np.minimum(dark, turned).sum() / max(np.maximum(dark, turned).sum(), 1)
                    for turned in (dark[:, ::-1], dark[::-1])
                )
                if alike < 0.45:
                    b, reach = self.box, 0.22 * self.unit
                    level = (b[:, 1] < y1 - 0.3 * (y1 - y0)) & (b[:, 3] > y0 + 0.3 * (y1 - y0)) & self.glyph
                    level[j] = False
                    if (level & (b[:, 2] > x0 - reach) & (b[:, 0] < x1 + reach)).any():
                        sign = None
            self._signs[j] = sign
        return self._signs[j]

    def _near(self, mask, x0, y0, x1, y1):
        b = self.box
        mx, my = (b[:, 0] + b[:, 2]) / 2, (b[:, 1] + b[:, 3]) / 2
        return np.flatnonzero(mask & (mx >= x0) & (mx <= x1) & (my >= y0) & (my <= y1))

    def fractions(self) -> list[Atom]:
        """Fractions with a number, a blank frame or nothing on either side of
        the bar; at least one side is a number."""
        u, found = self.unit, []
        for i in np.flatnonzero(self.bar & (self.w <= 6.5 * self.size)):
            x0, y0, x1, y1 = self.box[i]
            sides = []
            for a, b in ((y0 - 3.4 * u, y0), (y1, y1 + 3.4 * u)):
                marks = self._near(self.glyph | self.frame, x0 - 0.15 * u, a, x1 + 0.15 * u, b)
                gap = (lambda j: y0 - self.box[j, 3]) if b == y0 else (lambda j: self.box[j, 1] - y1)
                marks = [j for j in marks if gap(j) >= -2]
                nearest = min(marks, key=gap, default=None)
                if nearest is None or gap(nearest) > 0.95 * u:
                    marks = []
                else:  # and what stands on its level, a comma too
                    top, bottom = self.box[nearest, 1] - 0.2 * u, self.box[nearest, 3] + 0.2 * u
                    marks = [j for j in marks if top <= (self.box[j, 1] + self.box[j, 3]) / 2 <= bottom]
                frames = [j for j in marks if self.frame[j]]
                if frames:
                    sides.append(("_", frames[:1]))
                    continue
                if marks:
                    top, bottom = self.box[marks, 1].min(), self.box[marks, 3].max()
                    beside = self._near(self.glyph, x0 - 0.7 * u, top, x1 + 0.7 * u, bottom)
                    if len(beside) > len(marks):
                        sides = None  # a dash or an underline in running text
                        break
                    dots = self._near(self.dot, x0 - 0.1 * u, top, x1 + 0.1 * u, bottom + 0.3 * u)
                    marks += [j for j in dots if self.box[j, 1] > (top + bottom) / 2]
                sides.append((None, marks) if marks else ("", []))
            if not sides or not any(kind is None for kind, _ in sides):
                continue
            texts = [self.number(marks) if kind is None else kind for kind, marks in sides]
            if any(t is None for t in texts) or texts[1] in ("0", "1"):
                continue
            parts = [i, *sides[0][1], *sides[1][1]]
            atom = Atom(_outline(self.box[parts]), "fraction", "/".join(t or "_" for t in texts), parts)
            atom.y0, atom.y1 = y0 - 0.5 * u, y1 + 0.5 * u  # its place in the line
            found.append((atom, "" in texts))
        self._open = {tuple(atom.parts) for atom, is_open in found if is_open}
        return [atom for atom, _ in found]

    def number(self, marks) -> str | None:
        """The number these marks show, or None when they are something else."""
        key = tuple(sorted(marks))
        if key not in self._cache and (self._stepped(marks) or self._pointed(marks)):
            self._cache[key] = None
        if key not in self._cache:
            box = np.array(_outline(self.box[list(marks)]), np.float32)
            text, sure, _ = self._read(self.gray, box[None])[0]
            text = text.strip()
            if len(marks) == 1 and text in ("I", "l", "|", "/", "!") and self.w[marks[0]] < 0.55 * self.h[marks[0]] < 0.66 * self.size:
                text, sure = "1", max(sure, _SURE)  # a slanted 1 by itself
            if len(marks) == 1 and text == "1" and sure > 0.45 and self.w[marks[0]] < 0.62 * self.h[marks[0]]:
                sure = _SURE  # a thin upright stroke, and read as nothing else
            digits = sum(bool(self.glyph[j]) for j in marks)
            good = sure >= _SURE and _NUMBER.fullmatch(text) and len(re.sub(r"\D", "", text)) >= digits
            self._cache[key] = text if good else None
        return self._cache[key]

    def _pale_twin(self, j: int) -> bool:
        """Is there a second, paler stroke along this one? One line of a small
        `=` can be too pale to count as ink, and what is left is a minus."""
        x0, y0, x1, y1 = self.box[j].astype(int)
        inset = max(1, (x1 - x0) // 6)
        reach = int(0.65 * self.unit)
        top = max(0, y0 - reach)
        rows = self.gray[top : y1 + reach, x0 + inset : x1 - inset].astype(float)
        if not rows.size:
            return False
        dark = np.percentile(rows, 95) - np.percentile(rows, 80, axis=1)
        own = dark[y0 - top : y1 - top].max()
        # Blurred into one, the two strokes are twice as high as a minus.
        first = last = int((y0 + y1) // 2 - top)
        while first > 0 and dark[first - 1] > 0.3 * own:
            first -= 1
        while last + 1 < len(dark) and dark[last + 1] > 0.3 * own:
            last += 1
        if 0.5 * self.unit < last - first + 1 < 0.9 * self.unit:
            return True
        clear = int(0.12 * self.unit)
        above, below = dark[: max(0, y0 - top - clear)], dark[y1 - top + clear :]
        # A stroke has paper on both its sides: the blur of this one, or the edge
        # of a digit, has not.
        for side in (above[::-1], below):
            if len(side) < 3:
                continue
            at = int(side.argmax())
            peak = side[at]
            if peak > max(25, 0.3 * own) and at and min(side[:at]) < 0.5 * peak and side[-1] < 0.35 * peak:
                return True
        return False

    def _pointed(self, marks) -> bool:
        """Is there a point right under a stroke? 6! is not 61."""
        glyphs = self.box[[j for j in marks if self.glyph[j]]]
        x0, _y0, x1, y1 = _outline(self.box[list(marks)])
        for j in self._near(self.dot, x0, _y0, x1, y1 + 0.35 * self.unit):
            middle = (self.box[j, 0] + self.box[j, 2]) / 2
            above = (glyphs[:, 0] <= middle) & (middle <= glyphs[:, 2]) & (glyphs[:, 3] <= self.box[j, 1] + 1)
            if above.any():
                return True
        return False

    def _stepped(self, marks) -> bool:
        """Do the digits stand at two levels? 2 to the power of 11 is not 211."""
        digits = self.box[[j for j in marks if self.glyph[j] and self.h[j] > 0.62 * self.size]]
        if len(digits) < 2:
            return False
        height = (digits[:, 3] - digits[:, 1]).max()
        return max(np.ptp(digits[:, 3]), np.ptp(digits[:, 1])) > 0.27 * height

    def _shows_digits(self, atom: Atom, gap: float, level: float) -> bool:
        """Is this unread neighbour a piece of the exercise? `.3`, the number of
        a question on a Hebrew page, is not."""
        if atom.kind == "dot":  # raised, it is a sign: 6 · 5
            return abs(atom.middle - level) < 0.2 * self.unit
        if atom.kind == "number":  # the 1 of `113`, set a little apart
            return gap < 0.9 * self.unit
        first = min(atom.parts, key=lambda j: self.box[j, 0], default=None)
        if atom.kind != "glyph" or self.dot[first]:
            return False
        box = np.array(_outline(self.box[atom.parts]), np.float32)
        text = self._read(self.gray, box[None])[0][0]
        if len(_HEBREW.findall(text)) > 2 and not re.search(r"\d", text):
            return False  # the word before the exercise
        if self._stepped(atom.parts):
            return True
        # A sign that was not known, or a letter of algebra, stands close.
        return bool(re.search(r"\d", text)) or (gap < self.unit and not _HEBREW.search(text))

    def _raised(self, kept: list[Atom]) -> bool:
        """Does a small number stand at the shoulder or the foot of one of these?"""
        inside = {j for a in kept for j in a.parts}
        for atom in kept:
            if atom.kind not in ("number", "close"):
                continue
            height = atom.y1 - atom.y0
            for j in self._near(self.glyph, atom.x1, atom.y0 - 0.5 * height, atom.x1 + 0.6 * height, atom.y1 + 0.5 * height):
                x0, y0, _x1, y1 = self.box[j]
                small = y1 - y0 < 0.85 * height
                off = abs((y0 + y1) / 2 - atom.middle) > 0.2 * height
                if j not in inside and small and off and x0 - atom.x1 < 0.3 * height:
                    return True
        return False

    def _skipped(self, kept: list[Atom]) -> bool:
        """Is there ink between two of these that belongs to neither?"""
        inside = {j for a in kept for j in a.parts}
        every = np.ones(len(self.box), bool)
        for a, b in zip(kept, kept[1:]):
            if b.x0 - a.x1 > 0.5 * self.unit:
                level = (a.middle + b.middle) / 2
                between = self._near(every, a.x1, level - 0.5 * self.unit, b.x0, level + 0.5 * self.unit)
                if any(j not in inside and max(self.w[j], self.h[j]) > 0.25 * self.size for j in between):
                    return True
        return False

    def _over_a_bar(self, kept: list[Atom]) -> bool:
        """Is this the upper or lower half of a fraction of exercises?"""
        x0, y0, x1, y1 = _outline(self.box[[j for a in kept for j in a.parts]])
        u, b = self.unit, self.box
        inside = {j for a in kept for j in a.parts}
        for i in np.flatnonzero(self.bar & (b[:, 0] < x0 + 0.5 * u) & (b[:, 2] > x1 - 0.5 * u)):
            if i in inside:
                continue
            under, over = 0 <= b[i, 1] - y1 < 0.8 * u, 0 <= y0 - b[i, 3] < 0.8 * u
            low, high = (b[i, 3], b[i, 3] + 1.6 * u) if under else (b[i, 1] - 1.6 * u, b[i, 1])
            if (under or over) and len(self._near(self.glyph | self.frame, b[i, 0], low, b[i, 2], high)):
                return True
        return False

    def atoms(self, axis: float, used: set) -> list[Atom]:
        """What stands on one line, from left to right; numbers are not read yet."""
        u, b = self.unit, self.box
        middle = (b[:, 1] + b[:, 3]) / 2
        close = abs(middle - axis) < 0.62 * u
        free = np.array([j not in used for j in range(len(b))]) if used else np.ones(len(b), bool)
        # A circle stands for the sign: 250 × 18 ◯ 251 × 6.
        out = [
            Atom(b[j], "sign", "\u25ef", [j]) if self.circle[j] else Atom(b[j], "frame", "\u2610", [j])
            for j in np.flatnonzero(self.frame & free & (abs(middle - axis) < 0.8 * u))
        ]
        bars = sorted(np.flatnonzero(self.bar & close & free), key=lambda j: b[j, 0])
        taken: set = set()
        for j in bars:
            if j in taken:
                continue
            twin = [
                k for k in bars
                if k != j and k not in taken
                and abs(b[k, 0] - b[j, 0]) < 0.25 * u and abs(b[k, 2] - b[j, 2]) < 0.25 * u
                and 0.1 * u < abs(middle[k] - middle[j]) < 0.65 * u
            ]
            x0, y0, x1, y1 = b[j]
            points = [
                [k for k in self._near(self.dot & free, x0, low, x1, high)]
                for low, high in ((y0 - 0.6 * u, y0), (y1, y1 + 0.6 * u))
            ]
            both = [
                len(self._near(self.glyph & free, x0 - 0.1 * u, low, x1 + 0.1 * u, high))
                for low, high in ((y0 - 1.5 * u, y0), (y1, y1 + 1.5 * u))
            ]
            if all(both) and not twin:
                # A fraction that could not be read, not a minus or a blank.
                out.append(Atom(b[j], "unread", "", [j]))
            elif len(points[0]) == len(points[1]) == 1 and self.w[j] < 1.4 * self.size:
                parts = [j, *points[0], *points[1]]
                taken |= set(parts)
                out.append(Atom(_outline(b[parts]), "sign", "÷", parts))
            elif twin:
                taken |= {j, twin[0]}
                out.append(Atom(_outline(b[[j, twin[0]]]), "sign", "=", [j, twin[0]]))
            elif self.w[j] > 1.4 * self.size or middle[j] > axis + 0.35 * u:
                out.append(Atom(b[j], "blank" if self.w[j] > 1.4 * self.size else "other", "_", [j]))
            elif self._pale_twin(j):
                out.append(Atom(b[j], "sign", "=", [j]))
            elif abs(middle[j] - axis) < 0.3 * u:
                out.append(Atom(b[j], "sign", "-", [j]))
        dots = sorted(np.flatnonzero(self.dot & (abs(middle - axis) < 0.8 * u) & free), key=lambda j: b[j, 0])
        for j in dots:
            if j in taken:
                continue
            twin = [
                k for k in dots
                if k != j and k not in taken and abs(b[k, 0] - b[j, 0]) < 0.15 * u
                and 0.25 * u < abs(middle[k] - middle[j]) < 0.9 * u
            ]
            if twin:
                taken |= {j, twin[0]}
                out.append(Atom(_outline(b[[j, twin[0]]]), "sign", ":", [j, twin[0]]))
            else:
                out.append(Atom(b[j], "dot", ".", [j]))
        for j in np.flatnonzero(self.thick & free & (abs(middle - axis) < 0.3 * u)):
            out.append(Atom(b[j], "sign", "=", [j]))
        for j in np.flatnonzero(self.glyph & close & free):
            x0, y0, x1, y1 = b[j].astype(int)
            shape = self.labels[y0:y1, x0:x1] == j + 1
            sign = self._sign_of(j)
            if sign:
                out.append(Atom(b[j], "sign", sign, [j]))
            elif self.h[j] > 1.12 * self.size and self.w[j] < 0.5 * self.h[j]:
                thirds = [np.nonzero(part)[1].mean() for part in np.array_split(shape, 3) if part.any()]
                bend = thirds[1] - (thirds[0] + thirds[-1]) / 2 if len(thirds) == 3 else 0
                kind = "open" if bend < -0.08 * (x1 - x0) else "close" if bend > 0.08 * (x1 - x0) else "glyph"
                out.append(Atom(b[j], kind, {"open": "(", "close": ")"}.get(kind, ""), [j]))
            else:
                out.append(Atom(b[j], "glyph", "", [j]))
        return sorted(out, key=lambda a: a.x0)

    def _settle(self, atoms: list[Atom]) -> list[Atom]:
        """What a mark is by the ones beside it: a point halfway up two values is
        a multiplication sign, and a bracket no taller than its digit is a 1."""
        for before, atom, after in zip([None, *atoms], atoms, [*atoms[1:], None]):
            if atom.kind == "dot" and before is not None and after is not None:
                sides = [a for a in (before, after) if a.kind in ("glyph", "fraction", "open", "close")]
                # A speck between the digits of 96 has no room of its own.
                if len(sides) == 2 and after.x0 - before.x1 > 0.45 * self.unit and all(
                    a.y1 - a.y0 > 0.7 * self.unit and abs(a.middle - atom.middle) < 0.18 * min(a.y1 - a.y0, 1.5 * self.unit)
                    for a in sides
                ):
                    atom.kind, atom.text = "sign", "\u00b7"
            elif atom.kind in ("open", "close"):
                height = atom.y1 - atom.y0
                if any(
                    a is not None and a.kind == "glyph" and max(a.x0 - atom.x1, atom.x0 - a.x1) < 0.33 * self.unit
                    and a.y1 - a.y0 > 0.93 * height and abs(a.y1 - atom.y1) < 0.06 * height
                    for a in (before, after)
                ):
                    atom.kind, atom.text = "glyph", ""
        return atoms

    def _runs(self, atoms: list[Atom]) -> list[Atom]:
        """Joins digits, and the points and commas between them, into numbers."""
        out: list[Atom] = []
        for atom in atoms:
            last = out[-1] if out else None
            if (
                last is not None and last.kind in ("glyph", "dot") and atom.kind in ("glyph", "dot")
                # A typewriter leaves its point half a letter of room on each side.
                and atom.x0 - last.x1 < (0.48 if atom.kind == "dot" or self.dot[last.parts[-1]] else 0.38)
                * max(self.unit, min(3 * self.unit, last.y1 - last.y0))
            ):
                parts = last.parts + atom.parts
                kind = "glyph" if "glyph" in (last.kind, atom.kind) else "dot"
                out[-1] = Atom(_outline(self.box[parts]), kind, "", parts)
            else:
                out.append(Atom((atom.x0, atom.y0, atom.x1, atom.y1), atom.kind, atom.text, atom.parts))
        for atom in out:
            if atom.kind == "dot" and len(atom.parts) == 3 and atom.x1 - atom.x0 > 0.6 * self.unit:
                atom.kind, atom.text = "frame", "..."  # 1 + 3 + 5 + ... + 19
        return out

    def _resolve(self, atom: Atom, before: bool = False) -> bool:
        """Reads a number. False when the atom is no part of an exercise."""
        if atom.kind == "glyph":
            parts = sorted(atom.parts, key=lambda j: self.box[j, 0])
            if self.dot[parts[0]]:
                # `.3` after the exercise is the number of a question on a Hebrew
                # page. Before it the point ends the sentence: `.30 - 25 = 5`.
                if not before:
                    return False
                parts.pop(0)
            while parts and self.dot[parts[-1]]:
                parts.pop()
            text = self.number(parts)
            if text is None:
                return False
            box = _outline(self.box[parts])
            atom.x0, atom.x1, atom.parts, atom.kind, atom.text = box[0], box[2], parts, "number", text
        return atom.kind not in ("dot", "other", "unread")

    def _joins(self, a: Atom, b: Atom, right: bool = False) -> bool:
        """Do two neighbours belong to one exercise? Two values need a sign
        between them, but for the 4 of 4½."""
        gap = b.x0 - a.x1
        reach = 2.8 if "sign" in (a.kind, b.kind) else 1.9
        if gap >= reach * self.unit or not self._resolve(b if right else a, before=not right):
            return False
        values = ("number", "fraction", "blank", "glyph")
        if a.kind in values and b.kind in values:
            return a.kind in ("number", "glyph") and b.kind == "fraction" and gap < 0.6 * self.unit
        return True

    def expressions(self) -> list[tuple[tuple, str, list[Atom]]]:
        fractions = self.fractions()
        inside = {j for f in fractions for j in f.parts}
        bars = np.flatnonzero(self.bar & (self.w < 1.4 * self.size) & (self.w > 0.33 * self.size))
        seeds = [f.middle for f in fractions]
        glyphs = [j for j in np.flatnonzero(self.glyph) if j not in inside]
        for j in glyphs:
            if self._sign_of(j):
                seeds.append((self.box[j, 1] + self.box[j, 3]) / 2)
        seeds += [(self.box[j, 1] + self.box[j, 3]) / 2 for j in bars if j not in inside]
        seeds += [(self.box[j, 1] + self.box[j, 3]) / 2 for j in np.flatnonzero(self.frame) if j not in inside]
        # `9 · 1` has no other sign: a point halfway up between two digits.
        for j in np.flatnonzero(self.dot):
            x0, y0, x1, y1 = self.box[j]
            middle, u = (y0 + y1) / 2, self.unit
            sides = [
                self._near(self.glyph, x0 - 1.6 * u, middle - 0.15 * u, x0, middle + 0.15 * u),
                self._near(self.glyph, x1, middle - 0.15 * u, x1 + 1.6 * u, middle + 0.15 * u),
            ]
            if all(len(side) for side in sides):
                seeds.append(middle)
        # Signs of one line give nearly the same level.
        levels: list[float] = []
        for y in seeds:
            if not any(abs(y - other) < 0.12 * self.unit for other in levels):
                levels.append(y)
        found: dict = {}
        for axis in levels:
            near = [f for f in fractions if abs(f.middle - axis) < 0.4 * self.unit]
            atoms = self._runs(self._settle(sorted(self.atoms(axis, inside) + near, key=lambda a: a.x0)))
            for i, atom in enumerate(atoms):
                if atom.kind not in ("sign", "fraction"):
                    continue
                left = right = i
                while left > 0 and self._joins(atoms[left - 1], atoms[left]):
                    left -= 1
                while right + 1 < len(atoms) and self._joins(atoms[right], atoms[right + 1], right=True):
                    right += 1
                beside = [
                    (other, gap) for other, gap in (
                        (atoms[left - 1] if left else None, atoms[left].x0 - atoms[left - 1].x1),
                        (atoms[right + 1] if right + 1 < len(atoms) else None,
                         atoms[right + 1].x0 - atoms[right].x1 if right + 1 < len(atoms) else 0),
                    ) if other is not None and gap < 1.9 * self.unit
                ]
                kept = self._trim(atoms[left : right + 1])
                if kept and (
                    any(a.kind == "unread" or self._shows_digits(a, gap, axis) for a, gap in beside)
                    or self._torn(atoms[left : right + 1], kept)
                    or self._over_a_bar(kept)
                    or self._raised(kept)
                    or self._skipped(kept)
                ):
                    # Half an exercise is worse than Indra's reading of all of it.
                    self.torn.append(_outline(self.box[sorted(j for a in kept for j in a.parts)]))
                    kept = None
                if kept:
                    key = tuple(sorted(j for a in kept for j in a.parts))
                    found[key] = kept
        # The same line at two levels: the fuller reading holds the other.
        best: list[tuple[set, list[Atom]]] = []
        for key in sorted(found, key=len, reverse=True):
            if not any(set(key) & other for other, _ in best):
                best.append((set(key), found[key]))
        return [(_outline(self.box[sorted(k)]), _write(atoms), atoms) for k, atoms in best]

    @staticmethod
    def _torn(atoms: list[Atom], kept: list[Atom]) -> bool:
        """Is something missing at an end, or a bracket of a pair?"""
        first, last = atoms[0], atoms[-1]
        if first.kind == "sign" and first.text in "+×÷=\u00b7\u25ef" or last.kind == "sign" and last.text in "+×÷\u00b7-":
            return True
        for before, after in zip(kept, kept[1:]):
            if before.kind == after.kind == "sign" and (after.text != "-" or before.text == "-"):
                return True
        if [a.kind for a in kept] in (["number", "sign", "number"], ["number", "sign", "fraction"]) and kept[1].text == "=":
            # 25 = 325 is the end of 13 · 25 = 325.
            if kept[0].text != kept[2].text:
                return True
        kinds = [a.kind for a in kept]
        return kinds.count("open") != kinds.count("close")

    def _trim(self, atoms: list[Atom]) -> list[Atom] | None:
        atoms = list(atoms)
        # After a fraction in a sentence a thick mark is a Hebrew hyphen.
        while atoms and atoms[-1].text == "=" and self.thick[atoms[-1].parts[0]] and sum(a.kind == "sign" for a in atoms) < 2:
            atoms.pop()
        while atoms and atoms[0].kind == "sign" and atoms[0].text != "-":
            atoms.pop(0)
        while atoms and atoms[-1].kind == "sign" and atoms[-1].text != "=":
            atoms.pop()
        if (
            len(atoms) > 2 and atoms[-1].text == "1" and atoms[-2].text == "-"
            and atoms[-1].x0 - atoms[-2].x1 < 0.3 * self.unit < 0.7 * (atoms[-2].x0 - atoms[-3].x1)
        ):
            atoms = atoms[:-2]  # the Hebrew vav of `ו-4/15`, "and"
        numbers = [a for a in atoms if a.kind in ("number", "fraction")]
        values = [a for a in atoms if a.kind in ("number", "fraction", "blank", "frame")]
        signs = [a for a in atoms if a.kind == "sign"]
        opened = [f for f in atoms if f.kind == "fraction" and tuple(f.parts) in self._open]
        if not numbers or (opened and not signs):
            return None
        if any(a.kind == "fraction" for a in atoms):
            return atoms
        if len(values) < 2 or not signs:
            return None
        if {a.text for a in signs} == {"-"} and len(signs) > 1 and all(
            max(b.x0 - a.x1, 0) < 0.3 * self.unit for a, b in zip(atoms, atoms[1:])
        ):
            return None  # a telephone number: 1-599-501-100
        if any(a.text == ":" and re.fullmatch(r"0\d", b.text) for a, b in zip(atoms, atoms[1:])):
            return None  # the time of day: 16:00-17:00
        # `16-20` and `8:15` alone are as good in the text.
        return atoms if any(a.text in "+×÷=\u00b7\u25ef" for a in signs) or len(signs) > 1 else None


def _write(atoms: list[Atom]) -> str:
    out = ""
    for before, atom in zip([None, *atoms], atoms):
        text = "____" if atom.kind == "blank" else atom.text
        if atom.kind == "fraction":
            text = text.replace("_", "__")
        if before is None or before.kind == "open" or atom.kind == "close":
            out += text
        else:
            out += " " + text
    return out.replace("-", "\u2212")


def _shape(text: str) -> str:
    return re.sub(r"[_\s]+", "_", text)


class Reader:
    """Stands between Indra and its line finder and reader, over the reader of
    stacked fractions: what is found here is gone from the page it sees."""

    def __init__(self, ocr) -> None:
        self.scale: float | None = None
        self.hebrew = False
        self._model = None
        self.homes: dict[int, list] = {}
        self._ocr, self._detect_all, self._recognize = ocr, ocr.detect_all, ocr.recognize
        self._plain = ocr.recognize
        if hasattr(ocr, "fractions"):
            self._plain = ocr.fractions._recognize
        self._begin(None)
        ocr.detect_all, ocr.recognize, ocr.exercises = self.detect_all, self.recognize, self

    def _begin(self, gray) -> None:
        self.page = self.painted = gray
        self.found: list[tuple] = []  # (box, text, character)
        self.unsure: list[tuple] = []  # boxes read differently at two levels of ink
        self.rows: dict[int, list] = {}  # line made here: its labels and exercises

    def _one_by_one(self, gray, boxes):
        formulas, self._ocr.math = getattr(self._ocr, "math", None), None
        try:
            return self._plain(gray, boxes)
        finally:
            self._ocr.math = formulas

    def prepare(self, gray) -> None:
        self._begin(gray)
        painted = gray.copy()
        for x0, y0, x1, y1 in squared_paper(gray, self.scale):
            painted[max(0, y0 - 3) : y1 + 3, max(0, x0 - 3) : x1 + 3] = 255
        # Print in a light blue is paler than the darkest level that suits most pages.
        known: dict = {}  # the same crop, met at another level of ink

        def read(image, boxes):
            key = tuple(int(v) for v in boxes[0])
            if len(boxes) != 1:
                return self._one_by_one(image, boxes)
            if key not in known:
                known[key] = self._one_by_one(image, boxes)
            return known[key]

        levels = _LEVELS if float(np.median(gray)) < 248 else (228, *_LEVELS)
        views, readings = [], []
        for level in levels:
            if len(views) == len(levels) - 2 and not any(readings) and not any(view.torn for view in views):
                break  # a page of prose: nothing in it looked like an exercise
            views.append(_Page(painted, self.scale, level, read))
            readings.append(views[-1].expressions())
        groups: list[list] = []
        for reading in readings:
            for found in reading:
                home = next((g for g in groups if any(_overlap(found[0], o[0]) > 0.3 for o in g)), None)
                groups.append([found]) if home is None else home.append(found)
        for group in groups[:_MOST]:
            votes = [sum(_shape(o[1]) == _shape(found[1]) for o in group) for found in group]
            # Agreement first; then the one with the most in it, since a level
            # of ink that is wrong for a page loses marks and adds none.
            best = max(range(len(group)), key=lambda i: (votes[i] > 1, len(group[i][2]), votes[i]))
            box, text, _atoms = group[best]
            holds = _holds(text)
            if holds is False:
                # Another level of ink may have it right.
                other = [i for i, found in enumerate(group) if _holds(found[1]) is not False and len(found[2]) == len(_atoms)]
                if other:
                    best = max(other, key=lambda i: votes[i])
                    box, text, _atoms = group[best]
                    holds = _holds(text)
            if holds is False:
                # A blurred minus is as thick as a blurred `=`: 5 = 4 = 1 is 5 - 4 = 1.
                thick = [a for a in _atoms if a.text == "=" and len(a.parts) == 1]
                for atom in thick:
                    atom.text = "-"
                    # With a blank, 6,843 = _ = 1,959 can only be judged so far.
                    now = _holds(_write(_atoms))
                    if now or now is None and len(thick) == 1:
                        text, holds = _write(_atoms), now
                        break
                    atom.text = "="
            if votes[best] < 2 or holds is False:
                self.unsure.append((box, text))
            # The level of the line is that of the bars: a frame below one of them
            # moves the middle of the whole.
            level = float(np.median([atom.middle for atom in _atoms]))
            half = max(level - box[1], box[3] - level)
            box = (box[0], level - half, box[2], level + half)
            self.found.append((box, text, len(self.found)))
        torn = [(i, box) for i, view in enumerate(views) for box in view.torn]
        for _i, box in torn:
            # A letter and a dash look like a piece of an exercise at one level of
            # ink. A real one does at another too, and is longer than that.
            seen = {i for i, other in torn if _overlap(box, other) > 0.3}
            if (
                len(seen) > 1
                and box[2] - box[0] > 3 * 8 * self.scale
                and not any(_overlap(box, f[0]) > 0.3 for f in self.found)
                and not any(_overlap(box, u[0]) > 0.3 for u in self.unsure)
            ):
                self.unsure.append((box, ""))
        if not self.found and len(self.unsure) < 2:
            self.unsure = []  # one doubt on a page without arithmetic
        pad = max(2, int(0.8 * self.scale))
        for (x0, y0, x1, y1), _text, _mark in self.found:
            painted[max(0, int(y0) - pad) : int(y1) + pad, max(0, int(x0) - pad) : int(x1) + pad] = 255
        self.painted = painted

    def detect_all(self, gray):
        if not self.scale:
            self._begin(None)
            return self._detect_all(gray)
        self.prepare(gray)
        boxes, pictures = self._detect_all(self.painted)
        width = boxes.shape[1] if len(boxes) else 5
        lines = [list(map(float, box)) for box in boxes]
        unit = 8 * self.scale
        short = [i for i, line in enumerate(lines) if line[2] - line[0] < 2.6 * unit]
        long = [i for i in range(len(lines)) if i not in short]
        self.homes: dict[int, list] = {}
        alone = []
        for found in self.found:
            home = self._home(lines, long, short, found[0])
            if home is None:
                alone.append(found)
            else:
                self.homes.setdefault(home, []).append(found)
        # Exercises on one level, with the labels standing before them.
        rows: list[list] = []
        for found in sorted(alone, key=lambda f: f[0][0]):
            level = (found[0][1] + found[0][3]) / 2
            row = next((r for r in rows if abs(r[0] - level) < 0.45 * unit), None)
            rows.append([level, [found]]) if row is None else row[1].append(found)
        gone: set[int] = set()
        made = []
        for level, members in rows:
            labels = [
                (lines[i][:4], None, i) for i in short
                if abs((lines[i][1] + lines[i][3]) / 2 - level) < 0.7 * unit and i not in gone
            ]
            labels = [
                label for label in labels
                if not any(_between(lines[i], label[0], f[0]) for f in members for i in long)
            ]
            if len(labels) != len(members):
                made += [[found] for found in members]
                continue
            gone |= {i for _box, _text, i in labels}
            made.append(sorted(labels + members, key=lambda e: e[0][0]))
        kept = [i for i in range(len(lines)) if i not in gone]
        self.homes = {kept.index(i): found for i, found in self.homes.items()}
        out = [lines[i] for i in kept]
        for row in made:
            level = sum((e[0][1] + e[0][3]) / 2 for e in row) / len(row)
            # Close together, or the wide gaps would tear the row apart again.
            right = max(e[0][2] for e in row)
            left = right - 1.6 * unit * len(row) if len(row) > 1 else row[0][0][0]
            self.rows[len(out)] = row
            out.append([left, level - 0.6 * unit, right, level + 0.6 * unit] + [1.0] * (width - 4))
        for i, found in self.homes.items():
            line = out[i]
            for box, _text, _n in found:
                if box[2] < line[0]:
                    line[0] -= unit
                elif box[0] > line[2]:
                    line[2] += unit
        return np.array(out, np.float32).reshape(-1, width), pictures

    def _home(self, lines, long, short, box) -> int | None:
        """The line of text an exercise belongs to: around it, or beside it with
        nothing between. Further away when that line ends with a colon."""
        unit, level, best = 8 * self.scale, (box[1] + box[3]) / 2, None
        for i in long:
            line = lines[i]
            if abs((line[1] + line[3]) / 2 - level) > 0.6 * min(line[3] - line[1], 1.6 * unit):
                continue
            gap = max(line[0] - box[2], box[0] - line[2])
            others = [lines[j] for j in long + short if j != i] + [f[0] for f in self.found if f[0] != box]
            if gap > 16 * unit or (gap > 0 and any(_between(o, line, box) for o in others)):
                continue
            if gap > 2.5 * unit:
                text = self._one_by_one(self.painted, np.array([line[:4]], np.float32))[0][0].strip()
                if not (text.startswith(":") if box[2] < line[0] else text.endswith(":")):
                    continue
            if best is None or gap < best[0]:
                best = (gap, i)
        return best[1] if best else None

    def recognize(self, gray, boxes, *args, **options):
        ours = self.page is not None and (
            gray is self.page or (gray.shape == self.page.shape and np.array_equal(gray, self.page))
        )
        if not ours or not len(boxes):
            return self._recognize(gray, boxes, *args, **options)
        out = list(self._recognize(self.painted, boxes, *args, **options))
        if len(boxes) <= max([*self.rows, *self.homes], default=-1):
            return out  # not the lines found above
        letters = [c for text, *_ in out for c in text if c.isalpha()]
        self.hebrew = 2 * sum(bool(_HEBREW.match(c)) for c in letters) > len(letters)
        self._set_model(out, boxes)
        for i, row in self.rows.items():
            out[i] = self._row(row, boxes[i])
        for i, found in self.homes.items():
            out[i] = self._with(out[i], found, boxes[i])
        if self.hebrew:
            self._mend_lists(out, boxes)
            for i, (text, sure, _tokens) in enumerate(out):
                if i in self.rows or _HEBREW.search(text):
                    continue
                if re.fullmatch(r"\.\d{1,2}", text.strip()):
                    # The number of a question, as it looks and not as it is typed.
                    out[i] = _tokens_of(text.strip()[1:] + ".", boxes[i], sure)
                elif re.search(r"\d.*\. ?\w$", text.strip()):
                    # `א. 3,500,400 ו-3,510,400` has no word to show its script.
                    again = self._beside_hebrew(self._last_piece(boxes[i]))
                    if again and re.fullmatch("\\.? ?[\u05d0-\u05d9]", again):
                        rest = re.sub(r"\. ?\w$", "", text.strip())
                        rest = re.sub(r"(?<=\d)-1 (?=\d)", "-\u05d5 ", rest)
                        out[i] = _tokens_of(rest + "." + again[-1], boxes[i], sure)
        return out

    def _mend_lists(self, out, boxes) -> None:
        """
        Reads the numbers of `: 10 , 5 , 12` again, one by one. With a space before
        each comma Indra drops most of them (`: , 15 ,`), and a list of data
        without its numbers looks like any other line. A list that cannot be
        read is a doubt. The text of a line runs from left to right here, and a
        list in a Hebrew line from right to left.
        """
        unit = 8 * self.scale
        for i, (text, sure, tokens) in enumerate(out):
            head = re.match(r"[^\u05d0-\u05ea:]*(?=:)", text)
            if i in self.rows or not head or not re.search(r"^\s*[.,]*\s*,|,\s*,", head.group()):
                continue
            if len(tokens) != len(text):
                continue
            box = [float(v) for v in boxes[i][:4]]
            y0, y1, end = max(int(box[1]) - 2, 0), int(box[3]) + 2, int(tokens[head.end()][1] - 0.35 * unit)
            band = self.painted[y0:y1, :end] < 160
            inked = np.flatnonzero(band.any(axis=0))
            pieces: list[list[int]] = []
            for x in inked[::-1]:  # leftwards from the colon
                if pieces and pieces[-1][0] - x <= 0.3 * unit:
                    pieces[-1][0] = int(x)
                elif not pieces or pieces[-1][0] - x < 3 * unit:
                    pieces.append([int(x), int(x) + 1])
                else:
                    break
            read = []
            for x0, x1 in pieces:
                rows = np.flatnonzero(band[:, x0:x1].any(axis=1))
                if rows[-1] - rows[0] < 0.65 * unit and rows[0] > 0.5 * len(band):
                    read.append(",")
                    continue
                crop = np.array([[x0 - 3, y0, x1 + 3, y1]], np.float32)
                number, certain, _t = self._one_by_one(self.painted, crop)[0]
                number = number.strip()
                read.append(number if certain > 0.9 and re.fullmatch(r"\.?\d+(?:[.,]\d+)*,?", number) else "")
            joined = " ".join(read)
            if not re.fullmatch(r"[\d.]\S*(?: ,|,)(?: \S+(?: ,|,))+ [\d.]\S*(?: [.,])?", joined) or "" in read:
                self.unsure.append((tuple(box), ""))
                continue
            left = pieces[-1][0]
            # The layout keeps the order of numbers in a row, so they are given
            # as they are read: from the colon on.
            # Its full stop is left out: in front of a number it is a decimal point.
            numbers = read[:-1] if read[-1] == "," else [*read[:-1], read[-1].lstrip(".")]
            whole = re.sub(" (?=,)", "", " ".join(numbers)) + " " + text[head.end():]
            out[i] = _tokens_of(whole, [left, box[1], box[2], box[3]], 0.95)
            for j, other in enumerate(boxes):
                if j != i and j not in self.rows and other[0] >= left - unit and other[2] <= end + unit and y0 < (other[1] + other[3]) / 2 < y1:
                    out[j] = ("", 1.0, [])

    def _last_piece(self, box) -> list[float]:
        """The rightmost word of a line."""
        x0, y0, x1, y1 = map(int, box[:4])
        inked = np.flatnonzero((self.painted[y0:y1, x0 : x1 + 4] < 160).any(axis=0))
        wide = np.flatnonzero(np.diff(inked) > 2.2 * self.scale)
        return [x0 + float(inked[wide[-1] + 1]) - 2, y0, x1, y1] if len(wide) else [x0, y0, x1, y1]

    def _mark(self, number: int) -> str:
        return chr((_FIRST_RTL if self.hebrew else _FIRST_LTR) + number)

    def _row(self, row, box) -> tuple[str, float, list]:
        """An exercise alone, or labels and exercises: `א. 1/4 ב. 1/2`."""
        parts = []
        for edges, text, number in row:
            if text is not None:
                parts.append(self._mark(number))
                continue
            label = self._one_by_one(self.painted, np.array([edges], np.float32))[0][0].strip()
            if self.hebrew and not _HEBREW.search(label):
                again = self._beside_hebrew(edges)
                if again and _HEBREW.search(again):
                    label = again
            name = re.sub(r"[\s.]", "", label)
            parts.append(("." + name if self.hebrew else name + ".") if name else "")
        return _tokens_of(" ".join(part for part in parts if part), box, 0.95)

    def _with(self, line, mine, box) -> tuple[str, float, list]:
        text, sure, tokens = line
        chars = self._ocr.vocab.chars
        tokens = [(t if isinstance(t, str) else chars[t - 1], x) for t, x, *_ in tokens]
        if any(len(t) > 1 for t, _x in tokens):
            text, sure, tokens = self._one_by_one(self.painted, np.asarray(box)[None])[0]
            tokens = [(t if isinstance(t, str) else chars[t - 1], x) for t, x, *_ in tokens]
        for (x0, _y0, x1, _y1), _text, number in mine:
            middle = min(max((x0 + x1) / 2, float(box[0]) + 2), float(box[2]) - 2)
            before = [t for t in tokens if t[1] < middle]
            after = [t for t in tokens if t[1] >= middle]
            # What is left of a bar or a frame at the edge of the exercise.
            while before and before[-1][0] in " ·":
                before.pop()
            while after and after[0][0] in " ·":
                after.pop(0)
            new = [(self._mark(number), middle)]
            if before and before[-1][0] not in ".,":
                new.insert(0, (" ", middle - 1))
            if after:
                new.append((" ", middle + 1))
            tokens = before + new + after
        if self.hebrew:
            # `. 25/4 .1` with one of its points read: it belongs to the 1.
            text = "".join(t for t, _x in tokens)
            for match in re.finditer(r"\. ?([\U0001e800-\U0001e8c4]) ?(?=\d{1,2}(?: |$))", text):
                a, b = match.span()
                x, step = tokens[a][1], (tokens[b - 1][1] - tokens[a][1]) / 3
                tokens[a:b] = [(c, x + i * step) for i, c in enumerate(f"{match.group(1)} .".ljust(b - a, "\0"))]
            tokens = [t for t in tokens if t[0] != "\0"]
            text = "".join(t for t, _x in tokens)
            if re.fullmatch(r"\W*[\U0001e800-\U0001e8c4] \d{1,2}", text):
                # `3. 17/4` without its point would be three and seventeen
                # quarters; a number that belongs there was read with it.
                at = text.rindex(" ") + 1
                tokens.insert(at, (".", tokens[at][1] - 1))
        return "".join(t for t, _x in tokens), max(sure, 0.9), tokens

    def _set_model(self, out, boxes) -> None:
        """A Hebrew word of this page, to set beside a letter that stands alone."""
        self._model = None
        words = [
            i for i, (text, sure, _t) in enumerate(out)
            if sure > 0.95 and len(_HEBREW.findall(text)) >= 4 and not re.search(r"[^\u05d0-\u05ea .:]", text)
        ]
        if words:
            x0, y0, x1, y1 = np.asarray(boxes[min(words, key=lambda i: boxes[i][2] - boxes[i][0])][:4], int)
            self._model = self.painted[max(0, y0 - 2) : y1 + 2, max(0, x0 - 2) : x1 + 2]

    def _beside_hebrew(self, edges) -> str | None:
        """What stands in this box, read with a Hebrew word at its left. A letter
        alone (`א.` before an exercise) comes back as N, 2 or 7."""
        if self._model is None:
            return None
        x0, y0, x1, y1 = map(int, edges)
        piece = self.painted[max(0, y0 - 2) : y1 + 2, max(0, x0 - 3) : x1 + 3]
        space = int(5 * self.scale)
        height = max(piece.shape[0], self._model.shape[0]) + 12
        strip = np.full((height, self._model.shape[1] + piece.shape[1] + space + 20), 255, np.uint8)
        at = 10
        for part in (self._model, piece):
            top = (height - part.shape[0]) // 2
            strip[top : top + part.shape[0], at : at + part.shape[1]] = part
            at += part.shape[1] + space
        whole = np.array([[10, 6, at - space, height - 6]], np.float32)
        _text, _sure, tokens = self._one_by_one(strip, whole)[0]
        chars, start = self._ocr.vocab.chars, 10 + self._model.shape[1] + 0.3 * space
        text = "".join(t if isinstance(t, str) else chars[t - 1] for t, x, *_ in tokens if x > start)
        return text.strip() or None

    def reading(self) -> tuple[list, list]:
        """(exercises, those that are not sure) of the last page image."""
        return self.found, self.unsure

    @staticmethod
    def restore(markdown: str, reading: tuple[list, list]) -> str:
        texts = {number: text.replace("_", "\\_") for _box, text, number in reading[0]}

        def put(match: re.Match) -> str:
            code = ord(match.group())
            return texts.get(code - (_FIRST_RTL if code >= _FIRST_RTL else _FIRST_LTR), "")

        # An exercise is no heading, though it stands alone and is large.
        rows = [
            re.sub(r"^#+ +", "", row) if _MARK.search(row) and not re.search(r"[^\W\d_]{2,}", _MARK.sub("", row)) else row
            for row in markdown.split("\n")
        ]
        # A column of exercises came back as one line. Fractions may be a list; two
        # calculations side by side are two.
        def beside(match: re.Match) -> str:
            pair = [put(re.match(".", mark)) for mark in match.groups()]
            calculated = all(re.search(r"[+=\u00d7\u00f7:\u00b7\u2212<>] ", text) for text in pair)
            return match.group(1) + ("\n\n" if calculated else " ")

        rows = [row if "<td" in row or "|" in row else _PAIR.sub(beside, row) for row in rows]
        rows = [
            apart(_MARK.sub(put, row), "<br>" if "<td" in row or "<th" in row or row.startswith("|") else "\n\n")
            for row in rows
        ]
        # What the layout dropped, with a picture say, must not vanish.
        left = [n for n in texts if not re.search(f"[{chr(_FIRST_RTL + n)}{chr(_FIRST_LTR + n)}]", markdown)]
        return "\n".join(rows) + "".join("\n\n" + texts[n] for n in left)


_VALUE = r"(?:\d+ \d+/\d+|\d+/\d+|\d+(?:[.,]\d+)*|(?:\\?_)+|[\u2610\u25ef])"
_SUM_RUN = re.compile(
    rf"(?:{_VALUE}|[=()])(?:[ \t]*(?:{_VALUE}|[-+\u2212\u2013\u00d7\u00f7\u00b7:xX=()]))*"
)
_SUM_TOKEN = re.compile(rf"{_VALUE}|[-+\u2212\u2013\u00d7\u00f7\u00b7:xX=()]")


def _worth(tokens: list[str]) -> Fraction | None:
    """The value of one side of an exercise; None when it cannot be worked out."""
    text = ""
    for token in tokens:
        if re.match(r"[\\_\u2610\u25ef]", token):
            return None
        if re.match(r"\d", token):
            token = re.sub(r"(?<=\d),(?=\d{3}(?!\d))", "", token).replace(",", ".")
            whole, _, part = token.rpartition(" ")
            try:
                value = Fraction(whole or 0) + Fraction(part)
            except (ValueError, ZeroDivisionError):
                return None
            text += f"Fraction({value.numerator},{value.denominator})"
        elif token in "()":
            text += token
        else:
            text += {"x": "*", "X": "*", "\u00d7": "*", "\u00b7": "*", ":": "/", "\u00f7": "/", "+": "+"}.get(token, "-")
    # Only numbers written here and the four signs: nothing of the page is run.
    if not re.fullmatch(r"(?:Fraction\(\d+,\d+\)|[-+*/()])+", text) or re.search(r"\*\*|//", text):
        return None  # two signs together would be a power to Python
    try:
        return eval(text, {"__builtins__": {}, "Fraction": Fraction})
    except Exception:
        return None


def _holds(text: str) -> bool | None:
    """Is the equation true? None when a side is blank or is not of numbers only."""
    sides = [
        [m.group() for m in _SUM_TOKEN.finditer(side)] for side in text.split("=")
        if side.strip()
    ]
    if len(sides) < 2 or "..." in text:
        return None
    values = [_worth(side) for side in sides]
    known = {value for value in values if value is not None}
    return False if len(known) > 1 else None if None in values else True


def apart(text: str, between: str) -> str:
    """
    Puts exercises that came back as one line on lines of their own. Two numbers
    with no sign between them belong to two exercises (`5 = 7 - 2 6 = 11 - 5`), and so do
    the two sides of `9 \u00d7 632 = 612 \u00d7 5 =` when they are not equal.
    """

    def split(match: re.Match) -> str:
        run = match.group()
        tokens = [(m.group(), m.start(), m.end()) for m in _SUM_TOKEN.finditer(run)]
        pieces: list[list] = [[]]
        for token in tokens:
            last = pieces[-1][-1][0] if pieces[-1] else ""
            if last and re.match(r"[\d_\\\u2610)]", last) and re.match(r"[\d_\\\u2610]", token[0]):
                pieces.append([])
            pieces[-1].append(token)
        if len(pieces) > 1 and not all(
            any(t[0] == "=" for t in piece) and sum(bool(re.match(r"[\d_\\\u2610]", t[0])) for t in piece) > 1
            for piece in pieces[1:]
        ) or len(pieces) > 1 and not any(t[0] == "=" for t in pieces[0]):
            pieces = [tokens]
        out: list[list] = []
        for piece in pieces:
            sides: list[list] = [[]]
            for token in piece:
                sides[-1].append(token)
                if token[0] == "=":
                    sides.append([])
            values = [_worth([t[0] for t in side if t[0] != "="]) for side in sides]
            signs = [sum(t[0] in "-+\u2212\u2013\u00d7\u00f7\u00b7:xX" for t in side) for side in sides]
            if (
                len(sides) > 2 and not sides[-1] and all(signs[:-1])
                and all(v is not None for v in values[:-1]) and len(set(values[:-1])) == len(values) - 1
            ):
                out += sides[:-1]
            else:
                out.append(piece)
        return between.join(run[piece[0][1] : piece[-1][2]] for piece in out if piece) if len(out) > 1 else run

    return "".join(
        part if part.startswith("<") or part.count("=") < 2 else _SUM_RUN.sub(split, part)
        for part in re.split(r"(</?[a-zA-Z][^<>]*>)", text)
    )


def _overlap(a, b) -> float:
    w = min(a[2], b[2]) - max(a[0], b[0])
    h = min(a[3], b[3]) - max(a[1], b[1])
    if w <= 0 or h <= 0:
        return 0.0
    return w * h / min((a[2] - a[0]) * (a[3] - a[1]), (b[2] - b[0]) * (b[3] - b[1]))


def _between(box, a, b) -> bool:
    """Does `box` stand between a and b, on their level?"""
    left, right = (a, b) if a[0] < b[0] else (b, a)
    middle, level = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return left[2] - 2 < middle < right[0] + 2 and (min(a[1], b[1]) < level < max(a[3], b[3]))


def _tokens_of(text: str, box, sure: float) -> tuple[str, float, list]:
    """A line that was put together, its characters evenly over the box."""
    step = (float(box[2]) - float(box[0])) / max(1, len(text))
    return text, sure, [(c, float(box[0]) + (i + 0.5) * step) for i, c in enumerate(text)]
