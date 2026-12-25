#!/usr/bin/env python3
"""
Small CLI driver used by MarkItDownMac.

Usage:
    python convert_driver.py <path-to-file>

Converts the given file to Markdown and runs a lightweight post-conversion
validation pass over the result, then prints a single JSON object to stdout:
{"markdown": "...", "warnings": [...], "needs_confirmation": bool,
"completeness": "...", "image_count": n}. `image_count` is the number of
pictures that are content (not page decoration) in a PDF, 0 for other files;
`--export-images <pdf> <folder> [markdown file]` saves them (see image_export.py).
`completeness` says whether the source's words were
found in the result (see completeness.py); text that appears to be missing
also adds a warning and sets `needs_confirmation`.
`warnings` is empty when validation found nothing to flag. `needs_confirmation`
is true only when the content looks unreliable enough (currently: a Hebrew
orthography-violation rate far above this project's known-good baselines, or
several lines with a symbol where a Hebrew letter should be, or several Hebrew
lines with their brackets back to front, or OCR output
from a PDF without a text layer that does not read as text) that the caller
should ask the user before treating the conversion as done,
rather than just displaying a warning -- see `_validate`. On failure, prints
a clear message to stderr and exits with a non-zero status (no JSON is
printed in that case).

Engine routing (PDF only):
    Most files go through the vendored `markitdown` package unchanged. For
    `.pdf` files, this driver additionally routes non-Hebrew documents
    through `docling` (IBM's ML-based layout engine) first, since it
    handles complex multi-column/table layouts far better than the
    whitespace-gap heuristic in `engine/vendor/markitdown`'s `_pdf_converter.py`.
    Hebrew-heavy PDFs are deliberately kept on the `markitdown` path --
    `_pdf_converter.py` has proven, hand-tuned RTL handling that `docling`
    does not match (it has a known bug reversing Hebrew word order as of
    early 2026: https://github.com/docling-project/docling/issues/3021).
    A `docling` failure of any kind (unsupported PDF, missing models, a
    native crash, etc.) silently falls back to `markitdown` rather than
    breaking a conversion that used to work. `docling` runs in a child
    process for that reason: a crash inside its native libraries kills
    the process it happens in, so only a separate process leaves this one
    alive to fall back -- see `_convert_via_docling_subprocess`.

This script is copied into the app bundle's Contents/Resources and is run
by the bundled Python interpreter as a subprocess from the Swift app
(see ConversionService.swift).
"""

import json
import math
import os
import re
import sys
import unicodedata
from collections import Counter
from difflib import SequenceMatcher
from html.parser import HTMLParser

# Sibling modules (diagnostics, font_learning) must import even when the
# interpreter is started with -I, which leaves the script's folder off the path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

# onnxruntime (OCR, and markitdown's file-type detection) sends usage events to
# Microsoft over HTTPS by default. Only this, set before it loads, stops all of
# it; its Python switch comes after the first event. Child processes inherit it.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

import progress  # noqa: E402

# Matches the summary note `_pdf_converter.py` appends when a PDF contains
# images (diagrams, illustrations, numerals drawn as graphics) that have no
# text-layer representation -- see that file for why. Reusing its own
# wording here (rather than recomputing anything) keeps this in sync with
# whatever the converter actually decided to report. Only ever appears in
# markitdown's own output (docling has no equivalent note), so this simply
# won't match on docling-produced Markdown -- which is correct, not a gap.
_IMAGE_NOTE_PATTERN = re.compile(
    r"This document contains (\d[\d,]*) images? across (\d[\d,]*) pages? "
    r"not represented above"
)
# Fewer letters per page than this, with a picture on every page, is a scan.
_IMAGE_ONLY_LETTERS_PER_PAGE = 3
# The same note's per-page breakdown: `Per-page counts: p.1: 3, p.2: 1.`
_IMAGE_NOTE_PAGES_PATTERN = re.compile(r"Per-page counts: ([^*]*?)\.\*")
_PAGE_NUMBER_PATTERN = re.compile(r"p\.(\d+)")

# How many page ranges a warning spells out before saying "and N more".
_MAX_PAGE_RANGES_SHOWN = 8


def _format_pages(pages: list[int], most: int = _MAX_PAGE_RANGES_SHOWN) -> str:
    """
    `[3]` -> "page 3"; `[3, 5, 6, 7]` -> "pages 3, 5-7". Runs of consecutive
    pages are collapsed, and a long list is cut after `most` ranges so one
    warning cannot fill the card.
    """
    ranges: list[tuple[int, int]] = []
    for page in sorted(set(pages)):
        if ranges and page == ranges[-1][1] + 1:
            ranges[-1] = (ranges[-1][0], page)
        else:
            ranges.append((page, page))
    shown = [
        str(first) if first == last else f"{first}\u2013{last}"
        for first, last in ranges[:most]
    ]
    text = ", ".join(shown)
    hidden = len(ranges) - len(shown)
    if hidden > 0:
        text += f" and {hidden} more range{'s' if hidden != 1 else ''}"
    total = len(set(pages))
    return f"{'pages' if total != 1 else 'page'} {text}"


def _pages_with_lines(lines: list[str]) -> list[int]:
    """
    The pages of the last PDF read page by page on which any of `lines`
    appears, or [] when the page of a line is unknown (not a PDF, another
    engine, or the converter read the document as a whole).
    """
    try:
        from markitdown.converters import _pdf_converter
    except Exception:
        return []
    wanted = {line for line in lines if line.strip()}
    return sorted(
        {
            number
            for number, chunk in getattr(_pdf_converter, "last_page_markdown", [])
            if wanted.intersection(chunk.splitlines())
        }
    )


def _where(lines: list[str]) -> str:
    """` Found on pages 3, 5-7.` for the warning text, or '' if unknown."""
    pages = _pages_with_lines(lines)
    return f" Found on {_format_pages(pages)}." if pages else ""

# Matches the trailing note `_pdf_converter.py` appends when one or more
# pages hit an internal error during layout-aware extraction and fell back
# to plain per-page text extraction (see the try/except around the main
# per-page loop there). Before that per-page isolation existed, a single
# page's exception silently downgraded the *entire* document to a much
# cruder whole-document fallback -- confirmed as the real root cause of an
# otherwise-fine 145-page document converting badly throughout, caught only
# because the page that failed left this note behind. Surfacing it as a
# warning means a future not-yet-seen per-page edge case is visible instead
# of silently degrading quality with no signal at all.
_DEGRADED_PAGE_NOTE_PATTERN = re.compile(
    r"(\d[\d,]*) pages? \(([^)]+)\) hit an internal error during "
    r"layout-aware extraction"
)

# Hebrew orthography violations (see `_hebrew_orthography_violations` in
# _pdf_converter.py) scale with document length, so a raw count isn't a
# usable quality signal on its own -- a 150-page document with 40
# violations (mostly geresh-abbreviation false positives, per that
# project's regression baselines) is fine, but 40 violations in a 2-page
# document is a real problem. This threshold is a *rate*: violations per
# 1,000 Hebrew letters. Measured (2026-10-08) on the six Hebrew regression
# documents: 0.31 to 1.78 per 1,000, the top end being a worksheet with only
# 562 Hebrew letters in its output, where one decorative-spacing artifact
# alone is 1.78. The one known-bad document (a corrupted font encoding) came
# out at 8.9. That is a single data point, so 5.0 is a judgement call between
# the two, not a fitted value. Small samples are noisy: with ~500-1,000
# letters, three false positives would cross it (the user can accept such a
# file with "Use Anyway").
_HEBREW_VIOLATION_RATE_THRESHOLD = 5.0


def _hebrew_violation_rate(markdown: str) -> float | None:
    """
    Returns violations per 1,000 Hebrew letters, or None if the document
    has too little Hebrew content (fewer than 500 Hebrew letters) for the
    rate to be a meaningful signal either way -- avoids a short document
    with one bad word producing an alarming-looking rate.
    """
    try:
        from markitdown.converters._pdf_converter import (
            _hebrew_orthography_violations,
        )
    except Exception:
        return None

    hebrew_letters = sum(
        1 for ch in markdown if _HEBREW_BLOCK_START <= ord(ch) <= _HEBREW_BLOCK_END
    )
    if hebrew_letters < 500:
        return None
    violations = _hebrew_orthography_violations(markdown) - len(
        _HEBREW_ABBREVIATION_STEM_PATTERN.findall(markdown)
    )
    return violations / hebrew_letters * 1000


# A page needs this many Hebrew letters for its own rate to say anything.
_HEBREW_VIOLATION_PAGE_MIN_LETTERS = 150


def _hebrew_violation_pages() -> list[int]:
    """
    Pages of the last page-by-page PDF read whose own violation rate is above
    the document threshold. [] when the pages are unknown or none stands out
    (a document-wide rate can be high with no single page to point at).
    """
    try:
        from markitdown.converters import _pdf_converter
        from markitdown.converters._pdf_converter import (
            _hebrew_orthography_violations,
        )
    except Exception:
        return []
    pages = []
    for number, chunk in getattr(_pdf_converter, "last_page_markdown", []):
        letters = sum(
            1 for ch in chunk if _HEBREW_BLOCK_START <= ord(ch) <= _HEBREW_BLOCK_END
        )
        if letters < _HEBREW_VIOLATION_PAGE_MIN_LETTERS:
            continue
        violations = _hebrew_orthography_violations(chunk) - len(
            _HEBREW_ABBREVIATION_STEM_PATTERN.findall(chunk)
        )
        if violations / letters * 1000 > _HEBREW_VIOLATION_RATE_THRESHOLD:
            pages.append(number)
    return pages


# The stem of a Hebrew abbreviation: `תנ` in `תנ"ך`, `עמ` in `עמ'`. The
# orthography counter splits words at the gershayim/geresh, sees a word that
# ends in the regular form of a letter that has a final form, and counts a
# violation -- on correct text. Text dense in such abbreviations (Bible and
# rabbinic sources: תנ"ך, רמב"ם, חז"ל, עמ') could cross the threshold on
# those alone: a correct 1,140-character test text read 7.6 per 1,000.
#
# Each match is exactly one violation the counter reports (a word of two
# letters or more ending in כ/מ/נ/פ/צ), so the matches are subtracted from
# its count. A gershayim only counts when a Hebrew letter follows it, so an
# ordinary closing quotation mark is not mistaken for one. This is applied
# to the validation rate only: the same counter also decides the direction
# of each line in `_pdf_converter.py`, and changing it there would change
# the text of documents that already convert correctly.
_HEBREW_ABBREVIATION_STEM_PATTERN = re.compile(
    r"(?<=[א-ת])[כמנפצ](?:[\"״](?=[א-ת])|['׳])"
)


# An ASCII symbol standing where a Hebrew letter should be, inside a Hebrew
# word (`ני#וי` for `ניסוי`) or glued to its end (`ארגו&` for `ארגון`). The
# violation rate above cannot see this -- it only looks at Hebrew letters, so
# a symbol costs it nothing: a real document with 41 such lines still read
# 0.74 per 1,000, and even added to the rate they would only reach ~1.3,
# well under its threshold. So this is its own signal, counted in lines.
#
# Measured (2026-10-09) on the correct output of the seven Hebrew regression
# documents this matches 0 lines; on the one known-corrupt output it matches
# dozens (13 and 35 lines for its two halves, ~40 together). A symbol at the
# *start* of a word (`#ישראל`, a hashtag) is deliberately not matched, and
# neither is a digit glued after a word: footnote markers like `בעולם8` and
# labels like `פעילות1:` are legitimate and did match in two clean documents.
# The threshold of 3 sits in the gap between 0 and dozens, so a stray
# `R&D`-style token won't trip it; it is a judgement call, not a fitted value.
_HEBREW_SYMBOL_SUBSTITUTION_PATTERN = re.compile(
    r"[א-ת][#&][א-ת]|[א-ת]{2,}[#&](?![0-9A-Za-z])"
)
_HEBREW_SYMBOL_SUBSTITUTION_LINE_THRESHOLD = 3


def _hebrew_symbol_substitution_lines(markdown: str) -> list[str]:
    return [
        line
        for line in markdown.splitlines()
        if _HEBREW_SYMBOL_SUBSTITUTION_PATTERN.search(line)
    ]


# A character pdfminer could not decode at all, printed as `(cid:275)`. It is
# the loudest form of the same font problem, and was invisible to every check
# above: a 395-page teacher's guide carried 8,086 of them (`מ(cid:275)יאות`,
# every comma and full stop as `(cid:14)` / `(cid:15)`) and passed validation
# with no warning. Ordinary prose never contains the literal text `(cid:` plus
# digits, so a handful of lines is already proof; 3 matches the other
# font-damage signals above.
_UNDECODED_CHARACTER_PATTERN = re.compile(r"\(cid:\d+\)")
_UNDECODED_CHARACTER_LINE_THRESHOLD = 3


def _undecoded_character_lines(markdown: str) -> list[str]:
    return [
        line
        for line in markdown.splitlines()
        if _UNDECODED_CHARACTER_PATTERN.search(line)
    ]


# A Hebrew line whose brackets are back to front: the first one closes and
# the last one opens, `)AI( כלי הבינה`. Brackets are the one place where a
# right-to-left line put back in the wrong order shows itself without a
# dictionary -- the same lines have their Latin words and numbers on the wrong
# side of the Hebrew, which reads as plausible text and trips nothing else.
#
# Measured (2026-10-10) on six Hebrew documents: before the reordering fix in
# `_pdf_converter.py` (`_visual_to_logical`) four of them had 3, 13, 21 and 45
# such lines; after it, 0 or 1 each (the 1 is a table cell left unreordered).
# The threshold sits between those groups.
_REVERSED_BRACKET_LINE_THRESHOLD = 5
_BRACKET_PATTERN = re.compile(r"[()\[\]]")
_HEBREW_LETTER_PATTERN = re.compile(r"[א-ת]")


def _reversed_bracket_lines(markdown: str) -> list[str]:
    reversed_lines = []
    for line in markdown.splitlines():
        if not _HEBREW_LETTER_PATTERN.search(line):
            continue
        brackets = _BRACKET_PATTERN.findall(line)
        if len(brackets) >= 2 and brackets[0] in ")]" and brackets[-1] in "([":
            reversed_lines.append(line)
    return reversed_lines


# A pointed word split apart: a letter with vowel points standing alone before
# more Hebrew, `נִ פְ עַל` for `נִפְעַל`. Extraction reads the gap after a
# zero-width vowel point as a space (Chrome-printed PDFs draw every point that
# way), and the text then reads as fragments without tripping anything else.
#
# Measured (2026-10-26) before the fix in `_pdf_converter.py`
# (`_snap_marks_to_letters`): 35 such lines in a one-page grammar sheet and
# 160 in a science textbook; after it, 0 to 2 in every document (a real
# one-letter word such as `וֹ` matches too). The threshold sits between them.
_SPLIT_POINTED_WORD_PATTERN = re.compile(
    "(?<![\u05d0-\u05ea\ufb1d-\ufb4f\u0591-\u05c7])[\u05d0-\u05ea\ufb1d-\ufb4f]"
    "[\u0591-\u05bd\u05bf\u05c1\u05c2\u05c4\u05c5\u05c7]+ (?=[\u05d0-\u05ea\ufb1d-\ufb4f])"
)
_SPLIT_POINTED_WORD_LINE_THRESHOLD = 5


def _split_pointed_word_lines(markdown: str) -> list[str]:
    return [
        line
        for line in markdown.splitlines()
        if _SPLIT_POINTED_WORD_PATTERN.search(line)
    ]


# Unicode block for Hebrew (letters, points, punctuation).
_HEBREW_BLOCK_START = 0x0590
_HEBREW_BLOCK_END = 0x05FF

# A PDF whose sampled pages are at least this fraction Hebrew (by letter
# count, across all scripts) is treated as "meaningfully Hebrew" and kept
# on the proven `markitdown` RTL path rather than routed to `docling`.
# Deliberately not tiny -- a document that happens to quote a Hebrew phrase
# once shouldn't lose the layout benefits of `docling` for the rest of it.
_HEBREW_FRACTION_THRESHOLD = 0.15


# docling's bundled OCR engine (RapidOCR) reads Latin and Chinese script only.
# A scanned PDF in Hebrew has no text layer, so the Hebrew-fraction sample
# sees no letters at all, the file is routed to docling, and the OCR returns
# confident-looking noise (`UUUILIO ¿LXI XU LALOA IACI`). None of the Hebrew
# checks above can see that, since the output contains no Hebrew letters.
#
# So for text that came from OCR (see `ocr_derived` in main()), this measures
# how much of it reads as ordinary words: of the tokens containing a letter,
# the share that is a lowercase or Capitalised ASCII word of two letters or
# more. All-caps tokens are left out of the numerator on purpose -- the noise
# is mostly capitals, while real text only uses them for headings.
_OCR_WORDLIKE_PATTERN = re.compile(r"[A-Za-z][a-z]+(?:['’-][a-z]+)*")
_OCR_MIN_LETTER_TOKENS = 20
_OCR_WORDLIKE_THRESHOLD = 0.3


def _ocr_wordlike_fraction(markdown: str) -> float | None:
    """
    Share of letter-bearing tokens that look like ordinary Latin-script
    words, or None when there are too few tokens to judge either way.
    """
    letter_tokens = 0
    wordlike = 0
    for token in markdown.split():
        if not any(ch.isalpha() for ch in token):
            continue
        letter_tokens += 1
        core = token.strip("\"'“”‘’()[]{}<>.,:;!?*_#|-–—/")
        if _OCR_WORDLIKE_PATTERN.fullmatch(core):
            wordlike += 1
    if letter_tokens < _OCR_MIN_LETTER_TOKENS:
        return None
    return wordlike / letter_tokens


# Repair pass. A PDF that fails validation is re-extracted with other settings
# and the cleanest result kept, instead of handing the user text known to be
# damaged. Each attempt is a name (shown to the user when it wins) and the
# environment overrides it runs with; the extraction reads them at call time.
# Word-gap width is the first lever because it is what text layers without
# space characters get wrong: gaps narrower than pdfplumber's default are
# swallowed (words glued, lines then reversed), gaps wider than it split words.
_REPAIR_ATTEMPTS: list[tuple[str, dict[str, str]]] = [
    # The per-page reading knows about running headers, headings and the
    # position of vowel points; the whole-document reading is only the default
    # for plain text. Layout damage is what separates them, so it goes first.
    ("page-by-page layout reading", {"MARKITDOWN_PDF_FORCE_PAGES": "1"}),
    ("narrower word gaps (2pt)", {"MARKITDOWN_PDF_X_TOLERANCE": "2.0"}),
    ("narrowest word gaps (1.2pt)", {"MARKITDOWN_PDF_X_TOLERANCE": "1.2"}),
    ("wider word gaps (4pt)", {"MARKITDOWN_PDF_X_TOLERANCE": "4.0"}),
]


