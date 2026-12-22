"""
A second reading of a scanned book, to check the OCR against.

Many scans carry an invisible text layer written by the scanner's own OCR. It is
too rough to deliver (lines reversed, noise where it met a script it cannot
read), but it was made independently of ours: a page whose words are in the
layer and not in our text has lost something, and a word both readings agree on
was read correctly.

The layer is never believed blindly. It counts only when it agrees with our text
over most of the book (a PDF whose fonts decode to wrong letters never does),
and of its words only those seen elsewhere in the book count as missing: on a
Hebrew-Arabic leaflet the layer held 50 "words" like JJJLJJ for correct Arabic.
"""

import re
import statistics
from collections import Counter
from dataclasses import dataclass

_MARKS = re.compile("[\u0591-\u05c7\"'\u05f3\u05f4]")
_WORD = re.compile(r"(?<![^\W\d_])[^\W\d_]{3,}(?![^\W\d_])")
_TAG = re.compile(r"<[^>]+>")
_FLOATING_MARK = re.compile(r"\s[\u0591-\u05c7]+(?=[א-ת])")

_MIN_PAGE_WORDS = 15
_MIN_PAGES = 3
# Median page agreement: 0.98 on a real scan with a layer. A layer that decodes
# to wrong letters shares next to nothing.
_TRUSTED_FROM = 0.8
# A page has lost text when this many known words are gone, and this share.
_MIN_LOST = 10
_LOST_SHARE = 0.25


def words(text: str) -> Counter:
    return Counter(_WORD.findall(_MARKS.sub("", _TAG.sub(" ", text)).lower()))


@dataclass
class PageMatch:
    number: int
    total: int  # known words of the layer on this page
    missing: list[str]  # of those, the ones our text does not have

    @property
    def lost_text(self) -> bool:
        return len(self.missing) >= _MIN_LOST and len(self.missing) > _LOST_SHARE * self.total


def is_trusted(layers: list[str], pages: list[str]) -> bool:
    shares = []
    for layer, page in zip(layers, pages):
        theirs = words(layer)
        if theirs.total() >= _MIN_PAGE_WORDS:
            shares.append((theirs & words(page)).total() / theirs.total())
    return len(shares) >= _MIN_PAGES and statistics.median(shares) >= _TRUSTED_FROM


def compare(layers: list[str], pages: list[str]) -> list[PageMatch]:
    """One PageMatch per page, in order. Call `is_trusted` first."""
    theirs = [words(layer) for layer in layers]
    ours = [words(page) for page in pages]
    known = set().union(*ours)
    on_pages = Counter(word for page in theirs for word in page)
    known |= {word for word, count in on_pages.items() if count >= 2}
    matches = []
    for number, (raw_layer, layer, page) in enumerate(
        zip(layers, theirs, ours), start=1
    ):
        # Trust is document-wide, but a pointed page can still have a broken
        # hidden layer (`סנברג ְּקַּז`). It must not force good native text to
        # be replaced by our OCR. Exclude only that page from the comparison.
        if _FLOATING_MARK.search(raw_layer):
            matches.append(PageMatch(number, 0, []))
            continue
        matches.append(
            PageMatch(
                number,
                sum(count for word, count in layer.items() if word in known),
                [word for word in (layer - page).elements() if word in known],
            )
        )
    return matches


def report(matches: list[PageMatch]) -> tuple[str, str | None, list[int]]:
    """(line for the card, warning or None, pages that lost text)."""
    total = sum(match.total for match in matches)
    found = total - sum(len(match.missing) for match in matches)
    note = (
        f"Compared with the scan's own hidden text: {found:,} of {total:,} "
        f"known words found ({100 * found // total if total else 0}%)"
    )
    lost = [match for match in matches if match.lost_text]
    if not lost:
        return note, None, []
    examples = [word for match in lost for word in match.missing[:3]][:8]
    return (
        note,
        "Text appears to be missing: the scan's own hidden text has words that "
        f"were not read from the page image. Examples: {', '.join(examples)}.",
        [match.number for match in lost],
    )
