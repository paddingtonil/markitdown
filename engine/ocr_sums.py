"""
Exercises written in columns (sums, long multiplication, long division) on a
scanned page, run in the OCR worker of convert_driver.py.

Indra returns lines of text, not the place of a digit, and it misses most of
the operation signs: a lone minus was never read. Here every digit of its lines
is matched with a shape in the picture, the signs and rules are read from the
picture itself, and the result goes to the same functions that lay out the
exercises of a PDF with text, so that there is one rule for what an exercise is.

A number of shapes that differs from the number of digits that were read, or a
shape nobody read, blocks the exercise it stands in: it stays lines of text,
and the page is named in a warning.
"""

import re
import statistics

_SIGN_LINE = str.maketrans({"X": "×", "x": "×", "−": "-", "–": "-"})
_NUMBER_LINE = re.compile(r"[-+×]?[\d.,]*\d[\d.,]*|[-+×]")
# The width of a page in points; the functions for PDFs measure in points.
_PAGE_WIDTH = 595.0
# Stands for a stretch of words; a shape that was not read is a `?`.
_WORDS = "\ufffd"


class _Page:
    """As much of a pdfplumber page as the functions for PDFs look at."""

    def __init__(self, chars: list[dict], lines: list[dict]) -> None:
        self.objects = {"char": chars, "rect": lines}

    @property
    def chars(self) -> list[dict]:
        return self.objects["char"]

    def flush_cache(self, _names) -> None:
        pass


def _number(text: str) -> str | None:
    """The digits and signs of a line that holds nothing else."""
    text = "".join(text.split()).translate(_SIGN_LINE)
    return text if _NUMBER_LINE.fullmatch(text) else None


def _shapes(gray, digit: float):
    """(boxes of the glyphs, boxes of the rules, the picture without rules)."""
    import cv2
    import numpy as np

    dark = (gray < 150).astype(np.uint8)
    rules = []
    lines = np.zeros_like(dark)
    # Further down than across: a `1` is an upright too.
    across, down = max(12, int(1.15 * digit)), max(12, int(1.5 * digit))
    for kernel, thicken in (((1, across), (3, 1)), ((down, 1), (1, 3))):
        thick = cv2.dilate(dark, np.ones(thicken, np.uint8))
        found = cv2.morphologyEx(thick, cv2.MORPH_OPEN, np.ones(kernel, np.uint8)) & dark
        count, _, stats, _ = cv2.connectedComponentsWithStats(found, connectivity=8)
        for x, y, width, height, _area in stats[1:count].tolist():
            if min(width, height) <= 0.3 * digit and max(width, height) >= max(kernel):
                rules.append((x, y, x + width, y + height))
                lines[y:y + height, x:x + width] |= found[y:y + height, x:x + width]
    rest = dark & (1 - cv2.dilate(lines, np.ones((3, 3), np.uint8)))
    count, _, stats, _ = cv2.connectedComponentsWithStats(rest, connectivity=8)
    glyphs = [
        (x, y, x + width, y + height)
        for x, y, width, height, area in stats[1:count].tolist()
        if area >= max(6, 0.008 * digit * digit) and max(width, height) < 3 * digit
    ]
    return glyphs, rules, rest


def _outside_grids(rules: list[tuple], digit: float) -> list[tuple]:
    """The rules that are not the lines of a table: two or more across and two
    or more down that touch. The corner of a long division has one of each."""
    slack = 0.3 * digit
    groups: list[list[tuple]] = []
    for rule in rules:
        touching = [
            group for group in groups
            if any(
                rule[0] - slack < other[2] and other[0] < rule[2] + slack
                and rule[1] - slack < other[3] and other[1] < rule[3] + slack
                for other in group
            )
        ]
        groups = [g for g in groups if g not in touching] + [[rule] + [o for g in touching for o in g]]

    def is_grid(group: list[tuple]) -> bool:
        levels = {round(r[1] / digit) for r in group if r[2] - r[0] > r[3] - r[1]}
        places = {round(r[0] / digit) for r in group if r[2] - r[0] <= r[3] - r[1]}
        return len(levels) > 1 and len(places) > 1

    return [rule for group in groups if not is_grid(group) for rule in group]