# Layout damage. The checks above are about the letters; none of them sees text
# whose letters are all right but whose layout is not: justified lines padded
# with runs of spaces, headings spelled one letter at a time, page-break
# characters, the document's title repeated at every page break. A PDF with
# these used to pass as clean. Each finding is (description, number of lines).
# Padding between two words (letters, possibly with points or punctuation
# before the gap). A list marker followed by two spaces ("-  item") and numbers
# set apart in a worksheet are not it.
_STRETCHED_SPACE_LINE = re.compile(
    r"(?:[^\W\d_]|[\u0591-\u05c7.,;:!?]) {2,}[^\W\d_]"
)
_LIST_MARKER_PREFIX = re.compile(r"^(?:[-*o>]|#+|\d+[.)]) +")
_LETTER_SPACED_LINE = re.compile(
    r"^(?:#+ )?[א-ת](?: [א-ת]){2,}$"
)
_REPEATED_LINE_MIN_COUNT = 5
_REPEATED_LINE_MIN_GAP = 15
# A running header comes back once per page, so its spacing is about one page
# of text: the longest gap is a small multiple of the shortest. A phrase that
# recurs as part of the book's own structure (a teacher's guide whose boxes
# are titled "בעקבות קריאת קטע המידע – נדע..." in 22 chapters, 73 to 1,083
# lines apart) is content, not damage, and deleting it would lose text.
_REPEATED_LINE_MAX_GAP_RATIO = 3


def _is_evenly_spaced(spots: list[int]) -> bool:
    gaps = [b - a for a, b in zip(spots, spots[1:])]
    return max(gaps) <= _REPEATED_LINE_MAX_GAP_RATIO * min(gaps)


def _is_book_structure(lines: list[str], spots: list[int]) -> bool:
    """
    True when a repeated line (at the indexes `spots` of `lines`) belongs to
    the book's own structure, so it is not a page header left in the text.

    It does when every repeat stands directly under the same heading, as a
    note that opens one section of each chapter. A page header lands wherever
    a page happens to break. All repeats have to agree: a wrong "yes" hides a
    real defect, a wrong "no" only costs a warning.
    """
    # Workbook templates often repeat an instruction several times inside one
    # compact chapter. A running page header spans the document; a cluster
    # confined to a small region is local book structure.
    if spots[-1] - spots[0] < 0.15 * len(lines):
        return True
    above = {
        next((lines[i].strip() for i in range(spot - 1, -1, -1) if lines[i].strip()), "")
        for spot in spots
    }
    return len(above) == 1 and above.pop().startswith("#")


_MARK_FIRST = re.compile(r"[.,:;?!]\s?[א-ת]")
_MARK_LAST = re.compile(r"[א-ת][\'\"״׳)]?[.,:;?!]$")
_TURNED_LINES_MIN = 3
# About a page. A few turned pages must show in a long book.
_TURNED_LINES_WINDOW = 40


def _lines_from_last_word(markdown: str) -> list[str]:
    """Hebrew lines that open with a closing mark, where more lines do so than
    close with one. Measured on 40 pages of different files: found on 6 of the 7
    whose lines were turned round, and on none of the others."""
    body = [ln.strip() for ln in markdown.splitlines() if ln.strip() and not ln.lstrip().startswith("|")]
    found: list[str] = []
    for start in range(0, len(body), _TURNED_LINES_WINDOW):
        lines = body[start : start + _TURNED_LINES_WINDOW]
        first = [ln for ln in lines if _MARK_FIRST.match(ln)]
        if len(first) >= _TURNED_LINES_MIN and len(first) > sum(bool(_MARK_LAST.search(ln)) for ln in lines):
            found += first
    return found


