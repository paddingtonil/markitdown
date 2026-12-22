"""
Whether each page of a PDF came out in the order it is read in.

completeness.py counts words, so a passage moved to the end of its page, or
answers torn into table cells with their letters backwards, passes it with
every word present. This compares places instead:

  moved     a line printed under another comes before it in the result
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


def _places(words: list[str]) -> dict[tuple[str, ...], list[int]]:
    places = defaultdict(list)
    for at in range(len(words) - _KEY_WORDS + 1):
        places[tuple(words[at : at + _KEY_WORDS])].append(at)
    return places


def judge_page(runs, markdown: str) -> tuple[int, int, int]:
    """(pairs of lines that changed places, pairs compared, words backwards)."""
    plain = re.sub(r"<br>|[|*_#>\\]", " ", markdown)
    result = completeness.words(plain)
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
                moved, pairs, backwards = judge_page(_runs(page), markdown[number])
            finally:
                page.close()
            if backwards >= _MIN_BACKWARDS:
                reversed_words.append(number)
            if (
                pairs >= _MIN_PAIRS
                and moved > _MAX_MOVED_SHARE * pairs
            ):
                out_of_order.append(number)
    finally:
        document.close()
    return out_of_order, reversed_words