def _is_fraction_bar(bar: tuple, glyphs: list[tuple], digit: float) -> bool:
    """A short line with a number close above it and another close below."""
    near = [
        g for g in glyphs
        if g[3] - g[1] > 0.5 * digit and bar[0] - 0.3 * digit < (g[0] + g[2]) / 2 < bar[2] + 0.3 * digit
    ]
    return (
        any(-0.2 * digit < bar[1] - g[3] < 0.6 * digit for g in near)
        and any(-0.2 * digit < g[1] - bar[3] < 0.6 * digit for g in near)
    )


def _empty_squares(gray, digit: float, glyphs: list[tuple]) -> list[tuple]:
    """The empty squares for missing digits, drawn in any grey; none on squared
    paper, where digits stand in squares too."""
    import cv2
    import numpy as np

    light = (gray > 240).astype(np.uint8)
    count, _, stats, _ = cv2.connectedComponentsWithStats(light, connectivity=4)
    squares, filled = [], 0
    for x, y, width, height, area in stats[1:count].tolist():
        if not (1.1 * digit < width < 3 * digit and 0.7 * height < width < 1.4 * height):
            continue
        inside = any(
            x < (g[0] + g[2]) / 2 < x + width and y < (g[1] + g[3]) / 2 < y + height
            and g[3] - g[1] > 0.5 * digit
            for g in glyphs
        )
        if inside:
            filled += 1
        elif area > 0.9 * width * height:
            squares.append((x, y, x + width, y + height))
    return squares if filled <= 0.3 * len(squares) else []


def _joined(glyphs: list[tuple], digit: float) -> list[tuple]:
    """Glyphs from left to right; the pieces of a broken one, which stand close
    over one another, are one."""
    out: list[tuple] = []
    for g in sorted(glyphs):
        for i, last in enumerate(out):
            shared = min(last[2], g[2]) - max(last[0], g[0])
            apart = max(last[1], g[1]) - min(last[3], g[3])
            if shared > 0.5 * min(last[2] - last[0], g[2] - g[0]) and apart < 0.25 * digit:
                out[i] = (
                    min(last[0], g[0]), min(last[1], g[1]), max(last[2], g[2]), max(last[3], g[3])
                )
                break
        else:
            out.append(g)
    return out


