"""
Completeness check: did the words of the source document reach the Markdown?

The source is read a second time, separately from the converter, one "unit"
at a time (a PDF page, a slide, a whole Word or HTML document). Each unit's
words are then looked for in the converted Markdown. Word order is ignored,
so this finds lost text, not scrambled text.
"""

import re
import unicodedata
import zipfile
from collections import Counter
from dataclasses import dataclass, field

from lxml import etree

# Niqqud, cantillation, geresh/quotes and soft hyphen: dropped before words
# are compared, so a difference in pointing is not counted as a lost word.
_MARKS = re.compile("[­֑-ֽֿׁ-ׇ\"'׳״]")
_WORD = re.compile(r"[^\W_]{2,}")
_LINK_TARGET = re.compile(r"\]\([^)\n]*\)")
_HEBREW = re.compile("[א-ת]")
# Bold, italic and underline marks. Formatting can start inside a word (a Hebrew
# prefix before a bold word), so they are removed without leaving a gap. An
# escaped asterisk is text and stays.
_EMPHASIS = re.compile(r"(?<!\\)\*+|</?u>")

# A line standing on this many pages (and a quarter of them) is a running
# header or footer, which the converter removes on purpose.
_FURNITURE_MIN_PAGES = 4
# A page or slide with fewer words than this cannot be judged by words.
_MIN_UNIT_WORDS = 5
_SAMPLE_SIZE = 8
# A final-form letter inside a word, or a digit stuck to Hebrew letters, means
# the second reading itself is garbled (undecodable font, broken order). Above
# this share of such words a unit cannot be used as a reference.
_MAX_GARBLED_SHARE = 0.05
_GARBLED = re.compile(
    "(?<=.)[\u05da\u05dd\u05df\u05e3\u05e5](?=.)|\\d[\u05d0-\u05ea]|[\u05d0-\u05ea]\\d"
)
# A broken PDF text map can detach vowel points and place them before the next
# letter (`רי ֵש`, `סנברג ְּקַּז`).  Such a page is not an independent source
# of truth: treating the fragments as missing words makes a corrected OCR page
# look incomplete. Even one is direct evidence that this page's hidden-text
# reading detached a mark, so reject only that page as a reference while the
# rest of the document is still checked.
_FLOATING_MARK = re.compile(r"\s[\u0591-\u05c7]+(?=[א-ת])")
_MAX_FLOATING_MARKS = 0
# Loss is reported when at least this many words are gone, and they are more
# than this share of one unit, or of the whole document.
_MIN_LOST_WORDS = 10
_MAX_UNIT_LOSS = 0.10
_MAX_TOTAL_LOSS = 0.02


@dataclass
class Unit:
    number: int
    total: int  # words in the source unit
    missing: int  # of those, words not found in the Markdown
    sample: list[str] = field(default_factory=list)


@dataclass
class Coverage:
    kind: str  # "page", "slide" or "document"
    units: list[Unit]  # units with enough text to be judged
    unjudged: list[int]  # units with no usable text: scans, pictures, garble
    # The second reading is the file's own text (Word XML), not a reconstruction
    # of a page, so a word that is not found is unlikely to be a reading error.
    exact: bool = False

    @property
    def total(self) -> int:
        return sum(unit.total for unit in self.units)

    @property
    def missing(self) -> int:
        return sum(unit.missing for unit in self.units)


# A Greek letter beside another letter or a digit is a sign (a triangle's delta,
# 40 pi). Word can store it as a symbol, which the second reading does not have.
_GREEK_SIGN = re.compile(
    "(?<=[\u0370-\u03ff])(?=[^\\W_\u0370-\u03ff])|(?<=[^\\W_\u0370-\u03ff])(?=[\u0370-\u03ff])"
)


def words(text: str) -> list[str]:
    text = _MARKS.sub("", unicodedata.normalize("NFKC", text))
    text = _GREEK_SIGN.sub(" ", text)
    return _WORD.findall(text.lower())


# `ל־50` comes out of the second reading as `50ל`, one word that is nowhere in
# the result. The number and the letters are looked for separately.
_NUMBER_BESIDE_HEBREW = re.compile("(?<=\\d)(?=[\u05d0-\u05ea])|(?<=[\u05d0-\u05ea])(?=\\d)")


def _page_words(text: str) -> list[str]:
    return words(_NUMBER_BESIDE_HEBREW.sub(" ", text))


def _pdf_units(path: str) -> list[str]:
    import pypdfium2

    document = pypdfium2.PdfDocument(path)
    try:
        return [page.get_textpage().get_text_range() for page in document]
    finally:
        document.close()


