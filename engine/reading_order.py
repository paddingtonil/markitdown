"""
Whether each page of a PDF came out in the order it is read in.

completeness.py counts words, so a passage moved to the end of its page, or
answers torn into table cells with their letters backwards, passes it with
every word present. This compares places instead:

  moved     a line printed under another comes before it in the result
  torn      a line stands between two lines of a column beside it
  backwards words that are in the result only with their letters reversed

The page is read a second time with pdfium. A page is judged only where the
two readings can be compared; the rest is left out, never guessed.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict

import completeness

# A run of text is looked up by this many of its words, or not at all.
_KEY_WORDS = 3
# Pages with fewer pairs of lines than this say nothing.
_MIN_PAIRS = 20
# Measured on 13 books: 28-53% on pages with a passage out of place, up to 18%
# on pages whose small notes were lifted out of the text on purpose.
_MAX_MOVED_SHARE = 0.2
_MIN_BACKWARDS = 4
# Lines cut off from the next one by a line of another column.
_MIN_TORN = 4
_MAX_TORN_SHARE = 0.15
# Below this share of the page's words found as they are, the second reading
# itself is wrong (a font with false letters, a file stored backwards).
_MIN_SHARED_WORDS = 0.7
_HEBREW = re.compile(r"[א-ת]{3,}")
_FINAL_LETTERS = str.maketrans("ךםןףץ", "כמנפצ")


def _runs(page) -> list[tuple[float, float, float, float, list[str]]]:
    """(left, top, right, bottom, words) of each run of text; y grows upwards."""
    text = page.get_textpage()
    try:
        out = []
        for index in range(text.count_rects()):
            left, bottom, right, top = text.get_rect(index)
            words = completeness.words(text.get_text_bounded(left, bottom, right, top))
            if words:
                out.append((left, top, right, bottom, words))
        return out
    finally:
        text.close()


def _hebrew_lines(runs, turned: bool):
    """
    `runs` joined into lines that read from right to left.

    pdfium often gives each Hebrew word as a run of its own, and the words of a
    longer run from left to right (`turned`). Three words in a row were then
    never found in the result, and nearly every Hebrew page passed unchecked.
    """
    lines: list[list] = []
    for run in sorted(runs, key=lambda run: -run[2]):
        left, top, right, bottom, words = run
        height = top - bottom
        for line in lines:
            # Level with the line, and no further from its end than a wide space.
            if (
                min(top, line[1]) - max(bottom, line[3]) >= 0.5 * min(height, line[1] - line[3])
                and -0.5 * height <= line[0] - right <= 1.2 * max(height, line[1] - line[3])
            ):
                line[0] = min(left, line[0])
                line[1], line[3] = max(top, line[1]), min(bottom, line[3])
                line[4] = line[4] + (words[::-1] if turned else words)
                break
        else:
            lines.append([left, top, right, bottom, words[::-1] if turned else list(words)])
    return [tuple(line) for line in lines]


def _ways(runs) -> list:
    """`runs` as they are and, on a Hebrew page, joined into lines."""
    ways = [runs]
    letters = [word for run in runs for word in run[4]]
    if sum(1 for word in letters if _HEBREW.search(word)) >= 0.3 * len(letters):
        ways += [_hebrew_lines(runs, turned) for turned in (False, True)]
    return ways


def judge_runs(runs, markdown: str) -> tuple[int, int, int]:
    """`judge_page` for the way of joining the runs that finds most lines again."""
    return max((judge_page(way, markdown) for way in _ways(runs)), key=lambda found: found[1])


def _torn_lines(runs, markdown: str) -> tuple[int, int]:
    result, in_table, _quoted = _result_words(markdown)
    places, own = _places(result), _places([word for run in runs for word in run[4]])
    located = []
    for left, top, right, bottom, words in runs:
        keys = [tuple(words[at : at + _KEY_WORDS]) for at in range(len(words) - _KEY_WORDS + 1)]
        hits = [places[key][0] for key in keys if len(places.get(key, ())) == 1 and len(own[key]) == 1]
        if hits:
            located.append((left, top, right, bottom, min(hits), max(hits) + _KEY_WORDS - 1))

    def level(a, b) -> bool:
        return min(a[1], b[1]) - max(a[3], b[3]) >= 0.5 * min(a[1] - a[3], b[1] - b[3])

    torn = pairs = 0
    for line in located:
        left, top, right, bottom, start, end = line
        height = top - bottom
        below = [
            other
            for other in located
            if other is not line
            and -0.3 * height <= bottom - other[1] <= 1.2 * height
            and min(right, other[2]) - max(left, other[0]) >= 0.6 * min(right - left, other[2] - other[0])
        ]
        if not below or in_table[start]:
            continue
        following = max(below, key=lambda other: other[1])
        pairs += 1
        torn += any(
            end < other[4] < following[4]
            and (other[0] >= right - 2 or other[2] <= left + 2)
            and other[3] < top + 2 * height
            and other[1] > following[3] - 2 * height
            and not level(other, line)
            and not level(other, following)
            for other in located
        )
    return torn, pairs


def torn_lines(runs, markdown: str) -> tuple[int, int]:
    """
    (lines cut off from the line right under them, lines compared).

    Two columns written line by line in turn keep the order from top to bottom
    in each of them, so `judge_page` finds nothing. Here a line of one column
    stands between two lines of another. A line level with one of the two does
    not count: rows of short answers, or one line with a wide gap in it, are
    read across.
    """
    return max((_torn_lines(way, markdown) for way in _ways(runs)), key=lambda found: found[1])


def _is_torn(torn: int, pairs: int) -> bool:
    return torn >= _MIN_TORN and torn > _MAX_TORN_SHARE * pairs


def _places(words: list[str]) -> dict[tuple[str, ...], list[int]]:
    places = defaultdict(list)
    for at in range(len(words) - _KEY_WORDS + 1):
        places[tuple(words[at : at + _KEY_WORDS])].append(at)
    return places


def _result_words(markdown: str) -> tuple[list[str], list[bool], list[bool]]:
    """The words of the result, and for each whether it is in a table or a quotation."""
    result: list[str] = []
    in_table: list[bool] = []
    quoted: list[bool] = []
    for line in markdown.split("\n"):
        words = completeness.words(re.sub(r"<br>|[|*_#>\\]", " ", line))
        result += words
        in_table += [line.lstrip().startswith("|")] * len(words)
        quoted += [line.startswith(">")] * len(words)
    return result, in_table, quoted


def judge_page(runs, markdown: str) -> tuple[int, int, int]:
    """(pairs of lines that changed places, pairs compared, words backwards)."""
    result, _tables, quoted = _result_words(markdown)
    source = [word for run in runs for word in run[4]]
    have, theirs = Counter(result), Counter(source)
    if not source or (have & theirs).total() < _MIN_SHARED_WORDS * len(source):
        return 0, 0, 0

    backwards = 0
    for word, count in (have - theirs).items():
        turned = word[::-1]
        if _HEBREW.fullmatch(word) and turned != word and (theirs - have)[turned] > 0:
            backwards += min(count, (theirs - have)[turned])

    places, own = _places(result), _places(source)
    located = []
    for left, top, right, bottom, words in runs:
        for at in range(len(words) - _KEY_WORDS + 1):
            key = tuple(words[at : at + _KEY_WORDS])
            if len(places.get(key, ())) == 1 and len(own[key]) == 1:
                # A box beside the text, set as a quotation, is moved on purpose.
                if not quoted[places[key][0]]:
                    located.append((left, top, right, bottom, places[key][0]))
                break

    # Every pair of lines in one column, not neighbours only: a passage moved
    # whole breaks a single pair of neighbours, however long it is.
    moved = pairs = 0
    for index, (left, top, right, bottom, at) in enumerate(located):
        for other in located[index + 1 :]:
            if min(right, other[2]) - max(left, other[0]) < 0.6 * min(right - left, other[2] - other[0]):
                continue
            if other[1] <= bottom + 0.3 * (top - bottom):
                pairs += 1
                moved += other[4] < at
            elif top <= other[3] + 0.3 * (other[1] - other[3]):
                pairs += 1
                moved += at < other[4]
    return moved, pairs, backwards


def suspicious_pages(
    path: str, pages: list[tuple[int, str]]
) -> tuple[list[int], list[int]]:
    """The pages of `path` with lines out of order, and those with words
    written backwards."""
    import pypdfium2

    markdown: dict[int, str] = defaultdict(str)
    for number, chunk in pages:
        markdown[number] += "\n" + chunk
    out_of_order, reversed_words = [], []
    document = pypdfium2.PdfDocument(path)
    try:
        for number in sorted(markdown):
            if not 1 <= number <= len(document):
                continue
            page = document[number - 1]
            try:
                if page.get_rotation():
                    continue
                runs = _runs(page)
                moved, pairs, backwards = judge_runs(runs, markdown[number])
                torn = _is_torn(*torn_lines(runs, markdown[number]))
            finally:
                page.close()
            if backwards >= _MIN_BACKWARDS:
                reversed_words.append(number)
            if torn or (pairs >= _MIN_PAIRS and moved > _MAX_MOVED_SHARE * pairs):
                out_of_order.append(number)
    finally:
        document.close()
    return out_of_order, reversed_words