def lift(gray, lines) -> tuple[list[tuple[tuple[float, float, float, float], str]], object, bool]:
    """
    (the exercises laid out, each as its box in the picture and its table; the
    picture without them, or None; whether another was seen but not laid out).
    `lines` are Indra's, with `box`, `text` and `conf`.
    """
    numbers = [(line, _number(line.text)) for line in lines]
    heights = [
        line.box[3] - line.box[1] for line, text in numbers if text and any(c.isdigit() for c in text)
    ]
    if len(heights) < 2:
        return [], None, False
    from markitdown.converters import _pdf_converter as pdf

    # A line's box is a little taller than its digits.
    digit = 0.85 * statistics.median(heights)
    glyphs, rules, rest = _shapes(gray, digit)
    rules = _outside_grids(rules, digit)
    scale = _PAGE_WIDTH / min(gray.shape[:2])
    chars: list[dict] = []
    taken: set[tuple] = set()

    def add(text: str, box, size: float, base: float) -> None:
        """`base` is where the feet of a line of digits stand, in pixels."""
        bottom = base + 0.2 * size
        chars.append({
            "object_type": "char", "text": text, "upright": True, "fontname": "", "size": size * scale,
            "x0": box[0] * scale, "x1": box[2] * scale, "width": (box[2] - box[0]) * scale,
            "adv": (box[2] - box[0]) * scale, "top": (bottom - size) * scale,
            "bottom": bottom * scale, "doctop": (bottom - size) * scale,
        })

    def add_sign(sign: str, box, size: float) -> None:
        add(sign, box, size, (box[1] + box[3]) / 2 + 0.3 * size)

    def inside(line, wider: float = 0.0) -> list[tuple]:
        x0, y0, x1, y1 = line.box
        slack = 0.15 * (y1 - y0)
        x0, x1 = x0 - wider, x1 + wider
        return [
            g for g in glyphs
            if g not in taken and x0 - slack < (g[0] + g[2]) / 2 < x1 + slack
            and y0 - slack < (g[1] + g[3]) / 2 < y1 + slack
        ]

    for line, text in numbers:
        if text and any(c.isdigit() for c in text):
            # Between digits far apart the box may stop short of the last one.
            for wider in (0.0, digit):
                members = inside(line, wider)
                own = _joined(members, digit)
                if len(own) >= len(text):
                    break
            if not own:
                continue  # The digits of this line were read in another one.
            if len(own) != len(text):
                # A dot that is not in the picture.
                bare = text.replace(".", "").replace(",", "")
                text = bare if len(own) == len(bare) else text
            if len(own) == len(text):
                tall = [g for g, c in zip(own, text) if c.isdigit()]
                size = statistics.median(g[3] - g[1] for g in tall) / 0.68
                base = statistics.median(g[3] for g in tall)
                for box, c in zip(own, text):
                    if c in "-+×":
                        add_sign(c, box, size)
                    else:
                        add(c, box, size, base)
                taken.update(members)
                continue
        elif text:
            own = inside(line)
            if own:
                box = (min(g[0] for g in own), min(g[1] for g in own), max(g[2] for g in own), max(g[3] for g in own))
                add_sign(text, box, digit / 0.68)
                taken.update(own)
            continue
        elif not line.text.strip():
            continue  # Looked at below, as a shape nobody read.
        # Words, or digits that could not be told apart: nothing to lay out.
        x0, y0, x1, y1 = line.box
        step = max(y1 - y0, 1)
        at = x0
        unread = "?" if text else _WORDS
        while at < x1:
            add(unread, (at, y0, min(at + step, x1), y1), digit / 0.68, y1 - 0.15 * step)
            chars[-1]["number"] = bool(text)
            at += step
        taken.update(inside(line))

    size = digit / 0.68
    for g in _joined([g for g in glyphs if g not in taken], digit):
        width, height = g[2] - g[0], g[3] - g[1]
        if max(width, height) < 0.3 * digit:
            continue  # A speck.
        sign = _sign(rest, g, pdf) if max(width, height) < 1.3 * digit else None
        if sign == "\u2212" and _is_fraction_bar(g, glyphs, digit):
            continue
        if sign:
            add_sign(sign, g, size)
        elif height > 0.5 * digit:
            add("?", g, size, g[3])
    shapes = [
        {"object_type": "rect", "x0": r[0] * scale, "x1": r[2] * scale, "top": r[1] * scale, "bottom": r[3] * scale}
        for r in rules + _empty_squares(gray, digit, glyphs)
    ]

    page = _Page(chars, shapes)
    pdf._column_sums.clear()
    pdf._column_sum_areas.clear()
    pdf._left_sums[0] = 0
    pdf._lift_long_divisions(page)
    pdf._lift_column_sums(page)
    left = bool(
        pdf._left_sums[0] or pdf._unaligned_sums(page)
        or pdf._unaligned_sums(page, ruled=False) or pdf._sums_without_sign(page)
    )
    # A digit, a sign or a shape nobody read right beside an exercise belongs
    # to it: a table without it would look whole and be wrong.
    reach = 1.2 * size * scale
    whole = []
    for (x0, y0, x1, y1), cells in zip(pdf._column_sum_areas, pdf._column_sums):

        def near(c: dict) -> float:
            """How far above or below it counts: further in the same columns,
            where digits that touch (999) can hide a row or pass for a rule."""
            return 1.0 if c["text"] in "?0123456789" and x0 < (c["x0"] + c["x1"]) / 2 < x1 else 0.5

        if any(
            c["text"] in "?0123456789.,_+-\u2212×"
            and x0 - reach < c["x1"] and c["x0"] < x1 + reach
            and y0 - near(c) * reach < c["bottom"] and c["top"] < y1 + near(c) * reach
            for c in page.chars
        ):
            left = True
        else:
            whole.append(((x0, y0, x1, y1), cells))
    left = left or _sign_over_rule(page)
    if not whole:
        return [], None, left
    found = [
        (tuple(v / scale for v in area), pdf._render_markdown_table(cells))
        for area, cells in whole
    ]
    # Exercises are numbered from left to right, row after row.
    found.sort(key=lambda item: (round(item[0][1] / (3 * digit)), item[0][0]))
    clean = gray.copy()
    pad = round(0.4 * digit)
    for (x0, y0, x1, y1), _table in found:
        own = [
            r for r in rules
            if x0 - digit < (r[0] + r[2]) / 2 < x1 + digit and y0 - pad < (r[1] + r[3]) / 2 < y1 + pad
        ]
        x0, x1 = min([x0] + [r[0] for r in own]), max([x1] + [r[2] for r in own])
        clean[max(0, int(y0) - pad):int(y1) + pad, max(0, int(x0) - pad):int(x1) + pad] = 255
    return found, clean, left