# The converter writes an equation as $LaTeX$. A command is not part of the
# number before it (`5x\\right`), and names of layout are no words of the source.
_EQUATION = re.compile(r"\$\$[^$\n]+\$\$|\$[^$\n]+\$")
_LAYOUT_COMMAND = re.compile(r"\\(?:left|right|frac|sqrt|times|cdot|div|pm)(?![a-zA-Z])")
# The same number and letter are one run or two in Word (15x, 15 and x squared).
_NUMBER_BESIDE_LETTER = re.compile(r"(?<=\d)(?=[^\W\d_])|(?<=[^\W\d_])(?=\d)")


def _equation_parts(match: re.Match) -> str:
    text = _LAYOUT_COMMAND.sub(" ", match.group()).replace("\\", " ")
    return _NUMBER_BESIDE_LETTER.sub(" ", text)


# Not a picture: its description is no part of the word beside it.
_LINK = re.compile(r"(?<!!)\[([^\[\]\n]*)\]\([^)\n]*\)")

_MATH = "{http://schemas.openxmlformats.org/officeDocument/2006/math}"


# What a paragraph is read from: text, and what stands between two texts.
_XML_PIECES = ("{*}t", "{*}br", "{*}cr", "{*}tab", "{*}sym", "{*}blip", "{*}imagedata")


def _xml_paragraphs(data: bytes) -> str:
    """Text of an Office XML part, one line per paragraph. Runs inside a
    paragraph are joined directly: Word often splits one word across runs."""
    lines = []
    # The file is untrusted: no entity expansion, no network access.
    parser = etree.XMLParser(resolve_entities=False, no_network=True)
    root = etree.fromstring(data, parser)
    # A text box is stored twice, the second time as a fallback for old readers.
    for fallback in list(root.iter("{*}Fallback")):
        fallback.getparent().remove(fallback)
    for paragraph in root.iter("{*}p"):
        line, previous = "", None
        for node in paragraph.iter(*_XML_PIECES):
            # a text box's paragraphs sit inside another; count them once
            if next(node.iterancestors("{*}p")) is not paragraph:
                continue
            # The parts of an equation are apart: 1 over 10 is not 110. The runs
            # of one part, and those of the plain text, belong together.
            if not node.tag.endswith("}t"):
                line += " "  # a break, a sign or a picture, between two words
                continue
            part = node.getparent().getparent() if node.tag.startswith(_MATH) else None
            if part is not previous:
                line += " "
            piece = node.text or ""
            if part is not None:
                # with the last character of the run before it, `3` and `a`
                piece = _NUMBER_BESIDE_LETTER.sub(" ", line[-1:] + piece)
                line = line[:-1]
            line, previous = line + piece, part
        lines.append(line)
    return "\n".join(lines)


def _docx_units(path: str) -> list[str]:
    with zipfile.ZipFile(path) as archive:
        # Headers, footers and comments are not part of the converted text.
        parts = ["word/document.xml", "word/footnotes.xml", "word/endnotes.xml"]
        present = set(archive.namelist())
        return [
            "\n".join(_xml_paragraphs(archive.read(p)) for p in parts if p in present)
        ]


def _pptx_units(path: str) -> list[str]:
    with zipfile.ZipFile(path) as archive:
        slides = {
            int(match.group(1)): name
            for name in archive.namelist()
            if (match := re.fullmatch(r"ppt/slides/slide(\d+)\.xml", name))
        }
        # Numbered by file name, which can differ from the order on screen
        # when slides were rearranged.
        return [_xml_paragraphs(archive.read(slides[n])) for n in sorted(slides)]


def _html_units(path: str) -> list[str]:
    from bs4 import BeautifulSoup

    with open(path, "rb") as handle:
        soup = BeautifulSoup(handle.read(), "html.parser")
    for tag in soup(["script", "style", "noscript", "template", "head"]):
        tag.decompose()
    return [soup.get_text(" ")]


def _xml_units(path: str) -> list[str]:
    import xml_text

    return [xml_text.source_text(path)]


_READERS = {
    ".xml": ("document", _xml_units),
    ".pdf": ("page", _pdf_units),
    ".pptx": ("slide", _pptx_units),
    ".docx": ("document", _docx_units),
    ".html": ("document", _html_units),
    ".htm": ("document", _html_units),
}