def _structure_defects(markdown: str) -> list[tuple[str, int]]:
    lines = markdown.splitlines()
    body = [ln.strip() for ln in lines if ln.strip() and not ln.lstrip().startswith("|")]
    findings: list[tuple[str, int]] = []

    form_feeds = markdown.count("\x0c")
    if form_feeds:
        findings.append(("page-break control characters", form_feeds))

    stretched = sum(
        1
        for ln in lines
        if not ln.lstrip().startswith("|")
        and _STRETCHED_SPACE_LINE.search(_LIST_MARKER_PREFIX.sub("", ln.strip()))
    )
    if stretched >= max(5, len(body) // 30):
        findings.append(("lines padded with runs of spaces between words", stretched))

    letter_spaced = sum(1 for ln in body if _LETTER_SPACED_LINE.match(ln))
    if letter_spaced >= 2:
        findings.append(("lines spelled one letter at a time", letter_spaced))

    positions: dict[str, list[int]] = {}
    for index, ln in enumerate(lines):
        text = ln.strip()
        if (
            len(text) < 15
            or len(text.split()) < 3
            or text[0] in "|-*#>0123456789"
            or text[-1] in "-:,;"
        ):
            continue
        positions.setdefault(text, []).append(index)
    repeated = [
        spots
        for spots in positions.values()
        if len(spots) >= _REPEATED_LINE_MIN_COUNT
        and all(b - a >= _REPEATED_LINE_MIN_GAP for a, b in zip(spots, spots[1:]))
        and _is_evenly_spaced(spots)
        and not _is_book_structure(lines, spots)
    ]
    if repeated:
        findings.append(("a line repeated at regular intervals, as a page header would be", max(len(s) for s in repeated)))
    return findings


def _normalize_stretched_spaces(markdown: str) -> str:
    """Collapses visual justification gaps that Markdown cannot preserve.

    Pipe tables and indented/code lines keep their spacing.  In ordinary
    paragraphs, two spaces between words are a PDF positioning artefact, not
    semantic content; leaving them in made a structurally sound text fail the
    quality gate and unnecessarily triggered full-document OCR.
    """
    lines = []
    fenced = False
    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            fenced = not fenced
            lines.append(line)
        elif fenced or line.startswith(("|", "    ", "\t")):
            lines.append(line)
        else:
            lines.append(re.sub(r"(?<=\S) {2,}(?=\S)", " ", line))
    return _normalize_rtl_numbering("\n".join(lines))


def _normalize_rtl_numbering(markdown: str) -> str:
    """Restores logical list markers drawn as `.1` or after their choice.

    Hebrew PDFs commonly paint the number at the right edge after painting the
    choice text.  Extraction then emits `choice\n1`.  Runs of at least three
    sequential choices are unambiguous and become ordinary Markdown lists.
    """
    lines = [
        re.sub(r"(?<!\S)\.(\d+)(?=\s|$)", r"\1.", line)
        for line in markdown.splitlines()
    ]

    # `choice text`, `1`, `choice text`, `2`, ...
    index = 0
    while index < len(lines):
        if lines[index].strip() != "1":
            index += 1
            continue
        number_positions = [index]
        text_positions = []
        previous_text = next(
            (at for at in range(index - 1, -1, -1) if lines[at].strip()), None
        )
        if previous_text is None:
            index += 1
            continue
        text_positions.append(previous_text)
        cursor = index + 1
        expected = 2
        while expected <= 9:
            content = []
            while cursor < len(lines) and lines[cursor].strip() != str(expected):
                if lines[cursor].strip():
                    content.append(cursor)
                cursor += 1
            if cursor >= len(lines) or len(content) != 1:
                break
            text_positions.append(content[0])
            number_positions.append(cursor)
            cursor += 1
            expected += 1
        if len(number_positions) >= 3:
            for number, text_at, number_at in zip(
                range(1, len(number_positions) + 1), text_positions, number_positions
            ):
                lines[text_at] = f"{number}. {lines[text_at].strip()}"
                lines[number_at] = ""
            index = cursor
        else:
            index += 1

    # `1`, `2`, `3`, `4`, followed by four choice lines.
    index = 0
    while index < len(lines):
        positions = []
        cursor = index
        expected = 1
        while cursor < len(lines) and expected <= 9:
            if not lines[cursor].strip():
                cursor += 1
                continue
            if lines[cursor].strip() != str(expected):
                break
            positions.append(cursor)
            expected += 1
            cursor += 1
        if len(positions) < 3:
            index += 1
            continue
        choices = []
        while cursor < len(lines) and len(choices) < len(positions):
            if lines[cursor].strip():
                choices.append(cursor)
            cursor += 1
        if len(choices) == len(positions):
            for number, marker_at, text_at in zip(range(1, expected), positions, choices):
                lines[marker_at] = ""
                lines[text_at] = f"{number}. {lines[text_at].strip()}"
            index = cursor
        else:
            index += 1
    return "\n".join(lines)


def _letters_are_damaged(markdown: str) -> bool:
    """
    Whether the letters themselves are wrong, not only their layout: characters
    the fonts could not decode, symbols where letters belong, or spelling no
    Hebrew text has. The thresholds are those that send a file to review.
    """
    rate = _hebrew_violation_rate(markdown)
    return (
        (rate is not None and rate > _HEBREW_VIOLATION_RATE_THRESHOLD)
        or len(_hebrew_symbol_substitution_lines(markdown))
        >= _HEBREW_SYMBOL_SUBSTITUTION_LINE_THRESHOLD
        or len(_undecoded_character_lines(markdown)) >= _UNDECODED_CHARACTER_LINE_THRESHOLD
    )


def _candidate_regresses(baseline: str, candidate: str) -> bool:
    """Rejects a cleaner-looking candidate that introduces structural loss.

    OCR can remove whitespace warnings while turning forms into many nearly
    empty table rows.  That is not an improvement.  This guard is deliberately
    narrow: it compares a concrete defect in the candidate with the same
    defect in the native baseline rather than attempting a general quality
    score.

    It protects a text whose letters are right. Against unreadable letters a
    torn table is the smaller loss: a booklet kept 294 lines of undecoded
    characters because the good OCR had 40 almost empty rows, of a class list.
    """
    if _letters_are_damaged(baseline) and not _letters_are_damaged(candidate):
        return False
    before = len(_mostly_empty_table_rows(baseline))
    after = len(_mostly_empty_table_rows(candidate))
    return after >= before + 5 and after >= 2 * max(1, before)


def _rejected_ocr_warning(candidate: str) -> str:
    """Says that a second reading exists and why it was not used."""
    return (
        "The pages were also read from their images, but that reading was not used: "
        f"it has {len(_mostly_empty_table_rows(candidate))} almost empty table rows, "
        "a sign of broken tables. Where the text here looks wrong, compare it with "
        "the original."
    )


def _lost_fractions_warning(pages: list[int]) -> str:
    return (
        "Fractions written one number above the other could not all be read with "
        f"certainty on {_format_pages(pages, len(pages))}. Some may be missing or wrong there (4\u00bd "
        "as 42). Check them against the original."
    )


def _unsure_exercises_warning(pages: list[int]) -> str:
    return (
        "Some exercises could not be read with certainty from the picture on "
        f"{_format_pages(pages, len(pages))}. A number or a sign may be missing or "
        "wrong there. Check them against the original."
    )


def _badness(markdown: str) -> float:
    """Lower is cleaner: the orthography rate plus a penalty per flagged line."""
    rate = _hebrew_violation_rate(markdown) or 0.0
    flagged = (
        len(_hebrew_symbol_substitution_lines(markdown))
        + len(_undecoded_character_lines(markdown))
        + len(_reversed_bracket_lines(markdown))
        + len(_split_pointed_word_lines(markdown))
        + sum(count for _what, count in _structure_defects(markdown))
    )
    return rate + flagged


# The per-page Markdown of the text-layer reading that `main` is working with,
# kept so a page the OCR fallback is not needed for can keep its exact text.
_TEXT_LAYER_PAGES: list[tuple[int, str]] = []


def _current_pages() -> list[tuple[int, str]]:
    try:
        from markitdown.converters import _pdf_converter

        return list(getattr(_pdf_converter, "last_page_markdown", []))
    except Exception:
        return []


_NIQQUD_AND_MARKS = re.compile("[\u0591-\u05c7\"'\u05f3\u05f4]")
_WORD_TOKEN = re.compile(r"[\w]+", re.UNICODE)
# Below this share of a page's adjacent word pairs also being adjacent in the
# OCR reading of the same page, the text layer's reading order (a rotated
# table, mirrored lines, transposed cells) is not what the page shows.
_MIN_ORDER_AGREEMENT = 0.6
_OCR_SAMPLE_PAGES = 10
_HEBREW_WORD = re.compile(r"[א-ת]{2,}")
_MIXED_HEBREW_TOKEN = re.compile(
    r"(?:[א-ת][A-Za-z0-9*^><#&][א-ת]|[א-ת]{2,}[A-Za-z*^><#&]|"
    r"[A-Za-z*^><#&][א-ת]{2,})"
)


def _stratified_pages(page_numbers: list[int], limit: int = _OCR_SAMPLE_PAGES) -> list[int]:
    """First pages, quantiles and the last page, without reading the whole PDF."""
    numbers = sorted(set(page_numbers))
    if len(numbers) <= limit:
        return numbers
    chosen = set(numbers[:5]) | {numbers[-1]}
    slots = max(1, limit - len(chosen))
    for index in range(1, slots + 1):
        chosen.add(numbers[round(index * (len(numbers) - 1) / (slots + 1))])
    # Rounding or overlap with the first pages can leave a slot empty.
    for number in numbers:
        if len(chosen) >= limit:
            break
        chosen.add(number)
    return sorted(chosen)


def _hebrew_trigrams(markdown: str) -> list[str]:
    grams = []
    for word in _HEBREW_WORD.findall(_NIQQUD_AND_MARKS.sub("", markdown)):
        padded = "^" + word + "$"
        grams.extend(padded[i : i + 3] for i in range(len(padded) - 2))
    return grams


def _hebrew_language_model(pages: list[tuple[int, str]]) -> tuple[Counter, int]:
    """A small document-specific Hebrew trigram model learned from sampled OCR."""
    counts = Counter(
        gram for _number, chunk in pages for gram in _hebrew_trigrams(chunk)
    )
    return counts, sum(counts.values())


def _hebrew_language_loss(markdown: str, model: tuple[Counter, int]) -> float | None:
    grams = _hebrew_trigrams(markdown)
    counts, total = model
    if len(grams) < 20 or total < 100:
        return None
    vocabulary = max(100, len(counts))
    return -sum(
        math.log((counts.get(gram, 0) + 0.25) / (total + 0.25 * vocabulary))
        for gram in grams
    ) / len(grams)


def _hebrew_word_loss(word: str, model: tuple[Counter, int]) -> float | None:
    counts, total = model
    grams = _hebrew_trigrams(word)
    if not grams or total < 100:
        return None
    vocabulary = max(100, len(counts))
    return -sum(
        math.log((counts.get(gram, 0) + 0.25) / (total + 0.25 * vocabulary))
        for gram in grams
    ) / len(grams)


def _small_edit_distance(left: str, right: str, limit: int = 2) -> int:
    """Levenshtein distance, stopping above the tiny limit used for OCR repair."""
    if abs(len(left) - len(right)) > limit:
        return limit + 1
    previous = list(range(len(right) + 1))
    for i, a in enumerate(left, 1):
        current = [i]
        for j, b in enumerate(right, 1):
            current.append(
                min(current[-1] + 1, previous[j] + 1, previous[j - 1] + (a != b))
            )
        if min(current) > limit:
            return limit + 1
        previous = current
    return previous[-1]


def _page_quality(markdown: str, model: tuple[Counter, int]) -> float | None:
    """Lower is better: language loss plus strong mixed-script damage signals."""
    loss = _hebrew_language_loss(markdown, model)
    if loss is None:
        return None
    mixed = len(_MIXED_HEBREW_TOKEN.findall(markdown))
    undecoded = len(_UNDECODED_CHARACTER_PATTERN.findall(markdown))
    return loss + 0.35 * mixed + 0.7 * undecoded


def _prefer_ocr_page(
    native: str,
    ocr: str,
    model: tuple[Counter, int] | None,
    doubtful: bool = False,
) -> bool:
    """Whether the image reading is measurably cleaner without losing the page."""
    if doubtful or not ocr.strip() or model is None:
        return False
    native_letters = len(re.findall(r"[א-ת]", native))
    ocr_letters = len(re.findall(r"[א-ת]", ocr))
    if native_letters >= 80 and ocr_letters < 0.65 * native_letters:
        return False
    native_score = _page_quality(native, model)
    ocr_score = _page_quality(ocr, model)
    ocr_contents = _contents_entry_count(ocr)
    native_contents = _contents_entry_count(native)
    if (
        ocr_contents >= 8
        and ocr_contents >= 0.75 * max(1, native_contents)
        and native_score is not None
        and ocr_score is not None
        and ocr_score <= native_score + 0.2
    ):
        return True
    # A language model learned from OCR naturally favours OCR's own recurring
    # mistakes.  Do not replace an otherwise complete native page because one
    # or two words score slightly better in that self-referential model.  A
    # whole-page replacement needs several independently aligned word repairs;
    # isolated repairs are handled conservatively by
    # `_repair_native_words_from_ocr` while the exact native page is retained.
    repaired = _repair_native_words_from_ocr(native, ocr, model)
    native_words = _HEBREW_WORD.findall(native)
    repaired_words = _HEBREW_WORD.findall(repaired)
    changed_words = sum(
        max(a1 - a0, b1 - b0)
        for tag, a0, a1, b0, b1 in SequenceMatcher(
            a=native_words, b=repaired_words, autojunk=False
        ).get_opcodes()
        if tag != "equal"
    )
    minimum_changes = max(3, math.ceil(0.03 * len(native_words)))
    return (
        native_score is not None
        and ocr_score is not None
        and ocr_score + 0.08 < native_score
        and changed_words >= minimum_changes
    )


def _repair_uncommon_heading_words(
    markdown: str, filename_words: set[str] | None = None
) -> tuple[str, dict[str, str]]:
    """Repairs an opening-title error only when the filename corroborates it."""
    filename_words = filename_words or set()
    body = Counter(
        word
        for line in markdown.splitlines()
        if not line.lstrip().startswith("#") and len(line) >= 60
        for word in _HEBREW_WORD.findall(line)
    )
    common_by_length: dict[int, list[tuple[str, int]]] = {}
    for word, count in body.items():
        if count >= 5:
            common_by_length.setdefault(len(word), []).append((word, count))
    fixes: dict[str, str] = {}
    for index, line in enumerate(markdown.splitlines()):
        if (
            index >= 20
            or not line.lstrip().startswith("#")
            or len(line) > 60
            or len(_HEBREW_WORD.findall(line)) > 8
        ):
            continue
        for word in _HEBREW_WORD.findall(line):
            if body[word] or word in filename_words:
                continue
            candidates = sorted(
                (
                    (count, candidate)
                    for candidate, count in common_by_length.get(len(word), [])
                    if candidate in filename_words
                    if sum(a != b for a, b in zip(word, candidate)) == 1
                ),
                reverse=True,
            )
            if not candidates:
                continue
            best_count, best = candidates[0]
            runner_up = candidates[1][0] if len(candidates) > 1 else 0
            if best_count >= max(5, 2 * runner_up):
                fixes[word] = best
    if not fixes:
        return markdown, {}
    lines = []
    for index, line in enumerate(markdown.splitlines()):
        if index < 20 and line.lstrip().startswith("#"):
            line = _HEBREW_WORD.sub(lambda match: fixes.get(match.group(0), match.group(0)), line)
        lines.append(line)
    return "\n".join(lines), fixes


def _restore_cover_title_from_filename(path: str, markdown: str) -> str:
    """Uses the local PDF name when its image-only cover title was unreadable."""
    lines = markdown.splitlines()
    first = next((index for index, line in enumerate(lines) if line.strip()), None)
    if first is None or _UNREADABLE_HEADING not in lines[first]:
        return markdown
    title = os.path.splitext(os.path.basename(path))[0]
    title = re.sub(r"[_]+", " ", title).strip()
    title = re.sub(r"\s+", " ", title)
    if not (5 <= len(title) <= 120 and len(_HEBREW_WORD.findall(title)) >= 2):
        return markdown
    lines[first] = f"# {title}"
    return "\n".join(lines)


def _repair_native_words_from_ocr(
    native: str, ocr: str, model: tuple[Counter, int] | None, doubtful: bool = False
) -> str:
    """Uses aligned OCR words only when their Hebrew trigram score is much better."""
    if doubtful or model is None:
        return native
    native_matches = list(_HEBREW_WORD.finditer(native))
    ocr_words = _HEBREW_WORD.findall(ocr)
    native_words = [match.group(0) for match in native_matches]
    replacements: list[tuple[int, int, str]] = []
    replaced_spans: set[tuple[int, int]] = set()
    matcher = SequenceMatcher(a=native_words, b=ocr_words, autojunk=False)
    for tag, a0, a1, b0, b1 in matcher.get_opcodes():
        if tag != "replace" or a1 - a0 != b1 - b0 or a1 - a0 > 4:
            continue
        for native_match, ocr_word in zip(native_matches[a0:a1], ocr_words[b0:b1]):
            native_word = native_match.group(0)
            if (
                abs(len(native_word) - len(ocr_word)) > 1
                or _small_edit_distance(native_word, ocr_word) > 2
            ):
                continue
            native_loss = _hebrew_word_loss(native_word, model)
            ocr_loss = _hebrew_word_loss(ocr_word, model)
            if (
                native_loss is not None
                and ocr_loss is not None
                and ocr_loss + 0.35 < native_loss
            ):
                replacements.append((native_match.start(), native_match.end(), ocr_word))
                replaced_spans.add((native_match.start(), native_match.end()))
    # Layout changes can make SequenceMatcher group a whole paragraph. Recover
    # only an unambiguous one-letter correction that actually occurs in this
    # page's OCR and is absent from its native reading.
    ocr_vocabulary = set(ocr_words)
    for native_match in native_matches:
        span = (native_match.start(), native_match.end())
        native_word = native_match.group(0)
        if span in replaced_spans or native_word in ocr_vocabulary:
            continue
        candidates = [
            word
            for word in ocr_vocabulary
            if abs(len(word) - len(native_word)) <= 1
            and _small_edit_distance(native_word, word) <= 2
        ]
        scored = sorted(
            (
                (loss, word)
                for word in candidates
                if (loss := _hebrew_word_loss(word, model)) is not None
            )
        )
        native_loss = _hebrew_word_loss(native_word, model)
        if not scored or native_loss is None or scored[0][0] + 0.08 >= native_loss:
            continue
        if len(scored) > 1 and scored[1][0] < scored[0][0] + 0.2:
            continue
        replacements.append((native_match.start(), native_match.end(), scored[0][1]))
    for start, end, word in reversed(replacements):
        native = native[:start] + word + native[end:]
    return native


def _repair_split_pointed_words_from_ocr(
    native: str, ocr: str, trusted_vocabulary: set[str] | None = None
) -> str:
    """Joins PDF-split pointed words only when the page OCR sees the join.

    This preserves exact native letters and niqqud.  OCR supplies only the
    boundary decision; its less exact spelling never replaces the word.
    """
    ocr_plain = _NIQQUD_AND_MARKS.sub("", ocr)
    vocabulary = set(_HEBREW_WORD.findall(ocr_plain)) | (trusted_vocabulary or set())

    def repair_line(line: str) -> str:
        if not _SPLIT_POINTED_WORD_PATTERN.search(line):
            return line
        parts = re.split(r"( +)", line)
        index = 0
        while index + 2 < len(parts):
            matches = []
            joined_at = None
            for end in range(index, min(len(parts), index + 9), 2):
                match = re.fullmatch(
                    r"(?P<prefix>[^א-ת\u0591-\u05c7]*)(?P<body>[א-ת\u0591-\u05c7]+)(?P<suffix>[^א-ת\u0591-\u05c7]*)",
                    parts[end],
                )
                if match is None:
                    break
                matches.append(match)
                if len(matches) < 2:
                    continue
                if any(m.group("suffix") for m in matches[:-1]):
                    break
                if any(m.group("prefix") for m in matches[1:]):
                    break
                bodies = "".join(m.group("body") for m in matches)
                if (
                    re.search(r"[\u0591-\u05c7]", bodies)
                    and _NIQQUD_AND_MARKS.sub("", bodies) in vocabulary
                ):
                    joined_at = end
                    break
            if joined_at is not None:
                parts[index : joined_at + 1] = [
                    "".join(parts[position] for position in range(index, joined_at + 1, 2))
                ]
                index = max(0, index - 2)
            else:
                index += 2
        line = "".join(parts)
        # A single pointed Hebrew letter standing before more Hebrew is the
        # validator's narrow split-word signal. If OCR misspells the rare word,
        # still remove only that proven boundary and preserve every source
        # letter and point.
        while _SPLIT_POINTED_WORD_PATTERN.search(line):
            line = _SPLIT_POINTED_WORD_PATTERN.sub(
                lambda match: match.group(0).rstrip(), line
            )
        return line

    return "\n".join(repair_line(line) for line in native.splitlines())


def _drop_unseen_ornaments(native: str, ocr: str, doubtful: bool = False) -> str:
    """Drops an isolated non-Hebrew glyph only when the page OCR does not see it."""
    if doubtful or len(re.findall(r"[א-ת]", native)) < 100:
        return native
    seen = {line.strip() for line in ocr.splitlines() if line.strip()}
    kept = []
    for line in native.splitlines():
        token = line.strip().lstrip("# ").strip()
        ornament = (
            0 < len(token) <= 3
            and not re.search(r"[א-ת]", token)
            and token not in seen
            and (re.search(r"[^\w.]", token) or re.fullmatch(r"[A-Za-z]", token))
        )
        if not ornament:
            kept.append(line)
    return "\n".join(kept)


def _drop_disputed_sparse_numbers(native: str, ocr: str, doubtful: bool) -> str:
    """Drops a cover/logo number when two readings disagree and OCR is unsure."""
    if not doubtful or len(re.findall(r"[א-ת]", native)) >= 100:
        return native
    ocr_numbers = set(re.findall(r"(?m)^(?:#+\s*)?(\d{1,4})\s*$", ocr))
    lines = []
    for line in native.splitlines():
        match = re.fullmatch(r"(?:#+\s*)?(\d{1,4})\s*", line.strip())
        if match and match.group(1) not in ocr_numbers:
            continue
        lines.append(line)
    return "\n".join(lines)


def _order_agreement(text: str, reference: str) -> float:
    """Share of `text`'s adjacent word pairs that `reference` also has."""

    def pairs(markdown: str) -> list[tuple[str, str]]:
        words = _WORD_TOKEN.findall(_NIQQUD_AND_MARKS.sub("", markdown))
        return list(zip(words, words[1:]))

    own = pairs(text)
    if not own:
        return 1.0
    other = set(pairs(reference))
    return sum(1 for pair in own if pair in other) / len(own)


_PAGE_NUMBER_LINE = re.compile(r"^(?:#+\s*)?\d{1,3}$")
_FURNITURE_KEY_STRIP = re.compile(r"[\W\d_]+", re.UNICODE)
_FURNITURE_EDGE_LINES = 3
_FURNITURE_MIN_PAGES = 4


def _strip_page_furniture(pages: dict[int, str]) -> dict[int, str]:
    """
    Removes the running header or footer the text layer repeats on page after
    page (and the bare page number, beside it or alone). A line counts as furniture when
    the same words, ignoring digits and punctuation, stand among the first or
    last lines of at least `_FURNITURE_MIN_PAGES` pages and a quarter of them.
    """
    edges: dict[int, list[int]] = {}
    keys: dict[int, dict[int, str]] = {}
    for number, chunk in pages.items():
        lines = chunk.splitlines()
        filled = [i for i, line in enumerate(lines) if line.strip()]
        edge = filled[:_FURNITURE_EDGE_LINES] + filled[-_FURNITURE_EDGE_LINES:]
        edges[number] = sorted(set(edge))
        keys[number] = {
            i: _FURNITURE_KEY_STRIP.sub("", lines[i]) for i in edges[number]
        }
    seen: dict[str, set[int]] = {}
    for number, per_line in keys.items():
        for key in set(per_line.values()):
            if len(key) >= 8:
                seen.setdefault(key, set()).add(number)
    furniture = {
        key for key, where in seen.items()
        if len(where) >= _FURNITURE_MIN_PAGES and len(where) >= 0.25 * len(pages)
    }
    # The page number may stand alone, its running footer gone already. It runs
    # with the pages: the same distance from the page's place in the file.
    alone: dict[int, dict[int, int]] = {}
    for number, per_line in edges.items():
        lines = pages[number].splitlines()
        places = per_line[:1] + per_line[-1:]
        # Or one line further in, beside a footer on too few pages to go itself.
        for outer, inner in ((per_line[:1], per_line[1:2]), (per_line[-1:], per_line[-2:-1])):
            if outer and len(seen.get(keys[number][outer[0]], ())) >= _FURNITURE_MIN_PAGES:
                places += inner
        for i in places:
            if _PAGE_NUMBER_LINE.match(lines[i].strip()):
                printed = int(re.sub(r"\D", "", lines[i]))
                alone.setdefault(printed - number, {})[number] = i
    numbered = max(alone.values(), key=len, default={})
    if len(numbered) < _FURNITURE_MIN_PAGES:
        numbered = {}
    if not furniture and not numbered:
        return dict(pages)
    cleaned = {}
    for number, chunk in pages.items():
        lines = chunk.splitlines()
        drop = {i for i, key in keys[number].items() if key in furniture}
        if number in numbered:
            drop.add(numbered[number])
        if drop:
            # a bare page number standing right beside the furniture
            for i in edges[number]:
                if _PAGE_NUMBER_LINE.match(lines[i].strip()) and any(
                    abs(i - j) <= 2 for j in drop
                ):
                    drop.add(i)
        kept = [line for i, line in enumerate(lines) if i not in drop]
        cleaned[number] = re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip("\n")
    return cleaned


_BULLET_LINE = re.compile(r"^(#+\s+)?•\s*(.*)$")


def _tidy_text_layer_bullets(chunk: str) -> str:
    """
    The text layer writes a bullet glued to its text (`•הודעה`), as an empty
    line (`• •`), or inside a heading. Lists become Markdown list items;
    table rows are left alone.
    """
    out = []
    for line in chunk.splitlines():
        match = None if line.startswith("|") else _BULLET_LINE.match(line)
        if not match:
            out.append(line)
            continue
        heading, rest = match.group(1), match.group(2).strip()
        rest = re.sub(r"^(?:•\s*)+", "", rest)
        if not rest:
            continue
        out.append(f"{heading}{rest}" if heading else f"- {rest}")
    return "\n".join(out)


_REVERSED_BLANK_RANGE = re.compile(r"\)\s*(_+\s*-\s*_+)\s*\(")


def _table_word_counts(markdown: str) -> Counter:
    plain = _NIQQUD_AND_MARKS.sub("", markdown)
    return Counter(_HEBREW_WORD.findall(plain))


def _repair_reversed_table_cells(
    markdown: str, vocabulary: Counter | None = None
) -> tuple[str, int]:
    """Repairs table cells whose mirrored reading is independently repeated.

    A short cell can be extracted in visual order while the rest of its table
    is logical, so the table-wide orientation vote cannot decide it. Reverse a
    cell only when every resulting word occurs elsewhere at least twice and
    every original word occurs nowhere outside that cell. Blank line-number
    ranges have an even narrower proof: only their two brackets are mirrored.
    """
    vocabulary = vocabulary or _table_word_counts(markdown)
    try:
        from markitdown.converters._pdf_converter import (
            _reattach_hebrew_marks,
            _visual_to_logical,
        )
    except Exception:
        return markdown, 0

    repaired = 0
    output = []
    for line in markdown.splitlines():
        if not line.startswith("|") or "---" in line or "\\|" in line:
            output.append(line)
            continue
        cells = line.split("|")
        for index in range(1, len(cells) - 1):
            cell = cells[index]
            leading = cell[: len(cell) - len(cell.lstrip())]
            trailing = cell[len(cell.rstrip()) :]
            content = cell.strip()
            fixed = _REVERSED_BLANK_RANGE.sub(r"( \1 )", content)
            if fixed != content:
                content = fixed
                repaired += 1

            candidate = _visual_to_logical(content, rtl_context=True)
            if candidate and candidate != content:
                candidate = _reattach_hebrew_marks(candidate)
                old_words = _HEBREW_WORD.findall(
                    _NIQQUD_AND_MARKS.sub("", content)
                )
                new_words = _HEBREW_WORD.findall(
                    _NIQQUD_AND_MARKS.sub("", candidate)
                )
                own = Counter(old_words)
                if (
                    len(new_words) >= 2
                    and all(vocabulary[word] >= 2 for word in new_words)
                    and all(vocabulary[word] <= own[word] for word in own)
                ):
                    content = candidate
                    repaired += 1
            cells[index] = leading + content + trailing
        output.append("|".join(cells))
    return "\n".join(output), repaired


def _single_cell_row_key(line: str) -> str | None:
    stripped = line.strip()
    if not (
        stripped.startswith("|")
        and stripped.endswith("|")
        and stripped.count("|") == 2
    ):
        return None
    key = _FURNITURE_KEY_STRIP.sub("", stripped[1:-1])
    return key if len(key) >= 4 else None


def _drop_repeated_standalone_cell_rows(markdown: str) -> tuple[str, set[str]]:
    """Drops boxed running titles that OCR placed away from the page edge."""
    lines = markdown.splitlines()
    candidates = []
    for index, line in enumerate(lines):
        key = _single_cell_row_key(line)
        if key is None:
            continue
        before = next((lines[i] for i in range(index - 1, -1, -1) if lines[i].strip()), "")
        after = next((lines[i] for i in range(index + 1, len(lines)) if lines[i].strip()), "")
        if not before.startswith("|") and not after.startswith("|"):
            candidates.append(key)
    counts = Counter(candidates)
    repeated = {key for key, count in counts.items() if count >= 4}
    if not repeated:
        return markdown, set()
    return "\n".join(
        line for line in lines if _single_cell_row_key(line) not in repeated
    ), repeated


def _drop_single_cell_keys(markdown: str, keys: set[str]) -> str:
    if not keys:
        return markdown
    return "\n".join(
        line for line in markdown.splitlines() if _single_cell_row_key(line) not in keys
    )


def _clean_pdf_reading(
    markdown: str, pages: list[tuple[int, str]]
) -> tuple[str, list[tuple[int, str]], int]:
    vocabulary = _table_word_counts(markdown)
    markdown = _tidy_text_layer_bullets(markdown)
    markdown, repairs = _repair_reversed_table_cells(markdown, vocabulary)
    markdown, repeated_cells = _drop_repeated_standalone_cell_rows(markdown)
    cleaned_pages = []
    for number, chunk in pages:
        chunk = _tidy_text_layer_bullets(chunk)
        chunk, count = _repair_reversed_table_cells(chunk, vocabulary)
        chunk = _drop_single_cell_keys(chunk, repeated_cells)
        repairs += count
        cleaned_pages.append((number, chunk))
    return markdown, cleaned_pages, repairs


def _undo_collapsed_grids(markdown: str) -> tuple[str, int]:
    """Writes the rows of every collapsed grid as lines of text, in place.

    Its words are right and in reading order; only the columns are not. The
    rest of the page, real tables included, is left alone.
    """
    out: list[str] = []
    table: list[str] = []
    undone = 0
    for line in [*markdown.split("\n"), None]:
        if line is not None and line.strip().startswith("|"):
            table.append(line)
            continue
        if table and _mostly_empty_table_rows("\n".join(table)):
            undone += 1
            for row in table:
                if _SEPARATOR_ROW.fullmatch(row.strip()):
                    continue
                cells = re.split(r"(?<!\\)\|", row.strip().strip("|"))
                text = " ".join(" ".join(cell.split()) for cell in cells if cell.strip())
                out += [part.strip() for part in re.split(r"<br\s*/?>", text.replace("\\|", "|")) if part.strip()]
        else:
            out += table
        table = []
        if line is not None:
            out.append(line)
    return "\n".join(out), undone


def _recover_sparse_layout_pages(
    markdown: str, pages: list[tuple[int, str]]
) -> tuple[str, list[tuple[int, str]], list[int]]:
    """Undoes collapsed grids, and names the pages that had them.

    Until 2026-12-23 the whole page was replaced by PDFium's reading. For many
    Hebrew files that gives each line from its last word, and it has no tables.
    """
    revised, recovered = [], []
    for number, chunk in pages:
        chunk, undone = _undo_collapsed_grids(chunk)
        revised.append((number, chunk))
        if undone:
            recovered.append(number)
    if not recovered:
        return markdown, pages, []
    return _undo_collapsed_grids(markdown)[0], revised, recovered


def _table_rows(markdown: str) -> int:
    return sum(1 for line in markdown.splitlines() if line.startswith("|") and "---" not in line)


_COLLAPSED_TABLE_MIN_ROWS = 6


def _lines_not_on_page(text_chunk: str, ocr_chunk: str) -> int:
    """Lines of the text layer, outside tables, of which the OCR saw no word."""

    def words(text: str) -> set[str]:
        return set(re.findall(r"[א-ת]{2,}", text))

    seen = words(ocr_chunk)
    return sum(
        1
        for line in text_chunk.splitlines()
        if not line.startswith("|") and len(words(line)) >= 2 and not words(line) & seen
    )


def _table_collapsed(text_chunk: str, ocr_chunk: str) -> bool:
    """
    True when the text layer's table has far fewer rows than the OCR reads
    from the same page: its cells were merged into one, and the OCR's table
    separates them.
    """
    ocr_rows = _table_rows(ocr_chunk)
    return ocr_rows >= _COLLAPSED_TABLE_MIN_ROWS and ocr_rows >= 2 * _table_rows(text_chunk)


def _merge_text_layer_and_ocr(
    text_pages: list[tuple[int, str]],
    ocr_pages: list[tuple[int, str]],
    check_order: bool = False,
    force_ocr_pages: set[int] | None = None,
    quality_model: tuple[Counter, int] | None = None,
    doubtful_pages: set[int] | None = None,
    allow_quality_replacement: bool = True,
) -> str | None:
    """
    One reading from two: a page whose text layer decoded cleanly keeps it
    (exact letters and vowel points), and only a page with undecoded
    characters comes from the OCR. Reading everything from the images threw
    away vowel points and good text on 300 pages of a 395-page guide in order
    to fix 90, and turned pointed words into fragments. None when the text layer
    has pages the OCR does not, so the caller keeps the full OCR.
    """
    if not text_pages or not ocr_pages:
        return None
    force_ocr_pages = force_ocr_pages or set()
    doubtful_pages = doubtful_pages or set()
    ocr_by_page = dict(ocr_pages)
    text_by_page = dict(text_pages)
    if not set(text_by_page) <= set(ocr_by_page):
        return None
    if check_order:
        text_by_page = {
            number: _tidy_text_layer_bullets(chunk)
            for number, chunk in _strip_page_furniture(text_by_page).items()
        }
    trusted_vocabulary = _trusted_native_vocabulary(list(text_by_page.items()))
    chunks = []
    for number in sorted(ocr_by_page):
        # A page the text layer has nothing for (image-only) keeps the OCR.
        chunk = text_by_page.get(number)
        if chunk is not None:
            chunk = _drop_disputed_sparse_numbers(
                chunk, ocr_by_page[number], number in doubtful_pages
            )
            chunk = _repair_split_pointed_words_from_ocr(
                chunk, ocr_by_page[number], trusted_vocabulary
            )
            if allow_quality_replacement:
                chunk = _repair_native_words_from_ocr(
                    chunk,
                    ocr_by_page[number],
                    quality_model,
                    number in doubtful_pages,
                )
            chunk = _drop_unseen_ornaments(
                chunk, ocr_by_page[number], number in doubtful_pages
            )
        use = (
            ocr_by_page[number]
            if chunk is None
            # The independent source reading found substantial text missing
            # from this page. This is the reason OCR was started, so retaining
            # the same incomplete text-layer page would make the recovery a
            # no-op.
            or number in force_ocr_pages
            or _UNDECODED_CHARACTER_PATTERN.search(chunk)
            # A symbol where a letter belongs is the same doubt as an undecoded
            # character: the page is read from the image instead.
            or (check_order and _hebrew_symbol_substitution_lines(chunk))
            # Back-to-front pieces, or lines that cannot be seen on the page (the
            # booklet's marking pages carry an older title under the new one).
            # Cell by cell: the sound cells of a row would outvote a reversed one.
            or (check_order and _reversed_bracket_lines(chunk.replace("|", "\n")))
            or (check_order and _lines_not_on_page(chunk, ocr_by_page[number]) >= 3)
            or (check_order and _table_collapsed(chunk, ocr_by_page[number]))
            or (
                allow_quality_replacement
                and _prefer_ocr_page(
                    chunk,
                    ocr_by_page[number],
                    quality_model,
                    number in doubtful_pages,
                )
            )
            or (
                check_order
                and _order_agreement(chunk, ocr_by_page[number]) < _MIN_ORDER_AGREEMENT
            )
            else chunk
        )
        if os.environ.get("MARKITDOWN_DEBUG_MERGE") and chunk is not None:
            print(
                f"merge p.{number}: order {_order_agreement(chunk, ocr_by_page[number]):.2f} "
                f"{'OCR' if use is ocr_by_page[number] else 'text'}",
                file=sys.stderr,
            )
        if use.strip():
            chunks.append(use.strip())
    return "\n\n".join(chunks) or None


def _learn_fonts_and_reread(
    path: str,
    ocr_pages: list[tuple[int, str]],
    page_numbers: list[int] | None = None,
    restore_ocr_pages: bool = True,
) -> bool:
    """
    The text layer failed validation and OCR has now read the same pages. Where a
    font's table can be learned from that OCR (see font_learning.py), re-read
    the text layer with the learned tables, so that its exact words (and vowel
    points) can be used page by page. True when a table was learned and the re-read
    succeeded; `_TEXT_LAYER_PAGES` then holds the re-read pages and the OCR
    pages are put back as the current ones.
    """
    try:
        import font_learning
        from markitdown.converters import _pdf_converter

        learned = font_learning.learn(
            path,
            [chunk for _, chunk in ocr_pages],
            page_numbers=page_numbers,
        )
        if not learned:
            return False
        _pdf_converter.LEARNED_FONT_MAPS.update(learned)
    except Exception:
        return False
    try:
        reread = _run_markitdown(path)
        if reread is None:
            _pdf_converter.LEARNED_FONT_MAPS.clear()
            return False
        _TEXT_LAYER_PAGES[:] = _current_pages()
        return True
    finally:
        if restore_ocr_pages:
            _pdf_converter.last_page_markdown[:] = ocr_pages


def _learn_fonts_from_full_ocr(
    path: str, text: str, learned: bool, incomplete: set[int]
) -> tuple[bool, set[int]]:
    """
    Learns the fonts again, now that every page has been read from its image.
    Returns (whether a table was learned, the pages whose text is incomplete).

    The ten pages of the sample may not hold every letter of every font, so a
    sample that taught something is not enough while `text` is still unreadable.
    `incomplete` was found on the reading that is replaced here: kept as it was,
    it forced the OCR's damaged tables on pages whose text layer had become right.
    """
    if learned and not _letters_are_damaged(text):
        return learned, incomplete
    if not _learn_fonts_and_reread(path, _current_pages()):
        return learned, incomplete
    reread = "\n\n".join(chunk for _number, chunk in _TEXT_LAYER_PAGES)
    return True, _missing_source_pages(path, reread)


def _strong_later_ocr_pages(
    native: dict[int, str],
    ocr: dict[int, str],
    doubtful: set[int],
    model: tuple[Counter, int],
    opening: set[int],
) -> list[int]:
    """Well-covered, non-opening sample pages that independently prefer OCR."""
    strong = []
    for number in sorted((set(native) & set(ocr)) - opening):
        native_letters = len(re.findall(r"[א-ת]", native[number]))
        ocr_letters = len(re.findall(r"[א-ת]", ocr[number]))
        if (
            ocr_letters >= 0.9 * max(1, native_letters)
            and _prefer_ocr_page(
                native[number], ocr[number], model, number in doubtful
            )
        ):
            strong.append(number)
    return strong


def _trusted_native_vocabulary(text_pages: list[tuple[int, str]]) -> set[str]:
    """Unpointed words repeated in the native layer, safe as boundary guides."""
    vocabulary = Counter(
        _HEBREW_WORD.findall(
            _NIQQUD_AND_MARKS.sub(
                "", "\n".join(chunk for _number, chunk in text_pages)
            )
        )
    )
    return {word for word, count in vocabulary.items() if count >= 2}


def _sample_ocr_diagnosis(
    path: str, text_pages: list[tuple[int, str]]
) -> tuple[tuple[Counter, int] | None, bool, bool]:
    """
    OCRs a stratified sample and returns `(language_model, damaged, learned)`.

    Safe font-map adoption is the strongest damage signal. When a font cannot
    be learned, several sampled pages independently preferring OCR also trigger
    the full page-by-page comparison. A single decorative cover cannot do so.
    """
    sample_numbers = _stratified_pages([number for number, _chunk in text_pages])
    ocr_pages, doubtful = _read_indra_pages(path, sample_numbers)
    if not ocr_pages:
        return None, False, False
    model = _hebrew_language_model(ocr_pages)
    native = dict(text_pages)
    judged = [
        number
        for number, chunk in ocr_pages
        if number in native
        and _page_quality(native[number], model) is not None
        and _page_quality(chunk, model) is not None
    ]
    ocr_by_page = dict(ocr_pages)
    # Split niqqud is a spacing defect, not evidence that OCR's letters are
    # better. Repair those boundaries before the sample quality vote;
    # otherwise a heavily pointed book makes OCR win by hundreds of fragments
    # and replaces an exact text layer wholesale.
    trusted_vocabulary = _trusted_native_vocabulary(text_pages)
    judged_native = {
        number: _repair_split_pointed_words_from_ocr(
            native[number], ocr_by_page[number], trusted_vocabulary
        )
        for number in judged
    }
    opening = set(sample_numbers[:5])
    strong_later_pages = _strong_later_ocr_pages(
        judged_native,
        {number: ocr_by_page[number] for number in judged},
        doubtful,
        model,
        opening,
    )
    learned = False
    if len(strong_later_pages) >= 2:
        learned = _learn_fonts_and_reread(
            path,
            ocr_pages,
            page_numbers=sample_numbers,
            restore_ocr_pages=False,
        )
    damaged = learned or len(strong_later_pages) >= 2
    return model, damaged, learned


def _repair(path: str, text: str, ocr_derived: bool) -> tuple[str, list[str], bool, str | None]:
    """
    Tries `_REPAIR_ATTEMPTS` on a PDF whose first conversion needs review.
    Returns (text, warnings, needs_confirmation, repair_name) for the first
    attempt that validates clean, else for the least-bad attempt if it beats
    the original, else the original unchanged (repair_name None).
    """
    best = (_badness(text), text, None)
    _TEXT_LAYER_PAGES[:] = _current_pages()
    best_pages = list(_TEXT_LAYER_PAGES)
    for name, env in _REPAIR_ATTEMPTS:
        saved = {k: os.environ.get(k) for k in env}
        os.environ.update(env)
        try:
            candidate = _run_markitdown(path)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        if candidate is None:
            continue
        candidate = candidate.lstrip("\ufeff")
        warnings, needs = _validate(candidate, ocr_derived=ocr_derived)
        if not needs and not _structure_defects(candidate):
            _TEXT_LAYER_PAGES[:] = _current_pages()
            return candidate, warnings, False, name
        score = _badness(candidate)
        if score < best[0]:
            best = (score, candidate, name)
            best_pages = _current_pages()
    _TEXT_LAYER_PAGES[:] = best_pages
    _score, best_text, name = best
    warnings, needs = _validate(best_text, ocr_derived=ocr_derived)
    return best_text, warnings, needs, name


_SPARSE_TABLE_SHARE = 1 / 3
_SEPARATOR_ROW = re.compile(r"(?=.*-)[|\s:\-]+")


def _mostly_empty_table_rows(markdown: str) -> list[str]:
    """
    Table rows with at most one filled cell and at least three empty ones: the
    sign of a table whose columns were found wrongly, or of text laid out like
    a table that is not one (a contents page, a row of display lettering).
    The separator row of a table is not one, and neither is a row of a form
    to be filled in: full column titles, and each row with only its own label
    (a class list, a table of answers to tick).
    """

    def is_blank_form(table: list[str]) -> bool:
        raw_cells = [[c.strip() for c in row.strip().strip("|").split("|")] for row in table]
        if not any(any(row) for row in raw_cells):
            return True
        # A labelled answer grid has full column headings and then blank rows
        # (occasionally with one example answer). It is intentionally sparse,
        # not a collapsed table. A wholly blank ruled writing area is the same.
        filled = [sum(bool(cell) for cell in row) for row in raw_cells]
        if (
            filled[0] >= 2
            and all(count <= 1 for count in filled[1:])
            and sum(count == 0 for count in filled[1:]) >= 2
        ):
            return True
        # Every row is complete or wholly blank: nothing stands in a wrong column.
        if len(raw_cells[0]) >= 2 and all(count in (0, len(row)) for count, row in zip(filled, raw_cells)):
            return True
        # One row to fill in under a full row: `number of people | 3 | 4 | 5`
        # over `handshakes | | |`.
        if len(raw_cells) == 2 and all(raw_cells[0]) and raw_cells[1][0] and filled[1] == 1:
            return True
        cells = [row for row in raw_cells if any(row)]
        # The rows at the end that hold a label and nothing else.
        first = len(cells)
        while first and cells[first - 1][0] and not any(cells[first - 1][1:]):
            first -= 1
        labels = [row[0] for row in cells[first:]]
        titles = cells[first - 1] if first else []
        # Lines of a cell torn apart stand under a row that is filled in; a form
        # has only its column titles above, in one row or two.
        return (
            len(labels) >= 2
            and len(set(labels)) == len(labels)
            and (first == 1 or (first == 2 and "" in cells[0]))
            and titles.count("") <= max(1, len(titles) // 10)
        )

    rows: list[str] = []
    table: list[str] = []
    sparse: list[str] = []
    for line in [*markdown.splitlines(), ""]:
        stripped = line.strip()
        if not stripped.startswith("|"):
            # A few such rows in a full table are its section titles.
            if sparse and len(sparse) >= _SPARSE_TABLE_SHARE * len(table) and not is_blank_form(table):
                rows += sparse
            table, sparse = [], []
            continue
        if _SEPARATOR_ROW.fullmatch(stripped):
            continue
        table.append(line)
        cells = stripped.strip("|").split("|")
        empty = sum(1 for cell in cells if not cell.strip())
        if empty >= 3 and len(cells) - empty <= 1:
            sparse.append(line)
    return rows


# Pages whose pictures held a text that was read and added to the result.
_picture_text_pages: list[int] = []


def _drop_from_image_note(markdown: str, pages: list[int]) -> str:
    """The converter's note about pictures without the pictures of `pages`."""
    match = _IMAGE_NOTE_PAGES_PATTERN.search(markdown)
    start = markdown.rfind("\n\n---\n", 0, match.start()) if match else -1
    if match is None or start < 0:
        return markdown
    counts = {int(p): int(n) for p, n in re.findall(r"p\.(\d+): (\d+)", match.group(1))}
    left = {p: n for p, n in counts.items() if p not in pages}
    if not left:
        return markdown[:start].rstrip()
    note = markdown[start:match.end()].replace(
        match.group(1), ", ".join(f"p.{p}: {n}" for p, n in left.items())
    )
    note = re.sub(
        r"contains \d[\d,]* images? across \d[\d,]* pages?",
        f"contains {sum(left.values())} image{'s' * (sum(left.values()) != 1)} "
        f"across {len(left)} page{'s' * (len(left) != 1)}",
        note,
    )
    return markdown[:start] + note + markdown[match.end():]


def _image_note_warning(markdown: str) -> str | None:
    """The warning that belongs to the converter's note about pictures, if there is one."""
    image_match = _IMAGE_NOTE_PATTERN.search(markdown)
    if not image_match:
        return None
    image_count, page_count = image_match.group(1), image_match.group(2)
    pages_match = _IMAGE_NOTE_PAGES_PATTERN.search(markdown)
    image_pages = (
        [int(n) for n in _PAGE_NUMBER_PATTERN.findall(pages_match.group(1))] if pages_match else []
    )
    where = f" ({_format_pages(image_pages)})" if image_pages else ""
    return (
        f"{image_count} image(s) across {page_count} page(s){where} are "
        "visual content (diagrams, illustrations, numerals drawn as "
        "graphics, or a picture of text) that couldn't be converted to "
        "text -- see the note at the end of the Markdown for details."
    )


def _validate(markdown: str, ocr_derived: bool = False) -> tuple[list[str], bool]:
    """
    Lightweight, low-false-positive checks on the converted Markdown.
    Deliberately conservative: a warning here should mean something a user
    would actually want to know about, not routine heuristic noise. Applies
    the same way regardless of which engine (markitdown or docling)
    produced the text.

    Returns (warnings, needs_confirmation). Most warnings are purely
    informational (e.g. "N images couldn't be converted to text" -- true of
    essentially every scanned diagram, not a sign anything went wrong) and
    don't set needs_confirmation. It's set only when the content itself
    looks unreliable enough that silently handing the file over would be
    misleading -- currently: a Hebrew orthography-violation rate far above
    this project's own known-good baselines, or at least a few lines with a
    symbol standing where a Hebrew letter should be (the rate cannot see
    those; see `_HEBREW_SYMBOL_SUBSTITUTION_PATTERN`), or several Hebrew
    lines with their brackets back to front (mixed-direction lines put
    together in the wrong order; see `_reversed_bracket_lines`), or several
    lines with pointed words split into pieces (see
    `_SPLIT_POINTED_WORD_PATTERN`), or OCR output that
    does not read as text (`ocr_derived`: the PDF had no text layer and the
    text was read from page images; see `_OCR_WORDLIKE_PATTERN`). There is no automatic
    correction available for that case (the two engines available on this
    machine were both tried and neither recovers a genuinely corrupted
    font encoding -- see README's Hebrew/RTL section), so the honest move
    is to flag it for a human to look at rather than claim success.
    """
    warnings: list[str] = []

    if not markdown.strip():
        warnings.append(
            "No readable content was extracted from this file -- it may be "
            "a scanned document, an image-only file, or contain no "
            "extractable text."
        )
        return warnings, True

    image_only = False
    image_match = _IMAGE_NOTE_PATTERN.search(markdown)
    if image_match:
        image_count, page_count = image_match.group(1), image_match.group(2)
        warnings.append(_image_note_warning(markdown))
        # Nothing but pictures: a scan whose pages hold no text layer at all
        # (and docling, if it ran, found none either). The page images are the
        # only source, so ask for them to be read (see main()). A text PDF with
        # some pictures has letters on its pages and never gets here.
        images = int(image_count.replace(",", ""))
        pages = int(page_count.replace(",", ""))
        letters = len(re.findall(r"[A-Za-z\u05d0-\u05ea]", _IMAGE_NOTE_PATTERN.split(markdown)[0]))
        image_only = images >= pages and letters < _IMAGE_ONLY_LETTERS_PER_PAGE * pages

    degraded_match = _DEGRADED_PAGE_NOTE_PATTERN.search(markdown)
    if degraded_match:
        page_count, page_list = degraded_match.group(1), degraded_match.group(2)
        warnings.append(
            f"{page_count} page(s) ({page_list}) hit an internal error during "
            "extraction and used a simpler fallback for just that page -- "
            "text on those pages may be less reliably ordered than the rest "
            "of this document."
        )

    needs_confirmation = image_only
    rate = _hebrew_violation_rate(markdown)
    if rate is not None and rate > _HEBREW_VIOLATION_RATE_THRESHOLD:
        needs_confirmation = True
        warnings.append(
            f"This document's Hebrew text shows {rate:.1f} orthography "
            "violations per 1,000 letters, well above what a correctly "
            "extracted Hebrew document typically shows -- the text may be "
            "unreliable (e.g. a corrupted font encoding this app couldn't "
            "automatically recover from). Please review the output before "
            "relying on it."
            + (
                f" Worst on {_format_pages(bad_pages)}."
                if (bad_pages := _hebrew_violation_pages())
                else ""
            )
        )

    substituted = _hebrew_symbol_substitution_lines(markdown)
    if len(substituted) >= _HEBREW_SYMBOL_SUBSTITUTION_LINE_THRESHOLD:
        needs_confirmation = True
        example = substituted[0].strip()[:80]
        warnings.append(
            f"{len(substituted)} lines contain a symbol such as # or & where a "
            f"Hebrew letter should be (for example: \"{example}\") -- a sign "
            "of a font whose characters this app could not decode correctly. "
            "Please review the output before relying on it."
            + _where(substituted)
        )

    undecoded = _undecoded_character_lines(markdown)
    if len(undecoded) >= _UNDECODED_CHARACTER_LINE_THRESHOLD:
        needs_confirmation = True
        example = undecoded[0].strip()[:80]
        warnings.append(
            f"{len(undecoded)} lines contain characters the PDF's fonts could not "
            f"decode, shown as (cid:N) (for example: \"{example}\"). Please review "
            "the output before relying on it."
            + _where(undecoded)
        )

    reversed_brackets = _reversed_bracket_lines(markdown)
    if len(reversed_brackets) >= _REVERSED_BRACKET_LINE_THRESHOLD:
        needs_confirmation = True
        example = reversed_brackets[0].strip()[:80]
        warnings.append(
            f"{len(reversed_brackets)} Hebrew lines have their brackets back to "
            f"front (for example: \"{example}\") -- a sign that lines mixing "
            "Hebrew with English words or numbers were put together in the "
            "wrong order. Please review the output before relying on it."
            + _where(reversed_brackets)
        )

    turned = _lines_from_last_word(markdown)
    if turned:
        needs_confirmation = True
        example = turned[0].strip()[:80]
        warnings.append(
            f"{len(turned)} Hebrew lines begin with the mark that should end them "
            f"(for example: \"{example}\") -- a sign that lines were written from "
            "their last word to their first. Please review the output before "
            "relying on it."
            + _where(turned)
        )

    split_words = _split_pointed_word_lines(markdown)
    if len(split_words) >= _SPLIT_POINTED_WORD_LINE_THRESHOLD:
        needs_confirmation = True
        example = split_words[0].strip()[:80]
        warnings.append(
            f"{len(split_words)} lines have words with vowel points (niqqud) split "
            f"into pieces (for example: \"{example}\") -- the letters are all "
            "there, but words are broken by spaces. Please review the output "
            "before relying on it."
            + _where(split_words)
        )

    if ocr_derived:
        wordlike = _ocr_wordlike_fraction(markdown)
        if wordlike is not None and wordlike < _OCR_WORDLIKE_THRESHOLD:
            needs_confirmation = True
            warnings.append(
                "This PDF has no text layer (it is a scan), so its text was read "
                "from the page images, and the result does not read as text "
                f"(only {wordlike:.0%} of it looks like words). The text "
                "recognition in this app cannot read Hebrew, so a scanned Hebrew "
                "document comes out as meaningless characters. Please review the "
                "output before relying on it."
            )

    # Informational only: Indra reads decorative chapter-title fonts badly.
    unread = [line for line in markdown.splitlines() if _UNREADABLE_HEADING in line]
    if unread:
        warnings.append(
            f"{len(unread)} headings or labels are in a decorative font that could "
            "not be read and are marked " + _UNREADABLE_HEADING + "." + _where(unread)
        )
    if _display_font_repairs:
        wrong, right = next(iter(_display_font_repairs.items()))
        warnings.append(
            f"{len(_display_font_repairs)} words in headings were corrected "
            f"from how they were read (for example {wrong} to {right}), "
            "because the corrected word is the one used in the body text."
        )

    # Informational only, like the layout notes below.
    empty_rows = _mostly_empty_table_rows(markdown)
    if len(empty_rows) >= 3:
        warnings.append(
            f"{len(empty_rows)} table rows are almost empty -- the columns of a "
            "table may have been split in the wrong places, or text that is not "
            "a table (a diagram, a form) was read as one. Compare them with the "
            "original."
            + _where(empty_rows)
        )

    # Informational only: the letters are right, so nothing here asks the user
    # to confirm. main() has already tried to re-read the file by then.
    for what, count in _structure_defects(markdown):
        warnings.append(
            f"The layout of the text is not clean: {count} x {what}. "
            "This is about the formatting, which may need tidying."
        )

    return warnings, needs_confirmation


# Sampling for the Hebrew-fraction check below is adaptive rather than a
# fixed page list: it starts with a small, evenly-spaced sample and keeps
# widening it until either enough alphabetic signal has been seen or the
# page/document budget runs out. A fixed small sample can land entirely on
# structurally sparse pages -- caught on a real 39-page math worksheet
# booklet where an initial 5-page sample (first three + two from the
# middle) scored zero alphabetic characters, because those particular
# pages were almost entirely image-based numerals/icon-font grids with no
# text layer, despite the document containing substantial Hebrew prose
# elsewhere (instructions, section headers). That silently misrouted a
# Hebrew document to `docling` instead of the proven `markitdown` RTL path.
_HEBREW_SAMPLE_START = 5
_HEBREW_SAMPLE_MAX = 60
_HEBREW_MIN_ALPHA_CHARS = 200


def _evenly_spaced_indices(num_pages: int, count: int) -> list[int]:
    """Picks up to `count` page indices spread evenly across the document
    (always including the first and last page when count > 1), rather than
    clustering near the front."""
    if num_pages <= count:
        return list(range(num_pages))
    if count <= 1:
        return [0]
    step = (num_pages - 1) / (count - 1)
    return sorted({round(i * step) for i in range(count)})


def _sample_pdf_letters(path: str) -> tuple[int, int]:
    """
    Counts (Hebrew letters, all alphabetic characters) in a sample of a
    PDF's text layer: extracts text from a sample of pages via pdfplumber and counts
    characters in the Hebrew Unicode block against all alphabetic
    characters (any script). The sample starts small and evenly spaced
    (see `_evenly_spaced_indices`) and widens -- up to `_HEBREW_SAMPLE_MAX`
    pages or the whole document, whichever is smaller -- if it hasn't
    collected at least `_HEBREW_MIN_ALPHA_CHARS` alphabetic characters yet,
    so a document with long sparse/image-heavy stretches doesn't get judged
    on pages that happen to carry almost no text either way.

    Returns (0, 0) if the PDF can't be opened/sampled at all -- that
    failure will surface again, more informatively, when the actual
    conversion is attempted.
    """
    try:
        import pdfplumber
    except Exception:
        return 0, 0

    hebrew_count = 0
    alpha_count = 0
    try:
        with pdfplumber.open(path) as pdf:
            num_pages = len(pdf.pages)
            checked: set[int] = set()

            def scan(indices: list[int]) -> None:
                nonlocal hebrew_count, alpha_count
                for i in indices:
                    if i in checked:
                        continue
                    checked.add(i)
                    text = pdf.pages[i].extract_text() or ""
                    for ch in text:
                        if ch.isalpha():
                            alpha_count += 1
                            if _HEBREW_BLOCK_START <= ord(ch) <= _HEBREW_BLOCK_END:
                                hebrew_count += 1

            sample_size = min(_HEBREW_SAMPLE_START, num_pages)
            scan(_evenly_spaced_indices(num_pages, sample_size))

            while (
                alpha_count < _HEBREW_MIN_ALPHA_CHARS
                and sample_size < num_pages
                and sample_size < _HEBREW_SAMPLE_MAX
            ):
                sample_size = min(sample_size * 3, _HEBREW_SAMPLE_MAX, num_pages)
                scan(_evenly_spaced_indices(num_pages, sample_size))
    except Exception:
        return 0, 0

    return hebrew_count, alpha_count


def _estimate_hebrew_fraction(path: str) -> float:
    """
    Fraction of a PDF's sampled alphabetic characters that are Hebrew (see
    `_sample_pdf_letters`); 0.0 (i.e. "not Hebrew") when the sample has no
    letters at all.
    """
    hebrew_count, alpha_count = _sample_pdf_letters(path)
    if alpha_count == 0:
        return 0.0
    return hebrew_count / alpha_count


def _locate_model_cache_dir() -> str | None:
    """
    Resolves the bundled Hugging Face model cache directory (downloaded at
    build time so docling never needs network access -- see
    tools/build_python_runtime.sh), mirroring the same bundle-vs-dev
    fallback pattern `ConversionService.swift`'s `locateRuntime()` uses for
    the Python runtime itself:

    1. Packaged app: this script lives at Contents/Resources/convert_driver.py,
       so the cache is the sibling directory Contents/Resources/hf-cache.
    2. Dev layout: this script lives at engine/convert_driver.py under the
       project root, so the cache is build/hf-cache.

    Returns None if neither exists, in which case docling falls back to its
    own default cache location and may attempt a network download -- this
    should only happen if the build step that populates hf-cache was
    skipped.
    """
    here = os.path.dirname(os.path.abspath(__file__))

    packaged_candidate = os.path.join(here, "hf-cache")
    if os.path.isdir(packaged_candidate):
        return packaged_candidate

    project_root = os.path.dirname(here)
    dev_candidate = os.path.join(project_root, "build", "hf-cache")
    if os.path.isdir(dev_candidate):
        return dev_candidate

    return None


_DOCLING_WORKER_FLAG = "--docling-worker"
_INDRA_WORKER_FLAG = "--indra-worker"
# Fewer words than this on a slide that is a picture are a label, or noise.
_MIN_SLIDE_WORDS = 3
_PICTURES_ONLY = "--pictures-only"
_SLIDES = "--slides"


def _convert_via_docling_subprocess(path: str) -> str:
    """
    Converts `path` with docling in a child process (this same script, run
    with `_DOCLING_WORKER_FLAG`) and returns the Markdown. Raises on any
    failure, including the child being killed by a signal.
    """
    return _run_worker_subprocess(_DOCLING_WORKER_FLAG, path)["markdown"]


def _run_worker_subprocess(flag: str, path: str, *extra: str) -> dict:
    """
    Runs this script as a child process with `flag` and returns the JSON it
    prints. Raises on any failure, including the child being killed by a
    signal.

    docling's native libraries (PyTorch, onnxruntime) can crash with SIGSEGV,
    seen repeatedly on a 76-page document while the machine was short of
    memory. A crash like that is not a Python exception: run in-process it
    took the whole driver down, fallback code included, and the user got
    "Conversion failed" for a file markitdown could have converted. The OCR
    engine (onnxruntime too) gets the same isolation.

    If this process is told to stop (the app stops a conversion on timeout
    or when its card is removed), the child is stopped first -- otherwise it
    would carry on converting, with its models in memory, for nobody.

    A crash in native code often depends on where the memory happened to be, so
    a worker that crashed runs once more. One that was killed (out of memory) or
    that ended with an error of its own would only do the same again.
    """
    import signal

    crashes = {-signal.SIGSEGV, -signal.SIGBUS, -signal.SIGABRT}
    code, stdout = _run_worker_once(flag, path, *extra)
    if code in crashes:
        code, stdout = _run_worker_once(flag, path, *extra)
    if code != 0:
        raise RuntimeError(f"{flag} worker exited with {code}")
    return json.loads(stdout)


def _run_worker_once(flag: str, path: str, *extra: str) -> tuple[int, bytes]:
    """(exit code, standard output) of one run of the worker."""
    import signal
    import subprocess

    # The worker's own stderr is noise, so its page count has a pipe to itself.
    options: dict = {}
    follower = write_end = None
    if progress.enabled():
        import threading

        read_end, write_end = os.pipe()
        options = {
            "pass_fds": (write_end,),
            "env": {**os.environ, "MARKITDOWN_PROGRESS_FD": str(write_end)},
        }
        follower = threading.Thread(target=progress.follow, args=(read_end,), daemon=True)
    try:
        child = subprocess.Popen(
            [sys.executable, "-B", os.path.abspath(__file__), flag, path, *extra],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            **options,
        )
    finally:
        # Only the worker keeps it open, so that the pipe ends when it does.
        if write_end is not None:
            os.close(write_end)
        if follower is not None:
            follower.start()

    def stop_child(signum, frame):  # type: ignore[no-untyped-def]
        child.kill()
        sys.exit(128 + signum)

    previous = {s: signal.signal(s, stop_child) for s in (signal.SIGTERM, signal.SIGINT)}
    try:
        stdout, _ = child.communicate()
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
    if follower is not None:
        follower.join(timeout=2)

    return child.returncode, stdout


def _count_docling_pages(path: str) -> None:
    """Worker side: reports every page that leaves docling's last page stage.
    docling has no callback for this. If its pipeline changes, the bar only
    stops moving during this step."""
    if not progress.enabled():
        return
    try:
        import threading

        from docling.pipeline import standard_pdf_pipeline

        total = _page_count(path)
        stage = standard_pdf_pipeline.ThreadedPipelineStage
        process, lock, done = stage._process_batch, threading.Lock(), [0]

        def counted(self, batch):  # type: ignore[no-untyped-def]
            result = process(self, batch)
            if self.name == "assemble" and result:
                with lock:
                    done[0] += len(result)
                    progress.update(done[0], total)
            return result

        stage._process_batch = counted
        progress.update(0, total)
    except Exception:
        pass


def _count_text_pages(path: str) -> None:
    """Reports every page that markitdown's PDF converter begins. Its loop calls
    `_stand_page_upright` first for each page; hooking in there leaves the
    vendored package, and with it the built runtime, unchanged."""
    if not progress.enabled() or not path.lower().endswith(".pdf"):
        return
    try:
        from markitdown.converters import _pdf_converter

        progress.start("text", _page_count(path))
        upright = _pdf_converter._stand_page_upright
        if hasattr(upright, "__wrapped__"):
            return

        def counted(pdf, page):  # type: ignore[no-untyped-def]
            progress.update(page.page_number - 1)
            return upright(pdf, page)

        counted.__wrapped__ = upright
        _pdf_converter._stand_page_upright = counted
    except Exception:
        pass


def _page_count(path: str) -> int:
    import pypdfium2

    document = pypdfium2.PdfDocument(path)
    try:
        return len(document)
    finally:
        document.close()


def _make_opencv_resize_safe() -> None:
    """
    Worker side: gives every image that `cv2.resize` reads some room behind it.

    OpenCV 5.0.0 on Apple silicon (its KleidiCV part) reads a byte or more past
    the end of images of certain sizes, such as 337 x 1185 made 160 x 1184. It
    crashes only when the image ends exactly where its memory does, so the same
    file was converted on one run and lost on the next. The pixels are the same.
    """
    try:
        import cv2
        import numpy as np
    except ImportError:
        return
    resize = cv2.resize
    if hasattr(resize, "__wrapped__"):
        return

    def safe_resize(src, *args, **kwargs):
        if isinstance(src, np.ndarray) and src.ndim >= 2 and src.size:
            row = src[0].nbytes
            # At least 64 bytes, the longest step of a vector instruction.
            room = np.zeros((src.shape[0] + 64 // row + 1, *src.shape[1:]), src.dtype)
            room[: src.shape[0]] = src
            src = room[: src.shape[0]]
        return resize(src, *args, **kwargs)

    safe_resize.__wrapped__ = resize
    cv2.resize = safe_resize


def _exit_when_parent_dies() -> None:
    """Worker side of `_run_worker_subprocess`: the parent's signal handler
    cannot run if it is killed outright, so the child watches for it."""
    import threading
    import time

    parent = os.getppid()

    def exit_with_parent() -> None:
        while os.getppid() == parent:
            time.sleep(1)
        os._exit(1)

    threading.Thread(target=exit_with_parent, daemon=True).start()


# Offline OCR for what the text layer cannot give: Indra OCR (datalab-to/indra,
# a 1M-parameter ONNX model, no PyTorch) reads Hebrew in logical order from the
# page image. docling's RapidOCR cannot read Hebrew at all, and a PDF whose
# fonts decode to the wrong characters has no text to repair. Weights are
# bundled like docling's (see `_locate_model_cache_dir`), never downloaded at
# conversion time. Last resort only: it replaces the text layer's reading, which
# is exact where it works, with a recognizer that can still confuse similar
# letters, so the result is always announced to the user.
_INDRA_MODEL_DIR_NAME = "indra-models"


def _locate_indra_model_dir() -> str | None:
    """Bundled Indra weights: next to this script in the packaged app
    (Contents/Resources/indra-models), else build/indra-models in the project."""
    here = os.path.dirname(os.path.abspath(__file__))
    for candidate in (
        os.path.join(here, _INDRA_MODEL_DIR_NAME),
        os.path.join(os.path.dirname(here), "build", _INDRA_MODEL_DIR_NAME),
    ):
        if os.path.isdir(candidate):
            return candidate
    return None


def _indra_worker(
    path: str, page_numbers: list[int] | None = None, pictures_only: bool = False,
    slides: bool = False,
) -> int:
    """Child-process side of `_read_with_indra`: OCRs every page of `path`
    and prints {"pages": [markdown, ...], "doubtful": [page number, ...],
    "layers": [hidden text, ...], "sums": [page number, ...]} (see
    ocr_pages.read_pdf).
    Any failure is a non-zero exit."""
    _exit_when_parent_dies()
    _make_opencv_resize_safe()
    try:
        import indra_ocr
        import ocr_pages

        model_dir = _locate_indra_model_dir()
        converter = indra_ocr.load(
            path=model_dir, mode="ocr", threads=max(1, (os.cpu_count() or 2) - 1)
        )
        pages, doubtful, layers = ocr_pages.read_pdf(
            converter, path, page_numbers=page_numbers, pictures_only=pictures_only, slides=slides
        )
    except Exception:
        return 1
    json.dump(
        {
            "pages": pages,
            "page_numbers": page_numbers or list(range(1, len(pages) + 1)),
            "doubtful": doubtful,
            "layers": layers,
            "sums": sorted(ocr_pages.sum_pages),
            "lost_fractions": sorted(ocr_pages.lost_fractions),
            "unsure_exercises": sorted(ocr_pages.unsure_exercises),
            "left_out": sorted(ocr_pages.left_out),
        },
        sys.stdout,
        ensure_ascii=False,
    )
    return 0


class _HtmlTableCollector(HTMLParser):
    """Rows of cell texts from one Indra `<table>` block."""

    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._cell: list[str] | None = None
        self._span = 1

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag == "tr":
            self.rows.append([])
        elif tag in ("td", "th") and self.rows:
            self._cell = []
            span = dict(attrs).get("colspan") or ""
            self._span = int(span) if span.isdecimal() and 0 < int(span) < 100 else 1
        elif tag == "br" and self._cell is not None:
            self._cell.append("<br>")

    def handle_endtag(self, tag: str) -> None:
        if tag in ("td", "th") and self._cell is not None and self.rows:
            self.rows[-1].append(" ".join("".join(self._cell).split()))
            # A pipe table has no spans: empty cells keep the cells that follow
            # in their own columns.
            self.rows[-1].extend([""] * (self._span - 1))
            self._cell = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell.append(data)


_HTML_TABLE_PATTERN = re.compile(r"<table>.*?</table>", re.DOTALL)


def _dotted_contents_list(rows: list[list[str]], original_width: int) -> str | None:
    """A dotted-leader contents grid as `- label — page`, not sparse columns."""
    if original_width < 4 or len(rows) < 8 or any(len(row) != 2 for row in rows):
        return None
    for number_col, label_col in ((0, 1), (1, 0)):
        numbered = [
            (i, int(row[number_col]))
            for i, row in enumerate(rows)
            if re.fullmatch(r"\d{1,4}", row[number_col]) and row[label_col]
        ]
        if len(numbered) < max(8, math.ceil(0.75 * len(rows))):
            continue
        values = [value for _i, value in numbered]
        if sum(b < a for a, b in zip(values, values[1:])) > 1:
            continue
        return "\n".join(
            f"- {rows[i][label_col]} — {value}" for i, value in numbered
        )
    return None


_OCR_CONTENTS_NUMBERED = re.compile(
    r"(?:(?<=\s)|^)(\d{1,2})\.\s+(.+?)\s+(\d{1,3})"
    r"(?=\s+(?:\d{1,2}\.\s+|[א-ת]\.\s+)|$)"
)
_OCR_CONTENTS_SECTION = re.compile(
    r"(?:(?<=\s)|^)([א-ת])\.\s+(.+?)\s+(\d{1,3})(?=\s+\d{1,2}\.\s+)"
)


def _normalize_ocr_contents_page(markdown: str) -> str:
    """Turns an OCR paragraph made from dotted leaders into a two-column list."""
    if "תוכן העניינים" not in markdown or markdown.count("\n- ") >= 8:
        return markdown
    flat = " ".join(line.lstrip("# ").strip() for line in markdown.splitlines() if line.strip())
    entries: list[tuple[int, str]] = []
    for match in _OCR_CONTENTS_NUMBERED.finditer(flat):
        label = f"{match.group(1)}. {match.group(2).strip(' ._')}"
        entries.append((match.start(), f"- {label} — {match.group(3)}"))
    for match in _OCR_CONTENTS_SECTION.finditer(flat):
        label = f"{match.group(1)}. {match.group(2).strip(' ._')}"
        entries.append((match.start(), f"- {label} — {match.group(3)}"))
    intro = re.search(r"\b(מבוא)\s+(\d{1,3})(?=\s+1\.\s+)", flat)
    if intro:
        entries.append((intro.start(), f"- {intro.group(1)} — {intro.group(2)}"))
    if len(entries) < 8:
        return markdown
    entries.sort()
    return "## תוכן העניינים\n\n" + "\n".join(value for _at, value in entries)


def _contents_entry_count(markdown: str) -> int:
    return sum(
        bool(re.match(r"^- .+ — \d{1,4}$", line.strip()))
        for line in markdown.splitlines()
    )

# A question-number column such as `1א | 1ב | 2 | 15ב`. Indra reads the bold
# alef of `15א` as a Latin N and writes `N15`, while the bet rows beside it
# come out right. The column itself is the evidence: it is repaired only when
# at least one cell is a lettered number and most of its cells are numbers, so
# a plain `N5` in some other column is kept.
_QUESTION_NUMBER = re.compile(r"^(?:N)?\d{1,2}(?:[א-ת](?:-[א-ת])?)?$")
_LETTERED_NUMBER = re.compile(r"^\d{1,2}[א-ת](?:-[א-ת])?$")
_N_FOR_ALEF = re.compile(r"^N(\d{1,2})$")


def _repair_alef_read_as_n(rows: list[list[str]]) -> None:
    """Rewrites `N15` to `15א` in place, in columns that number their rows."""
    for col in range(max(len(row) for row in rows)):
        cells = [row[col] for row in rows if col < len(row) and row[col]]
        if not any(_LETTERED_NUMBER.match(cell) for cell in cells):
            continue
        if sum(1 for cell in cells if _QUESTION_NUMBER.match(cell)) < 0.6 * len(cells):
            continue
        for row in rows:
            if col < len(row):
                match = _N_FOR_ALEF.match(row[col])
                if match:
                    row[col] = match.group(1) + "א"


def _indra_tables_to_markdown(markdown: str) -> str:
    """
    Indra writes tables as HTML; every other path of this app writes pipe
    tables. A table whose cells are all empty (Indra finds ruled frames and
    boxes in decorative layouts) carries no content and is dropped.
    """

    def convert(match: re.Match) -> str:
        collector = _HtmlTableCollector()
        collector.feed(match.group(0))
        rows = [row for row in collector.rows if row]
        if not any(cell for row in rows for cell in row):
            return ""
        _repair_alef_read_as_n(rows)
        width = max(len(row) for row in rows)
        rows = [row + [""] * (width - len(row)) for row in rows]
        # A column with no text in any row is a gap or a ruling, not a column.
        used = [col for col in range(width) if any(row[col] for row in rows)]
        rows = [[row[col] for col in used] for row in rows]
        contents = _dotted_contents_list(rows, width)
        if contents is not None:
            return contents
        width = len(used)
        lines = ["| " + " | ".join(c.replace("|", "\\|") for c in row) + " |" for row in rows]
        lines.insert(1, "| " + " | ".join("---" for _ in range(width)) + " |")
        return "\n".join(lines)

    return re.sub(r"\n{3,}", "\n\n", _HTML_TABLE_PATTERN.sub(convert, markdown))


_UNREADABLE_HEADING = "[כותרת לא נקראה]"
_HEBREW_WORD_PATTERN = re.compile(r"[א-ת]{3,}")
_PARAGRAPH_MIN_CHARS = 60
_TWIN_MIN_PARAGRAPH_COUNT = 3
_TWIN_DOMINANCE = 5
# Only ayin read as tsadi occurs; the reverse swap would "fix" real words
# (עיור to ציור, העד to הצד).
_AYIN_TSADI = {"צ": "ע"}
_HEBREW_DOCUMENT_MIN_LETTERS = 200

# A Latin title ("InfoMed") is a title, not an unreadable Hebrew one.
_LATIN_TITLE_PATTERN = re.compile(r"[A-Za-z]{5,}")

_display_font_repairs: dict[str, str] = {}
_DOUBTFUL_PAGE_SHARE = 0.05
# Text of the pages the OCR itself was unsure of, by page number.
_doubtful_pages: dict[int, str] = {}
# Pages whose image shows more stacked fractions than their text has.
_fraction_pages: set[int] = set()
# Pages with an exercise that was not read the same way twice from the image.
_exercise_pages: set[int] = set()
# The scan's own hidden text, page by page; [] when there is none to be trusted.
_hidden_text: list[str] = []
# 1-based pages of the last PDF read by Indra with an exercise in columns.
_scanned_sum_pages: list[int] = []


def _ayin_tsadi_twins(word: str) -> list[str]:
    return [
        word[:i] + _AYIN_TSADI[ch] + word[i + 1 :]
        for i, ch in enumerate(word)
        if ch in _AYIN_TSADI
    ]


def _repair_display_fonts(
    pages: list[str], hidden_text: list[str] | None = None
) -> list[str]:
    """Display fonts: (1) a word with a tsadi that stands in a heading, and whose
    twin with an ayin is seen in >=3 paragraph lines at least as often as the word
    itself, is replaced by the twin in headings and other short lines, and in
    paragraphs when the twin is 5x as common. A word never seen in a heading is
    left alone however rare it is: being rarer than its twin says what the book
    is about, not that the word was misread (in a schoolbook with many
    נוער/ערכים/בעל this turned the correct נוצר/צרכים/בצל into them); (2) a heading with no Hebrew letter becomes
    _UNREADABLE_HEADING, an empty heading is dropped. Other paragraph words are untouched.
    A word that the scan's `hidden_text` has too was read correctly: never replaced."""
    _display_font_repairs.clear()
    all_text = "\n".join(pages)
    if len(re.findall(r"[א-ת]", all_text)) < _HEBREW_DOCUMENT_MIN_LETTERS:
        return pages

    def is_paragraph(line: str) -> bool:
        return len(line) >= _PARAGRAPH_MIN_CHARS and not line.startswith(("#", "|"))

    paragraph_counts: dict[str, int] = {}
    for line in all_text.splitlines():
        if is_paragraph(line):
            for word in _HEBREW_WORD_PATTERN.findall(line):
                paragraph_counts[word] = paragraph_counts.get(word, 0) + 1

    heading_words = {
        word
        for line in all_text.splitlines()
        if line.startswith("#")
        for word in _HEBREW_WORD_PATTERN.findall(line)
    }

    confirmed = set(_HEBREW_WORD_PATTERN.findall("\n".join(hidden_text or [])))
    fixes: dict[str, str] = {}
    paragraph_fixes: dict[str, str] = {}
    for line in all_text.splitlines():
        for word in _HEBREW_WORD_PATTERN.findall(line):
            if word in fixes or word in confirmed or word not in heading_words:
                continue
            own = paragraph_counts.get(word, 0)
            count, best = max(
                ((paragraph_counts.get(t, 0), t) for t in _ayin_tsadi_twins(word)),
                default=(0, ""),
            )
            # The twin must be a word of the body text, and far commoner there
            # than this word: a pair like ציר/עיר with similar counts is two
            # real words, not a misreading.
            if count >= _TWIN_MIN_PARAGRAPH_COUNT and count >= own:
                fixes[word] = best
                if count >= _TWIN_DOMINANCE * own:
                    paragraph_fixes[word] = best
    _display_font_repairs.update(fixes)

    def fix_words(line: str) -> str:
        known = paragraph_fixes if is_paragraph(line) else fixes
        return _HEBREW_WORD_PATTERN.sub(lambda m: known.get(m.group(0), m.group(0)), line)

    cleaned = []
    for page in pages:
        out = []
        for line in page.split("\n"):
            heading = re.match(r"^(#{1,6})[ \t]*(.*)$", line)
            if heading:
                title = heading.group(2).strip()
                if not title:
                    continue
                if not re.search(r"[א-ת]", title) and not _LATIN_TITLE_PATTERN.search(title):
                    out.append(f"{heading.group(1)} {_UNREADABLE_HEADING}")
                    continue
            out.append(fix_words(line))
        cleaned.append(re.sub(r"\n{3,}", "\n\n", "\n".join(out)))
    return cleaned


def _join_spaced_letters(pages: list[str]) -> list[str]:
    """
    A title set with wide letter spacing is read as single letters, and the gaps
    between its words are lost with them ("ב ח י ר ת ה ק ס ד ה"). The letters are
    joined and divided into words the document itself uses, with as few words as
    possible; a line that cannot be divided so is left as it is.
    """
    counts: dict[str, int] = {}
    for page in pages:
        for line in page.splitlines():
            for word in re.findall(r"(?<![א-ת])[א-ת]{2,}(?![א-ת])", line):
                counts[word] = counts.get(word, 0) + 1
    if not counts:
        return pages
    longest = max(map(len, counts))

    def divide(letters: str) -> str | None:
        # best[i]: (number of words, -commonness, words) for the first i letters
        best: list[tuple | None] = [(0, 0, ())] + [None] * len(letters)
        for end in range(1, len(letters) + 1):
            for start in range(max(0, end - longest), end):
                word = letters[start:end]
                if best[start] is None or word not in counts:
                    continue
                words, common, parts = best[start]
                option = (words + 1, common - counts[word], (*parts, word))
                if best[end] is None or option < best[end]:
                    best[end] = option
        return " ".join(best[-1][2]) if best[-1] else None

    def join(line: str) -> str:
        match = re.match(r"^(#{1,6} )?([א-ת](?: [-–־א-ת]){4,})$", line.strip())
        if not match:
            return line
        pieces = re.split(r"( [-–־] )", match.group(2))
        pieces[::2] = [divide(piece.replace(" ", "")) for piece in pieces[::2]]
        return line if None in pieces else (match.group(1) or "") + "".join(pieces)

    return ["\n".join(join(line) for line in page.split("\n")) for page in pages]


def _prepared_indra_pages(reading: dict, repair_display: bool) -> list[tuple[int, str]]:
    """Normalizes a full or sampled Indra worker response into numbered pages."""
    raw = [
        _normalize_ocr_contents_page(_indra_tables_to_markdown(page).strip())
        for page in reading["pages"]
    ]
    if repair_display:
        raw = _repair_display_fonts(raw, reading.get("layers"))
    chunks = [chunk.strip() for chunk in _join_spaced_letters(raw)]
    numbers = reading.get("page_numbers") or list(range(1, len(chunks) + 1))
    return list(zip(numbers, chunks))


def _read_indra_pages(path: str, page_numbers: list[int]) -> tuple[list[tuple[int, str]], set[int]]:
    """Reads only `page_numbers`; used for cheap diagnosis before full OCR."""
    if not page_numbers:
        return [], set()
    progress.start("sample", len(page_numbers))
    try:
        reading = _run_worker_subprocess(
            _INDRA_WORKER_FLAG, path, ",".join(map(str, page_numbers))
        )
    except Exception:
        return [], set()
    return _prepared_indra_pages(reading, repair_display=False), set(
        reading.get("doubtful", [])
    )


def _put_after_page(text: str, number: int, addition: str) -> str:
    """`text` with `addition` at the end of that page, or as near as can be told."""
    earlier = [chunk.strip() for n, chunk in _current_pages() if n <= number and chunk.strip()]
    for chunk in reversed(earlier):
        at = text.find(chunk)
        if at >= 0:
            at += len(chunk)
            return text[:at] + "\n\n" + addition + text[at:]
    if not earlier:
        return addition + "\n\n" + text
    note = text.rfind("\n\n---\n\n*This document contains")
    if note < 0:
        return text.rstrip() + "\n\n" + addition
    return text[:note].rstrip() + "\n\n" + addition + text[note:]


def _read_text_in_pictures(path: str, text: str, pages: list[int]) -> tuple[str, list[int], dict]:
    """
    `text` with what is written in the pictures of `pages` added after the text of
    each, the pages it was found on, and the worker's own doubts about them. A
    page whose pictures gave no reliable text is not among them. `no_text` in the
    doubts names those on which there was next to nothing to read: the leaves or
    the solar panels of a photograph stand in rows, too.
    """
    progress.start("ocr", len(pages))
    try:
        reading = _run_worker_subprocess(
            _INDRA_WORKER_FLAG, path, ",".join(map(str, pages)), _PICTURES_ONLY
        )
    except Exception:
        return text, [], {}
    doubtful = set(reading.get("doubtful", []))
    read = []
    no_text = reading["no_text"] = []
    # From the last page back: the place of a page is found by the pages before it.
    for number, chunk in reversed(_prepared_indra_pages(reading, repair_display=False)):
        if sum(ch.isalnum() for ch in chunk) < _PICTURE_TEXT_LETTERS:
            no_text.append(number)
            continue
        if number in doubtful:
            continue
        text = _put_after_page(text, number, _normalize_stretched_spaces(chunk))
        read.append(number)
    return text, sorted(read), reading


# Fewer letters and digits than this are labels, not a text.
_PICTURE_TEXT_LETTERS = 20


def _read_with_indra(path: str) -> str | None:
    """
    Reads every page of the PDF from its image with Indra OCR. None when the
    engine or its bundled weights are missing, or the worker failed -- the
    caller then keeps what it had. Also records the pages for `_where`, so
    warnings about this text name pages like the other engine's do.
    """
    import importlib.util

    if importlib.util.find_spec("indra_ocr") is None or _locate_indra_model_dir() is None:
        return None
    try:
        if progress.enabled():
            progress.start("ocr", _page_count(path))
        reading = _run_worker_subprocess(_INDRA_WORKER_FLAG, path)
    except Exception:
        return None
    numbered = _prepared_indra_pages(reading, repair_display=True)
    chunks = [chunk for _number, chunk in numbered]
    _hidden_text[:] = reading.get("layers") or []
    _scanned_sum_pages[:] = reading.get("sums") or []
    _fraction_pages.clear()
    _fraction_pages.update(reading.get("lost_fractions", []))
    _exercise_pages.clear()
    _exercise_pages.update(reading.get("unsure_exercises", []))
    _doubtful_pages.clear()
    _doubtful_pages.update(
        (number, dict(numbered).get(number, ""))
        for number in reading.get("doubtful", [])
    )
    try:
        from markitdown.converters import _pdf_converter

        _pdf_converter.last_page_markdown[:] = numbered
    except Exception:
        pass
    text = "\n\n".join(chunk for chunk in chunks if chunk)
    return text or None


def _docling_worker(path: str) -> int:
    """Child-process side of `_convert_via_docling_subprocess`: converts
    `path` and prints {"markdown": ...}. Any failure is a non-zero exit."""
    _exit_when_parent_dies()
    _make_opencv_resize_safe()

    try:
        markdown = _convert_via_docling(path)
    except Exception:
        return 1
    json.dump({"markdown": markdown}, sys.stdout, ensure_ascii=False)
    return 0


def _convert_via_docling(path: str) -> str:
    """
    Converts `path` with docling, returning the exported Markdown. Raises
    on any failure. Runs in the worker process (see `_docling_worker`).

    Sets up fully-offline operation (bundled model cache, no network
    fallback) and suppresses docling's/rapidocr's verbose logging before
    doing anything else, so a successful conversion prints nothing to
    stderr, consistent with this driver's stderr-for-fatal-errors-only
    contract.
    """
    if "HF_HOME" not in os.environ:
        cache_dir = _locate_model_cache_dir()
        if cache_dir:
            os.environ["HF_HOME"] = cache_dir
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
    os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")
    os.environ.setdefault("TQDM_DISABLE", "1")

    import contextlib
    import io
    import logging

    # Belt-and-suspenders: quiet the loggers we know about up front. Several
    # of docling's dependencies (notably rapidocr) construct their own
    # logger with an explicit INFO level lazily, inside convert() itself,
    # which can re-override a level set here before that import happens --
    # the redirect block below is what actually guarantees silence.
    for name in (
        "docling",
        "docling_core",
        "docling_ibm_models",
        "docling_parse",
        "rapidocr",
        "RapidOCR",
        "onnxruntime",
        "transformers",
        "huggingface_hub",
        "filelock",
        "PIL",
    ):
        logging.getLogger(name).setLevel(logging.ERROR)

    from docling.document_converter import DocumentConverter

    # Redirect BOTH stderr and stdout for the duration of the conversion,
    # not just stderr: some of docling's internal components (e.g.
    # docling_ibm_models' table-matching post-processor) log WARNINGs
    # through Python's default `logging.lastResort` handler, which in this
    # process writes to stdout rather than stderr -- discovered when that
    # leaked straight into this driver's JSON-on-stdout output and broke
    # JSON parsing. Our own `json.dump(...)` call happens later in main(),
    # outside this block, so it's unaffected -- it's the only thing that
    # should ever reach the real stdout.
    with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
        converter = DocumentConverter()
        _count_docling_pages(path)
        result = converter.convert(path)
        markdown = result.document.export_to_markdown()

    return markdown


# Plain-text formats whose bytes markitdown decodes by statistical guessing
# (charset_normalizer). HTML is not here: it went through the same tests and
# came out right with and without a charset declaration.
_LEGACY_CHARSET_EXTENSIONS = (".txt", ".text", ".md", ".markdown", ".csv")
_LEGACY_CHARSET_SAMPLE_BYTES = 1 << 20
_UNICODE_BOMS = (b"\xef\xbb\xbf", b"\xff\xfe", b"\xfe\xff")
_HEBREW_POINT_PATTERN = re.compile(r"(?<![\u0591-\u05ea])[\u0591-\u05c7]")
_HEBREW_LATIN_ADJACENT_PATTERN = re.compile(r"[A-Za-z][א-ת]|[א-ת][A-Za-z]")
_HEBREW_FINAL_MIDWORD_PATTERN = re.compile(r"[ךםןףץ](?=[א-ת])")


def _detect_legacy_hebrew_charset(path: str) -> str | None:
    """
    Returns "cp1255" when a text file is Hebrew in the legacy Windows
    encoding (ISO-8859-8 text decodes identically for the letters), else
    None, which leaves the decision to markitdown's own detection.

    That detection is statistical and needs more text than a short file
    has: a 26-byte Hebrew file was decoded as Cyrillic (Windows-1251), with
    no warning, because the two encodings use the same byte range for their
    letters. The bytes alone cannot tell the two apart, so this asks whether
    the Windows-1255 reading is plausible *Hebrew*:

    - every byte must be defined in Windows-1255 (Russian text almost always
      contains bytes that are not);
    - nearly all non-ASCII characters must be Hebrew, and not glued to Latin
      letters (rules out Western European text, where an accented letter
      inside a Latin word would decode to a lone Hebrew letter);
    - no vowel point without a letter before it (Cyrillic capitals decode
      to points, at the start of words);
    - final-form letters almost never mid-word (Cyrillic к, н, п, у decode
      to ך, ם, ן, ף, which are everywhere inside Russian words).

    Files that are valid UTF-8, carry a Unicode byte-order mark, or contain
    NUL bytes (UTF-16/32) are never touched.
    """
    try:
        with open(path, "rb") as fh:
            data = fh.read(_LEGACY_CHARSET_SAMPLE_BYTES)
    except OSError:
        return None
    return _legacy_hebrew_charset_of(data)


def _legacy_hebrew_charset_of(data: bytes) -> str | None:
    """The decision behind `_detect_legacy_hebrew_charset`, on bytes."""
    if not data or data.startswith(_UNICODE_BOMS) or b"\x00" in data:
        return None
    try:
        data.decode("utf-8")
        return None
    except UnicodeDecodeError as exc:
        # A sample that merely ends inside a multi-byte UTF-8 character.
        if len(data) == _LEGACY_CHARSET_SAMPLE_BYTES and exc.start >= len(data) - 4:
            return None
    try:
        text = data.decode("cp1255")
    except UnicodeDecodeError:
        return None

    non_ascii = sum(1 for ch in text if ord(ch) > 127)
    hebrew = sum(1 for ch in text if _HEBREW_BLOCK_START <= ord(ch) <= _HEBREW_BLOCK_END)
    letters = sum(1 for ch in text if "א" <= ch <= "ת")
    if letters < 2 or hebrew < 0.8 * non_ascii:
        return None
    if _HEBREW_POINT_PATTERN.search(text):
        return None
    if len(_HEBREW_LATIN_ADJACENT_PATTERN.findall(text)) * 10 > letters:
        return None
    if len(_HEBREW_FINAL_MIDWORD_PATTERN.findall(text)) * 20 > letters:
        return None
    return "cp1255"


# Delimiters a ".csv" file may use instead of a comma: Excel writes
# semicolons under locales whose decimal separator is a comma, and its
# "Unicode Text" export is tab-separated UTF-16.
_CSV_ALTERNATIVE_DELIMITERS = (";", "\t", "|")
_CSV_SNIFF_ROWS = 50


def _csv_column_count(lines: list[str], delimiter: str) -> int:
    """
    The number of columns `lines` has when split on `delimiter`, or 0 when
    that delimiter does not describe the file: fewer than two columns, a
    header row of a different width, or under 90% of the rows agreeing.
    """
    import csv

    try:
        widths = [len(row) for row in csv.reader(lines, delimiter=delimiter) if row]
    except csv.Error:
        return 0
    if not widths:
        return 0
    common = max(set(widths), key=widths.count)
    if common < 2 or widths[0] != common or widths.count(common) < 0.9 * len(widths):
        return 0
    return common


def _decode_text_bytes(data: bytes) -> str | None:
    """Decodes a text file's bytes the way this driver reads text: Unicode
    by its byte-order mark, then strict UTF-8, then legacy Hebrew, then
    markitdown's own statistical detector."""
    if data.startswith(b"\xef\xbb\xbf"):
        return data[3:].decode("utf-8", errors="replace")
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    if _legacy_hebrew_charset_of(data):
        return data.decode("cp1255")
    try:
        from charset_normalizer import from_bytes

        best = from_bytes(data).best()
    except Exception:
        return None
    return str(best) if best is not None else None


def _normalize_csv(path: str) -> bytes | None:
    """
    Returns the content of a CSV file re-written as comma-separated UTF-8
    when it uses another delimiter, else None (the file is passed to
    markitdown untouched). markitdown's CSV converter only splits on commas,
    so a semicolon- or tab-separated file came out as a one-column table with
    the separators left inside the cells.

    A file that reads consistently as comma-separated is never changed. For
    the others the delimiter must give every sampled row the same number of
    columns as the header (see `_csv_column_count`); when several qualify,
    the one giving the most columns wins.
    """
    import csv
    import io

    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return None
    text = _decode_text_bytes(data)
    if not text:
        return None

    sample = [line for line in text.splitlines() if line.strip()][:_CSV_SNIFF_ROWS]
    if len(sample) < 2 or _csv_column_count(sample, ","):
        return None
    counts = {d: _csv_column_count(sample, d) for d in _CSV_ALTERNATIVE_DELIMITERS}
    delimiter = max(counts, key=lambda d: counts[d])
    if not counts[delimiter]:
        return None

    out = io.StringIO(newline="")
    try:
        csv.writer(out, lineterminator="\n").writerows(
            csv.reader(io.StringIO(text, newline=""), delimiter=delimiter)
        )
    except csv.Error:
        return None
    return out.getvalue().encode("utf-8")


def _read_slide_pictures(path: str, text: str) -> tuple[str, list[str], bool]:
    """
    For a presentation: `text` with what the OCR read on the slides that are
    pictures (slide_pictures.py), the warnings about them, and whether the file
    needs review: most of it was read from pictures, or could not be read. Slides
    are often decorated, and lettering in a drawing comes out as nonsense words
    that no check here can tell from text.
    """
    import importlib.util
    import tempfile

    import slide_pictures

    with tempfile.TemporaryDirectory() as folder:
        drawn = os.path.join(folder, "slides.pdf")
        try:
            bare = slide_pictures.draw(path, drawn)
        except Exception:
            return text, [], False
        slides = list(bare)
        if not slides:
            return text, [], False
        read: dict[int, str] = {}
        doubtful: set[int] = set()
        reading: dict = {}
        if importlib.util.find_spec("indra_ocr") is not None and _locate_indra_model_dir():
            try:
                progress.start("ocr", len(slides))
                reading = _run_worker_subprocess(_INDRA_WORKER_FLAG, drawn, _SLIDES)
                for page, chunk in _prepared_indra_pages(reading, repair_display=False):
                    if len(re.findall(r"[^\W\d_]{2,}", chunk)) >= _MIN_SLIDE_WORDS:
                        read[slides[page - 1]] = chunk
                doubtful = {slides[page - 1] for page in reading.get("doubtful", [])}
            except Exception:
                read, doubtful, reading = {}, set(), {}
            progress.finish()

    def named(numbers) -> str:
        return _format_pages(sorted(numbers)).replace("page", "slide")

    warnings = []
    unread = {n for n in slides if n not in read and bare[n]} | (doubtful & set(read))
    if set(read) - unread:
        warnings.append(
            f"The text on {named(set(read) - unread)} stands in pictures, so it was read from "
            "them with offline text recognition. Compare it with the original."
        )
    if unread:
        warnings.append(
            f"No reliable text could be read from the pictures on {named(unread)}. "
            "If something is written there, it is missing or wrong in the result."
        )
    left_out = {slides[page - 1] for page in reading.get("left_out", [])} & set(read) - unread
    if left_out:
        warnings.append(
            f"Small lettering, or marks such as ticks in a table, in the pictures on {named(left_out)} "
            "could not be read and was left out. Compare with the original."
        )
    # The OCR's own doubts, on the slides whose text was kept.
    for kind, warn in (
        ("unsure_exercises", _unsure_exercises_warning),
        ("lost_fractions", _lost_fractions_warning),
    ):
        unsure = sorted({slides[page - 1] for page in reading.get(kind, [])} & set(read) - unread)
        if unsure:
            warnings.append(warn(unsure).replace(_format_pages(unsure, len(unsure)), named(unsure)))
    total = len(re.findall(r"<!-- Slide number: \d+ -->", text))
    from_pictures = {n for n in slides if bare[n]} | set(read)
    return slide_pictures.insert(text, read), warnings, 2 * len(from_pictures) > total


def _run_markitdown(path: str) -> str | None:
    """
    Converts `path` with the vendored `markitdown` package -- the original,
    unchanged conversion path this driver has always used. Used directly
    for non-PDF files and Hebrew-heavy PDFs, and as the fallback when
    `docling` fails on a non-Hebrew PDF.

    Returns the extracted text on success. On failure, prints a message to
    stderr and returns None (callers should treat that as the fatal-error
    exit path).
    """
    try:
        from markitdown import MarkItDown
    except Exception as exc:  # pragma: no cover - environment problem
        print(f"Failed to import markitdown: {exc}", file=sys.stderr)
        return None

    _count_text_pages(path)
    try:
        md = MarkItDown()
        charset = (
            _detect_legacy_hebrew_charset(path)
            if path.lower().endswith(_LEGACY_CHARSET_EXTENSIONS)
            else None
        )
        normalized_csv = _normalize_csv(path) if path.lower().endswith(".csv") else None
        if normalized_csv is not None:
            import io

            from markitdown import StreamInfo

            result = md.convert_stream(
                io.BytesIO(normalized_csv),
                stream_info=StreamInfo(extension=".csv", charset="utf-8"),
            )
        elif charset:
            from markitdown import StreamInfo

            result = md.convert(path, stream_info=StreamInfo(charset=charset))
        else:
            result = md.convert(path)
    except Exception as exc:
        print(f"Failed to convert '{path}': {exc}", file=sys.stderr)
        return None

    text = getattr(result, "text_content", None)
    if text is None:
        print(f"Conversion of '{path}' produced no text content.", file=sys.stderr)
        return None

    return text


# Extensions markitdown's AudioConverter accepts. Audio transcription was
# removed from the product: markitdown's only transcriber sends the recording
# to Google's cloud speech API, which contradicts the offline/private design.
# (The packages are also absent from the runtime, so audio inside a ZIP is
# skipped rather than uploaded; tests/regression_test.py guards that.)
_AUDIO_EXTENSIONS = (".wav", ".mp3", ".m4a", ".mp4")


def _record_diagnostics(path: str, outcome: str, warnings: list[str], route: list[str]) -> None:
    """Appends a content-free entry to the local problem log; see diagnostics.py."""
    try:
        import diagnostics

        diagnostics.record(path, outcome=outcome, warnings=warnings, route=route)
    except Exception:
        pass


def _compare_with_hidden_text() -> tuple[str, str, str | None] | None:
    """Like _check_completeness, against the scan's hidden text. None without it."""
    chunks = [chunk for _number, chunk in _current_pages()]
    if not _hidden_text or len(chunks) != len(_hidden_text):
        return None
    import second_reading

    note, warning, lost = second_reading.report(
        second_reading.compare(_hidden_text, chunks)
    )
    if warning is None:
        return "verified", note, None
    return "missing", note, f"{warning} Check {_format_pages(lost)}."


def _check_completeness(
    path: str, text: str, route: list[str], helpers: list | None = None
) -> tuple[str, str, str | None]:
    """Compares the result with a second reading of the source (completeness.py)."""
    # Page images were read because the file's own text could not be trusted as
    # a source. A scan's hidden text can still be good enough to check against.
    if "indra" in route:
        compared = _compare_with_hidden_text()
        if compared is not None:
            return compared
        return (
            "unverifiable",
            "Completeness not verified: the text was read from page images",
            None,
        )
    try:
        import completeness

        pages = None
        if helpers:
            import helper_files

            pages = helper_files.pages_for_check(helpers, text)
        return completeness.report(completeness.measure(path, text, pages))
    except Exception:
        # The check must never turn a finished conversion into a failure, and
        # must say so when it did not run.
        return "unverifiable", "Completeness not verified: the check could not run", None


def _read_helpers(path: str, names: list[str]) -> list:
    """The txt, html and xml files loaded together with the PDF at `path`."""
    if not names:
        return []
    import helper_files
    import pypdfium2

    try:
        document = pypdfium2.PdfDocument(path)
        page_count = len(document)
        document.close()
    except Exception:
        page_count = 0
    return [helper_files.read(name, page_count) for name in names]


def _check_reading_order(path: str, route: list[str]) -> tuple[str | None, bool]:
    """A warning naming the pages whose text is out of place (reading_order.py),
    and whether it calls for a review: words written backwards do, a paragraph
    or note standing elsewhere on its page does not."""
    # Page images were read because the file's own text could not be trusted.
    if "indra" in route:
        return None, False
    try:
        import reading_order

        moved, backwards = reading_order.suspicious_pages(path, _current_pages())
    except Exception:
        # As with completeness: never turns a finished conversion into a failure.
        return "The order of the text could not be checked against the PDF.", False
    parts = []
    if backwards:
        parts.append(f"some words are written backwards on {_format_pages(backwards)}")
    if moved:
        parts.append(
            "some lines are not in the order in which they stand on the page on "
            + _format_pages(moved)
        )
    if not parts:
        return None, False
    return (
        "The reading order may be wrong: " + "; ".join(parts)
        + ". Compare with the original.",
        bool(backwards),
    )


# A vowel under a final letter (ך and its two vowels aside) and a pointed letter
# standing alone are not Hebrew: a point went to the wrong letter, or cut a word.
# The range skips the maqaf (U+05BE), or every `ל־450` counts as a torn point.
_TORN_POINT_RE = re.compile(
    "[םןףץ]\u05bc?[\u05b0-\u05bb]"
    "|(?<![\u0591-\u05ea'\"\u05f3\u05f4])[א-ת][\u05b0-\u05bd\u05bf\u05c1\u05c2\u05c7]+(?![\u0591-\u05ea'\"\u05f3\u05f4.)])"
)
# Measured on 40 transcribed pages: 0-1 in the originals, 4 and 13 where the
# points were torn.
_MIN_TORN_POINTS = 4
_MIN_TORN_POINT_SHARE = 0.015


def _pages_with_torn_points(pages: list[tuple[int, str]]) -> list[int]:
    torn = []
    for number, chunk in pages:
        chunk = unicodedata.normalize("NFD", chunk)
        marks = len(re.findall("[א-ת]\u05bc?[\u05b0-\u05bb]", chunk))
        faults = len(_TORN_POINT_RE.findall(chunk))
        if faults >= _MIN_TORN_POINTS and faults >= _MIN_TORN_POINT_SHARE * marks:
            torn.append(number)
    return torn


# A picture over this share of a page, with fewer letters than this in the
# result, is a scan whose few words of text layer hid that it was not read.
_COVERED_SHARE = 0.9
_LITTLE_TEXT_LETTERS = 150


def _covered_pages(path: str, numbers: list[int] | None = None) -> set[int]:
    """The pages of the PDF (all, or those in `numbers`) that one picture fills."""
    import pypdfium2

    covered = set()
    document = pypdfium2.PdfDocument(path)
    try:
        for number in numbers or range(1, len(document) + 1):
            page = document[number - 1]
            try:
                width, height = page.get_size()
                for picture in page.get_objects(
                    filter=[pypdfium2.raw.FPDF_PAGEOBJ_IMAGE], max_depth=4
                ):
                    box = getattr(picture, "get_bounds", None) or picture.get_pos
                    left, bottom, right, top = box()
                    across = min(right, width) - max(left, 0)
                    down = min(top, height) - max(bottom, 0)
                    if across > 0 and down > 0 and across * down >= _COVERED_SHARE * width * height:
                        covered.add(number)
                        break
            finally:
                page.close()
    finally:
        document.close()
    return covered


_SCAN_SAMPLE_PAGES = 6
_SCAN_MIN_LETTERS = 100


def _is_hebrew_scan(path: str, without_text: bool = False) -> bool:
    """
    Whether the pages are pictures of Hebrew text, or hold them, whatever text
    lies under them.

    Asked only of a PDF whose own text holds next to no Hebrew. That text need
    not come from the document: macOS writes its own OCR under the pages of a
    PDF it saves, and it cannot read Hebrew. A 96-page Hebrew workbook carried
    `CCLL L, ULK SXILL` and Thai letters, and was taken for a foreign book. The
    page images are the only independent witness, so a few of them are read.

    In a file `without_text` one page with a text in its pictures is enough to
    ask: the others may hold a drawing and a line or two.
    """
    try:
        count = _page_count(path)
        sample = [i + 1 for i in _evenly_spaced_indices(count, _SCAN_SAMPLE_PAGES)]
        import picture_text

        covered = sorted(_covered_pages(path, sample) | set(picture_text.written_pages(path, sample)))
    except Exception:
        return False  # unreadable: the conversion itself will say so
    if not covered or (2 * len(covered) < len(sample) and not without_text):
        return False
    pages, _doubtful = _read_indra_pages(path, covered)
    letters = [ch for _number, chunk in pages for ch in chunk if ch.isalpha()]
    hebrew = sum(_HEBREW_BLOCK_START <= ord(ch) <= _HEBREW_BLOCK_END for ch in letters)
    return len(letters) >= _SCAN_MIN_LETTERS and 2 * hebrew > len(letters)


def _picture_pages_with_little_text(
    covered: set[int], pages: list[tuple[int, str]]
) -> list[int]:
    letters: Counter[int] = Counter()
    for number, chunk in pages:
        letters[number] += sum(ch.isalpha() for ch in chunk)
    return sorted(n for n in covered & set(letters) if letters[n] < _LITTLE_TEXT_LETTERS)


def _sum_pages(kind: str) -> list[int]:
    """Pages the PDF converter read with a sum in columns it could not lay out
    ("unaligned"), or with what may be one ("possible")."""
    try:
        from markitdown.converters import _pdf_converter
    except Exception:
        return []
    return sorted(set(getattr(_pdf_converter, f"last_{kind}_sum_pages", [])))


# An angle is named by letters: `∠/9:` is `∠ABC` in a formula font whose own
# table gives a sign for each letter it has no code for.
_ANGLE_WITHOUT_LETTERS = re.compile(r"[∠∢]\s?(?![\d.,]+\s*°)[\d/:;,.−-]{2,}(?![\w°])")


def _check_silent_damage(path: str, route: list[str], unread_pictures: list[int]) -> list[str]:
    """Warnings for damage that leaves the words, or the little text there is, in place."""
    pages = _current_pages()
    if not pages:
        return []
    found = []
    torn = _pages_with_torn_points(pages)
    if torn:
        found.append(
            f"Vowel points stand on the wrong letter, or cut a word, on {_format_pages(torn)}. "
            "Compare with the original."
        )
    lettered = [n for n, chunk in pages if len(_ANGLE_WITHOUT_LETTERS.findall(chunk)) > 1]
    if lettered:
        found.append(
            f"Letters in the formulas on {_format_pages(lettered)} came out as digits or signs, "
            "because of a faulty font in the file. Compare with the original."
        )
    if "indra" in route:
        if _scanned_sum_pages:
            found.append(
                f"Exercises written in columns on {_format_pages(_scanned_sum_pages)} were read from "
                "a picture. A digit, a sign or a column may be wrong. Compare with the original."
            )
    else:
        sums = _sum_pages("unaligned")
        if sums:
            found.append(
                f"An exercise written in columns (such as a long division) on {_format_pages(sums)} "
                "may have lost its columns or its sign. Compare with the original."
            )
        possible = _sum_pages("possible")
        if possible:
            found.append(
                f"There may be an exercise in columns on {_format_pages(possible)}, without a rule "
                "or an operation sign. If there is, its columns are lost. Compare with the original."
            )
        try:
            unread = _picture_pages_with_little_text(_covered_pages(path), pages)
        except Exception:
            unread = []  # An extra check: a finished conversion must not fail over it.
        unread = sorted(set(unread) - set(_picture_text_pages) - set(unread_pictures))
        if unread:
            one = len(unread) == 1
            found.append(
                _format_pages(unread).capitalize()
                + (" is a picture" if one else " are pictures")
                + " with little text of "
                + ("its" if one else "their")
                + " own. What is written in the picture is not in the result."
            )
    return found


def _missing_source_pages(path: str, text: str) -> set[int]:
    """PDF pages whose independent source reading finds substantial lost text.

    This is intentionally separate from the user-facing completeness report:
    it runs before the OCR decision so those pages can be repaired, while the
    final report is recomputed against the text actually returned.
    """
    try:
        import completeness

        coverage = completeness.measure(path, text)
        verdict, pages = completeness.judge(coverage)
        return set(pages) if verdict == "missing" else set()
    except Exception:
        return set()


def _pages_ocr_completes(
    path: str, incomplete: set[int], text_pages: dict[int, str], ocr_pages: dict[int, str]
) -> set[int]:
    """
    The incomplete pages that the page image gives more words of. The others keep
    the file's own text, and the final report still says what is missing: on a page
    of algebra the "lost" words were `x1` and `y2`, written as x₁ and y₂, and the
    reading that replaced it had no exercise right.
    """
    try:
        import completeness

        both = incomplete & set(text_pages) & set(ocr_pages)
        native = completeness.missing_on_pages(path, {n: text_pages[n] for n in both})
        image = completeness.missing_on_pages(path, {n: ocr_pages[n] for n in both})
    except Exception:
        return incomplete
    return {
        n for n in incomplete
        if n not in native or n not in image or image[n] < native[n]
    }


def main() -> int:
    if len(sys.argv) == 3 and sys.argv[1] == _DOCLING_WORKER_FLAG:
        return _docling_worker(sys.argv[2])
    if len(sys.argv) in (3, 4, 5) and sys.argv[1] == _INDRA_WORKER_FLAG:
        pages = (
            [int(value) for value in sys.argv[3].split(",") if value.isdecimal()]
            if len(sys.argv) > 3 and sys.argv[3] != _SLIDES
            else None
        )
        return _indra_worker(
            sys.argv[2], pages, sys.argv[4:] == [_PICTURES_ONLY], sys.argv[3:] == [_SLIDES]
        )

    if len(sys.argv) in (4, 5) and sys.argv[1] == "--export-images":
        import image_export

        # An optional file holding the converted Markdown: the pictures are then
        # put into the text, not only listed after it.
        markdown = None
        if len(sys.argv) == 5:
            with open(sys.argv[4], encoding="utf-8") as handle:
                markdown = handle.read()
        print(
            json.dumps(
                image_export.export_images(sys.argv[2], sys.argv[3], markdown),
                ensure_ascii=False,
            )
        )
        return 0

    helper_names: list[str] = []
    if len(sys.argv) > 3 and sys.argv[2] == "--helpers":
        helper_names = sys.argv[3:]
        del sys.argv[2:]
    if len(sys.argv) != 2:
        print(
            f"Usage: {sys.argv[0]} <path-to-file> [--helpers <txt, html or xml of the same PDF> ...]",
            file=sys.stderr,
        )
        return 2

    path = sys.argv[1]

    if path.lower().endswith(_AUDIO_EXTENSIONS):
        print(
            "Audio files are not supported. Transcription was removed because it "
            "required sending the recording to a cloud service, and this app works "
            "fully offline.",
            file=sys.stderr,
        )
        return 1

    text: str | None = None
    # Engines that touched this file, for the local problem log (diagnostics.py).
    route: list[str] = []
    # True when the text was read from page images rather than from the PDF's
    # own text layer: docling produced it, and the sample of the text layer
    # (up to `_HEBREW_SAMPLE_MAX` pages) found next to no letters.
    ocr_derived = False
    undone_grids: set[int] = set()
    # The pages whose text is the reading of their image, pictures included.
    image_pages: set[int] = set()

    use_docling = False
    docling_failed = False
    # The reading of the page images, when they are Hebrew and the text is not.
    scan_text: str | None = None
    alpha_count = 0
    if path.lower().endswith(".pdf"):
        hebrew_count, alpha_count = _sample_pdf_letters(path)
        hebrew_fraction = hebrew_count / alpha_count if alpha_count else 0.0
        use_docling = hebrew_fraction < _HEBREW_FRACTION_THRESHOLD
        if progress.enabled():
            try:
                progress.begin(_page_count(path), layout=use_docling)
            except Exception:
                pass  # unreadable: the conversion below says so
        if use_docling and _is_hebrew_scan(path, alpha_count < _HEBREW_MIN_ALPHA_CHARS):
            progress.drop("layout")
            scan_text = _read_with_indra(path)
        progress.finish()
        if scan_text is not None:
            # Neither docling nor the text layer has anything to add, and the
            # checks below must not hold that text against this one.
            text, use_docling, ocr_derived = scan_text, False, True

    if use_docling:
        progress.start("layout")
        try:
            text = _convert_via_docling_subprocess(path)
            route.append("docling")
            ocr_derived = alpha_count < _HEBREW_MIN_ALPHA_CHARS
        except Exception:
            # docling failed (unsupported/corrupt PDF, missing models, a
            # native crash in its worker process, whatever) -- fall back to
            # markitdown below
            # rather than breaking a conversion that used to work. Not
            # fatal, but not silent either: markitdown reads such layouts
            # worse (reversed captions, mixed columns), so the result says so.
            text = None
            docling_failed = True

    xml_warnings: list[str] = []
    if path.lower().endswith(".xml"):
        import xml_text

        converted = xml_text.convert(path)
        if converted is not None:
            text, xml_warnings = converted
            route.append("xml")

    if text is None:
        text = _run_markitdown(path)
        if text is None:
            _record_diagnostics(path, "failed", [], route)
            return 1
        route.append("markitdown")
        _TEXT_LAYER_PAGES[:] = _current_pages()

    # A UTF-8 byte-order mark at the start of a text file survives decoding
    # as an invisible U+FEFF character in front of the first word.
    text = _normalize_stretched_spaces(text.lstrip("\ufeff"))
    if _TEXT_LAYER_PAGES:
        _TEXT_LAYER_PAGES[:] = [
            (number, _normalize_stretched_spaces(chunk))
            for number, chunk in _TEXT_LAYER_PAGES
        ]
    if path.lower().endswith(".pdf"):
        text, cleaned_pages, _table_repairs = _clean_pdf_reading(
            text, list(_TEXT_LAYER_PAGES)
        )
        _TEXT_LAYER_PAGES[:] = cleaned_pages
        text, recovered_pages, recovered = _recover_sparse_layout_pages(
            text, list(_TEXT_LAYER_PAGES)
        )
        _TEXT_LAYER_PAGES[:] = recovered_pages
        undone_grids.update(recovered)

    slide_warnings, mostly_pictures = [], False
    if path.lower().endswith(".pptx"):
        text, slide_warnings, mostly_pictures = _read_slide_pictures(path, text)
        if slide_warnings:
            route.append("slide-pictures")

    warnings, needs_confirmation = _validate(text, ocr_derived=ocr_derived)
    warnings += slide_warnings
    needs_confirmation = needs_confirmation or mostly_pictures
    if xml_warnings:
        # Backwards text that was turned around: its line order is a guess.
        warnings = xml_warnings + warnings
        needs_confirmation = True
    quality_model: tuple[Counter, int] | None = None
    # Stay so for a PDF that is not sampled below: one that is not Hebrew.
    sampled_damage = False
    sampled_fonts = False

    if (
        (needs_confirmation or _structure_defects(text))
        and path.lower().endswith(".pdf")
        and not ocr_derived
    ):
        progress.expect_repair(len(_REPAIR_ATTEMPTS))
        text, warnings, needs_confirmation, repair = _repair(path, text, ocr_derived)
        progress.drop("text")  # the attempts that were not needed
        if not needs_confirmation:
            progress.drop("ocr")
        text = _normalize_stretched_spaces(text)
        if _TEXT_LAYER_PAGES:
            _TEXT_LAYER_PAGES[:] = [
                (number, _normalize_stretched_spaces(chunk))
                for number, chunk in _TEXT_LAYER_PAGES
            ]
        text, cleaned_pages, _table_repairs = _clean_pdf_reading(
            text, list(_TEXT_LAYER_PAGES)
        )
        _TEXT_LAYER_PAGES[:] = cleaned_pages
        text, recovered_pages, recovered = _recover_sparse_layout_pages(
            text, list(_TEXT_LAYER_PAGES)
        )
        _TEXT_LAYER_PAGES[:] = recovered_pages
        undone_grids.update(recovered)
        warnings, needs_confirmation = _validate(text, ocr_derived=False)
        if repair:
            route.append("repair")
            clean = not needs_confirmation and not _structure_defects(text)
            warnings.insert(
                0,
                f"The first conversion of this file looked damaged, so it was "
                f"re-read with {repair}"
                + (
                    "; the result now passes the checks."
                    if clean
                    else "; it is better but still needs review."
                ),
            )

    # A long Hebrew PDF can carry a plausible-looking but wrong ToUnicode map:
    # every page has plenty of text, yet valid Hebrew letters spell the wrong
    # words. The conservative validators above cannot see that. OCR a small,
    # stratified sample, try the existing safely-adopted font learner, and only
    # pay for full OCR when several sample pages agree that it is cleaner.
    if (
        path.lower().endswith(".pdf")
        and not ocr_derived
        and hebrew_fraction >= _HEBREW_FRACTION_THRESHOLD
        and _TEXT_LAYER_PAGES
    ):
        quality_model, sampled_damage, sampled_fonts = _sample_ocr_diagnosis(
            path, list(_TEXT_LAYER_PAGES)
        )
        if quality_model is not None:
            route.append("indra-sample")
        if sampled_fonts:
            route.append("font-learning")
            text = "\n\n".join(
                chunk.strip() for _number, chunk in _TEXT_LAYER_PAGES if chunk.strip()
            )
            text, cleaned_pages, _table_repairs = _clean_pdf_reading(
                text, list(_TEXT_LAYER_PAGES)
            )
            _TEXT_LAYER_PAGES[:] = cleaned_pages
            text, recovered_pages, recovered = _recover_sparse_layout_pages(
                text, list(_TEXT_LAYER_PAGES)
            )
            _TEXT_LAYER_PAGES[:] = recovered_pages
            undone_grids.update(recovered)
            warnings, needs_confirmation = _validate(text, ocr_derived=False)
            warnings.insert(
                0,
                "Sampled offline OCR found and repaired a damaged PDF font map; "
                "the remaining pages were checked against their page images.",
            )
        if sampled_damage:
            needs_confirmation = True

    progress.finish()
    progress.drop("sample")  # not taken for every PDF

    # Completeness is an independent reading of the source. Run it before the
    # OCR decision as well as for the final report: previously it ran only at
    # the end, so it could prove that pages had lost text but was too late to
    # trigger the page-image recovery intended to repair exactly that failure.
    completeness_ocr_pages: set[int] = set()
    if path.lower().endswith(".pdf") and scan_text is None:
        completeness_ocr_pages = _missing_source_pages(path, text)
        if completeness_ocr_pages:
            needs_confirmation = True

    if (needs_confirmation or scan_text is not None) and path.lower().endswith(".pdf"):
        # Nothing the text layer offers validates: read the page images. Kept
        # only when it validates clean, or (for a text layer that decoded to
        # damaged Hebrew) when it is measurably cleaner than what we had; a
        # scan read as Latin noise has no Hebrew to measure, so there only a
        # clean validation counts.
        ocr_text = scan_text if scan_text is not None else _read_with_indra(path)
        merged = None
        if ocr_text is not None and not ocr_derived:
            structural_recovery = bool(
                _reversed_bracket_lines(text)
                or _mostly_empty_table_rows(text)
                or _structure_defects(text)
            )
            # The stratified sample is the safety gate for font learning.  If
            # it found neither a learnable map nor repeated OCR superiority,
            # learning from the full OCR can fit that OCR's own errors and make
            # a healthy text layer look damaged.
            learned_fonts = sampled_fonts
            if sampled_damage:
                learned_fonts, completeness_ocr_pages = _learn_fonts_from_full_ocr(
                    path, text, learned_fonts, completeness_ocr_pages
                )
            if learned_fonts and "font-learning" not in route:
                route.append("font-learning")
            merged = _merge_text_layer_and_ocr(
                list(_TEXT_LAYER_PAGES),
                _current_pages(),
                check_order=learned_fonts or structural_recovery,
                force_ocr_pages=_pages_ocr_completes(
                    path,
                    completeness_ocr_pages,
                    dict(_TEXT_LAYER_PAGES),
                    dict(_current_pages()),
                ),
                quality_model=quality_model if sampled_damage else None,
                doubtful_pages=set(_doubtful_pages),
                allow_quality_replacement=sampled_damage,
            )
            # Kept when it passes the checks (the full OCR does not), or is no
            # worse: layout nits must not outweigh a result that needs review.
            if os.environ.get("MARKITDOWN_DEBUG_MERGE") and merged is not None:
                print(
                    f"merged: needs={_validate(merged)[1]} badness={_badness(merged):.2f} "
                    f"ocr badness={_badness(ocr_text):.2f} warnings={_validate(merged)[0]}",
                    file=sys.stderr,
                )
            if merged is not None and (
                # When the sample found no character damage, full OCR is only
                # a boundary oracle.  Its cleaner layout score must never
                # overrule the exact native letters (a 154-page pointed book
                # lost headings and names this way despite a sound text map).
                not sampled_damage
                or not _validate(merged)[1]
                or _badness(merged) <= _badness(ocr_text)
            ):
                ocr_text = merged
            else:
                merged = None
        if ocr_text is not None:
            ocr_text = _restore_cover_title_from_filename(
                path, _normalize_stretched_spaces(ocr_text)
            )
            ocr_text, _unused_pages, _table_repairs = _clean_pdf_reading(
                ocr_text, []
            )
            ocr_warnings, ocr_needs = _validate(ocr_text)
            regresses = not ocr_derived and _candidate_regresses(text, ocr_text)
            if regresses:
                route.append("indra-rejected")
                warnings.append(_rejected_ocr_warning(ocr_text))
            if not regresses and (
                not ocr_needs
                or scan_text is not None
                or (not ocr_derived and _badness(ocr_text) < _badness(text))
            ):
                # Squared paper and the lines of a graph are read as tables. Not
                # before the choice above: torn tables count against an OCR
                # that competes with a sound text.
                # The other pages of a merged result kept the text layer's reading.
                from_images = [
                    (number, chunk)
                    for number, chunk in _current_pages()
                    if merged is None or chunk.strip() in merged
                ]
                lost_fractions = sorted(_fraction_pages & {n for n, _chunk in from_images})
                unsure_exercises = sorted(_exercise_pages & {n for n, _chunk in from_images})
                ocr_text, _pages, recovered = _recover_sparse_layout_pages(
                    ocr_text, from_images
                )
                if recovered:
                    undone_grids.update(recovered)
                    ocr_warnings, ocr_needs = _validate(ocr_text)
                text, warnings, needs_confirmation = ocr_text, ocr_warnings, ocr_needs
                image_pages = {n for n, _chunk in from_images}
                route.append("indra")
                if lost_fractions:
                    # One page is worth a note; a maths book full of them is not right.
                    if len(lost_fractions) > _DOUBTFUL_PAGE_SHARE * len(_current_pages()):
                        needs_confirmation = True
                    ocr_warnings.append(_lost_fractions_warning(lost_fractions))
                if unsure_exercises:
                    if len(unsure_exercises) > _DOUBTFUL_PAGE_SHARE * len(_current_pages()):
                        needs_confirmation = True
                    ocr_warnings.append(_unsure_exercises_warning(unsure_exercises))
                # Not in _validate: only the OCR knows how sure it was.
                unsure = [n for n, chunk in _doubtful_pages.items() if chunk in text]
                if unsure:
                    # One picture page, often the cover, is worth a note; many
                    # such pages make the whole result unreliable.
                    if len(unsure) > _DOUBTFUL_PAGE_SHARE * len(_current_pages()):
                        needs_confirmation = True
                    ocr_warnings.append(
                        "Most of the text on these pages could not be read, so "
                        "words are missing or wrong there: "
                        + _format_pages(unsure)
                        + ". Compare them with the original."
                    )
                warnings.insert(
                    0,
                    (
                        "Some pages of this PDF could not be read reliably from the "
                        "file itself, so only those pages were read from their "
                        "images with offline text recognition; the other pages "
                        "keep their exact text"
                        if merged is not None
                        else "The text of this PDF could not be read reliably from "
                        "the file itself, so every page was read from its image "
                        "with offline text recognition"
                    )
                    + (
                        "; it passes the checks."
                        if not needs_confirmation
                        else "; it is better but still needs review."
                    )
                    + " Recognition can still confuse similar letters, so skim "
                    "the result before relying on it.",
                )

    progress.finish()
    progress.drop("ocr")
    if path.lower().endswith(".pdf"):
        filename_words = set(
            _HEBREW_WORD.findall(os.path.splitext(os.path.basename(path))[0])
        )
        text, heading_repairs = _repair_uncommon_heading_words(text, filename_words)
        if heading_repairs:
            wrong, right = next(iter(heading_repairs.items()))
            warnings.append(
                f"{len(heading_repairs)} uncommon heading word(s) were repaired "
                f"from repeated body text (for example {wrong} to {right})."
            )
        try:
            import pdf_extras

            text = pdf_extras.restore(path, text)
        except Exception:
            # An extra: a finished conversion must not fail over it.
            warnings.append("Links and code blocks could not be restored from this PDF.")

    # Text inside pictures, on the pages whose images were not read above.
    _picture_text_pages.clear()
    unread_pictures: list[int] = []
    if path.lower().endswith(".pdf"):
        try:
            import picture_text

            written = [n for n in picture_text.written_pages(path) if n not in image_pages]
        except Exception:
            written = []
        # Docling reads pictures too. Where it did, there is text on the page.
        if "docling" in route and sum(map(str.isalpha, text)) >= _LITTLE_TEXT_LETTERS * len(written):
            written = []
        if written:
            text, read, reading = _read_text_in_pictures(path, text, written)
            unread_pictures = sorted(set(written) - set(read) - set(reading.get("no_text", [])))
            if read:
                route.append("picture-text")
                _picture_text_pages.extend(read)
                note = _image_note_warning(text)
                text = _drop_from_image_note(text, read)
                if note in warnings:
                    left = _image_note_warning(text)
                    at = warnings.index(note)
                    warnings[at:at + 1] = [left] if left else []
                warnings.insert(
                    0,
                    f"Text inside pictures on {_format_pages(read)} was read with offline text "
                    "recognition and stands apart from the page's own text. Recognition can confuse "
                    "similar letters, so compare it with the original.",
                )
                unsure_exercises = sorted(set(reading.get("unsure_exercises", [])) & set(read))
                if unsure_exercises:
                    warnings.append(_unsure_exercises_warning(unsure_exercises))
                lost_fractions = sorted(set(reading.get("lost_fractions", [])) & set(read))
                if lost_fractions:
                    warnings.append(_lost_fractions_warning(lost_fractions))
            if unread_pictures:
                needs_confirmation = True
                warnings.insert(
                    0,
                    f"There is text inside pictures on {_format_pages(unread_pictures)} that could "
                    "not be read. It is not in the result. Compare with the original.",
                )
        progress.finish()

    if undone_grids:
        if "grids-undone" not in route:
            route.append("grids-undone")
        warnings.insert(
            0,
            "Text that stood in a broken grid was written as plain lines on "
            + _format_pages(sorted(undone_grids))
            + "; the wording is preserved, but if it was a table, its columns are "
            "gone. Compare with the original.",
        )

    helpers = _read_helpers(path, helper_names) if path.lower().endswith(".pdf") else []
    verdict, completeness_note, missing_warning = _check_completeness(
        path, text, route, helpers
    )
    if helpers:
        try:
            import helper_files

            notes, helper_warnings = helper_files.compare(
                helpers, text, _current_pages() or [(1, text)]
            )
            if notes:
                completeness_note += ". Compared with " + "; ".join(notes)
            warnings.extend(helper_warnings)
        except Exception:
            # An extra check: a finished conversion must not fail over it.
            warnings.append("The helper files could not be compared with the result.")
    if path.lower().endswith(".pdf"):
        warnings[:0] = _check_silent_damage(path, route, unread_pictures)
        order_warning, unreadable = _check_reading_order(path, route)
        if order_warning:
            warnings.insert(0, order_warning)
            needs_confirmation = needs_confirmation or unreadable
    if missing_warning:
        warnings.insert(0, missing_warning)
        needs_confirmation = True
    if docling_failed:
        route.append("docling-failed")
        needs_confirmation = True
        warnings.insert(
            0,
            "The layout engine failed on this file, so a simpler engine read it. "
            "Columns, captions and tables may be out of order. Converting the "
            "file again may help.",
        )

    _record_diagnostics(
        path,
        "needs_review" if needs_confirmation else ("warned" if warnings else "ok"),
        warnings,
        route,
    )

    image_count = 0
    if path.lower().endswith(".pdf"):
        import image_export

        image_count = image_export.count_content_images(path)

    json.dump(
        {
            "markdown": text,
            "warnings": warnings,
            "needs_confirmation": needs_confirmation,
            "completeness": completeness_note,
            "image_count": image_count,
        },
        sys.stdout,
        ensure_ascii=False,
    )
    return 0


if __name__ == "__main__":
    status = main()
    # Leave without running interpreter teardown. onnxruntime's telemetry
    # threads can still be dispatching events while the process is being torn
    # down, and locking a mutex that static destruction has already destroyed
    # throws inside a noexcept path: "libc++abi: terminating due to uncaught
    # exception of type std::__1::system_error", SIGABRT, exit code 6 -- after
    # the conversion had finished and its JSON was written. The app reads a
    # non-zero exit as a failed conversion. Everything this script produces is
    # already flushed below, so nothing is lost by skipping teardown.
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    finally:
        os._exit(status)