def _sign_over_rule(page: _Page) -> bool:
    """Is there a number with a sign before it and, below it or below the
    numbers under it, a rule? So stands a sum whose first line was read together
    with the words beside it, or which has a digit nobody read."""
    # Not the other shapes nobody read: those are mostly parts of drawings.
    digits = [c for c in page.chars if c["text"].isdigit() or c.get("number")]

    def under_something(d: dict, size: float) -> bool:
        return any(
            c["text"] not in "+-\u2212×" and min(c["x1"], d["x1"]) > max(c["x0"], d["x0"])
            and 0.5 * size < d["bottom"] - c["bottom"] < 2 * size
            for c in page.chars
        )

    def over_rule(d: dict, size: float) -> bool:
        for _row in range(10):
            if any(
                s["x0"] < d["x1"] < s["x1"] + 0.5 * size and s["x1"] - s["x0"] < 15 * size
                and 0 < s["top"] - (d["top"] + d["bottom"]) / 2 < size
                for s in page.objects["rect"]
            ):
                return True
            below = [
                c for c in digits
                if min(c["x1"], d["x1"]) > max(c["x0"], d["x0"]) and 0.5 * size < c["bottom"] - d["bottom"] < 2 * size
            ]
            if not below:
                return False
            d = min(below, key=lambda c: c["bottom"])
        return False

    return any(
        abs(d["bottom"] - c["bottom"]) < 0.3 * c["size"]
        and 0 < d["x0"] - c["x1"] < (1.8 if c["text"] == "+" else 1) * c["size"]
        and under_something(d, c["size"]) and over_rule(d, c["size"])
        for c in page.chars if c["text"] in "+-\u2212×"
        for d in digits
    )


def _sign(rest, box: tuple, pdf) -> str | None:
    from PIL import Image

    x0, y0, x1, y1 = box
    picture = Image.new("L", (x1 - x0 + 4, y1 - y0 + 4), 255)
    picture.paste(Image.fromarray((1 - rest[y0:y1, x0:x1]) * 255), (2, 2))
    return pdf._sign_in_picture(picture)


def keep_labels(markdown: str, page, first) -> str:
    """`markdown` of the second reading, `page`, with a short label such as the
    letter of a question as the `first` reading had it, if that was surer: alone
    in a white page such a letter is easily misread."""
    paragraphs = markdown.split("\n\n")
    for line in page.lines:
        if len(line.text.strip()) > 3 or paragraphs.count(line.text.strip()) != 1:
            continue
        x, y = (line.box[0] + line.box[2]) / 2, (line.box[1] + line.box[3]) / 2
        for old in first.lines:
            if (
                old.box[0] < x < old.box[2] and old.box[1] < y < old.box[3]
                and old.conf > line.conf and 0 < len(old.text.strip()) <= 3
            ):
                paragraphs[paragraphs.index(line.text.strip())] = old.text.strip()
                break
    return "\n\n".join(paragraphs)


def insert(markdown: str, page, found: list[tuple[tuple[float, float, float, float], str]]) -> str:
    """`markdown` of the page read without its exercises, with each of them
    back below the text it stood under or beside."""
    paragraphs = markdown.split("\n\n")
    plain = ["".join(re.findall(r"\w", p)) for p in paragraphs]
    after: dict[int, list[str]] = {}
    for (x0, y0, x1, _y1), table in found:
        place = -1
        above = [line for line in page.lines if line.text.strip() and line.box[1] < y0 + 0.3 * (x1 - x0)]
        for line in sorted(above, key=lambda line: line.box[3], reverse=True):
            words = "".join(re.findall(r"\w", line.text))
            hits = [i for i, text in enumerate(plain) if words and words in text]
            if hits:
                # The paragraph with the least besides this line; of several
                # alike, the one as far down as the line is.
                least = min(len(plain[i]) for i in hits)
                alike = [i for i in hits if len(plain[i]) == least]
                earlier = sum(
                    other.box[1] < line.box[1] and "".join(re.findall(r"\w", other.text)) == words
                    for other in page.lines
                )
                place = alike[min(earlier, len(alike) - 1)]
                break
        after.setdefault(place, []).append(table)
    out = after.get(-1, [])
    for i, paragraph in enumerate(paragraphs):
        out = out + [paragraph] + after.get(i, [])
    return "\n\n".join(p for p in out if p.strip())