def _without_furniture(texts: list[str]) -> list[str]:
    def key(line: str) -> str:
        return re.sub(r"[\W\d_]+", "", line)

    # A page number on a line of its own is removed by the converter too.
    page_number = re.compile(r"\s*\d{1,4}\s*")
    pages = [
        [ln for ln in text.splitlines() if ln.strip() and not page_number.fullmatch(ln)]
        for text in texts
    ]
    seen = Counter(k for lines in pages for k in {key(ln) for ln in lines} if k)
    repeated = {
        k for k, count in seen.items()
        if (count >= _FURNITURE_MIN_PAGES and count >= 0.25 * len(texts))
        # A short document: on three pages, and on most of them.
        or (count >= 3 and count > 0.6 * len(texts))
    }
    # A header that changes with the chapter never reaches a quarter of the
    # book, but it always stands first or last on its page.
    at_edge = Counter(k for lines in pages for k in {key(ln) for ln in lines[:1] + lines[-1:]} if k)
    headers = {k for k, count in at_edge.items() if count >= _FURNITURE_MIN_PAGES}
    return [
        "\n".join(
            ln
            for i, ln in enumerate(lines)
            if key(ln) not in repeated
            and not (i in (0, len(lines) - 1) and key(ln) in headers)
        )
        for lines in pages
    ]


def measure(
    path: str,
    markdown: str,
    helper_pages: dict[int, str] | None = None,
    source: list[str] | None = None,
) -> Coverage | None:
    """Returns None when this file type has no independent reading to compare
    with, or the source cannot be read. `helper_pages` (helper_files.py) stand
    in for the pages the second reading says nothing usable about. `source` is
    the second reading, when the caller has it."""
    suffix = path[path.rfind("."):].lower()
    if suffix not in _READERS:
        return None
    kind, read = _READERS[suffix]
    try:
        texts = read(path) if source is None else source
    except Exception:
        return None
    if kind == "page":
        texts = _without_furniture(texts)

    # Each word of the Markdown can account for one word of the source only,
    # so a paragraph that appears twice must come out twice.
    plain = markdown
    if suffix in (".docx", ".pptx"):
        plain = _EQUATION.sub(_equation_parts, plain)
        # A link can start inside a word, after a Hebrew prefix. (The reading of
        # a web page separates the two, so there the brackets stay.)
        plain = _LINK.sub(r"\1", plain)
    plain = _EMPHASIS.sub("", _LINK_TARGET.sub("]", plain)).replace("\\", "")
    # A PDF's digits are compared by place only. The second reading takes them
    # from the PDF's text table, which the converter overrules where the font
    # shows it to be wrong (35% read as 33%).
    def key(word: str) -> str:
        return re.sub(r"\d", "0", word) if kind == "page" else word

    split = _page_words if kind == "page" else words
    available = Counter(key(word) for word in split(plain))
    # The angle sign of a formula font is the letter B in the PDF's text table:
    # `BCAB` there is `∢CAB` in the result, which is right.
    angles = Counter(
        name.lower()
        for pair in re.findall(r"[∠∢]\s?([A-Za-z]{1,3})(?![A-Za-z])|(?<![A-Za-z])([A-Za-z]{1,3})[∠∢]", plain)
        for name in pair if name
    ) if kind == "page" else Counter()
    units: list[Unit] = []
    unjudged: list[int] = []
    for number, text in enumerate(texts, start=1):
        def is_unusable(source: list[str], text: str) -> bool:
            garbled = sum(1 for word in source if _GARBLED.search(word))
            floating_marks = len(_FLOATING_MARK.findall(text)) if kind == "page" else 0
            return (
                len(source) < _MIN_UNIT_WORDS
                or garbled > _MAX_GARBLED_SHARE * len(source)
                or floating_marks > _MAX_FLOATING_MARKS
            )

        source = words(text)
        if is_unusable(source, text) and (helper_pages or {}).get(number):
            text = helper_pages[number]
            source = words(text)
        if is_unusable(source, text):
            unjudged.append(number)
            continue
        source = split(text)
        lost = []
        for word in source:
            # Some PDFs store Hebrew right to left as drawn, so this second
            # reading gets a word backwards where the converter does not.
            backwards = word[::-1] if _HEBREW.search(word) else word
            readings = [word, backwards]
            # It also moves the last letter of an acronym to the front
            # (`ראמ"ה` read as `הראמ`).
            if kind == "page" and _HEBREW.search(word):
                readings.append(word[1:] + word[0])
                # And a pointed first letter to the end (`שַרטטו` read as `רטטוש`).
                readings.append(word[-1] + word[:-1])
            found = next((r for r in map(key, readings) if available[r] > 0), None)
            if found is not None:
                available[found] -= 1
            elif angles[word[1:]] > 0:
                angles[word[1:]] -= 1
            else:
                lost.append(word)
        if kind == "page" and lost:
            # The second reading also cuts words (`היק פי`). Two neighbours that
            # are one word of the result are not lost.
            for first, second in zip(source, source[1:]):
                if first in lost and second in lost:
                    whole = next(
                        (w for w in (first + second, second + first) if available[key(w)] > 0), None
                    )
                    if whole:
                        available[key(whole)] -= 1
                        lost.remove(first)
                        lost.remove(second)
        units.append(Unit(number, len(source), len(lost), lost[:_SAMPLE_SIZE]))
    return Coverage(kind, units, unjudged, exact=suffix == ".docx")


def missing_on_pages(path: str, pages: dict[int, str]) -> dict[int, int]:
    """How many words of the source each of these readings of a page lacks. A
    page the second reading says nothing usable about is left out."""
    sources = _READERS[path[path.rfind("."):].lower()][1](path)
    found = {}
    for number, text in pages.items():
        coverage = measure(path, text, source=[sources[number - 1]])
        if coverage and coverage.units:
            found[number] = coverage.missing
    return found


def _exact_source_lost_text(missing: int, total: int) -> bool:
    """
    Whether a Word document should be flagged for review although it is under
    the general limits (_MIN_LOST_WORDS, _MAX_TOTAL_LOSS), which are set loose
    for the noisy second reading of PDF pages. Any missing word counts.
    """
    return missing > 0


def judge(coverage: Coverage | None) -> tuple[str, list[int]]:
    """
    Decides what to tell the user. Returns (verdict, unit_numbers):
      "verified"      the text arrived; unit_numbers is empty
      "missing"       text looks lost; unit_numbers names where to look
      "unverifiable"  no honest answer; unit_numbers names the unjudged units
    """
    if coverage is None:
        return "unverifiable", []
    lossy = [
        unit.number
        for unit in coverage.units
        if unit.missing >= _MIN_LOST_WORDS
        and unit.missing > _MAX_UNIT_LOSS * unit.total
    ]
    overall = (
        coverage.missing >= _MIN_LOST_WORDS
        and coverage.missing > _MAX_TOTAL_LOSS * coverage.total
    )
    strict = coverage.exact and _exact_source_lost_text(coverage.missing, coverage.total)
    if lossy or overall or strict:
        if not lossy:  # spread thinly: name the units that lost the most
            worst = sorted(coverage.units, key=lambda unit: -unit.missing)[:5]
            lossy = sorted(unit.number for unit in worst if unit.missing)
        return "missing", lossy
    # A pass on only part of the document is not a pass on the document.
    if coverage.unjudged or not coverage.units:
        return "unverifiable", coverage.unjudged
    return "verified", []


def _numbers(numbers: list[int]) -> str:
    """[1, 2, 3, 7] -> "1-3, 7"."""
    runs: list[list[int]] = []
    for number in numbers:
        if runs and number == runs[-1][1] + 1:
            runs[-1][1] = number
        else:
            runs.append([number, number])
    return ", ".join(str(a) if a == b else f"{a}-{b}" for a, b in runs)


def report(coverage: Coverage | None) -> tuple[str, str, str | None]:
    """Returns (verdict, one-line summary for the card, warning or None)."""
    verdict, numbers = judge(coverage)
    if coverage is None:
        return verdict, "Completeness not verified for this file", None
    found = coverage.total - coverage.missing
    # Rounded down, so 100% is shown only when nothing is missing.
    percent = 100 * found // coverage.total if coverage.total else 0
    counted = f"{found:,} of {coverage.total:,} source words found ({percent}%)"
    if verdict == "verified":
        # Under the warning limit is not the same as complete: name the words.
        lost = [word for unit in coverage.units for word in unit.sample]
        named = f"; not found: {', '.join(lost[:_SAMPLE_SIZE])}" if lost else ""
        return verdict, f"Completeness checked: {counted}{named}", None
    if verdict == "unverifiable":
        if not coverage.units:
            return verdict, "Completeness not verified: no readable source text to compare with", None
        where = f"{coverage.kind}(s) {_numbers(numbers)}"
        return (
            verdict,
            f"Completeness partly verified: {counted}; {where} could not be checked",
            None,
        )
    sample: list[str] = []
    # With one place to look, show all its examples, not two.
    per_unit = _SAMPLE_SIZE if len(numbers) == 1 else 2
    for unit in coverage.units:
        if unit.number in numbers:
            sample.extend(unit.sample[:per_unit])
    where = (
        f" Check {coverage.kind}(s) {_numbers(numbers)}."
        if coverage.kind != "document"
        else ""
    )
    warning = (
        f"Text appears to be missing: {coverage.missing:,} of {coverage.total:,} "
        f"source words were not found in the result.{where} "
        f"Examples: {', '.join(sample[:_SAMPLE_SIZE])}"
    )
    return verdict, f"Incomplete: {counted}", warning
