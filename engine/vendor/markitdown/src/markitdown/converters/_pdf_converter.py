import sys
import bisect
import io
import os
import math
import re
import unicodedata
from collections import Counter
from types import SimpleNamespace
from typing import BinaryIO, Any

from .._base_converter import DocumentConverter, DocumentConverterResult
from .._stream_info import StreamInfo
from .._exceptions import MissingDependencyException, MISSING_DEPENDENCY_MESSAGE

# Pattern for MasterFormat-style partial numbering (e.g., ".1", ".2", ".10")
PARTIAL_NUMBERING_PATTERN = re.compile(r"^\.\d+$")

# Hebrew (U+0590-U+05FF) and Arabic (U+0600-U+08FF) Unicode blocks
_RTL_CHAR_PATTERN = re.compile(r"[֐-ࣿ]")

_HEBREW_WORD_PATTERN = re.compile(r"[א-ת]+")
_LAMED_MEM_SWAP_TABLE = str.maketrans({"ל": "ם", "ם": "ל"})

# Private Use Area (Basic Multilingual Plane)
_PUA_PATTERN = re.compile(r"[-]")


def _strip_pua(text: str) -> str:
    """
    Strip Private Use Area characters. PDF icon fonts (commonly
    Wingdings/Symbol-style fonts used for checkboxes, bullets, decorative
    marks) sometimes map their custom glyphs into the PUA range with no
    real Unicode meaning -- text extraction faithfully reproduces the
    codepoint, but it renders as an empty box or nothing in any normal
    font, so it's pure noise in the Markdown output. Worse, it can make
    an all-decorative table cell look "filled" (non-empty string) when
    it's actually empty of real content, which matters for the
    fill-ratio check below.
    """
    if not _PUA_PATTERN.search(text):
        return text
    return _PUA_PATTERN.sub("", text)


def _is_hebrew_dominant(text: str) -> bool:
    """
    True when at least half of `text`'s alphabetic characters are Hebrew.
    """
    if not _RTL_CHAR_PATTERN.search(text):
        return False
    hebrew_chars, alpha_chars = _letter_counts(text)
    return bool(alpha_chars) and hebrew_chars / alpha_chars >= 0.5


def _letter_counts(text: str) -> tuple[int, int]:
    """(Hebrew letters, all letters) in `text`."""
    hebrew_chars = sum(len(m.group(0)) for m in _HEBREW_WORD_PATTERN.finditer(text))
    return hebrew_chars, sum(1 for ch in text if ch.isalpha())


# Letter counts of the page being extracted and of all pages so far, as
# (Hebrew, all). `convert` resets and fills them; the table direction is
# read from them once the whole document has been counted.
_page_letter_counts = [0, 0]
_document_letter_counts = [0, 0]

# Tables found while extracting, kept in the physical left-to-right column
# order: (rows, letter counts of the table's page, sparse). Each leaves a
# `_TABLE_TOKEN_PATTERN` line in the page's text, which
# `_resolve_deferred_tables` replaces at the end of the document.
_pending_tables: list[tuple[list[list[str]], tuple[int, int], bool]] = []
_TABLE_TOKEN_PATTERN = re.compile("(\n?)\x00table:(\\d+)\x00(\n?)")

# (1-based page number, Markdown) for every page of the last PDF `convert`
# read page by page, in document order. Nothing in the Markdown says where a
# page ends, so a caller that finds a problem in the text (the validation in
# `convert_driver.py`) reads the page from here. Empty when the last
# conversion fell back to reading the whole document at once.
last_page_markdown: list[tuple[int, str]] = []

# A context (page or document) with fewer letters than this has no say.
_MIN_CONTEXT_LETTERS = 20
_SQUARED_PAPER_CELL_RE = re.compile(r"[\d_][.,]?|[-+:=\u2212\u2013\u00d7\u00f7]")


def _table_reads_rtl(
    rows: list[list[str]],
    page_counts: tuple[int, int],
    document_counts: tuple[int, int],
) -> bool:
    """
    Whether a table's columns run right to left, i.e. whether the
    physically rightmost column is the first one to the reader. Markdown
    has no direction of its own: a renderer lays the columns out in source
    order, starting from the right in a right-to-left document, so the
    first column the reader meets must be written first.

    A table whose letters are all Hebrew, or all non-Hebrew, answers for
    itself. A mixed table (an English term beside its Hebrew translation)
    or one with no letters at all (a grid of numbers) does not: the share
    of Hebrew letters in it says which language has the longer words, not
    which way the page runs, and two tables of one document could come out
    in opposite orders. Those follow the page when it is clearly of one
    direction, and the document otherwise.
    """
    hebrew, letters = _letter_counts(" ".join(cell for row in rows for cell in row))
    if letters and hebrew == letters:
        return True
    if letters and not hebrew:
        return False
    # Digits set out on squared paper: a number is read from left to right.
    cells = [cell.strip() for row in rows for cell in row]
    filled = [cell for cell in cells if cell]
    if 2 <= len(filled) < 0.5 * len(cells) and all(_SQUARED_PAPER_CELL_RE.fullmatch(c) for c in filled):
        return False
    page_hebrew, page_letters = page_counts
    if page_letters >= _MIN_CONTEXT_LETTERS:
        share = page_hebrew / page_letters
        if share >= 0.7 or share <= 0.3:
            return share >= 0.7
    document_hebrew, document_letters = document_counts
    if document_letters >= _MIN_CONTEXT_LETTERS:
        return document_hebrew / document_letters >= 0.5
    return bool(letters) and hebrew / letters >= 0.5


def _display_width(text: str) -> int:
    """
    Number of character cells `text` occupies: vowel points, cantillation
    and direction marks take none.
    """
    return sum(1 for ch in text if unicodedata.category(ch) not in ("Mn", "Me", "Cf"))


def _render_markdown_table(rows: list[list[str]]) -> str:
    """
    Formats rows (the first is the header) as a Markdown table. A `|`
    inside a cell is escaped, or it would end the cell there.
    """
    if not rows:
        return ""
    num_cols = max(len(row) for row in rows)
    cells = [
        [row[i].replace("|", "\\|") if i < len(row) else "" for i in range(num_cols)]
        for row in rows
    ]
    widths = [max(3, max(_display_width(row[i]) for row in cells)) for i in range(num_cols)]

    def fmt(row: list[str]) -> str:
        padded = (cell + " " * (widths[i] - _display_width(cell)) for i, cell in enumerate(row))
        return "| " + " | ".join(padded) + " |"

    lines = [fmt(cells[0]), "| " + " | ".join("-" * width for width in widths) + " |"]
    lines += [fmt(row) for row in cells[1:]]
    return "\n".join(lines)


_RANGE_CELL_RE = re.compile(r"(\d{1,4})(\s*[-–]\s*)(\d{1,4})(?=\s|$)")


def _order_range_column(column: list[str]) -> list[str]:
    """
    `6 – 4`, `10 – 7`, `11 – 14 בנים` as `4 – 6`, `7 – 10`, `11 – 14 בנים`. A
    Hebrew table sets a range from right to left; a cell with a word in it was
    put in reading order, but one with only numbers says nothing about its
    direction. The column does: turned round, its ranges must follow one another
    without overlap, which a column of subtractions or scores does not.
    """
    turned = list(column)
    ranges: list[tuple[int, int]] = []
    changed = False
    for i, cell in enumerate(column):
        match = _RANGE_CELL_RE.match(cell.strip())
        if not match:
            continue
        low, dash, high = int(match.group(1)), match.group(2), int(match.group(3))
        if low > high:
            if match.end() != len(cell.strip()):
                return column
            turned[i] = f"{match.group(3)}{dash}{match.group(1)}"
            low, high = high, low
            changed = True
        ranges.append((low, high))
    # A second series (boys, then girls) may start again further down; the
    # first two ranges must already follow one another.
    if not changed or len(ranges) < 2:
        return column
    follows = [a[1] < b[0] for a, b in zip(ranges, ranges[1:])]
    if follows[0] and sum(follows) >= 0.6 * len(follows):
        return turned
    return column


def _defer_table(rows: list[list[str]], sparse: bool = False) -> str:
    """
    Registers a table (rows in physical left-to-right column order) and
    returns the line that stands for it until the document's direction is
    known. `sparse` marks a nearly empty grid, written as plain lines of
    its filled cells instead of a table.
    """
    _pending_tables.append((rows, (_page_letter_counts[0], _page_letter_counts[1]), sparse))
    return f"\x00table:{len(_pending_tables) - 1}\x00"


def _resolve_deferred_tables(markdown: str) -> str:
    document_counts = (_document_letter_counts[0], _document_letter_counts[1])

    def render(match: "re.Match[str]") -> str:
        before, index, after = match.groups()
        rows, page_counts, sparse = _pending_tables[int(index)]
        if _table_reads_rtl(rows, page_counts, document_counts):
            rows = [list(reversed(row)) for row in rows]
            columns = [
                _order_range_column([row[i] if i < len(row) else "" for row in rows])
                for i in range(max(map(len, rows), default=0))
            ]
            rows = [list(row) for row in zip(*columns)]
        if sparse:
            filled = ([cell for cell in row if cell.strip()] for row in rows)
            text = "\n".join(" ".join(row) for row in filled if row)
        else:
            text = _render_markdown_table(rows)
        if text:
            return before + text + after
        # Nothing to write: drop the line the token stood on.
        return before if after else ""

    return _TABLE_TOKEN_PATTERN.sub(render, markdown)


# Hebrew final letter forms and their regular (non-final) counterparts.
# Final forms are only ever legal as the *last* character of a word;
# regular forms are only ever legal *not* in that position. Counting how
# often a line violates that rule is a cheap, dictionary-free proxy for
# "is this actually correctly-ordered Hebrew" -- mirrored text relocates
# word-final letters to the start/middle of the (now-reversed) word,
# which shows up as a spike in violations.
_FINAL_TO_REGULAR = {"ם": "מ", "ן": "נ", "ף": "פ", "ץ": "צ", "ך": "כ"}


def _hebrew_letters_only(text: str) -> str:
    """
    `text` without vowel points, and with each letter drawn together with its
    dagesh as one presentation form (`בּ`, `וֹ`) as the plain letter. Points
    and those forms both split a word for `_HEBREW_WORD_PATTERN`, and the
    piece before the split looks like a word ending in a non-final letter:
    `מִינְיוּם` yielded a "word" `ינ`, which counted as a violation in a
    correctly extracted textbook.
    """
    return "".join(
        ch for ch in unicodedata.normalize("NFKD", text) if unicodedata.category(ch) != "Mn"
    )


# An acronym with gershayim before its last letter (`ראמ"ה`). It is one word,
# and may end in either form of a letter (`סה"כ`, `תנ"ך`).
_HEBREW_ACRONYM_RE = re.compile('(?<![א-ת])([א-ת]+)["״][א-ת](?![א-ת])')


def _hebrew_orthography_violations(text: str) -> int:
    text = _hebrew_letters_only(text)
    # Split at the gershayim, `ראמ` looked like a word ending in a non-final
    # letter, which kept the footers of an exam specification mirrored.
    violations = sum(
        ch in _FINAL_TO_REGULAR
        for acronym in _HEBREW_ACRONYM_RE.finditer(text)
        for ch in acronym.group(1)
    )
    text = _HEBREW_ACRONYM_RE.sub(" ", text)
    for match in _HEBREW_WORD_PATTERN.finditer(text):
        word = match.group(0)
        # `פרופ'` is cut short, not misspelt.
        is_shortened = text[match.end() : match.end() + 1] in ("'", "׳")
        last_idx = len(word) - 1
        for i, ch in enumerate(word):
            if ch in _FINAL_TO_REGULAR and i != last_idx:
                violations += 1
            elif (
                len(word) > 1
                and not is_shortened
                and i == last_idx
                and ch in _FINAL_TO_REGULAR.values()
            ):
                violations += 1
    return violations


# The ~150 highest-frequency Hebrew function/short words (pronouns,
# prepositions, conjunctions, question words, common verbs/adverbs).
# Short lines -- especially ones without any word ending in a final
# letter -- give `_hebrew_orthography_violations` no signal either way
# (0 violations in both orientations), so this is a second, independent
# signal: count how many words exactly match this closed, high-frequency
# list. A correctly-ordered Hebrew sentence of any real length almost
# always contains several of these; a mirrored one almost never does,
# since mirroring turns them into other (non-matching) letter sequences.
_HEBREW_COMMON_WORDS = frozenset(
    """
    את של על אל עם כי גם רק לא כן מה מי איך למה מתי איפה כמה
    הוא היא הם הן אני אתה אנחנו אתם אתן זה זאת זו אלה אלו
    יש אין היה הייתה היו יהיה תהיה יכול יכולה יכולים יכולות
    צריך צריכה צריכים רוצה רוצים רוצות אחד אחת שני שתי שלושה שלוש
    כל עוד כבר עדיין תמיד פעם פעמים אחר אחרת אחרים אחרות
    קצת הרבה מאוד יותר פחות גדול קטן טוב רע חדש ישן ראשון אחרון
    בין תחת מעל ליד כאן שם הנה אז כעת עכשיו אחרי לפני
    אבל או אם כאשר כש בגלל כדי לכן למרות אף כמו כפי לפי בלי
    נגד לעומת מול סביב בתוך מחוץ מתוך משהו מישהו כלום אף אחד
    שלו שלה שלהם שלנו שלי שלך לו לה להם לנו לי לך אותו אותה אותם אותנו
    הזה הזאת האלה זהו זוהי דבר דברים אנשים אדם ילד ילדים תלמיד תלמידים
    לעשות לומר לראות לדעת לבוא ללכת לתת לקחת אמר אמרה אמרו אומר אומרת
    אפשר מספר מספרים דרך זמן מקום עבודה שאלה שאלות תשובה תשובות
    דוגמה דוגמאות נושא מילה מילים משפט משפטים טקסט
    """.split()
)


# Hebrew attaches single-letter prefixes (ו"and", ב"in", ל"to", כ"like",
# מ"from", ה"the", ש"that" -- and stacks of them, e.g. "and-the-X")
# directly with no space, so an extracted word token is rarely the bare
# dictionary form. Stripping up to two leading prefix-set letters before
# giving up on a match catches e.g. "המספרים" against the dictionary
# entry "מספרים".
_HEBREW_PREFIX_LETTERS = "ובלכמהש"


def _hebrew_common_word_hits(text: str) -> int:
    hits = 0
    for match in _HEBREW_WORD_PATTERN.finditer(text):
        word = match.group(0)
        if word in _HEBREW_COMMON_WORDS:
            hits += 1
            continue
        for strip_len in (1, 2):
            if len(word) <= strip_len:
                break
            prefix, rest = word[:strip_len], word[strip_len:]
            if all(c in _HEBREW_PREFIX_LETTERS for c in prefix) and rest in _HEBREW_COMMON_WORDS:
                hits += 1
                break
    return hits


def _hebrew_line_score(line: str, swapped: bool = False) -> tuple[int, int]:
    """
    How wrong a line looks, judged on its letters alone (see
    `_hebrew_letters_only`). Read with its points, `הפוֹסְפָטים` was `הפ`,
    `ס`, ..., which tied it with its mirror image on one violation each and
    left a textbook line mirrored; and `אֵילו` was not found among the
    common words.

    Except for a reading with lamed and mem swapped (`swapped`), whose common
    words are matched on the line as it is. Unpointed, a swapped pointed word
    can be a common one that the points say it is not: `פִּעֵם` (`פִּעֵל`
    swapped) matched `פעם`, and so did five more, which swapped six letters
    of a grammar sheet. Turning a line round keeps its letters, so the flip
    has no such risk.
    """
    return (
        _hebrew_orthography_violations(line),
        -_hebrew_common_word_hits(line if swapped else _hebrew_letters_only(line)),
    )


def _unbalanced_brackets(lines: Any) -> int:
    """Brackets left unmatched when `lines` are read in order as one text."""
    depth = misses = 0
    for line in lines:
        for bracket in _BRACKET_RE.findall(line):
            if bracket in _OPENING_BRACKETS:
                depth += 1
            elif depth:
                depth -= 1
            else:
                misses += 1
    return misses + depth


# -- Visual order to reading order ------------------------------------------
#
# A line read off the page left to right (which is what pdfplumber returns
# for every line, and what InDesign and browsers also write into the content
# stream for Hebrew) is in VISUAL order. Running the Unicode Bidi Algorithm
# over it once more turns it back into reading order, but only if the
# algorithm is told the line's real direction. With a left-to-right base it
# reverses each Hebrew run in place and keeps the runs where they were, so a
# Hebrew sentence with one embedded Latin word or number came out with its
# two halves exchanged: `כלי הבינה המלאכותית (AI) הביאו איתם` was emitted as
# `הביאו איתם )AI( כלי הבינה המלאכותית`, `ב-AI.` as `AI-ב.`, and sentence
# punctuation was stranded at the start of the line. A Hebrew-dominant line
# is therefore resolved with a right-to-left base; a mostly-Latin line with a
# few Hebrew words keeps the left-to-right base.
#
# Brackets need separate care, because the algorithm also MIRRORS them, and
# whether that is right depends on how the PDF's producer recorded them.
# InDesign and Word record the character that was typed (the bracket drawn
# on the visual left of a Hebrew parenthesis is `)`), so reversing the line
# already yields `(...)` and mirroring would break it. Producers that record
# the glyph's shape need the mirroring. The two readings are told apart by
# the brackets themselves: an opening bracket has to come before its closing
# one. `_visual_to_logical` returns the unmirrored reading and
# `_fix_hebrew_extraction` switches a line (or, by majority, a page) to the
# mirrored one when that is the reading whose brackets pair up.
_BRACKET_CHARS = "()[]{}<>«»"
# Stand-ins the algorithm treats exactly like brackets (class ON) but has no
# mirror image for, so a bracket swapped for one comes back unmirrored.
_BRACKET_PLACEHOLDERS = "⌀⌁⌂⌃⌄⌅⌆⌇⌑⌒"
_BRACKETS_TO_PLACEHOLDERS = str.maketrans(_BRACKET_CHARS, _BRACKET_PLACEHOLDERS)
_PLACEHOLDERS_TO_BRACKETS = str.maketrans(_BRACKET_PLACEHOLDERS, _BRACKET_CHARS)
_BRACKET_RE = re.compile(r"[()\[\]{}<>«»]")
_PLACEHOLDER_RE = re.compile("[" + _BRACKET_PLACEHOLDERS + "]")
_OPENING_BRACKETS = "([{<«"

# Bracket-convention evidence from the pages of the document being converted
# so far, as [typed-character votes, glyph-shape votes]. A page with a single
# unpaired bracket has no evidence of its own and borrows the document's.
# Reset at the start of every PDF conversion.
_document_bracket_votes = [0, 0]


# A Latin run at the visual left end of a right-to-left line (the line's
# logical end) with a comma on its RIGHT, before the Hebrew: in a
# right-to-left line a comma that followed the run would sit on its left, so
# this one can only be inside a left-to-right run that carries on to the next
# line (`Google Scholar,` / `SciSpace`). A left-to-right mark after it keeps
# it with the run.
_LATIN_RUN_THEN_PUNCT_RE = re.compile(r"^([A-Za-z][A-Za-z0-9 .\-]*[A-Za-z0-9][,;:])(?=\s+\S)")
_LRM = "\u200e"


def _is_rtl_line(line: str, rtl_context: bool) -> bool:
    """
    Whether a line containing Hebrew is a right-to-left line. Mostly-Hebrew
    lines are. On a page that is itself mostly Hebrew the bar is lower, a
    quarter of the letters: `Google Scholar-חיפוש ממוקד ב` has more Latin
    letters than Hebrew ones and is still a Hebrew list item, whereas an
    English sentence quoting one Hebrew word is not.
    """
    if _is_hebrew_dominant(line):
        return True
    if not rtl_context:
        return False
    hebrew = sum(len(m.group(0)) for m in _HEBREW_WORD_PATTERN.finditer(line))
    # The unknowns of an equation are not words of another language.
    line = _EXERCISE_RUN_RE.sub(lambda m: "" if _EXERCISE_SIGN_RE.search(m.group(0)) else m.group(0), line)
    alpha = sum(1 for ch in line if ch.isalpha())
    return bool(alpha) and hebrew / alpha >= 0.25


# The slash of a fraction folded by `_fold_stacked_fractions`. It is a plain "/"
# in the result; until then it tells an exercise with fractions from a date.
_FRACTION_SLASH = "\u2044"
# An exercise around such a fraction: numbers, signs and brackets, starting and
# ending with something that belongs to it. A dash at either end is the
# sentence's own, and so is a comma, which separates fractions in a list.
_FRACTION_RUN_RE = re.compile(
    r"[\d(=][\d.\s()+=<>×÷:·\u2044−–-]*\u2044[\d.\s()+=<>×÷:·\u2044−–-]*[\d)=]"
)

# A raised character as it is written on the line. The digits are digits to the
# bidi algorithm too, so a power stays with its number in a Hebrew line.
_RAISED = dict(zip("0123456789+-\u2212\u2013()n", "⁰¹²³⁴⁵⁶⁷⁸⁹⁺⁻⁻⁻⁽⁾ⁿ"))
_RAISED_SIGNS = "".join(dict.fromkeys(_RAISED.values()))

# Any other exercise or equation: numbers, unknowns of a letter or two, blanks,
# signs and brackets, as in `6 - 2(3 + x) - x = 12`. It counts only with a sign
# that a sentence does not use (`_EXERCISE_SIGN_RE`): `3 - 5` and `12:30` may be
# a range and an hour.
_EXERCISE_ITEM = (
    r"(?:\d+(?:[.,:]\d+)*|(?<![A-Za-z])[A-Za-zΑ-ω]{1,3}(?![A-Za-z])|[☐◯■]|_+|⁄|\.{3}|(?:\. ){2}\.|…)"
    r"(?:[" + _RAISED_SIGNS + r"]+|\^\([^()\s]*\)|\^[\w☐])*°?"
)
_EXERCISE_JOIN = r"[\s()+=<>≤≥≠≈×÷:∶·∙⋅→⇒∠∢√−–" + _RAISED_SIGNS + r"-]*"
_EXERCISE_RUN_RE = re.compile(
    r"(?<![A-Za-z\d])(?:[−–-](?=[\dA-Za-z(]))?(?:[∠∢√]|\(\s*[−–-]?\s*)*" + _EXERCISE_ITEM
    + r"(?:" + _EXERCISE_JOIN + _EXERCISE_ITEM + r")*(?:\s*\)[" + _RAISED_SIGNS + r"]*(?:\^[\w☐])?)*(?:\s*=)?(?![A-Za-z\d])"
)
_EXERCISE_SIGN_RE = re.compile(r"[\^+=<>≤≥≠×÷·∙⋅∶−" + _RAISED_SIGNS + "]")
# A line that is an equation from end to end, with both its sides.
_WHOLE_EQUATION_RE = re.compile(r"(?=.*\w.*=.*[\w\u2610])[^\u05d0-\u05ea|]*[^\u05d0-\u05ea|=+×·÷−–-]")
# `8 = AB` left of a unit in Hebrew was typed from right to left: `AB = 8 cm`.
_TYPED_RTL_RE = re.compile(r"[\d.,]+\s*=\s*[A-Za-z]{1,2}")


# Stand-ins for such exercises: letters of dead right-to-left scripts, so that
# the exercises themselves follow each other from right to left, comma included.
_RUN_STAND_INS = [
    chr(code) for code in range(0x10900, 0x10A00) if unicodedata.bidirectional(chr(code)) == "R"
]


def _exercises_apart(run: str) -> list[str]:
    """The exercises of a run, which wide spaces outside brackets keep apart."""
    pieces, start = [], 0
    for space in re.finditer(r"(?<=[\w)\u2610=" + _RAISED_SIGNS + r"])\s{2,}(?=[\w(\u2610])", run):
        if run.count("(", 0, space.start()) == run.count(")", 0, space.start()):
            pieces.append(run[start : space.start()])
            start = space.end()
    pieces.append(run[start:])
    # A blank or a result set a little apart belongs to the exercise before it.
    return pieces if all(_EXERCISE_SIGN_RE.search(p[1:]) and p[-1] != "=" for p in pieces) else [run]


def _shield_fraction_runs(line: str) -> tuple[str, dict[str, str]]:
    """
    Puts one right-to-left character in place of each exercise.
    The bidi algorithm turns the terms of `1/3 + 1/3 = 1` round inside a Hebrew
    line, and makes `7 1/2` into `1/2 7`; an exercise reads left to right.
    """
    kept: dict[str, str] = {}

    def shield(match: "re.Match[str]") -> str:
        run = match.group(0)
        # A bracket whose partner is outside the run belongs to the sentence,
        # as in `1/2 = 18/36 :(18 ...)`: it ends the exercise.
        cuts, open_at = [], []
        for i, sign in enumerate(run):
            if sign == "(":
                open_at.append(i)
            elif sign == ")":
                if open_at:
                    open_at.pop()
                else:
                    cuts.append(i)
        parts, start = [], 0
        for cut in [*sorted(cuts + open_at), len(run)]:
            part = run[start:cut]
            inner = part.strip(" \t.:·–-")
            if _FRACTION_SLASH in inner and len(kept) < len(_RUN_STAND_INS):
                stand_in = _RUN_STAND_INS[len(kept)]
                kept[stand_in] = inner
                part = part.replace(inner, stand_in, 1)
            parts.append(part + run[cut:cut + 1])
            start = cut + 1
        return "".join(parts)

    def shield_plain(match: "re.Match[str]") -> str:
        run = match.group(0)
        inner = run.strip()
        # A bracket of the sentence: open before it, or closed after it.
        while inner.startswith("(") and inner.count("(") > inner.count(")"):
            inner = inner[1:].lstrip()
        while inner.endswith(")") and inner.count(")") > inner.count("("):
            inner = inner[:-1].rstrip()
        depth = 0
        for sign in inner:
            depth += (sign == "(") - (sign == ")")
            if depth < 0:  # stored with its brackets turned round
                return run
        if (
            depth
            or not _EXERCISE_SIGN_RE.search(inner[1:])
            or len(re.findall(_EXERCISE_ITEM, inner)) < 2
            and not re.search(r"=$|[\^" + _RAISED_SIGNS + "]", inner)
            or _TYPED_RTL_RE.fullmatch(inner)
        ):
            return run
        # Exercises beside each other follow from right to left, each by itself.
        for piece in _exercises_apart(inner):
            if len(kept) < len(_RUN_STAND_INS):
                stand_in = _RUN_STAND_INS[len(kept)]
                kept[stand_in] = piece
                run = run.replace(piece, stand_in, 1)
        return run

    line = _EXERCISE_RUN_RE.sub(shield_plain, line)
    return _FRACTION_RUN_RE.sub(shield, line), kept


def _visual_to_logical(
    line: str,
    mirror_brackets: bool = False,
    rtl_context: bool = False,
    force_rtl: bool = False,
) -> str | None:
    """
    Reading-order text for a line extracted in visual order, or None when the
    bidi library is missing. See the comment block above for the base
    direction and for `mirror_brackets`; `rtl_context` says the surrounding
    page is mostly Hebrew (see `_is_rtl_line`), and `force_rtl` is for a line
    with no Hebrew at all that is known to sit in right-to-left text.
    """
    try:
        from bidi.algorithm import get_display
    except ImportError:
        return None

    if not force_rtl and not _is_rtl_line(line, rtl_context):
        return get_display(line, base_dir="L")
    if _FRACTION_SLASH in line or _EXERCISE_SIGN_RE.search(line):
        shielded, kept = _shield_fraction_runs(line)
        if kept:
            turned = _visual_to_logical(shielded, mirror_brackets, rtl_context, True)
            for stand_in, run in kept.items():
                turned = (turned or "").replace(stand_in, run)
            return turned
    line = _LATIN_RUN_THEN_PUNCT_RE.sub(lambda m: m.group(1) + _LRM, line)
    if mirror_brackets or not _BRACKET_RE.search(line) or _PLACEHOLDER_RE.search(line):
        return get_display(line, base_dir="R").replace(_LRM, "")
    return (
        get_display(line.translate(_BRACKETS_TO_PLACEHOLDERS), base_dir="R")
        .translate(_PLACEHOLDERS_TO_BRACKETS)
        .replace(_LRM, "")
    )


# Niqqud and cantillation marks. A mark is extracted after the letter it sits
# on, so reversing a line puts it before that letter, where it attaches to
# whatever came before: `מֵעבר` came out with its tsere stranded in front of
# the word. A word that starts with a mark is the sign of it, and then every
# mark in that word is one letter early. Decided word by word: on one real
# line `וּמטבע` was already right while `ְונשים` beside it was not.
#
# A letter here includes the presentation forms some fonts draw a letter
# with its dagesh as (`בּ` is U+FB31 in a textbook's font). Without them, the
# patah after that `בּ` looked like a mark starting a word, and the whole
# word's marks were moved one letter on (`בּרַזְלֶ` for `בַּרְזֶל`).
_HEBREW_MARKS = "\u0591-\u05bd\u05bf\u05c1\u05c2\u05c4\u05c5\u05c7"
_HEBREW_LETTER_RANGES = "א-ת\ufb1d-\ufb4f"
_MARK_INITIAL_WORD_RE = re.compile(
    r"(?<![" + _HEBREW_LETTER_RANGES + _HEBREW_MARKS + r"])[" + _HEBREW_MARKS + r"]+"
    r"[" + _HEBREW_LETTER_RANGES + r"][" + _HEBREW_LETTER_RANGES + _HEBREW_MARKS + r"]*"
)
_MARKS_BEFORE_LETTER_RE = re.compile(
    r"([" + _HEBREW_MARKS + r"]+)([" + _HEBREW_LETTER_RANGES + r"])"
)
_HEBREW_MARK_RE = re.compile("[" + _HEBREW_MARKS + "]")
_HEBREW_LETTER_RE = re.compile("[" + _HEBREW_LETTER_RANGES + "]")
# Marks drawn at their letter's top left corner, with the one letter they
# are drawn on instead (see `_snap_marks_to_letters`): holam, sin dot.
_LEFT_CORNER_MARKS = {"\u05b9": "ו", "\u05c2": "ש"}


# Two or more marks on one letter. Turning a line round reverses them too,
# and `בִּ` came out with its dagesh before its hiriq: it looks the same, but
# searching the text for the word as typed no longer finds it.
_MARK_STACK_RE = re.compile("[" + _HEBREW_MARKS + "]{2,}")


def _reattach_hebrew_marks(line: str) -> str:
    line = _MARK_INITIAL_WORD_RE.sub(
        lambda m: _MARKS_BEFORE_LETTER_RE.sub(r"\2\1", m.group(0)), line
    )
    return _MARK_STACK_RE.sub(
        lambda m: "".join(sorted(m.group(0), key=unicodedata.combining)), line
    )


# A line with no Hebrew in it, inside right-to-left text, that starts with
# closing punctuation: `.)SciSpace` is the end of a Hebrew sentence whose last
# word is Latin, read off the page left to right.
_LATIN_LINE_IN_RTL_RE = re.compile(r"^(?:[.,:;!?]+[()\[\]]?|[)\]])\s*[A-Za-z]")


def _bracket_order(line: str) -> int:
    """
    +1 when the line's first bracket opens and its last one closes, -1 when
    it is the other way round, 0 when there is nothing to judge by (fewer
    than two brackets, or a mix such as a `1)` list marker).
    """
    brackets = _BRACKET_RE.findall(line)
    if len(brackets) < 2:
        return 0
    first_opens = brackets[0] in _OPENING_BRACKETS
    last_opens = brackets[-1] in _OPENING_BRACKETS
    if first_opens and not last_opens:
        return 1
    if last_opens and not first_opens:
        return -1
    return 0


def _hebrew_line_candidates(
    line: str, rtl_context: bool = False
) -> list[tuple[str, bool, bool]]:
    """
    Builds up to four renderings of a single line -- (text, was_flipped,
    was_swapped) -- to handle two independent PDF-extraction bugs that
    can each be present or absent on any given line:

    1. Mirrored (visual-order) text: some PDF producers (e.g. browsers
       rendering "print to PDF" for RTL pages) write Hebrew/Arabic
       glyphs into the content stream in left-to-right visual order
       rather than logical reading order, so pdfminer/pdfplumber
       extract lines mirrored (e.g. "אפשר" becomes "רשפא") while
       embedded numbers/Latin text stay correct. Re-running the Unicode
       Bidi Algorithm (treating the already-visual line as if it needed
       resolving into visual order again) recovers the correct order.
    2. A font-encoding swap: some PDFs embed a subsetted Hebrew font
       whose character encoding has the glyphs for 'ל' (lamed) and 'ם'
       (final mem) mapped to each other's Unicode code points, so every
       extracted 'ל' is actually 'ם' and vice versa (e.g. "לבחור"
       extracts as "םבחור").

    A document can mix both bugs on the very same line, which is why
    every (flip x swap) combination is a candidate rather than deciding
    each independently: deciding order first, from text whose letters
    are still swap-corrupted, can throw off the order decision itself.
    """
    candidates = [(line, False, False)]
    flipped = _visual_to_logical(line, rtl_context=rtl_context)
    if flipped is not None:
        candidates.append((_reattach_hebrew_marks(flipped), True, False))
    candidates += [
        (text.translate(_LAMED_MEM_SWAP_TABLE), flipped, True)
        for text, flipped, _swapped in list(candidates)
    ]
    return candidates


# -- Punctuation and list markers on lines recovered from visual order -------
#
# Reordering a mirrored line with the Unicode Bidi Algorithm puts each Hebrew
# run in the right order but leaves neutral characters where the visual
# layout had them. A sentence's final period sits at the visual LEFT end of a
# right-to-left line, which is the START of the extracted string, so
# `מהרה, ... מוחלטת.` came out as `.מהרה, ... מוחלטת`. Measured on seven real
# documents, 19-49% of Hebrew lines began with sentence punctuation and almost
# none ended with it; the same reordering strands list numbers (`.4 text` for
# `4. text`), puts a page number after its period (`.98 ...שבעמוד` for
# `...שבעמוד 98.`) and detaches bullets from their text.
#
# Applied only to lines whose chosen reading was flipped, because the
# artifact comes from the flip. Each rule was checked on a random sample of
# the lines it rewrites: the first version of the numbering rule turned a page
# reference into a list number in about a third of its matches, which is what
# `_REFERENCE_WORD_RE` is for.
_LEADING_PUNCT_RE = re.compile(r"^(\s*)([.,:;!?]+)\s*(?=[^\s.,:;!?0-9])")
_LEADING_PUNCT_BEFORE_NUMBER_RE = re.compile(r"^(\s*)([,:;!?]+)\s*(?=\d)")
_DOT_NUMBERED_RE = re.compile(r"^(\s*)\.(\d{1,2})\.\s+(?=\S)")  # ".1. text"
_DOT_NUMBER_RE = re.compile(r"^(\s*)\.(\d{1,2})\s+(?=\S)")  # ".12 text"
_REFERENCE_WORD_RE = re.compile(
    r'^(?:ש?ב?עמ(?:וד)?|ה"ש|ב?פרק|ב?סעיף|ב?נספח|ב?טבלה|ב?איור)$'
)
_DOT_LEADER_RE = re.compile(r"(?<=\S)\s*(?:\.\s*){4,}(?=\s*\S)")
_BULLET_GLYPHS = ("•", "●", "▪")
_TRAILING_BULLET_RE = re.compile(r"\s[•●▪]\s*$")
_SPACE_BEFORE_FINAL_PUNCT_RE = re.compile(r"(?<=\S)\s+(?=[.,:;!?]$)")


def _tidy_reordered_hebrew_line(line: str) -> str:
    """
    Moves sentence punctuation that the reordering stranded at the start of a
    Hebrew line to its end, turns `.N text` into `N. text` (or, when the text
    ends in a page/footnote/chapter word, into `text N.`), turns a bullet
    stranded at either end into a Markdown `- ` item, and replaces
    table-of-contents dot leaders with a single "…". Leaves table rows and
    lines that are not mostly Hebrew alone.
    """
    if line.lstrip().startswith("|") or not _is_hebrew_dominant(line):
        return line

    bullet = False
    if line.startswith("\t") and line.strip():
        # InDesign separates an automatic list number or bullet from its item
        # with a tab, and draws the number itself as a vector outline, which
        # leaves no text. The tab (first on the line once it is in reading
        # order) is all that says "list item", so it becomes a Markdown one;
        # the number cannot be recovered and is not guessed.
        line, bullet = line.strip(), True
    elif _TRAILING_BULLET_RE.search(line):
        line, bullet = _TRAILING_BULLET_RE.sub("", line).strip(), True
    elif line.lstrip().startswith(tuple(glyph + " " for glyph in _BULLET_GLYPHS)):
        line, bullet = line.lstrip()[2:], True
    elif line.startswith(_BULLET_GLYPHS) and _RTL_CHAR_PATTERN.match(line[1:]):
        line, bullet = line[1:], True

    if (m := _LEADING_PUNCT_RE.match(line)) is not None:
        line = line[m.end():].rstrip() + m.group(2)
    elif (m := _DOT_NUMBERED_RE.match(line)) is not None:
        line = m.group(1) + m.group(2) + ". " + line[m.end():].rstrip() + "."
    elif (m := _DOT_NUMBER_RE.match(line)) is not None:
        rest = line[m.end():].rstrip()
        words = rest.split()
        if words and _REFERENCE_WORD_RE.match(words[-1].strip(".,;:")):
            line = m.group(1) + rest + " " + m.group(2) + "."
        else:
            line = m.group(1) + m.group(2) + ". " + rest
    elif (m := _LEADING_PUNCT_BEFORE_NUMBER_RE.match(line)) is not None:
        line = line[m.end():].rstrip() + m.group(2)

    if _DOT_LEADER_RE.search(line):
        line = _DOT_LEADER_RE.sub(" … ", line).strip()
    line = _SPACE_BEFORE_FINAL_PUNCT_RE.sub("", line)
    return "- " + line if bullet else line


def _merge_detached_bullets(lines: list[str]) -> list[str]:
    """
    A bullet that landed on a line of its own (it is a separate text object,
    often in a different row band from its item) is joined to the line right
    after it. Only unambiguous bullet symbols: a lone `-`, `–` or `o` is not
    necessarily a bullet (lone dashes in a math worksheet are not).
    """
    merged: list[str] = []
    i = 0
    while i < len(lines):
        following = lines[i + 1].strip() if i + 1 < len(lines) else ""
        if (
            lines[i].strip() in _BULLET_GLYPHS
            and following
            and not following.startswith("- ")
        ):
            merged.append("- " + following)
            i += 2
        else:
            merged.append(lines[i])
            i += 1
    return merged


# Whether the lines of the page being read are stored backwards: True, False, or
# None when they disagree or say too little (`_set_page_direction`).
_page_direction: list[bool | None] = [None]
_last_flip_votes: list[bool] = []


def _set_page_direction(page: Any) -> None:
    """
    Notes which way round the page's lines are, for the pieces of it that are
    read alone. A table cell of one word has no evidence of its own, and was
    left as drawn: `תועצמאב` for `באמצעות`. Only a page that is nearly of one
    mind counts; some pages hold lines of both kinds.
    """
    _page_direction[0] = None
    votes_before = list(_document_bracket_votes)
    _last_flip_votes.clear()
    try:
        _fix_hebrew_extraction(page.extract_text(x_tolerance=_word_gap_tolerance(page)) or "")
        votes = list(_last_flip_votes)
    finally:
        _document_bracket_votes[:] = votes_before
    if len(votes) >= 4 and not 0.1 < sum(votes) / len(votes) < 0.9:
        _page_direction[0] = sum(votes) > len(votes) / 2


def _fix_hebrew_extraction(
    text: str, tidy: bool = False, merge_bullets: bool = False
) -> str:
    """
    Applies the (flip x swap) orientation choice from
    `_hebrew_line_candidates` line by line, scoring each candidate with
    `_hebrew_line_score` (fewer Hebrew orthography violations --  final
    letter forms only ever legally appear as a word's last character --
    tie-broken by matches against a list of common Hebrew function
    words). The original line wins ties, to avoid unnecessary changes.

    Short lines -- headings, table-of-contents entries -- are often too
    short to give either signal anything to go on (no word ends in a
    final letter, and the words involved aren't in the small closed-class
    function-word list), so a per-line decision alone leaves them
    ambiguous and defaults to "no change", which is wrong whenever the
    underlying extraction actually is mirrored. To resolve those, lines
    that *do* get a decisive per-line verdict (in this same call, i.e.
    the same page or paragraph block, which in practice share one
    extraction encoding) vote on flip/swap, and every undecided line
    falls back to that majority -- e.g. a mirrored document-title line
    with no decisive signal of its own still gets flipped correctly
    because the body-text lines around it did have one.

    The per-line decisive check additionally requires that the flip
    question itself -- comparing only the two *unswapped* readings, i.e.
    original vs. flipped -- isn't a tie on its own. Without this, a line
    can be misjudged decisive purely because a swap-corrupted candidate
    happens to score differently, while the real flip choice (original
    vs. flipped, both unswapped) is genuinely ambiguous: a title made of
    distinctive proper nouns (e.g. a document title like "Portrait of the
    Graduate") can score identically unflipped and flipped (zero
    orthography violations either way, neither reading's words common
    enough for the function-word list), yet applying the swap purely by
    coincidence "fixes" one of the two readings' violation count without
    producing real words. Confirmed on a real document title line that
    regressed exactly this way. The fix is scoped narrowly to the
    unswapped-vs-unswapped comparison specifically, rather than
    comparing the best score achievable within each flip value (which
    was tried and caused a real regression elsewhere: a genuinely
    swap-corrupted line's correct flipped reading tied against an
    unrelated line's swap-of-the-wrong-orientation candidate, which
    happened to score identically well without being real Hebrew,
    wrongly marking a clearly-decisive line as ambiguous).

    `tidy` additionally runs `_tidy_reordered_hebrew_line` on the lines that
    were flipped, and `merge_bullets` joins detached bullets across lines.
    Both default to off, and must stay off wherever the returned text feeds a
    layout decision rather than the final output: the tidy pass changes text
    LENGTH (a dot-leader line shrinks from ~90 characters to a few), which
    the form path uses to classify a row as a paragraph, and an earlier
    version that tidied everywhere silently turned plain-text regions of two
    documents into tables. `merge_bullets` also changes the line count, so it
    is only valid on page text, never on one-cell-per-line input.
    """
    if not _RTL_CHAR_PATTERN.search(text):
        return text

    lines = text.split("\n")
    rtl_context = _is_hebrew_dominant(text)
    decided: list[str | None] = []
    pending_candidates: list[list[tuple[str, bool, bool]] | None] = []
    flip_votes: list[bool] = []
    swap_votes: list[bool] = []
    # Whether each line's chosen reading was the flipped one -- only those
    # lines get `_tidy_reordered_hebrew_line`, since the artifact it repairs
    # comes from the flip.
    was_flipped: list[bool] = []
    was_swapped: list[bool] = []

    for line in lines:
        if not _RTL_CHAR_PATTERN.search(line):
            decided.append(line)
            pending_candidates.append(None)
            was_flipped.append(False)
            was_swapped.append(False)
            continue

        candidates = _hebrew_line_candidates(line, rtl_context)
        original_score = _hebrew_line_score(line)
        is_decisive = any(
            _hebrew_line_score(c, s) != original_score for c, _f, s in candidates
        )
        if is_decisive:
            unswapped_flipped = next(
                (c for c, f, s in candidates if f and not s), None
            )
            if (
                unswapped_flipped is not None
                and _hebrew_line_score(unswapped_flipped) == original_score
            ):
                is_decisive = False
        if is_decisive:
            best_text, flipped, swapped = min(
                candidates, key=lambda c: _hebrew_line_score(c[0], c[2])
            )
            decided.append(best_text)
            was_flipped.append(flipped)
            was_swapped.append(swapped)
            # A verdict resting on a single function-word match, with the
            # orthography count level, is weak: `.אבה בלשל` (mirrored
            # `לשלב הבא.`) "contains" the word `של` once two prefix letters
            # are stripped, and that alone kept it mirrored on a page where
            # every other line was flipped. A weak verdict still votes (on a
            # page of short labels there is nothing else), but gives way to
            # the page's majority when it turns out to disagree with it.
            best_score = _hebrew_line_score(best_text, swapped)
            runner_up = min(
                _hebrew_line_score(c, s)
                for c, f, s in candidates
                if (f, s) != (flipped, swapped)
            )
            if best_score[0] == runner_up[0] and runner_up[1] - best_score[1] <= 1:
                pending_candidates.append(candidates)
            else:
                pending_candidates.append(None)
            flip_votes.append(flipped)
            swap_votes.append(swapped)
        else:
            decided.append(None)
            pending_candidates.append(candidates)
            was_flipped.append(False)
            was_swapped.append(False)

    flip_majority = bool(flip_votes) and sum(flip_votes) > len(flip_votes) / 2
    swap_majority = bool(swap_votes) and sum(swap_votes) > len(swap_votes) / 2

    # A weak verdict (see above) is overruled only by a clear majority; in a
    # block of two or three short cells the "majority" is no better informed
    # than the line itself.
    flips = sum(flip_votes)
    clear_majority = abs(2 * flips - len(flip_votes)) >= 3
    _last_flip_votes[:] = flip_votes
    if not clear_majority and _page_direction[0] is not None:
        flip_majority = _page_direction[0]
        clear_majority = True
    for i, candidates in enumerate(pending_candidates):
        if candidates is None:
            continue
        if decided[i] is not None and not clear_majority:
            continue
        chosen = next(
            (
                (text, flipped)
                for text, flipped, swapped in candidates
                if flipped == flip_majority and swapped == swap_majority
            ),
            None,
        )
        decided[i], was_flipped[i] = chosen if chosen is not None else (lines[i], False)
        was_swapped[i] = chosen is not None and swap_majority

    # Brackets: each flipped line was built unmirrored (see
    # `_visual_to_logical`). Lines whose brackets only pair up in the
    # mirrored reading vote for it; a line with no evidence of its own
    # follows the page, and a page with none follows the document so far.
    mirrored: dict[int, str] = {}
    line_verdicts: dict[int, int] = {}
    for i, flipped in enumerate(was_flipped):
        if not flipped or not _BRACKET_RE.search(decided[i]):  # type: ignore[arg-type]
            continue
        alternative = _visual_to_logical(
            lines[i], mirror_brackets=True, rtl_context=rtl_context
        )
        if alternative is None:
            continue
        alternative = _reattach_hebrew_marks(alternative)
        if alternative == decided[i]:
            continue
        if was_swapped[i]:
            alternative = alternative.translate(_LAMED_MEM_SWAP_TABLE)
        mirrored[i] = alternative
        plain_order = _bracket_order(decided[i])  # type: ignore[arg-type]
        mirrored_order = _bracket_order(alternative)
        if plain_order > 0 and mirrored_order <= 0:
            line_verdicts[i] = 0
        elif mirrored_order > 0 and plain_order <= 0:
            line_verdicts[i] = 1
    # The page as a whole: read in order, brackets must open before they
    # close, across lines too. A parenthesis that wraps (`(כיתות ה'-ו' ...` /
    # `... מותאמת).`) has one bracket on each line and no line to judge by,
    # and one such page turned out to use the other convention from the rest
    # of its document (a back cover made separately).
    page_votes = [
        sum(1 for v in line_verdicts.values() if v == 0),
        sum(1 for v in line_verdicts.values() if v == 1),
    ]
    if mirrored:
        plain_misses = _unbalanced_brackets(decided[i] for i in sorted(mirrored))  # type: ignore[misc]
        mirrored_misses = _unbalanced_brackets(mirrored[i] for i in sorted(mirrored))
        if plain_misses < mirrored_misses:
            page_votes[0] += 1
        elif mirrored_misses < plain_misses:
            page_votes[1] += 1
    _document_bracket_votes[0] += page_votes[0]
    _document_bracket_votes[1] += page_votes[1]
    if page_votes[0] != page_votes[1]:
        page_mirrors = page_votes[1] > page_votes[0]
    else:
        page_mirrors = _document_bracket_votes[1] > _document_bracket_votes[0]
    for i, alternative in mirrored.items():
        if line_verdicts.get(i, int(page_mirrors)) == 1:
            decided[i] = alternative

    # A Latin-only line inside flipped Hebrew text (see
    # `_LATIN_LINE_IN_RTL_RE`), with the page's bracket convention.
    if flip_majority and rtl_context:
        for i, line in enumerate(lines):
            if (
                not _RTL_CHAR_PATTERN.search(line)
                and _LATIN_LINE_IN_RTL_RE.match(line.strip())
            ):
                reordered = _visual_to_logical(
                    line.strip(), mirror_brackets=page_mirrors, force_rtl=True
                )
                if reordered is not None:
                    decided[i] = reordered

    if tidy:
        decided = [
            _tidy_reordered_hebrew_line(line) if flipped else line  # type: ignore[arg-type]
            for line, flipped in zip(decided, was_flipped)
        ]
    if merge_bullets:
        decided = _merge_detached_bullets(decided)  # type: ignore[arg-type]
    return "\n".join(decided)  # type: ignore[arg-type]


def _fix_hebrew_page_text(text: str) -> str:
    """`_fix_hebrew_extraction` for text that goes straight into the output."""
    return _fix_hebrew_extraction(text, tidy=True, merge_bullets=True)


def _merge_partial_numbering_lines(text: str) -> str:
    """
    Post-process extracted text to merge MasterFormat-style partial numbering
    with the following text line.

    MasterFormat documents use partial numbering like:
        .1  The intent of this Request for Proposal...
        .2  Available information relative to...

    Some PDF extractors split these into separate lines:
        .1
        The intent of this Request for Proposal...

    This function merges them back together.
    """
    lines = text.split("\n")
    result_lines: list[str] = []
    i = 0

    while i < len(lines):
        line = lines[i]
        stripped = line.strip()

        # Check if this line is ONLY a partial numbering
        if PARTIAL_NUMBERING_PATTERN.match(stripped):
            # Look for the next non-empty line to merge with
            j = i + 1
            while j < len(lines) and not lines[j].strip():
                j += 1

            if j < len(lines):
                # Merge the partial numbering with the next line
                next_line = lines[j].strip()
                result_lines.append(f"{stripped} {next_line}")
                i = j + 1  # Skip past the merged line
            else:
                # No next line to merge with, keep as is
                result_lines.append(line)
                i += 1
        else:
            result_lines.append(line)
            i += 1

    return "\n".join(result_lines)


# Load dependencies
_dependency_exc_info = None
try:
    import pdfminer
    import pdfminer.high_level
    import pdfplumber
except ImportError:
    _dependency_exc_info = sys.exc_info()


# -- Glyph names over a wrong ToUnicode map (Hebrew fonts) -------------------
#
# A simple (Type1/TrueType) PDF font can carry two independent descriptions of
# what each character code means: the glyph *names* in its /Encoding
# /Differences array (e.g. code 33 is "he", code 34 is "nun"), and a separate
# /ToUnicode CMap. pdfminer consults ToUnicode first and only falls back to
# the glyph names for codes ToUnicode doesn't mention at all.
#
# A real Israeli school-textbook PDF shipped Hebrew font subsets whose
# ToUnicode was generated from the character *codes* instead of the glyphs
# (code 33 -> "!", 34 -> '"', 48 -> "0" ...) and omitted about a third of the
# codes entirely, while the glyph names were correct for every code, niqqud
# included. The result was text made of Hebrew letters (the codes ToUnicode
# skipped, which fell back to the names) mixed with ASCII punctuation and
# digits (the codes it got wrong) -- unreadable, and not something any of the
# mirror/swap heuristics below can repair, because the information was gone
# before they ran. OCR can't help either: neither RapidOCR (docling's engine)
# nor macOS Vision recognizes Hebrew. The correct text is simply sitting in
# the PDF, one lookup away.
#
# The rule is deliberately narrow: only for a code whose glyph name resolves
# to a Hebrew character, and only when ToUnicode maps that code to something
# that is NOT Hebrew, the glyph name wins. A ToUnicode that agrees, that maps
# to a different Hebrew character, or that covers non-Hebrew fonts is left
# alone, and fonts with fewer than three Hebrew-named codes are skipped.
_HEBREW_CODEPOINT_RANGES = ((0x0590, 0x05FF), (0xFB1D, 0xFB4F))

# Glyph names Hebrew fonts commonly use that pdfminer's Adobe Glyph List
# lacks, so those codes would otherwise extract as "(cid:N)".
_EXTRA_HEBREW_GLYPH_NAMES = {
    "maqaf": "־",
    "geresh": "׳",
    "gershayim": "״",
    "sofpasuq": "׃",
    "shindot": "ׁ",
}

# Variant spellings seen in a real document's fonts, after underscores are
# removed: the Adobe list says "samekh", and spells the dagesh-tav "tavdages".
_HEBREW_GLYPH_NAME_ALIASES = {
    "samech": "samekh",
    "tavdagesh": "tavdages",
}


def _resolve_hebrew_glyph_name(name: str) -> str | None:
    """
    Resolves a glyph name pdfminer's own lookup could not. A second tool's
    export of the same typeface spelled its names with underscores
    (`final_mem`, `hataf_patah`) and `samech`, so exactly the samekh and the
    final-form letters stayed wrong while every other letter was fixed --
    `ניסוי` came out as `ני#וי`, `ארגון` as `ארגו9`. Only names actually
    observed are aliased; anything else stays unresolved, which leaves its
    code as it was rather than guessing.
    """
    from pdfminer.encodingdb import name2unicode
    from pdfminer.glyphlist import glyphname2unicode

    if name in _EXTRA_HEBREW_GLYPH_NAMES:
        return _EXTRA_HEBREW_GLYPH_NAMES[name]
    try:
        return name2unicode(name)
    except (KeyError, ValueError):
        pass
    # pdfminer reads "_" as a ligature separator ("final_mem" = "final" +
    # "mem"), which is correct per the Adobe spec and not what these fonts
    # mean, so the underscore is dropped to get the one glyph they name.
    normalized = name.replace("_", "")
    normalized = _HEBREW_GLYPH_NAME_ALIASES.get(normalized, normalized)
    return glyphname2unicode.get(normalized) or _EXTRA_HEBREW_GLYPH_NAMES.get(normalized)


def _is_hebrew_char(ch: str) -> bool:
    return len(ch) == 1 and any(lo <= ord(ch) <= hi for lo, hi in _HEBREW_CODEPOINT_RANGES)


def _prefer_hebrew_glyph_names(font: Any, spec: Any) -> None:
    from pdfminer.pdftypes import list_value, resolve1
    from pdfminer.psparser import PSLiteral

    encoding = resolve1(spec.get("Encoding"))
    if not isinstance(encoding, dict):
        return

    names: dict[int, str] = {}
    code = 0
    for item in list_value(encoding.get("Differences", [])):
        item = resolve1(item)
        if isinstance(item, int):
            code = item
        elif isinstance(item, PSLiteral):
            names[code] = item.name
            code += 1

    hebrew_by_code: dict[int, str] = {}
    for code, name in names.items():
        # Decided from the glyph *name*, never from `font.cid2unicode`: that
        # table starts as StandardEncoding and silently keeps its default
        # (code 35 stays "#") for any name pdfminer can't resolve, so asking
        # it first would return the stale default and never reach the resolver.
        ch = _resolve_hebrew_glyph_name(name)
        if ch and _is_hebrew_char(ch):
            hebrew_by_code[code] = ch
    if len(hebrew_by_code) < 3:
        return

    # Assigned, not `setdefault`, for the same reason: the existing entry
    # for an unresolved name is that stale default.
    for code, ch in hebrew_by_code.items():
        font.cid2unicode[code] = ch

    unicode_map = font.unicode_map
    if unicode_map is None:
        return
    for code, ch in hebrew_by_code.items():
        mapped = unicode_map.cid2unichr.get(code)
        if mapped is not None and not all(_is_hebrew_char(c) for c in mapped):
            unicode_map.cid2unichr[code] = ch


def _install_hebrew_glyph_name_priority() -> None:
    """
    Wraps `PDFSimpleFont.__init__` so every simple font pdfminer loads (for
    pdfplumber and for the whole-document pdfminer fallback alike) gets
    `_prefer_hebrew_glyph_names` applied. Idempotent. A failure inside the
    heuristic is swallowed on purpose: it must never be the reason a font,
    and therefore a whole PDF, fails to load.
    """
    from pdfminer import pdffont

    font_class = pdffont.PDFSimpleFont
    if getattr(font_class, "_hebrew_glyph_name_priority", False):
        return
    original_init = font_class.__init__

    def init_with_hebrew_glyph_names(self, descriptor, widths, spec):  # type: ignore[no-untyped-def]
        original_init(self, descriptor, widths, spec)
        try:
            _prefer_hebrew_glyph_names(self, spec)
        except Exception:
            pass
        try:
            _apply_learned_font_map(self)
        except Exception:
            pass

    font_class.__init__ = init_with_hebrew_glyph_names  # type: ignore[method-assign]
    font_class._hebrew_glyph_name_priority = True  # type: ignore[attr-defined]


# -- Truncated ToUnicode ranges (composite Hebrew fonts) -----------------------
#
# Some exporters write a composite (Type0, Identity-H) font whose glyph ids
# follow the typeface's own order -- the Hebrew alphabet is one run, the digits
# another -- and a ToUnicode CMap that lists each run but drops the codes at the
# edges of it: `<00fd><010f><05d0>` (alef..ayin) and `<0111><0112><05e4>`
# (pe, final tsadi) leave 0x110 (final pe) and 0x113 (tsadi) unmapped, and
# `<0011><0019><0030>` (digits 0-8) leaves 0x1a ('9') unmapped. pdfminer prints
# every such code as "(cid:N)": a real teacher's guide came out with 8,000 of
# them, `מ(cid:275)יאות`, page numbers `5(cid:26)`.
#
# Two narrow, evidence-based repairs, both applied only to a font that already
# maps at least three Hebrew letters:
#  * an unmapped code between two mapped codes whose code->character offsets
#    are identical belongs to the same run (the offset is the proof);
#  * a run of the digits '0'..'8' is continued to '9'.
# Anything else stays unmapped rather than guessed.
_MAX_RUN_GAP = 3


def _fill_truncated_run_gaps(cid2unichr: dict[int, str]) -> int:
    """Adds the missing codes to `cid2unichr` in place; returns how many."""
    single = {c: ord(u) for c, u in cid2unichr.items() if isinstance(u, str) and len(u) == 1}
    if sum(1 for u in single.values() if any(lo <= u <= hi for lo, hi in _HEBREW_CODEPOINT_RANGES)) < 3:
        return 0
    codes = sorted(single)
    added: dict[int, str] = {}
    for lower, upper in zip(codes, codes[1:]):
        gap = upper - lower - 1
        if not 0 < gap <= _MAX_RUN_GAP:
            continue
        offset = single[lower] - lower
        if single[upper] - upper != offset:
            continue
        for code in range(lower + 1, upper):
            if code not in cid2unichr:
                added[code] = chr(code + offset)
    digit_eight = ord("8")
    for code, u in single.items():
        if u == digit_eight and (code - 1) in single and single[code - 1] == digit_eight - 1:
            if (code + 1) not in cid2unichr and (code + 1) not in added:
                added[code + 1] = "9"
    cid2unichr.update(added)
    return len(added)


# -- Tables learned from OCR (see engine/font_learning.py) ----------------------
#
# A font whose ToUnicode lies (the space is a letter, digits are letters, the
# alphabet is shuffled) is given the table the driver learned by comparing the
# text layer with an OCR reading of the same pages. Keyed by
# `font_learning_key`, which must be computed on the table as it ships (after
# the gap fill, before anything here changes it).
LEARNED_FONT_MAPS: dict[str, dict] = {}


def _font_code_table(font: Any) -> dict:
    """The dict pdfminer decodes a font's codes with: the ToUnicode table when
    the font has one, else (a simple font) its encoding's table."""
    unicode_map = getattr(font, "unicode_map", None)
    if unicode_map is not None:
        return unicode_map.cid2unichr
    return getattr(font, "cid2unicode", None) or {}


def font_learning_key(font: Any) -> str:
    key = getattr(font, "_learning_key", None)
    if key is None:
        import hashlib

        items = sorted(_font_code_table(font).items())
        digest = hashlib.sha1(repr(items).encode("utf-8")).hexdigest()[:12]
        key = f"{getattr(font, 'fontname', '')}|{digest}"
        font._learning_key = key
    return key


def _is_hebrew_letter(char: Any) -> bool:
    return isinstance(char, str) and len(char) == 1 and "א" <= char <= "ת"


def _apply_learned_font_map(font: Any) -> None:
    """
    Replaces a font's Hebrew-letter entries with the learned ones. A letter
    code that was not learned stays unmapped, so pdfminer prints it as
    `(cid:N)` and the page is read from OCR instead of guessed. Digits that
    the shipped table turned into letters are restored from the run they sit
    in: codes with the digits' common width between known digit codes share
    one offset to ASCII.
    """
    entry = LEARNED_FONT_MAPS.get(font_learning_key(font))
    if not entry:
        return
    table = _font_code_table(font)
    for code in [c for c, u in table.items() if _is_hebrew_letter(u)]:
        del table[code]
    table.update(entry["letters"])
    for code in entry["spaces"]:
        table[code] = " "
    digits = {
        c: u for c, u in table.items()
        if isinstance(u, str) and len(u) == 1 and u.isascii() and u.isdigit()
    }
    widths = getattr(font, "widths", {}) or {}
    offsets = {ord(u) - c for c, u in digits.items()}
    if len(digits) >= 3 and len(offsets) == 1:
        offset = offsets.pop()
        digit_widths = [round(widths[c]) for c in digits if c in widths]
        if digit_widths:
            digit_width = max(set(digit_widths), key=digit_widths.count)
            for code in range(min(digits) - 6, max(digits) + 1):
                if code not in table and code in widths and abs(widths[code] - digit_width) <= 3:
                    table[code] = chr(code + offset)


# -- The font's own table over a wrong ToUnicode map (composite fonts) -------
#
# An embedded TrueType font keeps its own table of which character each glyph
# draws, apart from the PDF's /ToUnicode CMap. A real Word export (a national
# exam specification) shipped a ToUnicode that gave several digits the wrong
# value -- the page showed 35%, 20% and 2016, the text said 33%, 61% and 6112
# -- while the font's own table was right.


def _codes_the_font_corrects(
    to_unicode: dict[int, str], font_table: dict[int, str]
) -> dict[int, str]:
    """
    Both arguments map a glyph code to its text: `to_unicode` is what the PDF
    declares, `font_table` what the embedded font says about the same glyph.
    Returns only the entries of `to_unicode` that should be replaced.
    """
    # The font does not win in general: it holds the unmirrored bracket of a
    # right-to-left line, and may give a private-use character for a letter.
    corrections = {}
    for code, declared in to_unicode.items():
        actual = font_table.get(code, "")
        if len(actual) != 1 or actual == declared:
            continue
        wrong_digit = "0" <= actual <= "9" and len(declared) == 1 and "0" <= declared <= "9"
        lost_point = declared == " " and "\u05b0" <= actual <= "\u05c7"
        if wrong_digit or lost_point:
            corrections[code] = actual
    return corrections


def _install_font_table_reading() -> None:
    """
    Corrects how pdfminer reads the usual kind of font table (cmap format 4).
    An offset into its list of glyphs counts from the offset's own place in the
    array; pdfminer counts from the start of the array, so in the third run of
    characters every glyph is read two places too early. The digits of a real
    worksheet were in such a run: 0 was taken for 2, and 550 came out as 772.
    """
    import struct

    from pdfminer.pdffont import TrueTypeFont

    def parse_cmap_format_4(self, fp, char2gid):  # type: ignore[no-untyped-def]
        fp.read(4)
        (doubled_count, _, _, _) = struct.unpack(">HHHH", fp.read(8))
        count = doubled_count // 2
        ends = struct.unpack(f">{count}H", fp.read(2 * count))
        fp.read(2)
        starts = struct.unpack(f">{count}H", fp.read(2 * count))
        deltas = struct.unpack(f">{count}h", fp.read(2 * count))
        array = fp.tell()
        offsets = struct.unpack(f">{count}H", fp.read(2 * count))
        for i, (start, end, delta, offset) in enumerate(zip(starts, ends, deltas, offsets)):
            if not offset:
                for char in range(start, end + 1):
                    char2gid[char] = (char + delta) & 0xFFFF
                continue
            fp.seek(array + 2 * i + offset)
            for char in range(start, end + 1):
                (glyph,) = struct.unpack(">H", fp.read(2))
                if glyph:  # 0: the font has no such character
                    char2gid[char] = (glyph + delta) & 0xFFFF

    TrueTypeFont.parse_cmap_format_4 = parse_cmap_format_4  # type: ignore[method-assign]


def _apply_font_table_corrections(font: Any, spec: Any) -> None:
    from io import BytesIO

    from pdfminer.pdffont import TrueTypeFont
    from pdfminer.pdftypes import resolve1

    # Only when a glyph code is the font's own glyph number can the two tables
    # be compared entry by entry.
    gid_map = resolve1(spec.get("CIDToGIDMap"))
    if gid_map is not None and getattr(gid_map, "name", None) != "Identity":
        return
    fontfile = getattr(font, "fontfile", None)
    if fontfile is None or "ToUnicode" not in spec:
        return
    ttf = TrueTypeFont(font.basefont, BytesIO(fontfile.get_data()))
    table = font.unicode_map.cid2unichr
    table.update(
        _codes_the_font_corrects(table, ttf.create_unicode_map().cid2unichr)
    )


def _install_composite_font_gap_fill() -> None:
    """Wraps `PDFCIDFont.__init__` the same way as the simple-font patch."""
    from pdfminer import pdffont

    font_class = pdffont.PDFCIDFont
    if getattr(font_class, "_composite_gap_fill", False):
        return
    original_init = font_class.__init__

    def init_with_gap_fill(self, *args, **kwargs):  # type: ignore[no-untyped-def]
        original_init(self, *args, **kwargs)
        try:
            unicode_map = getattr(self, "unicode_map", None)
            if unicode_map is not None:
                try:
                    spec = kwargs["spec"] if "spec" in kwargs else args[1]
                    _apply_font_table_corrections(self, spec)
                except Exception:
                    pass  # most subsets carry no usable table of their own
                _fill_truncated_run_gaps(unicode_map.cid2unichr)
                _apply_learned_font_map(self)
        except Exception:
            pass

    font_class.__init__ = init_with_gap_fill  # type: ignore[method-assign]
    font_class._composite_gap_fill = True  # type: ignore[attr-defined]


if _dependency_exc_info is None:
    _install_font_table_reading()
    _install_hebrew_glyph_name_priority()
    _install_composite_font_gap_fill()


ACCEPTED_MIME_TYPE_PREFIXES = [
    "application/pdf",
    "application/x-pdf",
]

ACCEPTED_FILE_EXTENSIONS = [".pdf"]


def _to_markdown_table(table: list[list[str]], include_separator: bool = True) -> str:
    """Convert a 2D list (rows/columns) into a nicely aligned Markdown table.

    Args:
        table: 2D list of cell values
        include_separator: If True, include header separator row (standard markdown).
                          If False, output simple pipe-separated rows.
    """
    if not table:
        return ""

    # Normalize None → ""
    table = [[cell if cell is not None else "" for cell in row] for row in table]

    # Filter out empty rows
    table = [row for row in table if any(cell.strip() for cell in row)]

    if not table:
        return ""

    # Column widths
    col_widths = [max(len(str(cell)) for cell in col) for col in zip(*table)]

    def fmt_row(row: list[str]) -> str:
        return (
            "|"
            + "|".join(str(cell).ljust(width) for cell, width in zip(row, col_widths))
            + "|"
        )

    if include_separator:
        header, *rows = table
        md = [fmt_row(header)]
        md.append("|" + "|".join("-" * w for w in col_widths) + "|")
        for row in rows:
            md.append(fmt_row(row))
    else:
        md = [fmt_row(row) for row in table]

    return "\n".join(md)


def _has_hebrew_letters(chars: list[dict]) -> bool:
    return any("\u05d0" <= c["text"][:1] <= "\u05ea" for c in chars)


def _chars_without_trailing_blanks(chars: list[dict], touch_pt: float = 1.5) -> list[dict]:
    """
    The characters minus the blanks that end a run of text. A line of a column
    often ends in a space character that reaches across the gutter; counted as
    coverage it hid the gutter of a three-column journal page. A blank inside a
    line touches ink on both sides and stays: those are what hold a justified
    line together, and without them gaps that happen to line up between words
    read as a gutter in single-column text. Rows are found by baseline.
    """
    rows: dict[int, list[dict]] = {}
    for c in chars:
        rows.setdefault(round(c["bottom"]), []).append(c)
    kept: list[dict] = []
    for row in rows.values():
        row.sort(key=lambda c: c["x0"])
        inked = [i for i, c in enumerate(row) if c["text"].strip()]
        for i, c in enumerate(row):
            if c["text"].strip():
                kept.append(c)
                continue
            before = next((row[j] for j in range(i - 1, -1, -1) if row[j]["text"].strip()), None)
            after = next((row[j] for j in range(i + 1, len(row)) if row[j]["text"].strip()), None)
            if (
                before is not None
                and after is not None
                and before["x1"] >= c["x0"] - touch_pt
                and after["x0"] <= c["x1"] + touch_pt
            ):
                kept.append(c)
    return kept


def _is_digit_grid(chars: list[dict]) -> bool:
    """
    Whether this is a sum written in columns, one digit to a column
    (`+ 7 3 3` over `1, 2 4 6`). The space between its digits runs down all of
    its rows like the space between two text columns, and it was read one
    column of digits after another.
    """
    ink = sorted(
        (c for c in chars if c["text"].strip()), key=lambda c: (round(c["top"] / 3), c["x0"])
    )
    tokens: list[str] = []
    last = None
    for c in ink:
        if (
            last is not None
            and abs(c["top"] - last["top"]) < 3
            and c["x0"] - last["x1"] < 0.25 * c.get("size", 12)
        ):
            tokens[-1] += c["text"]
        else:
            tokens.append(c["text"])
        last = c
    digits = sum(1 for token in tokens if re.fullmatch(r"\d[,.]?", token))
    return digits >= 6 and digits >= 0.7 * len(tokens) and all(len(t) <= 2 for t in tokens)


def _detect_column_gutter(page: Any, min_gutter_pt: float = 8.0) -> tuple[float, float] | None:
    """
    Looks for a single page-spanning vertical gap in character coverage
    -- projecting every character's x-range onto the x-axis regardless
    of its y-position -- that sits roughly in the middle half of the
    page width and is comfortably wider than ordinary word-spacing.

    This is the signature of a two-column magazine/guidebook layout.
    pdfplumber's default text extraction reads primarily top-to-bottom,
    so on a two-column page it interleaves lines from both columns by
    y-position: every individual word extracts correctly, but the
    result reads as complete nonsense (column A's line 1, column B's
    line 1, column A's line 2, ...). Detecting the gutter and reading
    each column separately (see `_extract_plain_page_text`) fixes this.

    Returns (left_column_end_x, right_column_start_x) -- the exact
    bounds of the gap, safe to crop at without clipping any character
    -- if a confident gutter is found, else None. Callers must fall
    back to normal single-pass extraction on None: most pages are a
    single column, and this must not touch them (verified against
    several single-column documents with zero false positives).
    """
    if not page.chars:
        return None

    if _is_digit_grid(page.chars):
        return None

    # Measured within the region itself. `page` is often a crop, and a crop
    # reports absolute page coordinates, so comparing a gap's absolute
    # midpoint with a fraction of the crop's own width rejected every gutter
    # in a crop that does not start at the page's left edge: of three cards
    # side by side, only the first split was ever found, and the other two
    # were interleaved line by line.
    region_x0 = page.bbox[0]
    width = page.bbox[2] - region_x0
    # Hebrew layouts keep the whole-blank rule: they were tuned against it
    # (and are pinned by the regression suite), and the journal pages this
    # exists for are left-to-right.
    gutter_chars = page.chars if _has_hebrew_letters(page.chars) else _chars_without_trailing_blanks(page.chars)
    intervals = sorted((c["x0"], c["x1"]) for c in gutter_chars)
    merged: list[tuple[float, float]] = []
    for x0, x1 in intervals:
        if merged and x0 <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], x1))
        else:
            merged.append((x0, x1))

    best: tuple[float, float, float] | None = None  # (gap_width, prev_x1, next_x0)
    for (_prev_x0, prev_x1), (next_x0, _next_x1) in zip(merged, merged[1:]):
        gap = next_x0 - prev_x1
        mid = (prev_x1 + next_x0) / 2 - region_x0
        if gap >= min_gutter_pt and width * 0.25 <= mid <= width * 0.75:
            # A bullet is not a column: it belongs to the text beside it.
            if any(
                side and all(c["text"] in _BULLET_GLYPHS for c in side)
                for side in (
                    [c for c in page.chars if c["text"].strip() and c["x1"] <= prev_x1],
                    [c for c in page.chars if c["text"].strip() and c["x0"] >= next_x0],
                )
            ):
                continue
            if best is None or gap > best[0]:
                best = (gap, prev_x1, next_x0)

    return (best[1], best[2]) if best else None


_PROSE_WORD_RE = re.compile(r"[^\W\d_]{2,}")


def _column_side_stats(chars: list[dict]) -> tuple[int, float, float, float]:
    """
    (line count, share of lines that are prose, top, bottom) for one side of
    a gutter. A prose line has at least three words of two or more letters:
    digits, lone letters and symbols do not count, so rows of sums, answer
    marks or blanks are never prose however many of them a line holds.
    """
    lines: dict[int, list[dict]] = {}
    for c in chars:
        lines.setdefault(round(c["top"] / 2), []).append(c)
    if not lines:
        return 0, 0.0, 0.0, 0.0
    prose = sum(
        1
        for line in lines.values()
        if len(
            _PROSE_WORD_RE.findall(
                "".join(c["text"] for c in sorted(line, key=lambda c: c["x0"]))
            )
        )
        >= 3
    )
    return (
        len(lines),
        prose / len(lines),
        min(c["top"] for c in chars),
        max(c["bottom"] for c in chars),
    )


def _is_flowing_text_columns(
    region: Any,
    gutter: tuple[float, float],
    min_lines: int = 3,
    min_prose_share: float = 0.5,
    min_height_fraction: float = 0.6,
) -> bool:
    """
    True when both sides of `gutter` hold running text: several lines each,
    at least half of them prose (see `_column_side_stats`), each side
    covering most of the region's height.

    A gutter alone does not say what it separates. Between two columns of
    prose the sides are independent and each must be read top to bottom;
    between the columns of a form or table (label and value, name and
    number) each line belongs with the line beside it. Words per line is
    what tells them apart: prose fills its column, cells hold a word or two.
    The height condition excludes a block that merely sits beside part of
    the text, such as one card under a full-width heading.

    A gutter with a ruling drawn down it is a table's column border, never a
    gap between columns of prose, whatever its cells contain: a curriculum's
    rubric tables have whole paragraphs in every cell. Only thin strokes
    count, and they count a little outside the gap as well, since cell text
    can run up to its border. The edge of a wide filled shape (the card each
    text frame sits on) also falls inside the gutter and says nothing of the
    kind.
    """
    left_end, right_start = gutter
    # Rotated text (a download stamp running up the margin) is a column of
    # one-letter "lines"; counted as prose lines it outvoted the real text.
    chars = [c for c in region.chars if c.get("upright", True)]
    non_blank = [c for c in chars if c["text"].strip()]
    if not non_blank:
        return False
    height = max(c["bottom"] for c in non_blank) - min(c["top"] for c in non_blank)
    ruled = sum(
        obj["bottom"] - obj["top"]
        for obj in list(region.lines) + list(region.rects)
        if obj["x1"] - obj["x0"] <= 2.0
        and obj["x0"] >= left_end - 10.0
        and obj["x1"] <= right_start + 10.0
    )
    if ruled >= 0.5 * height:
        return False
    for side in (
        [c for c in chars if c["x1"] <= left_end + 0.01],
        [c for c in chars if c["x0"] >= right_start - 0.01],
    ):
        line_count, prose_share, top, bottom = _column_side_stats(side)
        if (
            line_count < min_lines
            or prose_share < min_prose_share
            or bottom - top < min_height_fraction * height
        ):
            return False
    return True


def _page_reads_as_columns(page: Any, bands: list[tuple[float, float]]) -> bool:
    """
    True when the whole page is two columns of running text that must each
    be read to the end before the other -- as opposed to a page whose row
    bands are each to be read across.

    Row bands are found first by default, because a full-width headline
    hides the gutter of the columns below it. That default breaks a page of
    two independent text frames whose paragraphs happen to start at the same
    heights: every shared paragraph gap becomes a band boundary, and the
    page comes out as heading, heading, paragraph, paragraph. So when a
    gutter runs the full height of the page between two sides of running
    text, and each side has at least twice as many lines as the page has
    bands (the bands are paragraphs, not the rows of a grid), the columns
    are split first.
    """
    gutter = _detect_column_gutter(page)
    if gutter is None or not _is_flowing_text_columns(page, gutter):
        return False
    left_end, right_start = gutter
    upright = [c for c in page.chars if c.get("upright", True)]
    left_lines = _column_side_stats([c for c in upright if c["x1"] <= left_end + 0.01])[0]
    right_lines = _column_side_stats([c for c in upright if c["x0"] >= right_start - 0.01])[0]
    return min(left_lines, right_lines) >= 2 * len(bands)


def _join_column_bands(
    page: Any, bands: list[tuple[float, float]], max_gap_pt: float = 24.0
) -> list[tuple[float, float]]:
    """
    Joins consecutive row bands that are really one set of columns: each has
    a gutter in the same place, they are less than `max_gap_pt` apart, and
    the joined region is columns of running text (the same test as
    `_page_reads_as_columns`, within the region).

    This is a column heading sitting a little above its text. The gap under
    a large heading is enough to start a new band, so two cards side by side
    came out as heading, heading, text, text. The distance limit keeps a
    separate block further down the page -- a two-column list under the
    cards, whose gutter happens to line up with theirs -- as a band of its
    own.
    """
    if len(bands) < 2:
        return bands
    x0, _top, x1, _bottom = page.bbox
    info = []
    for top, bottom in bands:
        band = page.crop((x0, top, x1, bottom))
        inked = [c for c in band.chars if c["text"].strip()]
        info.append(
            (
                _detect_column_gutter(band),
                min((c["top"] for c in inked), default=top),
                max((c["bottom"] for c in inked), default=bottom),
            )
        )

    groups: list[list[int]] = [[0]]
    for i in range(1, len(bands)):
        gutter, text_top, _text_bottom = info[i]
        prev_gutter, _prev_top, prev_bottom = info[i - 1]
        if (
            gutter is not None
            and prev_gutter is not None
            and min(gutter[1], prev_gutter[1]) - max(gutter[0], prev_gutter[0]) >= 8.0
            and text_top - prev_bottom < max_gap_pt
        ):
            groups[-1].append(i)
        else:
            groups.append([i])

    joined: list[tuple[float, float]] = []
    for group in groups:
        span = (bands[group[0]][0], bands[group[-1]][1])
        if len(group) > 1:
            region = page.crop((x0, span[0], x1, span[1]))
            if _page_reads_as_columns(region, [bands[i] for i in group]):
                joined.append(span)
                continue
        joined += [bands[i] for i in group]
    return joined


def _has_flowing_text_columns(page: Any) -> bool:
    """
    True when the page, or one of its row bands, is columns of running text.
    Used to keep such a page away from the word-position table heuristic,
    which sees two columns of prose plus a short list as a sparse table and
    emits the two columns' lines side by side in one row.
    """
    bands = _detect_row_bands(page)
    if _page_reads_as_columns(page, bands):
        return True
    if len(bands) < 2:
        return False
    x0, _top, x1, _bottom = page.bbox
    for top, bottom in bands:
        band = page.crop((x0, top, x1, bottom))
        gutter = _detect_column_gutter(band)
        if gutter is not None and _is_flowing_text_columns(band, gutter):
            return True
    return False


# An item that already carries a bullet of its own needs no second one.
_LIST_MARKER_CHARS = "·•●▪◦○■□-–—*"


def _mark_list_tabs(page: Any) -> None:
    """
    Turns the tab that follows an automatic list number or bullet into a
    bullet character, in place, so the item is still recognisable as one.

    InDesign draws automatic numbers and bullets as vector outlines, which
    leave no text behind; the only trace in the text layer is the tab
    between the marker and its item. In a right-to-left list that tab is at
    the item's right-hand end, with the text close on its left and nothing
    close on its right, and only such tabs are converted: a tab between two
    pieces of text is spacing, not a list marker. The numbers themselves are
    not recoverable and are not invented -- every item becomes a plain
    bullet.
    """
    tabs = [c for c in page.chars if c["text"] == "\t"]
    if not tabs:
        return
    letters = [c for c in page.chars if c["text"].strip()]
    for tab in tabs:
        same_line = [
            c for c in letters if c["top"] < tab["bottom"] and c["bottom"] > tab["top"]
        ]
        if not any(_RTL_CHAR_PATTERN.search(c["text"]) for c in same_line):
            continue
        # The marker is text after all, drawn under the tab: it needs no
        # second one.
        if any(
            c["text"] in _LIST_MARKER_CHARS
            and c["x0"] < tab["x1"]
            and c["x1"] > tab["x0"]
            for c in same_line
        ):
            continue
        right_gap = min(
            (c["x0"] - tab["x1"] for c in same_line if c["x0"] >= tab["x1"] - 0.5),
            default=float("inf"),
        )
        left_gap = min(
            (tab["x0"] - c["x1"] for c in same_line if c["x1"] <= tab["x0"] + 0.5),
            default=float("inf"),
        )
        nearest_left = max(
            (c for c in same_line if c["x1"] <= tab["x0"] + 0.5),
            key=lambda c: c["x1"],
            default=None,
        )
        if (
            right_gap > 15.0
            and left_gap < 15.0
            and nearest_left is not None
            and nearest_left["text"] not in _LIST_MARKER_CHARS
        ):
            tab["text"] = "•"


def _split_letter_mark_chars(page: Any) -> None:
    """
    Splits a glyph that is a letter and its points into the letter and one
    zero-width character per point, in place, so the points are handled as
    every other point is (`_snap_marks_to_letters`).

    Some fonts draw a letter with a point as one glyph that the PDF maps to
    two characters: `שׂ`, a shin with its sin dot, in a title's font. Turning
    the line round for right-to-left reading reversed the pair, which put the
    dot in front of its shin, on the sheva before it: `מְׂשַחקים` for
    `מְשַׂחקים`. As a separate mark in front of its letter, the dot comes out
    behind it, as every other point does.
    """
    chars = page.chars
    for char in list(chars):
        text = char["text"]
        if len(text) < 2 or not _HEBREW_LETTER_RE.fullmatch(text[0]):
            continue
        if not all(_HEBREW_MARK_RE.fullmatch(ch) for ch in text[1:]):
            continue
        middle = (char["x0"] + char["x1"]) / 2
        char["text"] = text[0]
        for mark_text in text[1:]:
            chars.append({**char, "text": mark_text, "x0": middle, "x1": middle})


# Points that sit above their letter: holam, shin dot, sin dot.
_ABOVE_LETTER_MARKS = "\u05b9\u05c1\u05c2"


def _lower_raised_mark(mark: dict, letters_by_row: dict[int, list[dict]]) -> None:
    """
    Moves a point drawn well above its letter down to that letter's line, in
    place. Some fonts raise the shin dot and the holam by most of a line, so
    the point's box overlaps the line above more than its own, and it came
    out as a line of bare points between the two. Only a point with no letter
    level with it is moved, to a letter under it, 0.5 to 0.9 of the type size
    lower (measured: 0.72).
    """
    if mark["text"] not in _ABOVE_LETTER_MARKS:
        return
    x, size = mark["x0"], mark["size"]
    row = round(mark["top"] / 4)
    reach = int(size / 4) + 1
    near = [
        letter
        for r in range(row - 1, row + reach + 1)
        for letter in letters_by_row.get(r, ())
        if letter["x0"] - 0.5 <= x <= letter["x1"] + 0.5
    ]
    if any(abs(letter["top"] - mark["top"]) < 0.3 * size for letter in near):
        return
    under = [c for c in near if 0.5 * size < c["top"] - mark["top"] < 0.9 * size]
    if under:
        for key in ("top", "bottom", "doctop"):
            mark[key] = under[0][key]


def _snap_marks_to_letters(page: Any) -> None:
    """
    Gives each zero-width vowel point its letter's box, in place, so that
    position-based extraction keeps the word in one piece.

    Chrome (Skia) writes every niqqud mark as a separate glyph with no width,
    placed where it is drawn, inside its letter. Ordered by position it still
    follows its letter, but the gap from the mark to the next letter is most
    of a letter wide, and a gap that size reads as a space: `נִפְעַל` came
    out as `נִ פְ עַל`. Spanning its letter and starting just before it, the
    mark leaves no gap and sorts right in front of the letter, which is where
    a right-to-left line read off the page needs it: turned round, the line
    has the mark after its letter. Behind the letter, the mark came out of
    the turn one letter early, and `_reattach_hebrew_marks` only catches that
    in a word that then starts with a mark (`רֹוֵקד` for `רוֹקֵד` does not).
    Snapping the mark to the letter's far end was also tried and failed on
    bold text, whose letter boxes overlap: the mark landed behind the next
    letter (`הִסְַּתֵּדר`).

    Most marks are drawn inside their letter. Two are drawn at its top left
    corner and can reach into the next letter: holam (except on a vav, where
    it sits on the vav) and the sin dot (except on a shin). One of those in
    the right half of another letter belongs to the letter on its right
    (`יִשְׁמרֹ` for `יִשְׁמֹר`). A dagesh is drawn in the left half of its
    letter, except in a letter too narrow to hold it, a vav (the shuruk) or
    a yod, where it is drawn just left of the letter: in the right quarter of
    the letter beside it, it belongs to the letter on its right (`להתנסותּ`
    for `להתנסוּת`, `הַנְּטִיָהּ` for `הַנְּטִיָּה`; measured on three documents,
    a letter's own dagesh sat at most halfway across it, these at 90%). Over
    a space or bracket, it is caught by the last rule, that a mark on no
    letter at all belongs to the nearest letter on its right, if that is less
    than a letter away (`הו-ּ` for `הוּ-`). Any other mark is left where it is.
    """
    marks = [
        c
        for c in page.chars
        if c["x1"] - c["x0"] < 0.1 and _HEBREW_MARK_RE.fullmatch(c["text"])
    ]
    if not marks:
        return
    letters_by_row: dict[int, list[dict]] = {}
    for c in page.chars:
        if _HEBREW_LETTER_RE.fullmatch(c["text"]) and c["x1"] - c["x0"] >= 0.1:
            letters_by_row.setdefault(round(c["top"] / 4), []).append(c)
    for mark in marks:
        _lower_raised_mark(mark, letters_by_row)
        row = round(mark["top"] / 4)
        same_line = [
            letter
            for near in (row - 1, row, row + 1)
            for letter in letters_by_row.get(near, ())
            if letter["top"] < mark["bottom"] and letter["bottom"] > mark["top"]
        ]
        x = mark["x0"]
        hosts = [letter for letter in same_line if letter["x0"] < x < letter["x1"]]
        on_right = sorted(
            (letter for letter in same_line if letter["x0"] >= x), key=lambda c: c["x0"]
        )
        base = None
        # A mark at a letter's left edge, to the width of a rounding error, is
        # that letter's: Word writes each point at its letter's origin. The
        # letter on the left ends in the same place, a hair further, and
        # counted as the host (`שהמשחַקים` for `שהמשַחקים`).
        at_origin = [letter for letter in same_line if abs(letter["x0"] - x) < 0.05]
        if len(at_origin) == 1:
            base = at_origin[0]
        elif len(hosts) == 1:
            host = hosts[0]
            beside = (
                on_right[0] if on_right and on_right[0]["x0"] - host["x1"] < 1.0 else None
            )
            own_letter = _LEFT_CORNER_MARKS.get(mark["text"])
            across = (x - host["x0"]) / (host["x1"] - host["x0"])
            if beside is not None and (
                (own_letter is not None and host["text"] != own_letter and across > 0.5)
                or (mark["text"] == "\u05bc" and across > 0.75)
            ):
                base = beside
            else:
                base = host
        elif not hosts and on_right and on_right[0]["x0"] - x < 0.6 * mark["size"]:
            base = on_right[0]
        if base is not None:
            mark["x0"] = base["x0"] - 0.01
            mark["x1"] = base["x1"]


def _turned_page_degrees(page: Any) -> int | None:
    """
    Returns the clockwise rotation (90 or 270) that stands a page upright when
    almost all of its text runs sideways, or None for any other page.

    A table too wide for the sheet is often laid out turned on its side on a
    portrait page: the PDF itself says nothing (no /Rotate), only the text
    matrices do. The margin-label lift bails out on such a page ("a turned
    table is left as it is"), and nothing downstream reads sideways text, so
    the page lost its words or went to OCR.

    A page counts as turned when at least 90% of at least 40 characters are
    sideways and they all read the same way: upwards needs the page turned
    90 degrees clockwise, downwards 270.
    """
    chars = page.chars
    if len(chars) < 40:
        return None
    up = sum(1 for c in chars if abs(c["matrix"][0]) < 0.01 and c["matrix"][1] > 0.01)
    down = sum(1 for c in chars if abs(c["matrix"][0]) < 0.01 and c["matrix"][1] < -0.01)
    if up >= 0.9 * len(chars):
        return 90
    if down >= 0.9 * len(chars):
        return 270
    return None


def _stand_page_upright(pdf: Any, page: Any) -> Any:
    """
    Returns the page re-read as if the file had asked for it to be displayed
    turned (see `_turned_page_degrees`), or the page itself when it is not a
    turned one or cannot be turned. Everything after this point -- lines,
    columns, tables, right-to-left repair -- then sees ordinary upright text.
    """
    try:
        degrees = _turned_page_degrees(page)
        if degrees is None:
            return page
        page_obj = page.page_obj
        page_obj.attrs["Rotate"] = (page.rotation + degrees) % 360
        page_obj.rotate = page_obj.attrs["Rotate"]
        turned = type(page)(
            pdf,
            page_obj,
            page_number=page.page_number,
            initial_doctop=page.initial_doctop,
        )
        return turned
    except Exception:
        return page


def _lift_footnotes(page: Any) -> list[str]:
    """
    Takes the footnotes off the foot of the page and returns them as
    `[^n]: text` lines, to be written after the page's text. Read with the
    body, a footnote's lines were threaded between the last lines of a
    paragraph and its raised number was taken for a number in the text.

    Footnotes are the lowest run of lines in the bottom 40% of the page, each
    set in type at most 0.9 times the page's usual size. A line is the
    characters whose vertical centres lie within about half a letter of each
    other, so a raised number (which sits higher than its line) stays with it.
    The number is the run of small digits (or a star) at one end of a line;
    a line without one goes on the note above. A block of small lines with no
    number in it is a running footer and is left where it is.
    """
    chars = [c for c in page.chars if c.get("upright", True) and c["text"].strip()]
    if len(chars) < 40:
        return []
    sizes = sorted(c["size"] for c in chars)
    body = sizes[len(sizes) // 2]

    placed = sorted(
        (((c["top"] + c["bottom"]) / 2, c) for c in chars), key=lambda item: item[0]
    )
    lines: list[list[tuple[float, dict]]] = []
    for item in placed:
        if lines and item[0] - lines[-1][-1][0] <= 0.6 * item[1]["size"] + 2:
            lines[-1].append(item)
        else:
            lines.append([item])

    foot: list[list[dict]] = []
    for line in reversed(lines):
        members = [c for _cy, c in line]
        size = sorted(c["size"] for c in members)[len(members) // 2]
        top = min(c["top"] for c in members)
        if size <= 0.9 * body and top > 0.6 * page.height and len(members) >= 3:
            foot.append(members)
        else:
            break
    if not foot:
        return []
    foot.reverse()

    taken = {id(c) for members in foot for c in members}
    entries: list[tuple[str | None, str]] = []
    for members in foot:
        line_size = sorted(c["size"] for c in members)[len(members) // 2]
        # The line's own spaces: blank characters level with it, between its ends.
        line_top = min(c["top"] for c in members)
        line_bottom = max(c["bottom"] for c in members)
        left = min(c["x0"] for c in members)
        right = max(c["x1"] for c in members)
        spaces = [
            c
            for c in page.chars
            if not c["text"].strip()
            and line_top - 1 <= (c["top"] + c["bottom"]) / 2 <= line_bottom + 1
            and left <= c["x0"] <= right
        ]
        members = sorted(members + spaces, key=lambda c: c["x0"])
        while members and not members[-1]["text"].strip():
            members.pop()
        while members and not members[0]["text"].strip():
            members.pop(0)
        if not members:
            continue

        def is_mark(c: dict) -> bool:
            return c["size"] < 0.8 * line_size and (c["text"].isdigit() or c["text"] == "*")

        label = ""
        if is_mark(members[-1]):
            while members and is_mark(members[-1]):
                label = members.pop()["text"] + label
        elif is_mark(members[0]):
            while members and is_mark(members[0]):
                label += members.pop(0)["text"]
        text = ""
        last = None
        for c in members:
            if last is not None and not text.endswith(" "):
                gap = c["x0"] - last["x1"]
                if gap > 0.35 * c["size"]:
                    text += " "
            text += c["text"]
            last = c
        text = _strip_pua(text.strip())
        if text:
            entries.append((label or None, text))
    # A running footer is small text at the foot too: only a block with a
    # raised number or star in it is footnotes.
    if not any(label for label, _text in entries):
        return []

    fixed = _fix_hebrew_extraction("\n".join(t for _l, t in entries), tidy=True).split("\n")
    notes: list[list[str | None]] = []
    for (label, _raw), text in zip(entries, fixed):
        text = re.sub(r" {2,}", " ", text).strip()
        if label is not None or not notes:
            notes.append([label, text])
        else:
            notes[-1][1] = f"{notes[-1][1]} {text}"
    # The spaces between their words go with them.
    lo = min(c["top"] for members in foot for c in members) - 1
    hi = max(c["bottom"] for members in foot for c in members) + 1
    page.objects["char"] = [
        c
        for c in page.chars
        if id(c) not in taken
        and not (not c["text"].strip() and lo <= (c["top"] + c["bottom"]) / 2 <= hi)
    ]
    return [f"[^{label}]: {text}" if label else text for label, text in notes]


def _is_level(c: dict) -> bool:
    """Whether a character stands on a level line, and is not part of a watermark
    or of a note pinned at an angle."""
    matrix = c.get("matrix")
    if not matrix:
        return c.get("upright", True)
    return matrix[0] > 0 and max(abs(matrix[1]), abs(matrix[2])) < 0.02 * matrix[0]


# The slanted texts of this document so far: a watermark is written once.
_slanted_texts: set[str] = set()


def _lift_slanted_text(page: Any) -> list[str]:
    """
    Takes a watermark set across the page off it. Its letters, a few on each
    line's height, came out inside the words they cross (a `l` in the middle of
    `equations`), as lines of one letter and as tables around them.
    """
    slanted: dict[int, list[dict]] = {}
    for c in page.chars:
        matrix = c.get("matrix")
        if matrix and c.get("upright", True) and abs(matrix[0]) > 0.01:
            angle = math.degrees(math.atan2(matrix[1], matrix[0]))
            if 25 < abs(angle) < 85:
                slanted.setdefault(round(angle / 2), []).append(c)
    blocks, lifted = [], set()
    for steps, group in slanted.items():
        # A few letters are the labels of a drawing, and those say where they are.
        if sum(c["text"].isalpha() for c in group) < 8:
            continue
        theta = math.radians(steps * 2)
        size = sorted(c["size"] for c in group)[len(group) // 2]
        placed = []
        for c in group:
            x, y = (c["x0"] + c["x1"]) / 2, (c["top"] + c["bottom"]) / 2
            placed.append(
                (x * math.cos(theta) - y * math.sin(theta), x * math.sin(theta) + y * math.cos(theta), c)
            )
        placed.sort(key=lambda item: item[1])
        lines: list[list[tuple[float, float, dict]]] = []
        for item in placed:
            if lines and item[1] - lines[-1][-1][1] <= 0.6 * size:
                lines[-1].append(item)
            else:
                lines.append([item])
        block = _note_markdown(lines, size)
        if block:
            blocks.append(block)
        lifted.update(id(c) for c in group)
    if lifted:
        page.objects["char"] = [c for c in page.chars if id(c) not in lifted]
    return blocks


def _once(blocks: list[str]) -> list[str]:
    """The slanted texts that no earlier page had."""
    new = []
    for block in blocks:
        key = "".join(sorted(ch for ch in block if ch.isalnum()))
        if key not in _slanted_texts:
            _slanted_texts.add(key)
            new.append(block)
    return new


def _lift_tilted_notes(page: Any) -> list[str]:
    """
    Takes text set at a slight angle off the page and returns it as quoted
    blocks, one per note. A sticky note or a pinned card is drawn a few
    degrees off the horizontal, and its text was lost: the characters are not
    in line by height, so every reading of the page either scattered them or
    left them out.

    The characters of one angle are turned back by that angle, grouped into
    lines and then into notes (a clear gap between lines starts another),
    each read like any other lines of text. A first line set larger than the
    rest, or bold, is the note's title.
    """
    chars = page.chars
    tilted = []
    for c in chars:
        a, b = c["matrix"][0], c["matrix"][1]
        if abs(a) < 0.3 or abs(b) < 0.005:
            continue
        angle = math.degrees(math.atan2(b, a))
        if 0.3 <= abs(angle) <= 25:
            tilted.append((c, angle))
    if len(tilted) < 20:
        return []

    by_angle: dict[float, list[dict]] = {}
    for c, angle in tilted:
        by_angle.setdefault(round(angle * 2) / 2, []).append(c)

    blocks: list[str] = []
    lifted: set[int] = set()
    for angle, group in sorted(by_angle.items()):
        if len(group) < 20:
            continue
        theta = math.radians(angle)
        cos_t, sin_t = math.cos(theta), math.sin(theta)
        placed = []
        for c in group:
            cx, cy = (c["x0"] + c["x1"]) / 2, (c["top"] + c["bottom"]) / 2
            placed.append((cx * cos_t - cy * sin_t, cx * sin_t + cy * cos_t, c))
        size = sorted(c["size"] for c in group)[len(group) // 2]
        placed.sort(key=lambda item: item[1])
        lines: list[list[tuple[float, float, dict]]] = []
        for item in placed:
            if lines and item[1] - lines[-1][-1][1] <= 0.6 * size:
                lines[-1].append(item)
            else:
                lines.append([item])
        # Notes: a line gap of over three letter heights starts another note.
        notes: list[list[list[tuple[float, float, dict]]]] = []
        for line in lines:
            y = sum(item[1] for item in line) / len(line)
            if notes and y - notes[-1][-1][0][1] <= 3 * size:
                notes[-1].append(line)
            else:
                notes.append([line])
        for note in notes:
            note_text = _note_markdown(note, size)
            if note_text:
                blocks.append(note_text)
        lifted.update(id(c) for c in group)
    if not lifted:
        return []
    page.objects["char"] = [c for c in chars if id(c) not in lifted]
    return blocks


def _note_markdown(note: list[list[tuple[float, float, dict]]], body_size: float) -> str:
    """One tilted note, its lines in reading order, as a Markdown quote."""
    paragraphs: list[list[str]] = [[]]
    title: str | None = None
    previous_y: float | None = None
    gaps = []
    ys = []
    for line in note:
        ys.append(sum(item[1] for item in line) / len(line))
    gaps = [b - a for a, b in zip(ys, ys[1:])]
    usual = sorted(gaps)[len(gaps) // 2] if gaps else 0.0
    for index, line in enumerate(note):
        line.sort(key=lambda item: item[0])
        text = ""
        last = None
        for x, _y, c in line:
            if last is not None and c["text"] != " " and not text.endswith(" "):
                gap = (x - last[0]) - ((c["x1"] - c["x0"]) + (last[1]["x1"] - last[1]["x0"])) / 2
                if gap > 0.35 * c["size"]:
                    text += " "
            text += c["text"]
            last = (x, c)
        text = _strip_pua(text.strip())
        if not text:
            continue
        sizes = [c["size"] for _x, _y, c in line]
        bold = all("bold" in c["fontname"].lower() for _x, _y, c in line)
        if index == 0 and (max(sizes) > body_size * 1.1 or bold) and len(note) > 1:
            title = text
            previous_y = ys[index]
            continue
        # A larger gap than the usual line gap starts a paragraph.
        if previous_y is not None and usual and ys[index] - previous_y > 1.5 * usual and paragraphs[-1]:
            paragraphs.append([])
        paragraphs[-1].append(text)
        previous_y = ys[index]
    # One reading for the whole note: a short title has no vote of its own on
    # which way round its letters are, the lines under it do (the same as
    # `_fix_hebrew_extraction` does for the lines of a page).
    flat = ([title] if title else []) + [line for lines in paragraphs for line in lines]
    fixed = _fix_hebrew_extraction("\n".join(flat), tidy=True).split("\n") if flat else []
    if title:
        title = fixed.pop(0).strip()
    body = []
    for lines in paragraphs:
        if lines:
            body.append(re.sub(r" {2,}", " ", " ".join(fixed[: len(lines)])).strip())
            del fixed[: len(lines)]
    parts = ([f"**{title}**"] if title else []) + [b for b in body if b]
    if not parts:
        return ""
    return "\n>\n".join("> " + part for part in parts)


def _is_white(color: Any) -> bool:
    """Pure white in gray, RGB or CMYK."""
    values = color if isinstance(color, (list, tuple)) else [color]
    if not values or not all(isinstance(v, (int, float)) for v in values):
        return False
    return all(v == 0 for v in values) if len(values) == 4 else all(v >= 0.999 for v in values)


# Signs that symbol fonts draw at private-use codes, by font and code. Only the
# ones that carry meaning in a text; the rest stay noise for `_strip_pua`.
_SYMBOL_FONT_SIGNS = {
    ("webdings", "\uf059"): "♥",
    ("wingdings", "\uf0fb"): "✗",
    ("wingdings", "\uf0fc"): "✓",
    ("wingdings2", "\uf04f"): "✗",
    ("wingdings2", "\uf050"): "✓",
    ("wingdings", "\uf09e"): "·",
    ("wingdings2", "\uf038"): "⊙",
}
# Symbol, the font Word's equation editor takes its signs from: without them
# `2×4` came out as `24`. The font's own code of each sign; a file gives it as it
# is or moved to the private-use area. Its bullet (B7) is left to the bullet rules.
_SYMBOL_CODES = {
    **dict(zip(range(0x61, 0x7B), "αβχδεφγηιϕκλμνοπθρστυϖωξψζ")),
    **{0x41 + "ABCDEFGHIJKLMNOPQRSTUVWXYZ".index(a): b for a, b in zip("DFGLPQSUWXY", "ΔΦΓΛΠΘΣΥΩΞΨ")},
    0x28: "(", 0x29: ")", 0x2B: "+", 0x2C: ",", 0x2D: "−", 0x2E: ".", 0x2F: "/", 0x3A: ":",
    0x3C: "<", 0x3D: "=", 0x3E: ">", 0x40: "≅", 0x5B: "[", 0x5D: "]", 0x5E: "⊥", 0x7B: "{",
    0x7C: "|", 0x7D: "}", 0x7E: "∼", 0xA3: "≤", 0xA5: "∞", 0xAB: "↔", 0xAC: "←", 0xAD: "↑",
    0xAE: "→", 0xAF: "↓", 0xB0: "°", 0xB1: "±", 0xB3: "≥", 0xB4: "×", 0xB8: "÷", 0xB9: "≠",
    0xBA: "≡", 0xBB: "≈", 0xBC: "…", 0xC7: "∩", 0xC8: "∪", 0xCC: "⊂", 0xCE: "∈", 0xCF: "∉",
    0xD0: "∠", 0xD6: "√", 0xD7: "·", 0xDB: "⇔", 0xDE: "⇒",
}
# The pieces a tall bracket is put together from, one below the other.
_SYMBOL_BRACKET_PIECES = {
    code: sign
    for codes, sign in (
        (range(0xE6, 0xE9), "("), (range(0xE9, 0xEC), "["), (range(0xEC, 0xEF), "{"),
        (range(0xF6, 0xF9), ")"), (range(0xF9, 0xFC), "]"), (range(0xFC, 0xFF), "}"),
    )
    for code in codes
}
# MathMagic, the equation editor of schoolbooks set in InDesign. Its fonts keep
# their signs at the codes of ordinary letters: `5·3` came out as `5$3`, and
# nothing in the text shows that a sign is wrong. Read off the pages.
_MATHMAGIC_SIGNS = {
    "binary": {"$": "·", "#": "×", "'": "÷", "5": "⊕", "9": "⊙", ")": "∗", "!": "±"},
    "relation": {"#": "≤", "$": "≥", "A": "⋈"},
    "extra": {"B": "∢", "1": "<", "2": ">"},
    "arrow": {'"': "→"},
    "etc": {"Y": "■", "T": "▲", "I": "♠", "_": "★", "[": "♦", "F": "♣", "c": "°", "]": "∢"},
    "greek": {a: b for a, b in zip("abcdrDl", "αβγδπΔλ") if a not in "l"},
    "variablea": {"^": "(", "h": ")", "c": "(", "m": ")", "a": "(", "k": ")"},
    "variableb": {"6": "[", "@": "]", "8": "[", "B": "]"},
}


def _symbol_font_sign(font: str, text: str) -> str | None:
    """The sign that a symbol font draws for this character, if it is known."""
    sign = _SYMBOL_FONT_SIGNS.get((font, text))
    if sign:
        return sign
    if len(text) != 1:
        return None
    if font in ("symbol", "symbolps"):
        code = ord(text) - 0xF000 if "\uf000" <= text <= "\uf0ff" else ord(text)
        # A letter as it is may be a letter: the file says so.
        return _SYMBOL_CODES.get(code) if code != ord(text) else None
    if font.startswith("mm"):
        return _MATHMAGIC_SIGNS.get(re.sub("^mma?", "", font), {}).get(text)
    return None


def _join_bracket_pieces(page: Any) -> bool:
    """One bracket in place of the pieces a tall one is drawn from."""
    pieces: dict[tuple[str, int], list[dict]] = {}
    for c in page.chars:
        if len(c["text"]) == 1 and "\uf0e6" <= c["text"] <= "\uf0fe" and "symbol" in c["fontname"].lower():
            sign = _SYMBOL_BRACKET_PIECES.get(ord(c["text"]) - 0xF000)
            if sign:
                pieces.setdefault((sign, round(c["x0"])), []).append(c)
    gone: set[int] = set()
    for (sign, _x), group in pieces.items():
        group.sort(key=lambda c: c["top"])
        tall: list[list[dict]] = []
        for c in group:
            if tall and c["top"] - tall[-1][-1]["bottom"] < 0.5 * c["size"] and c["text"] != tall[-1][0]["text"]:
                tall[-1].append(c)
            else:
                tall.append([c])
        for parts in tall:
            first, middle = parts[0], (parts[0]["top"] + parts[-1]["bottom"]) / 2
            _move_to(first, middle - first["size"] / 2, middle + first["size"] / 2)
            first["text"] = sign
            gone.update(id(c) for c in parts[1:])
    if gone:
        page.objects["char"] = [c for c in page.chars if id(c) not in gone]
    return bool(pieces)


def _move_to(c: dict, top: float, bottom: float) -> None:
    """Puts a character on another level."""
    if "doctop" in c:
        c["doctop"] += top - c["top"]
    c["top"], c["bottom"] = top, bottom


def _name_symbol_font_signs(page: Any) -> bool:
    """Gives a heart, tick, cross or sign of arithmetic drawn with a symbol font
    its real character. Returns whether there was one."""
    for c in page.chars:
        # An equation pasted into Word may be turned by a millionth of a degree.
        # That is no longer "upright", and its digits were read one by one.
        if not c.get("upright", True) and _is_level(c):
            c["upright"] = True
    named = _join_bracket_pieces(page)
    for c in page.chars:
        if "\U0001d400" <= c["text"] <= "\U0001d7ff" or c["text"] == "\u210e":
            # Word's italic and bold letters and digits of an equation.
            c["text"] = unicodedata.normalize("NFKC", c["text"])
            continue
        if not c["text"].strip() or c["text"].isalnum() and "MM" not in c["fontname"]:
            continue
        font = re.sub(r"[^a-z0-9]", "", c["fontname"].split("+")[-1].lower())
        font = font.removesuffix("regular").removesuffix("mt")
        sign = _symbol_font_sign(font, c["text"])
        if sign:
            c["text"] = sign
            named = True
            # Drawn larger than the words around it, it was read as a line
            # of its own: it takes the height of the nearest letter. A tall
            # bracket reaches up from its own height.
            tall = font.startswith("mm") and "variable" in font
            middle = c["top"] if tall else (c["top"] + c["bottom"]) / 2
            level = [
                d
                for d in page.chars
                if d["text"].isalnum() if d is not c
                if d["top"] < middle < d["bottom"]
                and max(d["x0"] - c["x1"], c["x0"] - d["x1"]) < 1.5 * c["size"]
            ]
            if level:
                beside = min(level, key=lambda d: max(d["x0"] - c["x1"], c["x0"] - d["x1"]))
                for edge in ("top", "bottom", "doctop", "size"):
                    if edge in beside:
                        c[edge] = beside[edge]
    return named


def _write_powers(page: Any) -> bool:
    """
    Writes a raised number on the line of what it stands on: `5²`, `(a + 1)²`,
    `2ⁿ`. The number is a small character above the line, and came out as an
    ordinary digit: `5² · 3` was read as `52 · 3`, which looks like an exercise
    and is another one.

    It is raised when it is set smaller and higher than the digit, unknown or
    closing bracket it touches. The number of a footnote stands on a word, and
    the upper number of a fraction has a rule, a slash or another small number
    below it: neither is a power. Returns whether there was one.
    """
    ink = sorted((c for c in page.chars if c["text"].strip() and _is_level(c)), key=lambda c: c["x1"])
    if len({round(c["size"]) for c in ink}) < 2:
        return False
    ends = [c["x1"] for c in ink]
    rules = [
        s for kind in ("rect", "line", "curve") for s in page.objects.get(kind, [])
        if s["bottom"] - s["top"] < 2 and 3 < s["x1"] - s["x0"] < 200
    ]

    def beside(x: float, reach: float) -> list[dict]:
        return ink[bisect.bisect_left(ends, x - reach) : bisect.bisect_right(ends, x + 0.45 * reach)]

    def word_before(c: dict) -> str:
        text, at = "", c
        while len(text) < 4:
            before = [
                o for o in beside(at["x0"], 0.25 * c["size"])
                if o is not at and o["x0"] < at["x0"] and abs(o["bottom"] - c["bottom"]) < 0.1 * c["size"]
            ]
            if not before or not before[0]["text"].isalpha():
                break
            at = max(before, key=lambda o: o["x1"])
            text = at["text"] + text
        return text

    def closes_a_sum(c: dict) -> bool:
        line = sorted(
            (o for o in ink if o["x0"] < c["x0"] and abs(o["bottom"] - c["bottom"]) < 0.35 * c["size"]),
            key=lambda o: -o["x0"],
        )
        depth, inside = 1, ""
        other = "(" if c["text"] == ")" else ")"  # some files store them mirrored
        for o in line[:40]:
            depth += (o["text"] == c["text"]) - (o["text"] == other)
            if not depth:
                if not inside:  # `(3/5)²` as a stacked fraction: above and below the line
                    inside = "".join(
                        i["text"] for i in ink
                        if o["x1"] - 1 < i["x0"] and i["x1"] < c["x0"] + 1
                        and abs(i["top"] + i["bottom"] - c["top"] - c["bottom"]) < 2.4 * c["size"]
                    )
                return bool(re.search(r"[\dA-Za-z\u2610]", inside)) and not re.search("[\u05d0-\u05ea]|[A-Za-z]{3}", inside)
            inside += o["text"]
        return False

    powers: dict[int, tuple[dict, bool]] = {}  # id -> what it stands on, raised twice
    order = sorted(ink, key=lambda c: c["x0"])
    for c in order:
        if c["text"] not in _RAISED and not re.fullmatch("[a-zA-Z]", c["text"]):
            continue
        for base in reversed(beside(c["x0"], 0.35 * c["size"])):
            if base is c or base["x0"] >= c["x0"]:
                continue
            if id(base) in powers and abs(base["bottom"] - c["bottom"]) < 0.15 * c["size"]:
                powers[id(c)] = powers[id(base)]
                break
            lift = base["bottom"] - c["bottom"]
            if not (c["size"] < 0.85 * base["size"] and 0.2 * base["size"] < lift < (1.4 if base["text"] in "()" else 0.95) * base["size"]):
                continue
            if id(base) in powers:
                powers[id(c)] = (powers[id(base)][0], True)
                break
            text = base["text"]
            if not (
                text.isdigit() or text in "()" and closes_a_sum(base)
                or re.fullmatch("[A-Za-z\u03b1-\u03c9]", text)
                and (len(word_before(base)) < 2 and not re.fullmatch("[a-z]", c["text"]) or c["text"] == "n")
            ) or c["text"] not in _RAISED and not text.isalnum():
                continue
            if c["text"].isalpha() and any(  # `1st`, `2nd`
                o["text"].isalpha() and abs(o["bottom"] - c["bottom"]) < 1
                and -1 <= max(o["x0"] - c["x1"], c["x0"] - o["x1"]) < 0.3 * c["size"]
                for o in ink if o is not c
            ):
                continue
            middle = (c["x0"] + c["x1"]) / 2
            if any(
                rule["x0"] - 1 < middle < rule["x1"] + 1 and -1.5 < rule["top"] - c["bottom"] < 0.35 * base["size"]
                for rule in rules
            ) or any(
                o["size"] < 0.85 * base["size"]
                and o["x0"] < c["x1"] and o["x1"] > c["x0"] and c["bottom"] - 0.3 * c["size"] < o["top"] < base["bottom"]
                or o["text"] in "/\u2044" and 0 <= o["x0"] - c["x0"] < 1.6 * c["size"]
                and abs(o["bottom"] - base["bottom"]) < 0.5 * base["size"]
                for o in ink if o is not c
            ):
                break
            powers[id(c)] = (base, False)
            break
    if not powers:
        return False
    runs: dict[int, list[dict]] = {}
    for c in order:
        if id(c) in powers:
            runs.setdefault(id(powers[id(c)][0]), []).append(c)
    for run in runs.values():
        if not any(c["text"].isalnum() or c["text"] == "\u2610" for c in run):
            continue  # the dash after the page number in `- 127 -`
        base, twice = powers[id(run[0])][0], any(powers[id(c)][1] for c in run)
        plain = twice or any(c["text"] not in _RAISED for c in run)
        deep = False
        for i, c in enumerate(run):
            text = c["text"]
            if plain:
                up = powers[id(c)][1]
                text = ("^(" if len(run) > 1 else "^") * (not i) + "^" * (up and not deep) + text + ")" * (len(run) > 1 and c is run[-1])
                deep = up
            else:
                text = _RAISED[text]
            c["text"] = text
            for key in ("top", "bottom", "doctop", "size", "fontname", "matrix", "y0", "y1"):
                if key in base:
                    c[key] = base[key]
    return True


def _drop_letters_drawn_twice(page: Any) -> bool:
    """
    Removes the second copy of a letter printed on top of itself. Printing a
    word twice, a fraction of a point apart, is a way of making it bold; read
    as text it came out as `אאחחתת`, or as the same line twice. Returns whether
    there was one.
    """
    seen: dict[tuple[str, int], list[dict]] = {}
    repeated: set[int] = set()
    for c in page.chars:
        if not c["text"].strip() or c["x1"] - c["x0"] < 2:
            continue
        row = round(c["top"])
        reach = min(1.2, 0.3 * (c["x1"] - c["x0"]))
        if any(
            abs(other["x0"] - c["x0"]) < reach and abs(other["top"] - c["top"]) < 0.6
            for near in (row - 1, row, row + 1)
            for other in seen.get((c["text"], near), ())
        ):
            repeated.add(id(c))
        else:
            seen.setdefault((c["text"], row), []).append(c)
    repeated |= _shadow_letters(page.chars)
    if repeated:
        page.objects["char"] = [c for c in page.chars if id(c) not in repeated]
    return bool(repeated)


def _shadow_letters(chars: list[dict]) -> set[int]:
    """
    The ids of the letters that are the shadow of a heading: the same words in
    another colour, all moved by the same small step (WordArt and the text
    effects of Word). Read as text, `חלק 1:` came out as `חחללקק 11::`. The other
    colour and the common step tell a shadow from a letter that is really
    written twice.
    """
    groups: dict[tuple, list[dict]] = {}
    for c in chars:
        groups.setdefault((c["text"], c["fontname"], round(c["size"], 1)), []).append(c)
    # (size, step) -> pairs of a letter and its copy. Not the font: Word sets the
    # colon of a bold heading in the regular one.
    pairs: dict[tuple, list[tuple[dict, dict]]] = {}
    for (_text, _font, size), same in groups.items():
        same.sort(key=lambda c: c["x0"])
        reach = 0.1 * size
        for i, first in enumerate(same):
            for second in same[i + 1 :]:
                right = second["x0"] - first["x0"]
                if right > reach:
                    break
                down = second["top"] - first["top"]
                if abs(down) > reach or right + abs(down) < 0.2:
                    continue
                if first.get("non_stroking_color") == second.get("non_stroking_color"):
                    continue
                pairs.setdefault((size, round(right * 2), round(down * 2)), []).append(
                    (first, second)
                )
    shadows: set[int] = set()
    for found in pairs.values():
        # One or two letters can lie close to their like by chance.
        if sum(1 for first, _second in found if first["text"].strip()) >= 3:
            shadows.update(id(second) for _first, second in found)
    return shadows


def _centre_in(obj: dict, left: float, top: float, right: float, bottom: float) -> bool:
    return (
        left <= (obj["x0"] + obj["x1"]) / 2 <= right
        and top <= (obj["top"] + obj["bottom"]) / 2 <= bottom
    )


def _part_of_page(page: Any, left: float, top: float, right: float, bottom: float) -> Any:
    """A crop that takes each character once, by its centre: a plain crop
    gives a letter on the border to both sides."""
    page_left, page_top, page_right, page_bottom = page.bbox
    area = (max(left, page_left), max(top, page_top), min(right, page_right), min(bottom, page_bottom))
    return page.crop(area).filter(
        lambda obj: obj.get("object_type") != "char" or _centre_in(obj, *area)
    )


def _find_passages(page: Any) -> list[dict]:
    """
    Shaded boxes that hold a part of the page's own text, top to bottom.

    A textbook sets a reading passage on a tinted ground, with the numbers of
    its lines, and often a label for each paragraph, beside it. That is not a
    note beside the text (`_lift_shaded_boxes`): the questions under it follow
    it. What tells them apart is what stands level with the box: nothing but
    line numbers and a narrow column of labels, or running text.
    """
    page_left, _top, page_right, _bottom = page.bbox
    width = page_right - page_left
    shapes = [
        shape
        for shape in list(page.rects) + list(page.curves)
        if shape.get("fill")
        and not _is_white(shape.get("non_stroking_color"))
        and 0.4 * width <= shape["x1"] - shape["x0"] <= 0.95 * width
        and 40 <= shape["bottom"] - shape["top"] <= 0.92 * page.height
    ]
    shapes.sort(key=lambda s: -(s["x1"] - s["x0"]) * (s["bottom"] - s["top"]))
    boxes: list[dict] = []
    for shape in shapes:
        if not any(_overlap_share(shape, other) > 0.6 for other in boxes):
            boxes.append(shape)

    visible = [c for c in page.chars if c["text"].strip()]
    passages = []
    tables = None
    for box in boxes:
        area = (box["x0"] - 2, box["top"] - 2, box["x1"] + 2, box["bottom"] + 2)
        inside = [c for c in visible if _centre_in(c, *area)]
        letters = sum(c["text"].isalpha() for c in inside)
        if letters < 60 or not all(c.get("upright", True) for c in inside):
            continue
        level = [
            c for c in visible
            if _centre_in(c, page_left, area[1], page_right, area[3]) and not _centre_in(c, *area)
        ]
        # A letter on the edge: the shape lies behind the page's own lines.
        if sum(c["x1"] > box["x0"] + 1 and c["x0"] < box["x1"] - 1 for c in level) > 3:
            continue
        if tables is None:
            try:
                tables = [t for t in page.find_tables() if len(t.cells) > 1]
            except Exception:
                tables = []
        if any(
            t.bbox[0] < area[2] and t.bbox[2] > area[0] and t.bbox[1] < area[3] and t.bbox[3] > area[1]
            for t in tables
        ):
            continue
        numbers, labels = _line_numbers_beside(page, box, level)
        # A lone number is a line's only where a book prints one: at the first
        # line or at every fifth. Any other is the page's own number.
        if len(numbers) == 1 and numbers[0]["value"] != 1 and numbers[0]["value"] % 5:
            continue
        if labels and not any(c["text"].isalpha() for c in labels):
            continue
        if sum(c["text"].isalpha() for c in labels) > 0.35 * letters or (
            labels and max(c["x1"] for c in labels) - min(c["x0"] for c in labels) > 0.3 * width
        ):
            continue
        # The first page's lettering on its own ground is a title.
        if not numbers and getattr(page, "page_number", None) == 1:
            continue
        part = _part_of_page(page, *area)
        if _detect_column_gutter(part) is not None:
            continue
        beside = [n["char"] for n in numbers] + labels
        passages.append(
            {
                "area": area,
                "top": min([area[1]] + [c["top"] for c in beside]),
                "bottom": max([area[3]] + [c["bottom"] for c in beside]),
                "labels": labels,
                "numbers": numbers,
            }
        )
    passages.sort(key=lambda p: p["top"])
    # Boxes side by side are cards, not passages one after another.
    if any(a["bottom"] > b["top"] for a, b in zip(passages, passages[1:])):
        return []
    return passages


def _line_numbers_beside(page: Any, box: dict, level: list[dict]) -> tuple[list[dict], list[dict]]:
    """Splits the characters level with a box into its line numbers (a column
    of lone numbers that only grow) and the rest."""
    if not level:
        return [], []
    found: list[dict] = []
    for on_right in (True, False):
        side = [c for c in level if (c["x0"] >= box["x1"] - 2) == on_right]
        # Rows first: a number and the label beside it differ in size, so their
        # baselines are a little apart and would mix if sorted by height alone.
        rows: list[list[dict]] = []
        for c in sorted(side, key=lambda c: c["bottom"]):
            if rows and c["bottom"] - rows[-1][0]["bottom"] < 0.4 * c["size"]:
                rows[-1].append(c)
            else:
                rows.append([c])
        runs: list[list[dict]] = []
        for row in rows:
            row.sort(key=lambda c: c["x0"])
            runs.append([row[0]])
            for last, c in zip(row, row[1:]):
                if c["x0"] - last["x1"] < 0.6 * c["size"] and abs(c["size"] - last["size"]) < 1.5:
                    runs[-1].append(c)
                else:
                    runs.append([c])
        lone = [run for run in runs if re.fullmatch(r"[0-9]{1,3}", "".join(c["text"] for c in run))]
        if not lone:
            continue
        # The column nearest to the box; a number inside a label is not in it.
        def distance(run: list[dict]) -> float:
            return run[0]["x0"] - box["x1"] if on_right else box["x0"] - run[-1]["x1"]

        nearest = min(map(distance, lone))
        column = sorted((run for run in lone if distance(run) <= nearest + 12), key=lambda run: run[0]["top"])
        values = [int("".join(c["text"] for c in run)) for run in column]
        others = [run for run in runs if run not in column]
        if all(a < b for a, b in zip(values, values[1:])) and all(distance(run) >= nearest for run in others):
            found = [
                {"value": value, "char": run[0], "chars": run,
                 "middle": (run[0]["top"] + run[0]["bottom"]) / 2}
                for value, run in zip(values, column)
            ]
            break
    taken = {id(c) for number in found for c in number["chars"]}
    return found, [c for c in level if id(c) not in taken]


def _fixed_lines(region: Any) -> list[tuple[float, str]]:
    """A region's lines, each with the height of its middle, in reading order."""
    lines = [
        ((line["top"] + line["bottom"]) / 2, _strip_pua(line["text"]).strip())
        for line in region.extract_text_lines(
            x_tolerance=_region_x_tolerance[0], return_chars=False
        )
    ]
    lines = [line for line in lines if line[1]]
    # All lines vote together on their direction.
    fixed = _fix_hebrew_extraction("\n".join(text for _y, text in lines), tidy=True).split("\n")
    if len(fixed) != len(lines):
        fixed = [_fix_hebrew_extraction(text, tidy=True) for _y, text in lines]
    return [(y, text.strip()) for (y, _raw), text in zip(lines, fixed)]


def _passage_markdown(page: Any, passage: dict) -> str:
    """The passage line by line, each printed number at the start of its line
    and each margin label as a paragraph before the line it stands beside."""
    left, top, right, bottom = passage["area"]
    lines = _fixed_lines(_part_of_page(page, left, top, right, bottom))
    if not lines:
        return ""

    def nearest(y: float) -> int:
        return min(range(len(lines)), key=lambda i: abs(lines[i][0] - y))

    texts = [text for _y, text in lines]
    for number in passage["numbers"]:
        at = nearest(number["middle"])
        texts[at] = f"{number['value']} {texts[at]}"

    before: dict[int, list[str]] = {}
    if passage["labels"]:
        # By place, not by character: the spaces between the words count too.
        numbers = {id(c) for number in passage["numbers"] for c in number["chars"]}
        column = _part_of_page(
            page,
            min(c["x0"] for c in passage["labels"]) - 1,
            min(c["top"] for c in passage["labels"]) - 1,
            max(c["x1"] for c in passage["labels"]) + 1,
            max(c["bottom"] for c in passage["labels"]) + 1,
        ).filter(lambda obj: id(obj) not in numbers)
        groups: list[tuple[float, list[str]]] = []
        lines_beside = _fixed_lines(column)
        # A label opens with its number, `פסקה (3)`; without numbers, with the
        # words the first one opens with. The first on the page may be the rest
        # of a label from the page before.
        numbered = any(re.search(r"[0-9]", text) for _y, text in lines_beside)
        for y, text in lines_beside:
            opens = bool(re.search(r"[0-9]", text)) if numbered else text == lines_beside[0][1]
            if not groups or opens:
                groups.append((y, []))
            if re.fullmatch(r"[_\s]+", text):  # a line to write on, however many
                if groups[-1][1] and groups[-1][1][-1].endswith("_"):
                    continue
                text = "________"
            groups[-1][1].append(text)
        for y, parts in groups:
            before.setdefault(nearest(y), []).append(" ".join(parts))

    out: list[str] = []
    for i, text in enumerate(texts):
        for label in before.get(i, ()):
            out += ["", label, ""]
        out.append(text)
    return "\n".join(out).strip()


_LINE_RANGE_RE = re.compile(r"(\bש?[בולמהכ]{0,2}שורות )(\d{1,3})([-–])(\d{1,3})(?!\d)")
_BRACKETED_RANGE_RE = re.compile(r"(\()(\d{1,3})([-–])(\d{1,3})(?=\))")


def _order_line_ranges(text: str, has_numbered_lines: bool) -> str:
    """
    `שורות 7-6` as `שורות 6-7`. A Hebrew book sets a range from right to left,
    so in the order it is drawn its larger number comes first; Markdown is shown
    with the digits left to right. Only references to lines are touched: after
    the word itself or, on a page of numbered lines, alone in brackets.
    """

    def ascending(match: re.Match) -> str:
        lead, first, dash, last = match.groups()
        if int(first) <= int(last):
            return match.group()
        return f"{lead}{last}{dash}{first}"

    text = _LINE_RANGE_RE.sub(ascending, text)
    return _BRACKETED_RANGE_RE.sub(ascending, text) if has_numbered_lines else text


def _extract_page_with_passages(page: Any, passages: list[dict]) -> str | None:
    """Each passage in its place, and the parts of the page between them read
    the way a page of their own would be."""
    left, top, right, bottom = page.bbox
    _region_x_tolerance[0] = _word_gap_tolerance(page)

    def between(start: float, end: float) -> str:
        if end - start < 4:
            return ""
        part = _part_of_page(page, left, start, right, end)
        if not any(c["text"].strip() for c in part.chars):
            return ""
        text = _extract_page_with_line_tables(part)
        if text is None and not _has_flowing_text_columns(part):
            text = _extract_form_content_from_words(part)
        if text is None:
            text = _fix_hebrew_page_text(_strip_pua((_extract_plain_page_text(part) or "").strip()))
        return text.strip()

    segments = []
    cursor = top
    for passage in passages:
        segments.append(between(cursor, passage["top"]))
        segments.append(_passage_markdown(page, passage))
        cursor = passage["bottom"]
    segments.append(between(cursor, bottom))
    return "\n\n".join(segment for segment in segments if segment) or None


def _lift_shaded_boxes(page: Any, passages: list[dict] | None = None) -> list[str]:
    """
    Takes the text of a shaded callout box off the page and returns it as a
    quoted block, one per box. Left in place, a box beside or between
    paragraphs was read line by line with them, its sentences broken by the
    lines of the text next to it.

    A box is a filled shape of 5% to 30% of the page, at least 80 points on a
    side, with at least 25 letters set inside it. A smaller shape is a table
    cell or a bullet; a larger one is the page's own background. Shapes that
    lie over each other (a box and its shadow) count once, the larger.
    """
    # A title page's lettering sits on shapes of its own; it is the title, not a note.
    if getattr(page, "page_number", None) == 1:
        return []
    page_area = page.width * page.height
    if page_area <= 0:
        return []
    shapes = []
    for shape in list(page.rects) + list(page.curves):
        width, height = shape["x1"] - shape["x0"], shape["bottom"] - shape["top"]
        if (
            shape.get("fill")
            # White is the paper, or the background of a table's cell.
            and not _is_white(shape.get("non_stroking_color"))
            and width >= 80
            and height >= 80
            and 0.05 * page_area <= width * height <= 0.30 * page_area
        ):
            shapes.append((width * height, shape))
    shapes.sort(key=lambda item: -item[0])
    boxes: list[dict] = []
    for _area, shape in shapes:
        if not any(
            _overlap_share(shape, other) > 0.6 for other in boxes
        ):
            boxes.append(shape)

    # Part of the text, read in its place (`_extract_page_with_passages`).
    boxes = [
        box
        for box in boxes
        if not any(
            _centre_in(box, *passage["area"]) for passage in passages or ()
        )
    ]

    # A page of cards or tiles (three or more shapes) is a layout, read as
    # columns elsewhere; a callout page has one or two.
    if len(boxes) > 2:
        return []

    chars = page.chars
    taken: set[int] = set()
    blocks: list[tuple[float, str]] = []
    for box in boxes:
        # Text that runs across the edge of the shape is not set in it: the
        # shape is a background or a divider, and what lies on it is part of
        # the page's own lines.
        straddling = [
            c
            for c in chars
            if c["text"].strip()
            and c["x0"] < box["x1"]
            and c["x1"] > box["x0"]
            and c["top"] < box["bottom"]
            and c["bottom"] > box["top"]
            and not (
                box["x0"] - 2 <= c["x0"]
                and c["x1"] <= box["x1"] + 2
                and box["top"] - 2 <= c["top"]
                and c["bottom"] <= box["bottom"] + 2
            )
        ]
        if len(straddling) > 3:
            continue
        inside = [
            c
            for c in chars
            if id(c) not in taken
            and box["x0"] - 2 <= (c["x0"] + c["x1"]) / 2 <= box["x1"] + 2
            and box["top"] - 2 <= (c["top"] + c["bottom"]) / 2 <= box["bottom"] + 2
            and c["text"].strip()
        ]
        if len(inside) < 25:
            continue
        # Pointed text has its own repair of split letters and points; set in a
        # box it came out with its points moved and its lines run together.
        if any(re.search("[\u05b0-\u05c7]", c["text"]) for c in inside):
            continue
        with_spaces = [
            c
            for c in chars
            if id(c) not in taken
            and box["x0"] - 2 <= (c["x0"] + c["x1"]) / 2 <= box["x1"] + 2
            and box["top"] - 2 <= (c["top"] + c["bottom"]) / 2 <= box["bottom"] + 2
        ]
        size = sorted(c["size"] for c in inside)[len(inside) // 2]
        placed = sorted(
            (((c["x0"] + c["x1"]) / 2, (c["top"] + c["bottom"]) / 2, c) for c in with_spaces),
            key=lambda item: item[1],
        )
        lines: list[list[tuple[float, float, dict]]] = []
        for item in placed:
            if lines and item[1] - lines[-1][-1][1] <= 0.6 * size:
                lines[-1].append(item)
            else:
                lines.append([item])
        text = _note_markdown(lines, size)
        if text:
            blocks.append((box["top"], text))
            taken.update(id(c) for c in with_spaces)
    if not taken:
        return []
    page.objects["char"] = [c for c in chars if id(c) not in taken]
    return [text for _top, text in sorted(blocks)]


def _overlap_share(a: dict, b: dict) -> float:
    """The share of the smaller shape that the two have in common."""
    width = min(a["x1"], b["x1"]) - max(a["x0"], b["x0"])
    height = min(a["bottom"], b["bottom"]) - max(a["top"], b["top"])
    if width <= 0 or height <= 0:
        return 0.0
    smaller = min(
        (a["x1"] - a["x0"]) * (a["bottom"] - a["top"]),
        (b["x1"] - b["x0"]) * (b["bottom"] - b["top"]),
    )
    return (width * height) / smaller if smaller > 0 else 0.0


def _lift_margin_labels(page: Any) -> list[str]:
    """
    Takes sideways text in the page's left or right margin off the page and
    returns it, one line per label. Left in place it was read as horizontal
    text, one letter to a line, through the middle of the body.

    Only for a label: a page with sideways text anywhere else, or much of it
    (a turned table), is left as it is.
    """
    chars = page.chars
    sideways = [
        c for c in chars if abs(c["matrix"][0]) < 0.01 and abs(c["matrix"][1]) > 0.01
    ]
    # Up to 40%: a page that is mostly sideways is stood upright first
    # (`_stand_page_upright`), so what is left here is a label on a sparse page.
    if not sideways or len(sideways) > 0.4 * len(chars):
        return []
    left, _top, right, _bottom = page.bbox
    margin = 0.12 * (right - left)
    if any(left + margin < c["x1"] and c["x0"] < right - margin for c in sideways):
        return []

    # One label is one line of text, and a line set in two sizes (a large
    # initial letter) has its letters at different x: grouping by x0 cut such
    # a label into one fragment per size. Characters whose centres are within
    # half a letter of each other are one line.
    columns: dict[tuple[float, bool], list[dict]] = {}
    for reads_upwards in (True, False):
        group = sorted(
            (c for c in sideways if (c["matrix"][1] > 0) == reads_upwards),
            key=lambda c: (c["x0"] + c["x1"]) / 2,
        )
        start = 0.0
        last_centre = None
        for c in group:
            centre = (c["x0"] + c["x1"]) / 2
            if last_centre is None or centre - last_centre > 0.5 * max(
                c.get("size") or (c["x1"] - c["x0"]), 1.0
            ):
                start = centre
            columns.setdefault((round(start, 1), reads_upwards), []).append(c)
            last_centre = centre
    labels = []
    for (_x, reads_upwards), column in sorted(columns.items()):
        # Sorted by position, so this is the order the eye sees, left to right
        # for a reader who turns the page.
        column.sort(key=lambda c: c["top"], reverse=reads_upwards)
        text = "".join(c["text"] for c in column).strip()
        if _RTL_CHAR_PATTERN.search(text):
            text = _visual_to_logical(text, rtl_context=True) or text
        if text:
            labels.append(text)
    lifted = {id(c) for c in sideways}
    page.objects["char"] = [c for c in chars if id(c) not in lifted]
    return labels


# What may stand above or below a fraction bar. Not Hebrew: a short rule between
# two words is an underline or a table border far more often than a fraction.
_FRACTION_TERM_RE = re.compile(
    r"[\dA-Za-zα-ωΔ?□☐.,()+×·⋅∙÷−–\- °√" + _RAISED_SIGNS + r"]*[\dA-Za-zα-ωΔ?□☐°" + _RAISED_SIGNS + r"][)]?[" + _RAISED_SIGNS + "]*"
)
_FRACTION_OPERATOR_RE = re.compile(r"[+×·⋅∙÷−–\-]")


def _fraction_term(chars: list[dict]) -> str | None:
    """The text of one side of a fraction bar, or None when it cannot be one."""
    # One line only, so that the terms of a sum written in columns are not one.
    # A sign may come from a font of its own, whose letters stand higher.
    level = [c["top"] for c in chars if not _FRACTION_OPERATOR_RE.match(c["text"])]
    if not level or max(level) - min(level) > 2 or any(
        not min(level) - 4 < c["top"] < max(level) + 4 for c in chars
    ):
        return None
    text = "".join(c["text"] for c in sorted(chars, key=lambda c: c["x0"]))
    if not _FRACTION_TERM_RE.fullmatch(text) or _FRACTION_OPERATOR_RE.match(text):
        return None  # `+15` above a rule is a sum written in columns.
    return "(" + text + ")" if _FRACTION_OPERATOR_RE.search(text) else text


def _write_blank_fraction_terms(page: Any) -> None:
    """
    Puts a box where a fraction beside an equals sign has nothing above or below
    its rule: `3/6 = [ ]/[ ]`, which came out as `3/6 =`. The places to fill in
    may be tinted with a gradient, which pdfplumber does not report, so what
    counts is the rule. Its height tells it from a line for an answer: measured
    on 300 pages of exercises, a fraction's rule runs 0.4 to 0.58 of the type
    size below the top of the sign, an answer's from 0.76.
    """
    signs = [c for c in page.chars if c["text"] == "=" and _is_level(c)]
    if not signs:
        return
    ink = [c for c in page.chars if c["text"].strip() and _is_level(c)]
    rules = [
        s for kind in ("rect", "line", "curve") for s in page.objects.get(kind, [])
        if s["bottom"] - s["top"] < 2 and 6 < s["x1"] - s["x0"] < 60
    ]
    added = []
    for rule in rules:
        y, middle = (rule["top"] + rule["bottom"]) / 2, (rule["x0"] + rule["x1"]) / 2
        sign = next(
            (
                c for c in signs
                if 0.38 < (y - c["top"]) / c["size"] < 0.6
                and -1 < max(rule["x0"] - c["x1"], c["x0"] - rule["x1"]) < 1.5 * c["size"]
            ),
            None,
        )
        if sign is None or rule["x1"] - rule["x0"] > 3 * sign["size"]:
            continue
        size = sign["size"]
        if any(  # the edge of a frame
            other is not rule and abs(other["x0"] - rule["x0"]) < 2 and abs(other["x1"] - rule["x1"]) < 2
            and 2 < abs((other["top"] + other["bottom"]) / 2 - y) < 2 * size
            for other in rules
        ):
            continue
        over = [c for c in ink if rule["x0"] - 1 < (c["x0"] + c["x1"]) / 2 < rule["x1"] + 1]
        sides = [
            [c for c in over if 0 < way * ((c["top"] + c["bottom"]) / 2 - y) < 1.3 * size]
            for way in (-1, 1)
        ]
        if all(sides) or any(c["top"] < y < c["bottom"] and not c["text"].isdigit() for c in over):
            continue
        for way, side in zip((-1, 1), sides):
            if side:
                continue
            top = y + way * 0.6 * size - size / 2
            added.append(
                {**sign, "text": "\u2610", "x0": rule["x0"] + 0.5, "x1": rule["x1"] - 0.5,
                 "top": top, "bottom": top + size, "doctop": sign["doctop"] + top - sign["top"],
                 "width": rule["x1"] - rule["x0"] - 1, "adv": rule["x1"] - rule["x0"] - 1}
            )
            for kind in ("rect", "curve"):  # the box itself, where one is drawn
                if kind in page.objects:
                    page.objects[kind] = [
                        s for s in page.objects[kind]
                        if not (
                            s["bottom"] - s["top"] > 4 and s["x1"] - s["x0"] < 1.8 * (rule["x1"] - rule["x0"])
                            and s["x0"] < middle < s["x1"] and s["top"] < top + size / 2 < s["bottom"]
                        )
                    ]
    if added:
        page.objects["char"] = page.chars + added
        page.flush_cache(["_rect_edges", "_curve_edges", "_edges"])


def _fold_stacked_fractions(page: Any) -> bool:
    """
    Writes a fraction drawn as a number, a rule and a number below it on the
    line it belongs to, as `1/3`. Read by position, the numerators of a line
    came out as a line of their own above it and the denominators as another
    below (`1 1 1` / `= + +` / `3 3 3`), or as a table: the words were all
    there and the exercise was gone. Returns whether there was one.

    The rule is recognised by its size: as wide as the wider of its two
    numbers, touching no other rule (a cell border does), with one of them
    close above it and the other close below.
    """
    _write_blank_fraction_terms(page)
    bars, others = [], []
    for kind in ("rect", "line", "curve"):
        for shape in page.objects.get(kind, []):
            width = shape["x1"] - shape["x0"]
            if shape["bottom"] - shape["top"] < 2 and 3 < width < 120:
                bars.append(shape)
            elif not (
                kind == "curve" and shape.get("fill") and not shape.get("stroke")
                and min(width, shape["bottom"] - shape["top"]) > 2.5
            ):  # a filled leaf or letter of a drawing behind the text borders nothing
                others.append(shape)
    if not bars:
        return False
    ink = [c for c in page.chars if c["text"].strip() and _is_level(c)]

    def touches(bar: dict, shape: dict) -> bool:
        if shape["x1"] - shape["x0"] > 5 and shape["bottom"] - shape["top"] > 5:
            # A filled area or a frame: only its outline counts.
            sides = (abs(shape["x0"] - bar["x1"]), abs(shape["x1"] - bar["x0"]),
                     abs(shape["x0"] - bar["x0"]), abs(shape["x1"] - bar["x1"]))
            return min(sides) < 1 and shape["top"] < bar["bottom"] and shape["bottom"] > bar["top"]
        return (
            shape["x0"] < bar["x1"] + 1 and shape["x1"] > bar["x0"] - 1
            and shape["top"] < bar["bottom"] + 1 and shape["bottom"] > bar["top"] - 1
        )

    def is_column_sum(above: list[dict], bar: dict) -> bool:
        """Whether another number stands right above the upper one, its last
        digit over the other's last digit: a sum in columns, not a fraction."""
        last = max(above, key=lambda c: c["x1"])
        return any(
            c["text"].isdigit()
            and abs(c["x1"] - last["x1"]) < 0.5
            and c["fontname"] == last["fontname"]
            and abs(c["size"] - last["size"]) < 0.1
            and 0.8 * last["size"] < last["top"] - c["top"] < 1.6 * last["size"]
            for c in ink
        )

    found = []
    used: set[int] = set()
    for bar in bars:
        y = (bar["top"] + bar["bottom"]) / 2
        above, below = [], []
        for c in ink:
            centre = (c["x0"] + c["x1"]) / 2
            if id(c) in used or not bar["x0"] - 1 < centre < bar["x1"] + 1:
                continue
            middle = (c["top"] + c["bottom"]) / 2
            if 0 < y - middle < 1.1 * c["size"]:
                above.append(c)
            elif 0 < middle - y < 1.1 * c["size"]:
                below.append(c)
        numerator, denominator = _fraction_term(above), _fraction_term(below)
        if numerator is None or denominator is None or denominator == "0":
            continue  # `6` over a rule over `0` is a step of a long division.
        if is_column_sum(above, bar):
            continue
        members = above + below
        size = max(c["size"] for c in members)
        widest = max(
            max(c["x1"] for c in side) - min(c["x0"] for c in side) for side in (above, below)
        )
        if bar["x1"] - bar["x0"] > widest + 0.6 * size:
            continue
        # A number that runs on past the rule is part of something longer.
        if any(
            id(c) not in {id(m) for m in members}
            and any(
                abs(c["top"] - side[0]["top"]) < 1
                and -0.5 < max(c["x0"] - bar["x1"], bar["x0"] - c["x1"]) < 0.12 * size
                and (c["text"].isalnum())
                for side in (above, below)
            )
            for c in ink
        ):
            continue
        if any(touches(bar, shape) for shape in others):
            continue
        if any(shape is not bar and touches(bar, shape) for shape in bars):
            continue
        used.update(id(c) for c in members)
        found.append((bar, y, size, members, f"{numerator}{_FRACTION_SLASH}{denominator}"))
    if not found:
        return False

    rest = [c for c in ink if id(c) not in used]
    folded = []
    for bar, y, size, members, text in found:
        centre = (bar["x0"] + bar["x1"]) / 2

        def away(c: dict) -> float:
            return max(c["x0"] - bar["x1"], bar["x0"] - c["x1"], 0)

        # The line the rule runs through; its characters give the height.
        level = [
            c for c in rest
            if c["top"] + 0.15 * c["size"] < y < c["bottom"] - 0.1 * c["size"]
        ]
        beside = min(level, key=away, default=None)
        if beside is not None and away(beside) > 60:
            beside = None
        model = dict(beside or members[0])
        if beside is None:
            shift = y - 0.6 * size - model["top"]
            for edge in ("top", "bottom", "doctop"):
                model[edge] += shift
            # Fractions apart from any text still have to share a line.
            for edge in ("top", "bottom", "doctop"):
                model[edge] = round(model[edge])
        # A space to each neighbour but a bracket or a full stop, all the way
        # to it: a gap wider than a word's was taken for a gap between columns.
        near = [c for c in level if away(c) < 1.5 * size] + [
            {"x0": other["x0"], "x1": other["x1"], "text": "1"}
            for other, other_y, *_rest in found
            if other is not bar and abs(other_y - y) < 2 and away(other) < 1.5 * size
        ]
        before = max((c for c in near if (c["x0"] + c["x1"]) / 2 < centre),
                     key=lambda c: c["x1"], default=None)
        after = min((c for c in near if (c["x0"] + c["x1"]) / 2 > centre),
                    key=lambda c: c["x0"], default=None)
        lead = " " if before and before["text"] != "(" else ""
        trail = " " if after and after["text"] not in ").,;:" else ""
        text = lead + text + trail
        step = (bar["x1"] - bar["x0"]) / len(text)
        for i, sign in enumerate(text):
            left, right = bar["x0"] + i * step, bar["x0"] + (i + 1) * step
            if lead and i == 0:
                left = min(left, before["x1"])
            if trail and i == len(text) - 1:
                right = max(right, after["x0"])
            folded.append(
                {**model, "text": sign, "x0": left, "x1": right,
                 "width": right - left, "adv": right - left}
            )
    # Word leaves spaces of its own around an exercise; one lying across a
    # folded fraction would cut it.
    boxes = [(bar["x0"], bar["x1"], y) for bar, y, _size, _members, _text in found]
    page.objects["char"] = [
        c for c in page.chars
        if id(c) not in used
        and not (
            not c["text"].strip()
            and any(
                left - 0.5 < (c["x0"] + c["x1"]) / 2 < right + 0.5
                and c["top"] - c["size"] < y < c["bottom"] + c["size"]
                for left, right, y in boxes
            )
        )
    ] + folded
    drawn = {id(bar) for bar, *_rest in found}
    for kind in ("rect", "line", "curve"):
        if kind in page.objects:
            page.objects[kind] = [s for s in page.objects[kind] if id(s) not in drawn]
    # pdfplumber keeps the edges it has worked out; the bars must leave them too.
    page.flush_cache(["_rect_edges", "_curve_edges", "_edges"])
    return True


# The rows of each sum `_lift_column_sums` took off a page, and the signs that
# stand for them in the text until `_write_column_sums`: letters of a script no
# document uses (Linear A), so that nothing on the way drops or splits them.
_column_sums: list[list[list[str]]] = []
# Where each of them stood (left, top, right, bottom), for `ocr_sums.py`.
_column_sum_areas: list[tuple[float, float, float, float]] = []
# 1-based pages of the last PDF with a sum or a long division that is still
# plain lines, for a warning by `convert_driver.py`; `_left_sums` counts them
# on the page being read.
last_unaligned_sum_pages: list[int] = []
# The same for what may be a sum, but has no rule or no operation sign.
last_possible_sum_pages: list[int] = []
_left_sums = [0]
# The font size of every digit taken off the page being read. On a sheet of
# exercises they are the body text that makes its title a heading.
_lifted_sizes: list[float] = []
_COLUMN_SUM_FIRST = 0x10600
_COLUMN_SUM_COUNT = 0x137
_COLUMN_SUM_RE = re.compile("[\U00010600-\U00010736]")
# Not the letter x: it heads a table of values far more often.
_SUM_SIGNS = "+-\u2212\u2013\u00d7"
# A digit the pupil fills in: an underscore or an empty square.
_BLANK_DIGITS = "_\u25a1\u25a2\u25fb\u25fd\u2610"


def _is_sum_digit(c: dict) -> bool:
    return c["text"].isdigit() or c["text"] in _BLANK_DIGITS


def _drawn_blank_digits(page: Any, ink: list[dict]) -> tuple[list[dict], set[int]]:
    """The empty squares drawn on the page at the size of its digits, each as
    an underscore of that size, with the shapes it was drawn with; and the ids
    of the digits that stand in such squares themselves."""
    sizes = [c["size"] for c in ink if c["text"].isdigit()]
    if not sizes:
        return [], set()
    size = sorted(sizes)[len(sizes) // 2]
    squares: dict[tuple[int, int], dict] = {}
    for kind in ("rect", "curve"):
        for shape in page.objects.get(kind, []):
            width, height = shape["x1"] - shape["x0"], shape["bottom"] - shape["top"]
            if not (0.6 * size < width < 2.5 * size and 0.7 * height < width < 1.4 * height):
                continue
            if any(
                shape["x0"] < (c["x0"] + c["x1"]) / 2 < shape["x1"]
                and shape["top"] < (c["top"] + c["bottom"]) / 2 < shape["bottom"]
                for c in ink
            ):
                continue
            key = (round(shape["x0"] / 2), round(shape["top"] / 2))
            if key in squares:  # Its fill and its outline.
                squares[key]["shapes"].append(shape)
                continue
            middle = (shape["top"] + shape["bottom"]) / 2
            squares[key] = {
                "text": "_", "x0": shape["x0"], "x1": shape["x1"], "size": size,
                "top": middle - size / 2, "bottom": middle + size / 2, "shapes": [shape],
            }
    cells, boxed = _bordered_cells(page, ink, size)
    # On squared paper every empty square looks like a blank. There the digits
    # stand in squares too, and the whole grid is a table that keeps columns.
    if len(boxed) <= 0.3 * len(sizes):
        for left, right, top, bottom in cells:
            middle = (top + bottom) / 2
            squares.setdefault(
                (round(left / 2), round(top / 2)),
                {
                    "text": "_", "x0": left, "x1": right, "size": size,
                    "top": middle - size / 2, "bottom": middle + size / 2, "shapes": [],
                },
            )
    return list(squares.values()), boxed


def _bordered_cells(
    page: Any, ink: list[dict], size: float
) -> tuple[list[tuple[float, float, float, float]], set[int]]:
    """
    The empty cells about the size of a digit that thin lines close on all four
    sides, as (left, right, top, bottom), and the ids of the digits that stand
    in such cells.
    """
    sides: dict[int, list[tuple[float, float, float]]] = {}
    levels: list[tuple[float, float, float]] = []
    for kind in ("rect", "line", "curve"):
        for s in page.objects.get(kind, []):
            width, height = s["x1"] - s["x0"], s["bottom"] - s["top"]
            if width < 2.5 and 0.6 * size < height < 2.5 * size:
                sides.setdefault(round(s["top"] / 3), []).append((s["x0"], s["top"], s["bottom"]))
            elif height < 2.5 and width > 0.4 * size:
                levels.append((s["x0"], s["x1"], s["top"]))

    def closed(left: float, right: float, y: float) -> bool:
        middle = (left + right) / 2
        return any(a <= middle <= b and abs(at - y) < 4 for a, b, at in levels)

    empty: list[tuple[float, float, float, float]] = []
    boxed: set[int] = set()
    for row in sides.values():
        row.sort()
        columns = [row[0]]
        for side in row[1:]:
            if side[0] - columns[-1][0] > 2.5:
                columns.append(side)
        for (left, top, bottom), (right, _top, _bottom) in zip(columns, columns[1:]):
            if not 0.7 * (bottom - top) < right - left < 1.5 * (bottom - top):
                continue
            if not closed(left, right, top) or not closed(left, right, bottom):
                continue
            held = [
                c for c in ink
                if left < (c["x0"] + c["x1"]) / 2 < right and top < (c["top"] + c["bottom"]) / 2 < bottom
            ]
            if not held:
                empty.append((left + 1, right, top, bottom))
            boxed.update(id(c) for c in held if c["text"].isdigit())
    return empty, boxed


def _is_pale(shape: dict) -> bool:
    """Whether a line is drawn in a light grey or a pastel, like squared paper."""
    colour = shape.get("non_stroking_color" if shape.get("object_type") == "rect" else "stroking_color")
    if isinstance(colour, (int, float)):
        colour = (colour,)
    if not colour or len(colour) not in (1, 3) or not all(isinstance(v, (int, float)) for v in colour):
        return False
    return sum(colour) / len(colour) > 0.6


def _joined_lines(page: Any, upright: bool) -> list[tuple[float, float, float]]:
    """
    The dark lines across the page, or `upright` down it, as (position, start,
    end). Word draws a line in pieces, one for each cell it passes.
    """
    along, across = (("top", "bottom"), ("x0", "x1")) if upright else (("x0", "x1"), ("top", "bottom"))
    pieces = sorted(
        (round(s[across[0]]), s[along[0]], s[along[1]], s[across[0]])
        for kind in ("rect", "line", "curve") for s in page.objects.get(kind, [])
        if s[across[1]] - s[across[0]] < 3.5 and not _is_pale(s)
    )
    lines: list[list[float]] = []
    for _, start, end, at in pieces:
        for line in reversed(lines[-8:]):
            if abs(line[0] - at) < 2 and start - line[2] < 2 and line[1] - end < 2:
                line[1:] = [min(line[1], start), max(line[2], end)]
                break
        else:
            lines.append([at, start, end])
    return [(at, start, end) for at, start, end in lines if end - start > 8]


def _lift_long_divisions(page: Any) -> bool:
    """
    Takes long divisions off the page like `_lift_column_sums`, which runs
    after it: the dividend stands left of a corner drawn by a rule and an
    upright, the divisor right of it, the quotient above and the steps below.
    Read as a line, `7152 : 6` became the number 71526. The corner becomes a
    column with `:`. A digit that fits no column of the dividend leaves the
    whole exercise as it is, to be named in a warning.
    Returns whether there was one.
    """
    ink = [c for c in page.chars if c["text"].strip() and c.get("upright", True)]
    if not any(c["text"].isdigit() for c in ink):
        return False
    uprights = _joined_lines(page, True)
    if not uprights:
        return False
    rules = _joined_lines(page, False)
    marks: list[dict] = []
    used: set[int] = set()
    drawn: set[int] = set()

    def centre(c: dict) -> float:
        return (c["x0"] + c["x1"]) / 2

    def middle(c: dict) -> float:
        return (c["top"] + c["bottom"]) / 2

    for x, top, bottom in uprights:
        roofs = [r for r in rules if abs(r[0] - top) < 3.5 and abs(r[2] - x) < 3.5]
        if not roofs or any(
            # A table goes on beyond the corner, or is closed below it.
            (abs(r[0] - top) < 3.5 and r[1] < x + 6 and r[2] > x + 5)
            or (abs(r[0] - bottom) < 3 and r[1] < x + 3 and r[2] > x - 3)
            for r in rules
        ):
            continue
        roof, left, _right = roofs[0]
        first = [
            c for c in ink
            if id(c) not in used and left - 2 < centre(c) < x and roof < middle(c) < roof + 2 * c["size"]
        ]
        if not first:
            continue
        base = min(first, key=middle)
        size = base["size"]
        if bottom - top > 12 * size:
            continue
        level = sorted((c for c in ink if abs(c["bottom"] - base["bottom"]) < 0.25 * size), key=centre)
        dividend = [c for c in level if left - 2 < centre(c) < x]
        places = [centre(c) for c in dividend if _is_sum_digit(c)]
        if len(places) < 2 or not all(_is_sum_digit(c) or c["text"] in ".," for c in dividend):
            # On a scan these stand for what was not read as digits.
            _left_sums[0] += len(places) > 0 and any(c["text"] in "?\ufffd" for c in dividend)
            continue
        steps = [b - a for a, b in zip(places, places[1:])]
        pitch = sorted(steps)[len(steps) // 2]
        if pitch > 3 * size:
            continue  # The numbers along the top of an open table.
        if max(steps) > 1.6 * min(steps):
            _left_sums[0] += 1  # A digit between them was not read.
            continue
        divisor: list[dict] = []
        for c in (c for c in level if centre(c) > x):
            if c["x0"] - (divisor[-1]["x1"] if divisor else x) > max(1.2 * pitch, 0.8 * size):
                break
            divisor.append(c)
        if not any(c["text"].isdigit() for c in divisor) or not all(
            _is_sum_digit(c) or c["text"] in ".," for c in divisor
        ):
            continue

        def row_of(chars: list[dict]) -> list[str] | None:
            """The cells of a row above or below the dividend."""
            cells = [""] * (len(places) + 1)
            at = None
            for c in sorted(chars, key=centre):
                if c["text"] in ".,":
                    if at is None:
                        return None
                    cells[at] += c["text"]
                    continue
                near = min(range(len(places)), key=lambda i: abs(places[i] - centre(c)))
                if abs(places[near] - centre(c)) > 0.4 * pitch or cells[near + 1]:
                    return None
                if at is not None and near != at:
                    return None  # A gap in the number.
                at = near + 1
                cells[at] = "_" if c["text"] in _BLANK_DIGITS else c["text"]
            return cells

        members = dividend + divisor
        table = [row_of(dividend)]
        # The quotient, unless what stands there is not a number.
        above = [
            c for c in ink
            if id(c) not in used and left - 2 < centre(c) < x + 0.5 * pitch and 0 < roof - middle(c) < 1.3 * size
        ]
        fits, given = True, 0
        if above and all(_is_sum_digit(c) or c["text"] in ".," for c in above):
            row = row_of(above)
            fits = row is not None
            table.insert(0, row)
            given = 1
            members += above
        # The steps, line after line, with the signs between them.
        edge = middle(base)
        waiting: list[dict] = []
        below = [
            c for c in ink
            if id(c) not in used and left - 1.5 * pitch - 2 < centre(c) < x + 0.5 * pitch
            and middle(c) > edge + 0.3 * size
        ]
        while fits and below:
            level_below = min(below, key=middle)
            if middle(level_below) - edge > 2 * size:
                break
            line = [c for c in below if abs(middle(c) - middle(level_below)) < 0.3 * size]
            if not all(_is_sum_digit(c) or c["text"] in "-\u2212\u2013.," for c in line):
                break
            below = [c for c in below if not any(c is other for other in line)]
            signs = [c for c in line if c["text"] in "-\u2212\u2013"]
            numbers = [c for c in line if c["text"] not in "-\u2212\u2013"]
            waiting += signs
            members += line
            if not numbers:
                continue
            row = row_of(numbers)
            if row is None or len(waiting) > 1:
                fits = False
                break
            if waiting:
                start = next(i for i, cell in enumerate(row) if cell)
                if start == 0 or centre(waiting[0]) > centre(min(numbers, key=centre)):
                    fits = False
                    break
                row[start - 1] = waiting[0]["text"]
                waiting = []
            table.append(row)
            edge = middle(level_below)
        if not fits or waiting or table[-1] is None or len(_column_sums) >= _COLUMN_SUM_COUNT:
            _left_sums[0] += 1
            continue
        tail: list[str] = []
        for c in divisor:
            if c["text"] in ".," and tail:
                tail[-1] += c["text"]
            else:
                tail.append("_" if c["text"] in _BLANK_DIGITS else c["text"])
        cells = [
            row + ([":"] + tail if i == given else [""] * (len(tail) + 1))
            for i, row in enumerate(table)
        ]
        if not any(row[0] for row in cells):
            cells = [row[1:] for row in cells]
        start_char = min(members, key=lambda c: (round(c["top"]), c["x0"]))
        marks.append({
            **start_char, "text": chr(_COLUMN_SUM_FIRST + len(_column_sums)),
            "x1": start_char["x0"] + size / 2, "width": size / 2, "adv": size / 2,
        })
        _column_sums.append(cells)
        _column_sum_areas.append((
            min(c["x0"] for c in members), min(c["top"] for c in members),
            max(c["x1"] for c in members), max(c["bottom"] for c in members),
        ))
        _lifted_sizes.extend(c["size"] for c in members)
        used.update(id(c) for c in members)
        low = max(max(c["bottom"] for c in members), bottom)
        high = min(roof, min(c["top"] for c in members))
        end = max(c["x1"] for c in divisor)
        used.update(
            id(c) for c in page.chars
            if not c["text"].strip() and left - pitch < centre(c) < end + 2 and high - 2 < middle(c) < low + 2
        )
        drawn.update(
            id(s) for kind in ("rect", "line", "curve") for s in page.objects.get(kind, [])
            if min(s["x1"] - s["x0"], s["bottom"] - s["top"]) < 3.5 and not _is_pale(s)
            and left - pitch < s["x0"] and s["x1"] < end + 2
            and high - 4 < s["top"] and s["bottom"] < low + 0.5 * size
        )
    if not marks:
        return False
    drawn |= _emptied_squared_paper(page, [c for c in ink if id(c) not in used], marks)
    page.objects["char"] = [c for c in page.chars if id(c) not in used] + marks
    for kind in ("rect", "line", "curve"):
        if kind in page.objects:
            page.objects[kind] = [s for s in page.objects[kind] if id(s) not in drawn]
    page.flush_cache(["_rect_edges", "_curve_edges", "_edges"])
    return True


def _emptied_squared_paper(page: Any, ink: list[dict], marks: list[dict]) -> set[int]:
    """The ids of the pale lines of squared paper that held only the exercises
    in `marks`: with these gone it would be an empty table."""
    pale = sorted(
        (s for kind in ("rect", "line", "curve") for s in page.objects.get(kind, []) if _is_pale(s)),
        key=lambda s: s["top"],
    )
    sheets: list[list[dict]] = []
    low = 0.0
    for shape in pale:
        if not sheets or shape["top"] - low > 3:
            sheets.append([])
            low = shape["bottom"]
        sheets[-1].append(shape)
        low = max(low, shape["bottom"])
    empty: set[int] = set()
    for sheet in sheets:
        left, right = min(s["x0"] for s in sheet), max(s["x1"] for s in sheet)
        top, bottom = min(s["top"] for s in sheet), max(s["bottom"] for s in sheet)

        def inside(c: dict) -> bool:
            return left < (c["x0"] + c["x1"]) / 2 < right and top < (c["top"] + c["bottom"]) / 2 < bottom

        if any(map(inside, marks)) and not any(map(inside, ink)):
            empty.update(id(s) for s in sheet)
    return empty


def _sign_in_picture(picture: Any) -> str | None:
    """The operation sign a small greyscale picture shows, or None if unsure."""
    import numpy as np

    grey = np.asarray(picture.convert("L"), dtype=float)
    if grey.size == 0 or grey.max() - grey.min() < 80:
        return None
    ink = grey < (grey.max() + grey.min()) / 2
    if ink.mean() > 0.6:
        return None
    rows, columns = np.flatnonzero(ink.any(axis=1)), np.flatnonzero(ink.any(axis=0))
    ink = ink[rows[0]: rows[-1] + 1, columns[0]: columns[-1] + 1]
    height, width = ink.shape
    if width < 5:
        return None
    if width > 2.5 * height:
        return "\u2212" if ink.mean() > 0.85 else None
    if not 0.7 < width / height < 1.4:
        return None
    # Five by five fields, each with the share of ink in it.
    fields = np.array([
        [part.mean() for part in np.array_split(band, 5, axis=1)]
        for band in np.array_split(ink, 5, axis=0)
    ])
    diagonal = np.eye(5, dtype=bool) | np.eye(5, dtype=bool)[::-1]
    upright = np.zeros((5, 5), dtype=bool)
    upright[2, :] = upright[:, 2] = True
    for sign, shape in (("\u00d7", diagonal), ("+", upright)):
        # The fields beside the strokes hold a little of a thick one.
        if fields[shape].min() > 0.25 and fields[shape].mean() > 2 * fields[~shape].mean():
            if fields[~shape].min() < 0.05:
                return sign
    return None


def _picture_signs(page: Any, ink: list[dict]) -> list[dict]:
    """The pictures the size of a sign that stand before or above a number and
    show an operation sign, each as that sign, with the picture it was."""
    digits = [c for c in ink if c["text"].isdigit()]
    found: list[dict] = []
    drawing = None
    for image in page.objects.get("image", []):
        width, height = image["x1"] - image["x0"], image["bottom"] - image["top"]
        near = [
            c for c in digits
            if 0.2 * c["size"] < width < 1.2 * c["size"] and height < 1.2 * c["size"]
            and -0.5 * c["size"] < c["x0"] - image["x1"] < 5 * c["size"]
            and abs((c["top"] + c["bottom"]) / 2 - (image["top"] + image["bottom"]) / 2) < 1.5 * c["size"]
        ]
        if not near:
            continue
        try:
            if drawing is None:
                drawing = page.to_image(resolution=216).original
            scale = drawing.width / float(page.width)
            left, top = page.bbox[0], page.bbox[1]
            sign = _sign_in_picture(drawing.crop((
                round((image["x0"] - left) * scale), round((image["top"] - top) * scale),
                round((image["x1"] - left) * scale), round((image["bottom"] - top) * scale),
            )))
        except Exception:
            return found
        if sign:
            size = near[0]["size"]
            middle = (image["top"] + image["bottom"]) / 2
            found.append({
                "text": sign, "x0": image["x0"], "x1": image["x1"], "size": size,
                "top": middle - size / 2, "bottom": middle + size / 2, "picture": image,
            })
    return found


def _lift_column_sums(page: Any) -> bool:
    """
    Takes sums written in columns (`+ 7 3 3` over `1, 2 4 6` over a rule) off
    the page and leaves one sign in the place of each, for a table with one
    digit to a cell. As lines of text the digits lost their columns, and in an
    exercise on finding the mistake the column was the mistake.

    A sum has one operation sign, a rule about as wide as its numbers, at
    least two rows above the rule, and digits that share columns and follow one
    another without a gap. Without all of these it is left as it is: the axis
    of a graph (`-2 0 2 4`) and a multiplication table have a sign, a rule and
    columns too. A digit may be a blank for the pupil to fill in, and the sign
    may stand on a line of its own between the numbers.
    Returns whether there was one.
    """
    shapes = sorted(
        (
            s for kind in ("rect", "line", "curve") for s in page.objects.get(kind, [])
            if s["bottom"] - s["top"] < 3.5 and s["x1"] - s["x0"] < 300
        ),
        key=lambda s: (_is_pale(s), round(s["top"]), s["x0"]),
    )
    # The pale lines around the squares of a page are not the rules of its sums.
    if shapes and _is_pale(shapes[-1]) and not _is_pale(shapes[0]):
        shapes = [s for s in shapes if not _is_pale(s)]
    # Word draws the rule in pieces, one for each cell above it.
    rules: list[list[dict]] = []
    for shape in shapes:
        last = rules[-1] if rules else None
        if last and abs(last[-1]["top"] - shape["top"]) < 1 and shape["x0"] - max(s["x1"] for s in last) < 1:
            last.append(shape)
        else:
            rules.append([shape])
    ink = [c for c in page.chars if c["text"].strip() and c.get("upright", True)]
    if not shapes:
        return False
    ink += _picture_signs(page, ink)
    if not any(c["text"] in _SUM_SIGNS for c in ink):
        return False
    blanks, boxed = _drawn_blank_digits(page, ink)
    # Squared paper: the digits stand in squares too, and an empty square is
    # paper, not a digit to fill in.
    squared = len(boxed) > 0.5 * sum(c["text"].isdigit() for c in ink)
    if not squared:
        ink += blanks
    signs = set("0123456789.," + _SUM_SIGNS + _BLANK_DIGITS)
    used: set[int] = set()
    drawn: set[int] = set()
    marks: list[dict] = []
    # Pictures of signs, now written in a table.
    shown: set[int] = set()

    def row_at(level: dict, left: float, right: float) -> list[dict] | None:
        """The part of a line above or below the rule, or None if it is not
        all digits. It may start left of the rule: the sign, a longer answer."""
        line = sorted(
            (
                c for c in ink
                if abs(c["bottom"] - level["bottom"]) < 0.25 * level["size"] and "picture" not in c
            ),
            key=lambda c: c["x0"],
        )
        row = [c for c in line if left - 1 < (c["x0"] + c["x1"]) / 2 < right + 1]
        for c in reversed([c for c in line if (c["x0"] + c["x1"]) / 2 <= left - 1]):
            # The `+` of a long multiplication stands left of its longest row.
            reach = 1.8 if c["text"] == "+" else 1
            if row[0]["text"] in _SUM_SIGNS or row[0]["x0"] - c["x1"] > reach * level["size"]:
                break
            row.insert(0, c)
        return row if all(c["text"] in signs for c in row) else None

    for pieces in rules:
        left, right = min(s["x0"] for s in pieces), max(s["x1"] for s in pieces)
        y = pieces[0]["top"]
        if right - left < 10:
            continue
        within = [
            c for c in ink
            if id(c) not in used and "picture" not in c
            and left - 1 < (c["x0"] + c["x1"]) / 2 < right + 1
        ]
        rows: list[list[dict]] = []
        answers = 0
        for above in (True, False):
            edge = y
            while True:
                beyond = [
                    c for c in within
                    if (0 < edge - (c["top"] + c["bottom"]) / 2 if above
                        else 0 < (c["top"] + c["bottom"]) / 2 - edge)
                ]
                if not beyond:
                    break
                level = (max if above else min)(beyond, key=lambda c: c["top"] + c["bottom"])
                middle = (level["top"] + level["bottom"]) / 2
                gap = abs(middle - edge) / level["size"]
                # Further apart only for a sign on a line of its own between them.
                if gap > 1.7 and not (above and rows and gap < 2.2 and any(
                    c["text"] in _SUM_SIGNS and middle < (c["top"] + c["bottom"]) / 2 < edge
                    and -2.5 * c["size"] < c["x0"] - rows[0][0]["x0"] < 0
                    for c in ink
                )):
                    break
                row = row_at(level, left, right)
                if row is None:
                    break
                if above:
                    rows.insert(0, row)
                else:
                    rows.append(row)
                    answers += 1
                edge = middle - 0.3 * level["size"] if above else middle + 0.3 * level["size"]
        # A sign on a line of its own belongs to the number below it.
        alone = [r for r in rows if len(r) == 1 and r[0]["text"] in _SUM_SIGNS]
        answers -= sum(r in alone for r in rows[len(rows) - answers:]) if answers else 0
        rows = [r for r in rows if r not in alone]
        signs_alone = [r[0] for r in alone]
        for before, after in zip(rows, rows[1:]):
            start = min(before[0]["x0"], after[0]["x0"])
            for c in ink:
                if "picture" in c and id(c) not in used and c not in signs_alone:
                    # Placed by hand, level with either number or between them.
                    half, at = c["size"] / 2, (c["top"] + c["bottom"]) / 2
                    upper_at, lower_at = ((r[0]["top"] + r[0]["bottom"]) / 2 for r in (before, after))
                    if upper_at - 0.6 * half < at < lower_at + half:
                        at = (upper_at + lower_at) / 2
                        c["top"], c["bottom"] = at - half, at + half
                if (
                    c["text"] in _SUM_SIGNS and id(c) not in used and c not in signs_alone
                    and c is not before[0] and c is not after[0]
                    and before[0]["bottom"] - 0.6 * c["size"] < (c["top"] + c["bottom"]) / 2
                    and (c["top"] + c["bottom"]) / 2 < after[0]["bottom"] - 0.6 * c["size"]
                    and -0.5 * c["size"] < start - c["x1"] < 2.5 * c["size"]
                    and not any(
                        other is not c and abs(other["bottom"] - c["bottom"]) < 0.25 * c["size"]
                        and other["x0"] < start + c["size"] and other["x1"] > c["x0"] - 2 * c["size"]
                        for other in ink
                    )
                ):
                    signs_alone.append(c)
        numbers = [[c for c in row if _is_sum_digit(c)] for row in rows]
        if (
            len(rows) - answers < 2
            or not all(numbers)
            or max(map(len, numbers)) < 2
            or sum(c["text"].isdigit() for row in numbers for c in row) < 3
            or any(c["text"] in _SUM_SIGNS for row in rows for c in row[1:])
        ):
            continue

        # Each sign with the number it stands before: one operation above the
        # rule, and below it at most the `+` of a long multiplication.
        owners: list[dict | None] = [
            row[0] if row[0]["text"] in _SUM_SIGNS else None for row in rows
        ]
        for c in signs_alone:
            below = [
                i for i, row in enumerate(rows)
                if row[0]["bottom"] > (c["top"] + c["bottom"]) / 2 + 0.3 * c["size"]
            ]
            place = below[0] if below else len(rows) - 1
            if owners[place]:
                break
            owners[place] = c
            rows[place] = [c] + rows[place]
        else:
            place = -1
        upper = [c for c in owners[: len(rows) - answers] if c]
        lower = [c for c in owners[len(rows) - answers:] if c]
        if place >= 0 or not upper:
            continue
        # A long division takes away again and again.
        division = len(signs_alone) > 1 and all(c["text"] not in "+\u00d7" for c in upper + lower)
        if not division and (
            len(upper) != 1 or len(lower) > 1
            or (lower and (upper[0]["text"] != "\u00d7" or lower[0]["text"] != "+"))
        ):
            continue
        operation = upper[0]

        shift: dict[int, float] = {}

        def centre(c: dict) -> float:
            return (c["x0"] + c["x1"]) / 2 + shift.get(id(c), 0.0)

        steps = [centre(b) - centre(a) for row in numbers for a, b in zip(row, row[1:])]
        pitch = min(steps)
        digits = [c for row in numbers for c in row]
        if right - left > max(map(centre, digits)) - min(map(centre, digits)) + 3 * pitch + 6:
            continue

        def column_places() -> list[float]:
            """Columns: every digit within a third of a step from the others in it."""
            columns: list[list[float]] = []
            for c in sorted(digits, key=centre):
                if columns and centre(c) - columns[-1][0] < 0.35 * pitch:
                    columns[-1].append(centre(c))
                else:
                    columns.append([centre(c)])
            return [sum(column) / len(column) for column in columns]

        def crowded(places: list[float]) -> bool:
            return any(b - a < 0.65 * pitch for a, b in zip(places, places[1:]))

        places = column_places()
        if crowded(places):
            # Whole numbers set centred, their digits half a column apart, are
            # put under one another by their units. With blanks or gaps it is a
            # table or an axis, and no news.
            if len(rows) - answers != 2 or max(steps) >= 1.5 * pitch or not all(
                c["text"].isdigit() for c in digits
            ):
                continue
            middles = [(centre(row[0]) + centre(row[-1])) / 2 for row in numbers]
            if max(middles) - min(middles) < 0.25 * pitch and not any(
                c["text"] in ".," for row in rows for c in row
            ):
                units = max(centre(row[-1]) for row in numbers)
                for row in numbers:
                    shift.update(dict.fromkeys(map(id, row), units - centre(row[-1])))
                places = column_places()
            if crowded(places):
                _left_sums[0] += 1
                continue
        spans = [
            [min(range(len(places)), key=lambda i: abs(places[i] - centre(c))) for c in row]
            for row in numbers
        ]
        if any(span != list(range(span[0], span[0] + len(span))) for span in spans):
            continue  # A gap in a number: the marks along an axis.
        if max(b - a for a, b in zip(places, places[1:])) > 2.5 * pitch:
            continue
        if any(
            centre(row[0]) < centre(operation) + 0.35 * pitch
            for row in numbers[: len(rows) - answers]
        ):
            continue  # A number under the sign: the side of an operation table.
        if not squared and sum(id(c) in boxed for c in digits) > 0.5 * len(digits):
            continue  # A grid with numbers in it, on a page of other things.
        # A step of a long division: a rule over its first number, or more than
        # two numbers above the rule of a subtraction, or one below it.
        roof = min(c["top"] for c in rows[0])
        if (
            division
            # A digit further along the line: the number is wider than was read.
            or any(
                c["text"].isdigit() and id(c) not in {id(m) for m in row}
                and abs(c["bottom"] - row[-1]["bottom"]) < 0.25 * c["size"]
                and (0 <= c["x0"] - row[-1]["x1"] < 2 * pitch or 0 <= row[0]["x0"] - c["x1"] < 2 * pitch)
                for row in numbers for c in ink
            )
            or (answers > 1 and operation["text"] != "\u00d7")
            or (operation["text"] not in "+\u00d7" and len(rows) - answers > 2)
            or any(
                -0.6 * operation["size"] < s["top"] - roof < 0.3 * operation["size"]
                and s["x0"] < right and s["x1"] > left
                for other in rules if other is not pieces for s in other
            )
        ):
            _left_sums[0] += 1
            continue
        cells: list[list[str]] = []
        for row in rows:
            line = [""] * (len(places) + 1)
            at = 0
            for c in row:
                if _is_sum_digit(c) or c["text"] in _SUM_SIGNS:
                    near = min(range(len(places)), key=lambda i: abs(places[i] - centre(c)))
                    # A sign has a column of its own unless it stands over a digit.
                    at = near + 1
                    if c["text"] in _SUM_SIGNS and abs(places[near] - centre(c)) > 0.35 * pitch:
                        at = 0
                line[at] += "_" if c["text"] in _BLANK_DIGITS else c["text"]
            cells.append(line)
        if not any(line[0] for line in cells):
            cells = [line[1:] for line in cells]
        if len(_column_sums) >= _COLUMN_SUM_COUNT:
            break
        members = [c for row in rows for c in row]
        first = next(c for row in rows for c in row if "shapes" not in c and "picture" not in c)
        shown.update(id(c["picture"]) for c in members if "picture" in c)
        drawn.update(id(shape) for c in members for shape in c.get("shapes", []))
        marks.append({
            **first, "text": chr(_COLUMN_SUM_FIRST + len(_column_sums)),
            "x1": first["x0"] + first["size"] / 2,
            "width": first["size"] / 2, "adv": first["size"] / 2,
        })
        _column_sums.append(cells)
        _column_sum_areas.append((
            min(c["x0"] for c in members), min(c["top"] for c in members),
            max(c["x1"] for c in members), max(c["bottom"] for c in members),
        ))
        _lifted_sizes.extend(c["size"] for c in members)
        if operation["text"] == "+" and any(
            other is not pieces and rows[0][0]["bottom"] < other[0]["top"] < y - operation["size"]
            and other[0]["x0"] < right and other[-1]["x1"] > left
            for other in rules
        ):
            # A long multiplication whose `\u00d7` is a picture, so it is missing.
            _left_sums[0] += 1
        used.update(id(c) for c in members)
        top, bottom = min(c["top"] for c in members), max(c["bottom"] for c in members)
        start, end = min(c["x0"] for c in members), max(c["x1"] for c in members)
        # The spaces between the digits, and every rule of the sum.
        used.update(
            id(c) for c in page.chars
            if not c["text"].strip()
            and start - 1 < centre(c) < end + 1 and top < (c["top"] + c["bottom"]) / 2 < bottom
        )
        drawn.update(
            id(s) for kind in ("rect", "line", "curve") for s in page.objects.get(kind, [])
            if min(s["x1"] - s["x0"], s["bottom"] - s["top"]) < 3.5
            and top - 0.5 * pitch < s["top"] and s["bottom"] < bottom + 0.5 * pitch
            and start - pitch < s["x0"] and s["x1"] < end + pitch
        )
    if not marks:
        return False
    page.objects["char"] = [c for c in page.chars if id(c) not in used] + marks
    for kind in ("rect", "line", "curve"):
        if kind in page.objects:
            page.objects[kind] = [s for s in page.objects[kind] if id(s) not in drawn]
    if shown:
        page.objects["image"] = [i for i in page.objects["image"] if id(i) not in shown]
    page.flush_cache(["_rect_edges", "_curve_edges", "_edges"])
    return True


def _close_exercise_gaps(page: Any) -> None:
    """
    Widens the signs of an exercise up to the numbers beside them. The room
    around `=` is the same down a sheet of exercises, and was taken for the
    space between two columns: `5\u00b3` and `= [ ]` came out in two cells.
    """
    ink = [c for c in page.chars if c["text"].strip() and _is_level(c)]
    walls = [
        s for kind in ("rect", "line", "curve") for s in page.objects.get(kind, [])
        if s["x1"] - s["x0"] < 2 and s["bottom"] - s["top"] > 6
    ]
    # A real table may have a column of signs: its rules are walls.
    rows: dict[int, list[dict]] = {}
    for c in ink:
        rows.setdefault(round((c["top"] + c["bottom"]) / 8), []).append(c)

    def is_term(c: dict, strict: bool) -> bool:
        first = c["text"][0]
        return (
            first.isdigit() or first in "\u2610\u25ef()^\u00b0\u221a\u2220" or first in _RAISED_SIGNS
            or not strict and bool(re.match("[A-Za-z\u0391-\u03c9.\u2026]", first))
        )

    for sign in ink:
        if sign["text"] not in "+=<>\u2264\u2265\u2260\u00d7\u00f7\u00b7\u22c5\u2219\u2212\u2013-:\u2236":
            continue
        size, middle = sign["size"], (sign["top"] + sign["bottom"]) / 2
        level = [
            c for key in (-1, 0, 1) for c in rows.get(round((sign["top"] + sign["bottom"]) / 8) + key, [])
            if c is not sign and abs((c["top"] + c["bottom"]) / 2 - middle) < 0.35 * size
            and max(c["x0"] - sign["x1"], sign["x0"] - c["x1"]) < 2 * size
        ]
        before = max((c for c in level if c["x0"] < sign["x0"]), key=lambda c: c["x1"], default=None)
        after = min((c for c in level if c["x0"] > sign["x0"]), key=lambda c: c["x0"], default=None)
        strict = sign["text"] in "\u2013-:"
        sides = [c is not None and is_term(c, strict) for c in (before, after)]
        if not (all(sides) or sides[0] and sign["text"] == "="):
            continue
        for side, c in zip(("x0", "x1"), (before, after)):
            if not c or not is_term(c, strict):
                continue
            edge = c["x1"] + 0.25 * size if side == "x0" else c["x0"] - 0.25 * size
            wide = sign["x0"] - edge if side == "x0" else edge - sign["x1"]
            if wide > 0 and not any(
                min(edge, sign[side]) - 0.3 * size < w["x0"] < max(edge, sign[side]) + 0.3 * size
                and w["top"] < middle < w["bottom"]
                for w in walls
            ):
                sign[side] = edge


def _level_item_letters(page: Any) -> None:
    """
    Puts the letter of an item (`\u05d0.`) on the level of the exercise left of it.
    They are separate pieces of the page, a point apart, and the letters came
    out as a line of their own: four letters under four exercises, those in the
    opposite order.
    """
    ink = [c for c in page.chars if c["text"].strip() and _is_level(c)]
    marks = "\u2610\u25ef^" + _FRACTION_SLASH + _RAISED_SIGNS
    signs = [c for c in ink if c["text"].isdigit() or c["text"][0] in "=)" + marks]
    if not any(c["text"][0] in marks for c in signs):
        return

    def beside(c: dict, reach: float) -> list[dict]:
        return [
            o for o in ink
            if o is not c and abs((o["top"] + o["bottom"] - c["top"] - c["bottom"]) / 2) < 0.4 * c["size"]
            and max(o["x0"] - c["x1"], c["x0"] - o["x1"]) < reach * c["size"]
        ]

    for letter in ink:
        if not re.fullmatch("[\u05d0-\u05ea]", letter["text"]):
            continue
        close = beside(letter, 0.4)
        if len(close) != 1 or close[0]["text"] not in ".)":
            continue
        left = [o for o in beside(letter, 12) if o["x1"] < close[0]["x0"] + 1]
        nearest = max(left, key=lambda o: o["x1"], default=None)
        if nearest is None or not any(nearest is sign for sign in signs):
            continue
        step = nearest["bottom"] - letter["bottom"]
        if not 0.2 < abs(step) < 0.4 * letter["size"]:
            continue
        for c in page.chars:
            if (
                abs(c["bottom"] - letter["bottom"]) < 0.5
                and max(c["x0"] - letter["x1"], letter["x0"] - c["x1"]) < 0.4 * letter["size"]
            ):
                for side in ("top", "bottom", "doctop"):
                    if side in c:
                        c[side] += step


def _boxes_of_lines(page: Any) -> list[dict]:
    """The boxes drawn as four lines, as Word's equation editor draws them."""
    seen = [
        s for s in page.objects.get("line", []) if not _is_white(s.get("stroking_color"))
    ]
    flat = [s for s in seen if s["bottom"] - s["top"] < 0.6 and 6 < s["x1"] - s["x0"] < 200]
    upright = sorted(
        (s for s in seen if s["x1"] - s["x0"] < 0.6 and 6 < s["bottom"] - s["top"] < 60), key=lambda s: s["x0"]
    )
    boxes = []
    for i, left in enumerate(upright):
        for right in upright[i + 1 :]:
            if right["x0"] - left["x0"] < 6 or abs(right["top"] - left["top"]) > 1.5 or abs(right["bottom"] - left["bottom"]) > 1.5:
                continue
            sides = [
                next((f for f in flat if abs(f["x0"] - left["x0"]) < 2 and abs(f["x1"] - right["x0"]) < 2 and abs(f["top"] - y) < 2), None)
                for y in (left["top"], left["bottom"])
            ]
            if all(sides):
                boxes.append({
                    **left, "x1": right["x0"], "stroke": True, "fill": False, "shapes": [left, right, *sides],
                })
            break
    return boxes


def _write_blank_powers(page: Any, boxes: list[dict]) -> list[dict]:
    """
    Writes the small boxes raised beside a number (`4³ = 2^[ ]`), and a raised
    number beside a box (`[ ]² = 49`) as a power. Returns the boxes written.
    """
    ink = [c for c in page.chars if c["text"].strip() and _is_level(c)]
    signs = [c for c in ink if c["text"] in "=\u00b7\u22c5\u2219\u00d7:+\u2212"]
    written, blanks = [], []
    for box in boxes:
        height = box["bottom"] - box["top"]
        for base in ink:
            size = base["size"]
            if (
                (base["text"].isdigit() or base["text"] == ")" or re.fullmatch("[a-z]", base["text"]))
                and 0.4 * size < height < 0.9 * size and box["x1"] - box["x0"] < size
                and -0.2 * size < box["x0"] - base["x1"] < 0.35 * size
                and 0.25 * size < base["bottom"] - box["bottom"] < 0.9 * size
                and any(abs(s["bottom"] - base["bottom"]) < 0.4 * size and abs(s["x0"] - box["x1"]) < 5 * size for s in signs)
                and not any(_centre_in(c, box["x0"], box["top"], box["x1"], box["bottom"]) for c in ink)
            ):
                blanks.append({**base, "text": "^\u2610", "x0": box["x0"], "x1": box["x1"], "width": box["x1"] - box["x0"]})
                written.append(box)
                break
    if blanks:
        page.objects["char"] = page.chars + blanks
    return written


def _write_blank_rules(page: Any) -> bool:
    """
    Writes the line to fill in of an exercise (`5x = ____ + 2`) where it is drawn
    and not typed: it came out as `5x = + 2`. It lies at the foot of a sign of
    arithmetic and beside it, with nothing on it or under it, and touches no
    other line. Returns whether there was one.
    """
    ink = [c for c in page.chars if c["text"].strip() and _is_level(c)]
    signs = [c for c in ink if c["text"] in "=+\u00d7\u00f7\u2212\u00b7\u22c5<>"]
    if not signs:
        return False
    shapes = [s for kind in ("rect", "line", "curve") for s in page.objects.get(kind, [])]
    added: list[dict] = []
    for rule in shapes:
        width, y = rule["x1"] - rule["x0"], (rule["top"] + rule["bottom"]) / 2
        if rule["bottom"] - rule["top"] > 1.6 or not 8 < width < 110:
            continue
        beside = [
            c for c in signs
            if -0.35 * c["size"] < y - c["bottom"] < 0.25 * c["size"] and width > 1.1 * c["size"]
            and -1 < max(rule["x0"] - c["x1"], c["x0"] - rule["x1"]) < 1.3 * c["size"]
        ]
        if not beside:
            continue
        model = beside[0]
        size = model["size"]
        if any(
            rule["x0"] - 1 < (c["x0"] + c["x1"]) / 2 < rule["x1"] + 1 and y - 1.1 * size < (c["top"] + c["bottom"]) / 2 < y + 1.1 * size
            for c in ink
        ) or not any(
            c["text"].isalnum() and abs(c["bottom"] - model["bottom"]) < 0.3 * size
            and max(c["x0"] - model["x1"], model["x0"] - c["x1"]) < 1.5 * size and not "\u05d0" <= c["text"] <= "\u05ea"
            for c in ink
        ):
            continue
        if any(
            other is not rule and other["x0"] < rule["x1"] + 1 and other["x1"] > rule["x0"] - 1
            and other["top"] < y + 1.5 and other["bottom"] > y - 1.5
            and not (abs(other["x0"] - rule["x0"]) < 1 and abs(other["x1"] - rule["x1"]) < 1)
            and not (other["x0"] < rule["x0"] - 5 and other["x1"] > rule["x1"] + 5 and other["bottom"] - other["top"] > 2 * size)
            for other in shapes
        ) or any(abs(a["x0"] - rule["x0"]) < 3 and abs(a["bottom"] - model["bottom"]) < 2 for a in added):
            continue
        added.append(
            {**model, "text": "____", "x0": rule["x0"] + 0.5, "x1": rule["x1"] - 0.5,
             "width": width - 1, "adv": width - 1, "_rule": rule}
        )
    if not added:
        return False
    drawn = {id(a.pop("_rule")) for a in added}
    page.objects["char"] = [
        c for c in page.chars
        # the spaces that were underlined
        if c["text"].strip() or not any(
            a["x0"] - 1 < (c["x0"] + c["x1"]) / 2 < a["x1"] + 1 and abs(c["bottom"] - a["bottom"]) < a["size"] for a in added
        )
    ] + added
    for kind in ("rect", "line", "curve"):
        if kind in page.objects:
            page.objects[kind] = [s for s in page.objects[kind] if id(s) not in drawn]
    page.flush_cache(["_rect_edges", "_curve_edges", "_edges"])
    return True


def _write_blank_boxes(page: Any) -> bool:
    """
    Writes the empty boxes of exercises (`32 = [ ] \u00d7 5 + [ ]`) as characters.
    A box is drawn, not typed, so the exercise lost its blanks and with them
    its sense: `32 = \u00d7 5 +`. A box counts when it is empty, stands apart from
    other boxes (a table's cells and squared paper touch) and has a sign of
    arithmetic right beside it on its own level, or a number on both sides. A
    number on one side is the length of a rectangle's side.
    Returns whether there was one.
    """
    ink = [c for c in page.chars if c["text"].strip() and _is_level(c)]
    near = [c for c in ink if c["text"] in "0123456789+-\u2212\u2013\u00d7\u00f7:=<>"]
    if not near:
        return False
    boxes: dict[tuple, dict] = {}
    for kind in ("rect", "curve"):
        for shape in page.objects.get(kind, []):
            width, height = shape["x1"] - shape["x0"], shape["bottom"] - shape["top"]
            seen = (shape.get("stroke") and not _is_white(shape.get("stroking_color"))) or (
                shape.get("fill") and not _is_white(shape.get("non_stroking_color"))
            )
            if kind == "curve" and seen and width and height:
                # A box or a circle, not a leaf of a watermark: every point of
                # its outline is far from the middle.
                around = [
                    (abs(2 * (x - shape["x0"]) / width - 1), abs(2 * (y - shape["top"]) / height - 1))
                    for x, y in shape.get("pts", [])
                ]
                seen = len(around) >= 4 and all(0.95 < x * x + y * y < 2.3 for x, y in around) and (
                    0.8 < width / height < 1.25 or any(min(x, y) > 0.75 for x, y in around)
                )
                shape["round"] = seen and not any(min(x, y) > 0.8 for x, y in around)
            if seen and 8 < height < 60 and 0.6 * height < width < 9 * height:
                key = tuple(round(shape[side] / 3) for side in ("x0", "top", "x1", "bottom"))
                boxes.setdefault(key, {**shape, "shapes": []})["shapes"].append(shape)
    for box in _boxes_of_lines(page):
        key = tuple(round(box[side] / 3) for side in ("x0", "top", "x1", "bottom"))
        boxes.setdefault(key, box)
    raised = _write_blank_powers(page, list(boxes.values()))
    boxes = {key: box for key, box in boxes.items() if not any(box is other for other in raised)}
    if raised:
        ink = [c for c in page.chars if c["text"].strip() and _is_level(c)]
    found = []
    waiting = []
    sides = {id(shape) for box in [*raised, *boxes.values()] for shape in box["shapes"]}
    bars = [
        s for kind in ("rect", "line", "curve") for s in page.objects.get(kind, [])
        if s["bottom"] - s["top"] < 2.5 and 6 < s["x1"] - s["x0"] < 80 and id(s) not in sides
    ]
    for box in boxes.values():
        x0, top, x1, bottom = box["x0"], box["top"], box["x1"], box["bottom"]
        if any(_centre_in(c, x0, top, x1, bottom) for c in ink):
            continue
        if any(
            other is not box
            and other["x0"] < x1 + 1.5 and other["x1"] > x0 - 1.5
            and other["top"] < bottom + 1.5 and other["bottom"] > top - 1.5
            and not (abs(other["x0"] - x0) < 3 and abs(other["x1"] - x1) < 3 and abs(other["top"] - top) < 3)
            for other in boxes.values()
        ):
            continue
        level = [
            c for c in near
            if top < (c["top"] + c["bottom"]) / 2 < bottom
            and 0.7 * c["size"] < bottom - top < 3.5 * c["size"]
            and max(c["x0"] - x1, x0 - c["x1"]) < 1.45 * c["size"]
        ]
        # A power beside the box is not of its line.
        level = [c for c in level if c["size"] > 0.8 * max(d["size"] for d in level)]
        if any(
            bar["x0"] < x0 + 2 and bar["x1"] > x1 - 2 and bar["x1"] - bar["x0"] < 4 * (x1 - x0)
            and min(abs(bar["top"] - bottom), abs(top - bar["bottom"])) < 0.4 * (bottom - top)
            # Across the bar, another box or a digit.
            and any(
                bar["x0"] - 1 < (o["x0"] + o["x1"]) / 2 < bar["x1"] + 1
                and 0 < ((o["top"] + o["bottom"]) / 2 - bar["top"]) * (1 if bottom < bar["top"] + 2 else -1) < 1.3 * (bottom - top)
                for o in [*boxes.values(), *(c for c in ink if c["text"].isdigit())]
            )
            and any(
                c["text"] == "=" and abs((c["top"] + c["bottom"]) / 2 - bar["top"]) < 0.6 * c["size"]
                and -4 * c["size"] < c["x0"] - bar["x1"] and c["x1"] - bar["x0"] < 4 * c["size"]
                for c in near
            )
            for bar in bars
        ):
            _left_sums[0] += 1  # The half of a fraction: `[ ]/[ ]` is not written yet.
        elif any(
            c["text"] in "+=<>\u00d7\u00f7\u2212" or (
                # `the area: [ ]` is no exercise, `56 : [ ]` is.
                c["text"] in ":-\u2013" and any(
                    d["text"].isdigit() and abs(d["bottom"] - c["bottom"]) < 0.3 * c["size"]
                    and max(d["x0"] - c["x1"], c["x0"] - d["x1"]) < c["size"]
                    for d in near
                )
            )
            for c in level
        ) or (
            any(c["text"].isdigit() and c["x1"] <= x0 + 1 for c in level)
            and any(c["text"].isdigit() and c["x0"] >= x1 - 1 for c in level)
        ):
            found.append((box, min(level, key=lambda c: max(c["x0"] - x1, x0 - c["x1"]))))
        else:
            waiting.append(box)
    # `[ ] O [ ] = 3`: a box beside one that counts, with nothing or a comma or a
    # point between them, is of the same exercise.
    grown = True
    while grown:
        grown = False
        for box in list(waiting):
            for other, model in found:
                left, right = sorted((box, other), key=lambda b: b["x0"])
                if (
                    -1 < right["x0"] - left["x1"] < 1.6 * model["size"]
                    and abs(box["top"] + box["bottom"] - other["top"] - other["bottom"]) < model["size"]
                    and box["bottom"] - box["top"] < 3.5 * model["size"]
                ):
                    found.append((box, model))
                    waiting.remove(box)
                    grown = True
                    break
    # The fill and the outline of one box may differ by a point.
    kept: list[tuple[dict, dict]] = []
    for box, model in found:
        if not any(_overlap_share(box, other) > 0.6 for other, _ in kept):
            kept.append((box, model))
    drawn = {id(shape) for box in [*raised, *(box for box, _model in found)] for shape in box["shapes"]}
    for kind in ("rect", "curve", "line"):
        if kind in page.objects and drawn:
            page.objects[kind] = [s for s in page.objects[kind] if id(s) not in drawn]
    page.flush_cache(["_rect_edges", "_curve_edges", "_edges"])
    if not kept:
        return bool(raised)
    blanks = [
        {
            **model, "text": "\u25ef" if box.get("round") else "\u2610", "x0": box["x0"] + 1, "x1": box["x1"] - 1,
            "width": box["x1"] - box["x0"] - 2, "adv": box["x1"] - box["x0"] - 2,
        }
        for box, model in kept
    ]
    for blank in blanks:
        # `[ ]² = 49`
        middle = (blank["top"] + blank["bottom"]) / 2
        for c in ink:
            if (
                c["text"] in _RAISED and c["size"] < 0.85 * blank["size"] and c["bottom"] < middle + 0.25 * blank["size"]
                and c["top"] > middle - 1.6 * blank["size"] and -1 < c["x0"] - blank["x1"] < 0.4 * blank["size"]
            ):
                c["text"] = _RAISED[c["text"]]
                c["size"] = blank["size"]
                _move_to(c, blank["top"], blank["bottom"])
    page.objects["char"] = page.chars + blanks
    # The pieces of one exercise are text boxes placed by hand, a few points up
    # or down: put on one level, or each would be a line of its own.
    pieces = [c for c in ink if not c["text"].isalpha()] + blanks
    settled: set[int] = set()
    for blank in blanks:
        if id(blank) in settled:
            continue
        settled.add(id(blank))
        size, middle = blank["size"], (blank["top"] + blank["bottom"]) / 2
        row = [blank]
        while True:
            left, right = min(c["x0"] for c in row), max(c["x1"] for c in row)
            more = [
                c for c in pieces
                if id(c) not in settled and abs((c["top"] + c["bottom"]) / 2 - middle) < 0.45 * size
                and max(c["x0"] - right, left - c["x1"]) < 1.5 * size
            ]
            if not more:
                break
            settled.update(map(id, more))
            row += more
        spaces = [
            c for c in page.chars
            if not c["text"].strip() and left - size < c["x0"] < right + size
            and abs((c["top"] + c["bottom"]) / 2 - middle) < 0.45 * size
        ]
        # The room around the boxes is the same down a whole sheet, and would be
        # taken for the space between two columns.
        row.sort(key=lambda c: c["x0"])
        for before, after in zip(row, row[1:]):
            room = after["x0"] - before["x1"] - 0.3 * size
            if room > 0 and after["text"] in "\u2610\u25ef":
                after["x0"] -= room
            elif room > 0 and before["text"] in "\u2610\u25ef":
                before["x1"] += room
        bottom = blank["bottom"]
        for c in row + spaces:
            step = bottom - c["bottom"]
            for side in ("top", "bottom", "doctop"):
                if side in c:
                    c[side] += step
            for side in ("y0", "y1"):
                if side in c:
                    c[side] -= step
    return True


def _sums_without_sign(page: Any) -> int:
    """
    How many times two whole numbers stand right-aligned over a rule of their
    own width, with no operation sign: an exercise whose sign was forgotten or
    is said in words. A rule that meets another line is the border of a table.
    """
    ink = [c for c in page.chars if c["text"].strip() and c.get("upright", True)]
    lines = [
        (s["x0"], s["x1"], s["top"], s["bottom"])
        for kind in ("rect", "line", "curve") for s in page.objects.get(kind, [])
        if min(s["x1"] - s["x0"], s["bottom"] - s["top"]) < 3.5
    ]
    found = 0
    for y, left, right in _joined_lines(page, False):
        if not 10 < right - left < 200:
            continue
        near = [c for c in ink if left - 60 < c["x1"] and c["x0"] < right + 60 and 0 < y - c["bottom"] + 6 < 80]
        rows: list[list[dict]] = []
        edge = y
        while len(rows) < 3:
            above = [
                c for c in near
                if left - 2 < (c["x0"] + c["x1"]) / 2 < right + 2 and (c["top"] + c["bottom"]) / 2 < edge
            ]
            if not above:
                break
            level = max(above, key=lambda c: c["top"] + c["bottom"])
            if edge - (level["top"] + level["bottom"]) / 2 > 1.7 * level["size"]:
                break
            size = level["size"]
            row = sorted(
                (c for c in near if abs(c["bottom"] - level["bottom"]) < 0.25 * size
                 and left - 2 * size < c["x1"] and c["x0"] < right + 2 * size),
                key=lambda c: c["x0"],
            )
            if not all(_is_sum_digit(c) for c in row):
                rows = []
                break
            rows.append(row)
            edge = (level["top"] + level["bottom"]) / 2 - 0.3 * size
        if len(rows) != 2 or min(map(len, rows)) < 2 or max(map(len, rows)) > 7:
            continue
        size = rows[0][0]["size"]
        start, end = min(r[0]["x0"] for r in rows), max(r[-1]["x1"] for r in rows)
        steps = [b["x0"] - a["x0"] for r in rows for a, b in zip(r, r[1:])]
        if max(steps) > 1.6 * min(steps) or abs(rows[0][-1]["x1"] - rows[1][-1]["x1"]) > 0.35 * min(steps):
            continue
        if right - left > end - start + 2.5 * size or start < left - size or end > right + size:
            continue
        top = min(c["top"] for c in rows[-1]) - size
        if any(
            a < right + 3 and b > left - 3 and up < y + 3 and low > top
            and not (left - 1 <= a and b <= right + 1 and abs(up - y) < 3)
            for a, b, up, low in lines
        ):
            continue
        found += 1
    return found


def _unaligned_sums(page: Any, ruled: bool = True) -> int:
    """
    How many sums in columns are still on the page after `_lift_column_sums`:
    a number, and close below it, ending under its end, a sign and a number,
    with nothing else on either line nearby and a rule below them. They come
    out as lines of text, without their columns. With `ruled` false, those
    that have no rule below them.
    """
    ink = [c for c in page.chars if c["text"].strip() and c.get("upright", True)]
    rules = [
        s for kind in ("rect", "line", "curve") for s in page.objects.get(kind, [])
        if s["bottom"] - s["top"] < 2 and s["x1"] - s["x0"] > 3
    ]
    by_line: dict[int, list[dict]] = {}
    for c in ink:
        by_line.setdefault(round(c["bottom"]), []).append(c)

    def level(bottom: float) -> list[dict]:
        near = [c for b in range(round(bottom) - 1, round(bottom) + 2) for c in by_line.get(b, [])]
        return sorted(near, key=lambda c: c["x0"])

    def run(line: list[dict], start: float, end: float, size: float) -> list[dict]:
        """What stands between `start` and `end`, and whatever touches it."""
        row = [c for c in line if start < (c["x0"] + c["x1"]) / 2 < end]
        if not row:
            return []
        for c in line:
            if row[-1]["x1"] - 1 <= c["x0"] < row[-1]["x1"] + 1.3 * size:
                row.append(c)
        for c in reversed(line):
            if row[0]["x0"] - 1.3 * size < c["x1"] <= row[0]["x0"] + 1:
                row.insert(0, c)
        return row

    found = 0
    for sign in ink:
        if sign["text"] not in _SUM_SIGNS:
            continue
        size = sign["size"]
        row = run(level(sign["bottom"]), sign["x0"] - 1, sign["x1"] + 2 * size, size)
        if not row or row[0] is not sign or not 3 <= len(row) <= 9:
            continue
        if not all(_is_sum_digit(c) or c["text"] in ".," for c in row[1:]):
            continue
        end = row[-1]["x1"]
        above = []
        for step in range(round(0.8 * size), round(2 * size) + 1):
            above = run(level(sign["bottom"] - step), sign["x1"] - 1, end + 0.5 * size, size)
            if above:
                break
        if (
            not 2 <= len(above) <= 8
            or not all(_is_sum_digit(c) or c["text"] in ".," for c in above)
            or abs(above[-1]["x1"] - end) > 0.7 * size
        ):
            continue
        if not ruled and any(
            # Beside a bullet, a label or another number it is a list or a
            # table of positive and negative numbers.
            c is not sign and not any(c is own for own in row + above)
            and sign["x0"] - 3 * size < c["x1"] and c["x0"] < end + 3 * size
            and above[0]["bottom"] - 2 * size < c["bottom"] < sign["bottom"] + 1.6 * size
            for c in ink
        ):
            continue
        width = end - min(sign["x0"], above[0]["x0"])
        if ruled == any(
            -2 < s["top"] - sign["bottom"] < size
            and s["x0"] < end - 0.3 * width and s["x1"] > end - 0.7 * width
            and s["x1"] - s["x0"] < width + 3 * size
            for s in rules
        ):
            found += 1
    return found


def _write_column_sums(text: str) -> str:
    """
    Puts the sums back as tables, their columns from left to right whatever
    the page's direction, as numbers are read. A sum inside a table's cell
    follows that table.
    """
    if not _COLUMN_SUM_RE.search(text):
        return text
    out: list[str] = []
    waiting: list[str] = []

    def release() -> None:
        for mark in waiting:
            index = ord(mark) - _COLUMN_SUM_FIRST
            if index < len(_column_sums):
                out.extend(["", _render_markdown_table(_column_sums[index]), ""])
        waiting.clear()

    for line in text.split("\n"):
        in_table = line.lstrip().startswith("|")
        if not in_table:
            release()
        found = _COLUMN_SUM_RE.findall(line)
        if found:
            waiting.extend(found)
            line = _COLUMN_SUM_RE.sub("", line).rstrip()
            if not line.strip(" #*"):
                release()
                continue
        out.append(line)
        if not in_table:
            release()
    release()
    return "\n".join(out)


def _align_mixed_size_baselines(page: Any) -> None:
    """
    Gives the characters of one baseline one common top and bottom, when they
    are set in more than one size. A title with a large first letter on each
    word has the large letters' tops well above the small ones, and a line is
    found by the tops: the large letters came out as a line of their own, the
    rest as another, both read backwards.

    Only a baseline whose tops differ by over 2.5 points is touched; text in
    one size, and superscripts (their own baseline), are left as they are.
    A blank is not a size of its own: the large space Word leaves at the end of
    a paragraph lifted half of its line, and `הממוצע` came out as `מוצע` on one
    line and `המ` on the next.
    """
    by_baseline: dict[tuple[int, int], list[dict]] = {}
    for c in page.chars:
        if not c.get("upright", True):
            continue
        try:
            baseline = round(c["matrix"][5])
        except (KeyError, IndexError, TypeError):
            continue
        by_baseline.setdefault((baseline, round(c["x0"] / 400)), []).append(c)
    for group in by_baseline.values():
        letters = [c for c in group if c["text"].strip()]
        if len({round(c["size"]) for c in letters}) < 2:
            continue
        top = min(c["top"] for c in letters)
        if max(c["top"] for c in letters) - top <= 2.5:
            continue
        bottom = max(c["bottom"] for c in group)
        for c in group:
            c["doctop"] += top - c["top"]
            c["top"] = top
            c["bottom"] = bottom


_SUM_CHUNK_RE = re.compile(r"(?:(?<![A-Za-z])[A-Za-z](?![A-Za-z])|[^\u0590-\u05ffA-Za-z\n|\[\]])+")


def _turn_sum_brackets(text: str) -> str:
    """`3)4x - 5(` for `3(4x - 5)`: an exercise stored with every bracket mirrored."""

    def turn(match: "re.Match[str]") -> str:
        chunk = match.group(0)
        if not re.search(r"\w\)[\w\u2212\u2013-]", chunk) or not re.search(r"[\w" + _RAISED_SIGNS + r"]\([=+\s\d\u2212\u2013-]?", chunk):
            return chunk
        if re.search(r"\)\s|\s\(", chunk) or not _EXERCISE_SIGN_RE.search(chunk) and "=" not in chunk:
            return chunk
        if re.search("[\u05d0-\u05ea]", match.string[: match.start()][-1:]):
            return chunk
        depth = 0
        for sign in chunk:
            depth += (sign == ")") - (sign == "(")
            if depth < 0:
                return chunk
        return chunk if depth else chunk.translate({40: ")", 41: "("})

    if ")" not in text:
        return text
    # One equation at a time: those beside it may be the right way round.
    return re.sub(r"[^\s|]+", lambda m: _SUM_CHUNK_RE.sub(turn, m.group(0)), text)


def _swap_reversed_brackets(text: str) -> str:
    """
    The text with the brackets of a Latin line turned the right way round where
    they are reversed: `)2000(` for `(2000)`. A Latin reference set inside
    right-to-left text can come with its brackets mirrored in the file itself,
    which nothing about the letters corrects.

    Only a line with no Hebrew letters. Brackets that pair up normally are
    left alone; what is left over, a closer that opens nothing and an opener
    that closes nothing, is a reversed pair when the leftovers alternate
    closer, opener, closer, opener. A list marker (`1)`) leaves one closer on
    its own and stays.
    """
    out = []
    for line in _turn_sum_brackets(text).split("\n"):
        if _RTL_CHAR_PATTERN.search(line) or ")" not in line:
            out.append(line)
            continue
        chars = list(line)
        for opener, closer in (("(", ")"), ("[", "]")):
            stack: list[int] = []
            leftovers: list[int] = []
            for i, ch in enumerate(chars):
                if ch == opener:
                    stack.append(i)
                elif ch == closer:
                    if stack:
                        stack.pop()
                    else:
                        leftovers.append(i)
            leftovers = sorted(leftovers + stack)
            if len(leftovers) >= 2 and len(leftovers) % 2 == 0 and all(
                chars[i] == (closer if k % 2 == 0 else opener)
                for k, i in enumerate(leftovers)
            ):
                for i in leftovers:
                    chars[i] = opener if chars[i] == closer else closer
        out.append("".join(chars))
    return "\n".join(out)


def _drop_overlapped_spaces(page: Any) -> Any:
    """
    Returns the page without space characters that sit inside another
    character's box.

    InDesign writes the space that ended a line of right-to-left text (the
    one the line was broken at) on top of the line's last letter, which is
    its leftmost. Read by position, that space lands between the last two
    letters and splits the word: `רק` came out as `ר ק`, `שמורידה` as
    `שמוריד ה`. A space has no extent of its own to protect, so one lying
    inside a letter is not a word gap. "Inside" is 80% of its width: measured
    on six documents, spaces are either under 30% covered (22,000 real ones)
    or over 80% (the stray ones), with almost nothing between. Pages without such a space
    are returned untouched.
    """
    spaces = [c for c in page.chars if c["text"] == " "]
    if not spaces:
        return page
    letters_by_row: dict[int, list[dict]] = {}
    for c in page.chars:
        if c["text"].strip():
            letters_by_row.setdefault(round(c["top"] / 4), []).append(c)
    overlapped: set[tuple[float, float]] = set()
    for space in spaces:
        width = space["x1"] - space["x0"]
        row = round(space["top"] / 4)
        same_line = [
            letter
            for near in range(row - 3, row + 4)
            for letter in letters_by_row.get(near, ())
            if letter["top"] < space["bottom"] and letter["bottom"] > space["top"]
        ]
        if width > 0:
            # By ONE letter. Adding up the letters on both sides was tried
            # and removed real word gaps in a font whose letter boxes are
            # wider than its glyphs (`הבעתעמדהאישית`).
            is_overlapped = any(
                min(space["x1"], c["x1"]) - max(space["x0"], c["x0"]) >= 0.8 * width
                for c in same_line
            )
        else:
            is_overlapped = any(
                c["x0"] - 0.5 <= space["x0"] <= c["x1"] + 0.5 for c in same_line
            )
        if is_overlapped:
            overlapped.add((space["x0"], space["top"]))
    if not overlapped:
        return page
    return page.filter(
        lambda obj: not (
            obj.get("object_type") == "char"
            and obj.get("text") == " "
            and (obj["x0"], obj["top"]) in overlapped
        )
    )


def _detect_sidebar_gutter(
    region: Any,
    min_gap_pt: float = 20.0,
    min_chars: int = 80,
    min_lines: int = 5,
    max_baseline_match: float = 0.5,
    max_narrow_width_fraction: float = 0.4,
) -> tuple[float, float, str] | None:
    """
    Finds a narrow, independently-flowing column sitting off-centre -- a
    sidebar -- that `_detect_column_gutter` cannot see, and returns
    `(left_end_x, right_start_x, narrow_side)` with `narrow_side` being
    "left" or "right", or None.

    `_detect_column_gutter` only accepts a gap whose midpoint is in the
    middle half of the region, because that is where two-column body text
    puts its gutter. A real textbook put a teaching-note sidebar at the far
    left edge, with a clear 29pt gap whose midpoint sat at 23% of the page
    width -- two points outside the window -- so its lines were interleaved
    one by one with the story beside it.

    Simply widening that window would be wrong: an off-centre gap is also
    what a label/value layout or a table of contents looks like, and
    splitting those would separate every label from its value. What tells
    the two apart is baselines. In a label/value layout both sides share
    them, because each label sits on the same line as its value. A sidebar
    has its own font size and leading, so its lines mostly don't line up
    with the main text. The conditions, all required:

    - a gap of at least `min_gap_pt`, well above word spacing, with its
      midpoint within 10-90% of the region (the middle-half case is left
      to `_detect_column_gutter`);
    - a narrow side holding at least `min_chars` characters on at least
      `min_lines` distinct lines, no wider than `max_narrow_width_fraction`
      of the region -- so a page number or a one-line margin note never
      qualifies;
    - fewer than `max_baseline_match` of the narrow side's lines sharing a
      baseline (within 1.5pt) with a line on the other side.

    Checked against every Hebrew document in this project's regression set
    (about 320 pages) it never fires; in the textbook that motivated it, it
    fires on four pages, all genuine sidebars.
    """
    chars = region.chars
    if len(chars) < 2 * min_chars:
        return None

    region_x0, _top, region_x1, _bottom = region.bbox
    width = region_x1 - region_x0
    merged: list[tuple[float, float]] = []
    for x0, x1 in sorted((c["x0"], c["x1"]) for c in chars):
        if merged and x0 <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], x1))
        else:
            merged.append((x0, x1))

    best: tuple[float, float, float, str] | None = None  # (gap, prev_x1, next_x0, side)
    for (_prev_x0, prev_x1), (next_x0, _next_x1) in zip(merged, merged[1:]):
        gap = next_x0 - prev_x1
        mid = (prev_x1 + next_x0) / 2 - region_x0
        if gap < min_gap_pt or not (0.10 * width <= mid <= 0.90 * width):
            continue
        left = [c for c in chars if c["x1"] <= prev_x1 + 0.01]
        right = [c for c in chars if c["x0"] >= next_x0 - 0.01]
        if len(left) <= len(right):
            narrow, wide, side = left, right, "left"
        else:
            narrow, wide, side = right, left, "right"
        if len(narrow) < min_chars:
            continue
        narrow_width = max(c["x1"] for c in narrow) - min(c["x0"] for c in narrow)
        if narrow_width > max_narrow_width_fraction * width:
            continue
        narrow_lines = sorted({round(c["top"]) for c in narrow})
        if len(narrow_lines) < min_lines:
            continue
        wide_tops = sorted({round(c["top"], 1) for c in wide})
        shared = sum(
            1 for t in narrow_lines if any(abs(t - w) <= 1.5 for w in wide_tops)
        )
        if shared / len(narrow_lines) >= max_baseline_match:
            continue
        if best is None or gap > best[0]:
            best = (gap, prev_x1, next_x0, side)

    return (best[1], best[2], best[3]) if best else None


def _detect_row_bands(page: Any, min_gap_pt: float = 12.0) -> list[tuple[float, float]]:
    """
    Splits a page into horizontal bands by finding page-width-spanning
    vertical gaps -- projecting every character's y-range onto the
    y-axis regardless of x-position -- wider than ordinary line-spacing.
    This is the y-axis counterpart to `_detect_column_gutter`, and
    exists for the same reason: a page can mix layouts vertically (e.g.
    a full-width headline above a two-column body, or a two-column body
    interrupted by a full-width photo caption). Column-gutter detection
    that looks at the *whole* page at once fails on such pages, because
    a single full-width row anywhere is enough to defeat any gutter
    search spanning the full page height even though a clear gutter
    exists within, say, just the body region below the headline.

    Returns (top, bottom) y-ranges covering the whole page top-to-bottom
    (always at least one band, the whole page, when no qualifying gap
    is found or the page has no characters).

    Uses `page.bbox` rather than assuming the page's valid area starts
    at y=0 and ends at `page.height` -- a real document had a cover page
    whose CropBox origin sat above 0 (bbox top -7.8), where `page.height`
    (derived from the box's own height, 842.25) was numerically fine but
    a crop built from literal 0/page.height overshot the actual bottom
    edge (834.42) by that same offset, raising pdfplumber's
    out-of-bounds ValueError. That exception propagated out of the
    per-page loop in the caller and silently downgraded the *entire*
    document (all 145 pages, not just the one cover page) to the crude
    whole-document pdfminer fallback -- confirmed as the actual cause of
    a real document converting badly throughout, not a Hebrew-fix issue.
    """
    page_top, page_bottom = page.bbox[1], page.bbox[3]
    if not page.chars:
        return [(page_top, page_bottom)]

    intervals = sorted((c["top"], c["bottom"]) for c in page.chars)
    merged: list[tuple[float, float]] = []
    for top, bottom in intervals:
        if merged and top <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], bottom))
        else:
            merged.append((top, bottom))

    bands: list[tuple[float, float]] = []
    band_start = page_top
    for (_top0, bottom0), (top1, _bottom1) in zip(merged, merged[1:]):
        gap = top1 - bottom0
        if gap >= min_gap_pt:
            # Clamped to the page: text positioned below (or above) the page
            # edge makes the midpoint of a gap land off the page, and
            # pdfplumber refuses to crop outside it. That happened on 27 of
            # a 76-page travel planner's pages, each silently degrading to
            # plain extraction when it raised. A gap that clamps to nothing
            # is dropped, not turned into an empty band.
            band_end = min(max((bottom0 + top1) / 2, page_top), page_bottom)
            if band_end > band_start:
                bands.append((band_start, band_end))
                band_start = band_end
    if page_bottom > band_start or not bands:
        bands.append((band_start, page_bottom))
    return bands


# The page-wide tolerance, set by `_extract_plain_page_text` before it crops the
# page into bands and columns: a single band holds too few characters for
# `_word_gap_tolerance` to judge, and would fall back to the default.
_region_x_tolerance: list[float] = [3.0]


def _word_gap_tolerance(page: Any) -> float:
    """
    Returns the x_tolerance (pt) for reading words off this page: pdfplumber's
    default 3, or 1.5 when the page's word gaps are narrower than that.

    Some generators (Word exports among them) write no space character
    between words and leave only a gap of about 2.5-2.9pt at 11pt. pdfplumber
    joins characters closer than `x_tolerance`, so with the default 3 every
    such word gap was swallowed: whole lines came out as one word, and the
    Hebrew line fixer, seeing no word boundaries, reversed or garbled them.

    The lower value is used only when the page's letter gaps and word gaps
    are cleanly separated: nearly all neighbouring letters touch (gap under
    0.3pt), none sit in between (0.5-1.5pt), and a real population of gaps
    lies in 1.5-3pt (measured: 11,412 / 0 / 1,185 on the document that
    showed this). Letter-spaced headings, which put every gap in that range,
    fail the first test and keep the default.
    """
    forced = os.environ.get("MARKITDOWN_PDF_X_TOLERANCE")
    if forced:
        # Set by convert_driver's repair pass, which retries a document that
        # failed validation with other word-gap settings.
        try:
            return float(forced)
        except ValueError:
            pass
    rows: dict[int, list[dict]] = {}
    for c in page.chars:
        if c["text"].strip():
            rows.setdefault(round(c["top"]), []).append(c)
    touching = middle = narrow_word = 0
    for chars in rows.values():
        chars.sort(key=lambda c: c["x0"])
        for a, b in zip(chars, chars[1:]):
            gap = b["x0"] - a["x1"]
            if gap < 0.3:
                touching += 1
            elif gap < 0.5:
                pass
            elif gap < 1.5:
                middle += 1
            elif gap <= 3.0:
                narrow_word += 1
    if narrow_word >= 20 and middle * 10 <= narrow_word and touching >= 3 * narrow_word:
        return 1.5
    return 3.0


def _extract_column_zones_text(region: Any) -> str | None:
    """
    For a column that was itself split off a page (so it may hold two further
    columns) but shows no gutter of its own because something wider crosses
    it: a table spanning columns 1 and 2 of a three-column journal page hides
    their gutter from the whole-height test, and the two columns then came out
    interleaved line by line above the table. Cuts the region into row bands,
    reads each stretch of bands whose columns line up (`_join_column_bands`)
    as columns, and everything else as it is. None when the region has no
    such stretch, so a region without one is read exactly as before.
    """
    if _has_hebrew_letters(region.chars):
        return None
    bands = _detect_row_bands(region)
    if len(bands) < 2:
        return None
    zones = _join_column_bands(region, bands)
    x0, _top, x1, _bottom = region.bbox
    zone_regions = [region.crop((x0, t, x1, b)) for t, b in zones]
    if not any(_detect_column_gutter(r) is not None for r in zone_regions):
        return None
    texts = []
    for r in zone_regions:
        text = _extract_region_text(r, depth=0) if _detect_column_gutter(r) is not None else (
            r.extract_text(x_tolerance=_region_x_tolerance[0]) or ""
        ).strip()
        if text:
            texts.append(text)
    return "\n\n".join(texts) or None


def _only_item_marks(chars: list[dict]) -> bool:
    """Whether these characters are the numbers of a list (`\u05d0.` over `\u05d1.`):
    they belong to what stands beside them and are not a column of their own."""
    rows: dict[int, list[dict]] = {}
    for c in chars:
        if c["text"].strip():
            rows.setdefault(round(c["bottom"] / 6), []).append(c)
    marks = ["".join(c["text"] for c in sorted(row, key=lambda c: c["x0"])) for row in rows.values()]
    return bool(marks) and all(re.fullmatch("[.)]?[\u05d0-\u05ea][\"'\u05f3\u05f4\u05d0-\u05ea]{0,2}[.)]?", m) for m in marks)


def _extract_region_text(region: Any, depth: int = 0, max_depth: int = 2) -> str:
    """
    Extracts one region's (a page, or a crop of one) text, recursively
    splitting into columns wherever `_detect_column_gutter` finds a
    confident gutter within that region -- so a column that itself
    contains a further column split (seen in practice: a three-column
    page where the widest gutter only separates column 1 from columns
    2+3) still gets fully separated, not just the single widest split.
    `max_depth` bounds the recursion (2 levels = up to 4 columns) to
    avoid pathological over-splitting on noisy gutter detections.

    Each column is read via pdfplumber's own `extract_text()` on the
    cropped region -- reusing its line-grouping rather than
    reimplementing it -- and columns are joined in reading order:
    left-to-right, or right-to-left when the region's text is mostly Hebrew.

    A sidebar (`_detect_sidebar_gutter`) is split off only when there is
    no ordinary column gutter, and is the one exception to left-to-right:
    a sidebar is an aside to the main text, so the main column is emitted
    first and the sidebar after it, whichever side it sits on.
    """
    gutter = _detect_column_gutter(region) if depth < max_depth else None
    if gutter is not None and any(
        _only_item_marks([c for c in region.chars if (c["x0"] < gutter[0]) == left]) for left in (True, False)
    ):
        gutter = None
    sidebar = _detect_sidebar_gutter(region) if gutter is None and depth < max_depth else None
    if gutter is None and sidebar is None:
        if depth > 0:
            banded = _extract_column_zones_text(region)
            if banded is not None:
                return banded
        return (region.extract_text(x_tolerance=_region_x_tolerance[0]) or "").strip()

    narrow_side = None
    if gutter is not None:
        left_end, right_start = gutter
    else:
        left_end, right_start, narrow_side = sidebar  # type: ignore[misc]

    # `.bbox` is (x0, top, x1, bottom) in absolute page coordinates for
    # both a Page and a CroppedPage, and pdfplumber's `.crop()` always
    # expects absolute page coordinates too (even when called on an
    # already-cropped region) -- verified empirically, since getting
    # this wrong would silently crop the wrong area rather than error.
    x0, top, x1, bottom = region.bbox
    left = region.crop((x0, top, left_end, bottom))
    right = region.crop((right_start, top, x1, bottom))
    left_text = _extract_region_text(left, depth + 1, max_depth)
    right_text = _extract_region_text(right, depth + 1, max_depth)
    # Columns are read in the direction of the text: right column first on a
    # Hebrew page. A left sidebar also comes after the main text.
    if narrow_side == "left" or (
        narrow_side is None
        and _is_hebrew_dominant("".join(c["text"] for c in region.chars))
    ):
        return "\n\n".join(t for t in (right_text, left_text) if t)
    return "\n\n".join(t for t in (left_text, right_text) if t)


def _extract_banded_region_text(region: Any) -> str:
    """
    `_extract_region_text` for a region that may mix layouts vertically,
    used for the text around a page's tables. That path never split a
    region into row bands, so a full-width element anywhere in it (the
    textbook's pink question banner, spanning the whole card) filled the
    gap beside a sidebar and hid it. Bands are used only when some band
    actually contains a sidebar; otherwise this is exactly
    `_extract_region_text`, so no page without a sidebar changes.
    """
    bands = _detect_row_bands(region)
    if len(bands) > 1:
        x0, _top, x1, _bottom = region.bbox
        band_regions = [region.crop((x0, t, x1, b)) for t, b in bands]
        if any(_detect_sidebar_gutter(r) is not None for r in band_regions):
            return "\n\n".join(
                text for r in band_regions if (text := _extract_region_text(r))
            )
    return _extract_region_text(region)


def _extract_plain_page_text(page: Any) -> str | None:
    """
    Extracts a page's text, first splitting it into horizontal bands
    (`_detect_row_bands`) to isolate regions with a consistent layout,
    then within each band recursively splitting into columns wherever a
    confident gutter is found (`_extract_region_text`). Both steps fall
    back to a single whole-page pass via plain `page.extract_text()`
    when no band/column signal is found at all, which is the common
    single-column case and the large majority of pages even in
    multi-column documents (covers, section dividers, and other
    non-body-text pages are usually single-column) -- verified to
    produce byte-identical output to the pre-existing behavior on such
    pages before trusting this on real multi-column content.

    Two exceptions to "bands first", both for columns of running text
    whose paragraphs line up across the gutter: a page that is such
    columns from top to bottom is split into columns straight away
    (`_page_reads_as_columns`), and a heading band is joined to the
    column band right under it (`_join_column_bands`).
    """
    _region_x_tolerance[0] = _word_gap_tolerance(page)
    bands = _detect_row_bands(page)
    if (
        len(bands) == 1
        and _detect_column_gutter(page) is None
        and _detect_sidebar_gutter(page) is None
    ):
        # No band signal, no column signal: identical to prior behavior.
        return page.extract_text(x_tolerance=_region_x_tolerance[0])

    if len(bands) > 1 and _page_reads_as_columns(page, bands):
        return _extract_region_text(page) or None
    bands = _join_column_bands(page, bands)

    page_x0, _page_top, page_x1, _page_bottom = page.bbox
    band_texts = [
        text
        for top, bottom in bands
        if (
            text := _extract_region_text(
                page.crop((page_x0, top, page_x1, bottom))
            )
        )
    ]
    combined = "\n\n".join(band_texts)
    return combined or None


# A bullet at either end of a cell's line: first in left-to-right text, last in
# the visual order of Hebrew. The two private-use characters are the round and
# square bullets of the Symbol and Wingdings fonts.
_CELL_BULLET_RE = re.compile(r"^\s*[•●▪\uf0b7\uf0a7]\s*|\s*[•●▪\uf0b7\uf0a7]\s*$")


def _join_cell_lines(lines: list[str], bulleted: list[bool]) -> str:
    """
    A cell's lines as one line of Markdown. With two bulleted points or more,
    each starts its own line (`<br>`, since a table row cannot be broken);
    run together, a list of eight topics read as one sentence. So do two
    equations, one below the other: `10x–14=6x 4x=14` is neither of them.
    """
    if sum(bulleted) < 2:
        out, above = "", False
        for line, mark in zip(lines, bulleted):
            equation = bool(_WHOLE_EQUATION_RE.fullmatch(line.strip()))
            between = "<br>" if above and equation else " "
            out += (between if out else "") + ("• " + line if mark else line)
            above = equation
        return out.strip()
    items: list[str] = []
    for line, mark in zip(lines, bulleted):
        if mark:
            items.append("• " + line.strip())
        elif items:
            items[-1] += " " + line.strip()
        else:
            items.append(line.strip())
    return "<br>".join(items)


def _markdown_table_from_cells(rows: list[list[str | None]]) -> str:
    """
    Converts a pdfplumber `Table.extract()` result (a list of rows, each a
    list of cell strings, with `None` for empty/merged cells) into a
    Markdown table, applying the Hebrew RTL/PUA fixes to every cell (a
    line-detected table's cells go through raw word extraction just like
    any other text, so they need the same corrections).

    All cells are fixed together in a single `_fix_hebrew_extraction` call
    (one cell per line) rather than one call per cell -- a short cell with
    no RTL-order evidence of its own (e.g. a two-word date-range header
    like "אפריל-מאי") needs to borrow the majority verdict from other
    cells in the same table, exactly like `_fix_hebrew_extraction` already
    does for short lines within a block of plain text. Fixing cells
    independently defeats that cross-line voting entirely -- confirmed on
    a real table where a long, decisive intro cell fixed correctly but a
    short month-range header cell right next to it did not, until this.
    """
    if not rows:
        return ""

    num_cols = max(len(row) for row in rows)
    split = [
        [(row[i] or "").strip().split("\n") if i < len(row) else [""] for i in range(num_cols)]
        for row in rows
    ]
    # Noted before the private-use bullets are stripped as noise.
    marks = [
        [[bool(_CELL_BULLET_RE.search(line)) for line in cell] for cell in row]
        for row in split
    ]
    raw = [
        [[_strip_pua(_CELL_BULLET_RE.sub("", line)) for line in cell] for cell in row]
        for row in split
    ]
    # Each line of a cell is fixed as a line of its own and the lines are
    # joined afterwards: joined first, a two-line cell was turned round as a
    # whole and came out with its lines in reverse order.
    flat = [line for row in raw for cell in row for line in cell]
    # Per-line tidy only: lines must not be merged.
    fixed_flat = _fix_hebrew_extraction("\n".join(flat), tidy=True).split("\n")
    fixed_it = iter(fixed_flat)
    cleaned = [
        [
            _join_cell_lines([next(fixed_it) for _ in cell], bulleted)
            for cell, bulleted in zip(row, row_marks)
        ]
        for row, row_marks in zip(raw, marks)
    ]
    return _defer_table(cleaned)


def _find_rule_segment_grids(page: Any) -> list[tuple[list[float], list[float]]]:
    """
    Finds tables whose only borders are horizontal rules drawn one cell at a
    time, as (column edges, row edges).

    A browser printing an HTML table with a bottom border on each cell (and
    a background on the header cells) draws no vertical line at all, so
    `find_tables` sees no grid; but each rule is a row of rectangles laid end
    to end, and where one ends and the next begins is a column edge. Rules
    of several rows that break at the same places are one table: its column
    edges are those break points, its row edges the rules' heights, plus the
    top and bottom of any cell background with the same breaks (that is how
    the header row's top edge is known). Found on a Chrome-printed Hebrew
    grammar sheet that converted as interleaved lines of all eight columns.
    The first row of a table with neither a top border nor a header
    background has no edge to find and stays outside the table.
    """
    # Only rules on the page itself: a page's drawing can reach past its
    # visible box, and cropping a table found out there raises.
    page_x0, page_top, page_x1, page_bottom = page.bbox
    # Rules and cell backgrounds are gathered apart: a background that starts
    # where a rule is drawn overlaps it, which ended the run of segments and
    # lost that row edge (the header rows of an exam specification's tables).
    by_height: dict[tuple[int, bool], list[tuple[float, float]]] = {}
    for rect in page.rects:
        if not (
            page_x0 <= rect["x0"] and rect["x1"] <= page_x1
            and page_top <= rect["top"] and rect["bottom"] <= page_bottom
        ):
            continue
        width = rect["x1"] - rect["x0"]
        height = rect["bottom"] - rect["top"]
        if width < 10:
            continue
        edges = [rect["top"]] if height <= 3 else [rect["top"], rect["bottom"]]
        for y in edges:
            key = (round(y), height <= 3)
            by_height.setdefault(key, []).append((rect["x0"], rect["x1"]))

    # Each height's runs of end-to-end segments, keyed by where they break.
    grids: dict[tuple[float, ...], list[float]] = {}
    for (y, _is_rule), spans in sorted(by_height.items()):
        spans.sort()
        run = [spans[0]]
        for span in spans[1:] + [(float("inf"), float("inf"))]:
            if abs(span[0] - run[-1][1]) <= 1.0:
                run.append(span)
                continue
            if len(run) >= 2:
                breaks = tuple([run[0][0]] + [right for _, right in run])
                key = next(
                    (
                        known
                        for known in grids
                        if len(known) == len(breaks)
                        and all(abs(a - b) <= 1.0 for a, b in zip(known, breaks))
                    ),
                    breaks,
                )
                grids.setdefault(key, []).append(y)
            run = [span]

    # Upright rules. A table drawn with them is a bordered table, which
    # `find_tables` reads (or declines on purpose); only the borderless
    # kind is for this function. Its rules come one cell at a time too, so
    # without this check it took over the rubric matrices of a curriculum
    # document and the grids of a math worksheet, losing digits.
    upright = [
        (obj["x0"], obj["top"], obj["bottom"])
        for obj in page.rects + page.lines
        if obj["x1"] - obj["x0"] <= 3 and obj["bottom"] - obj["top"] >= 5
    ]

    found = []
    for columns, heights in grids.items():
        rows: list[float] = []
        for y in heights:
            if not rows or y - rows[-1] > 3:
                rows.append(y)
        if len(rows) < 3:
            continue
        if any(
            columns[0] - 2 <= x <= columns[-1] + 2 and top < rows[-1] and bottom > rows[0]
            for x, top, bottom in upright
        ):
            continue
        found.append((list(columns), rows))
    return found


def _extract_layout_box_text(page: Any, columns: list[float], top: float, bottom: float) -> str:
    """
    The text of a ruled box that holds side-by-side columns of running text
    rather than a table (a heading and a single body row), one column after
    the other in the page's reading order.
    """
    blocks = []
    for left, right in zip(columns, columns[1:]):
        region = page.crop((left, top, right, bottom))
        text = _fix_hebrew_page_text(_strip_pua(_extract_banded_region_text(region)))
        if text:
            blocks.append(text)
    box_text = "".join(c["text"] for c in page.crop((columns[0], top, columns[-1], bottom)).chars)
    if _is_hebrew_dominant(box_text):
        blocks.reverse()
    return "\n\n".join(blocks)


# A table of multi-line cells with more than this share of empty cells is
# taken for a layout grid, not a table; see `_extract_page_with_line_tables`.
_DENSE_TABLE_MAX_EMPTY_FRACTION = 0.6


def _extract_contents_page(page: Any) -> str | None:
    """
    A table-of-contents page as a nested list, or None for any other page.

    A contents page is rows with a page number at one end, the entry in the
    middle and, in a third column, the name of the section the entries belong
    to. Read as text the three columns were interleaved, the entries torn
    across table cells and the section names turned backwards; read as a
    table the empty cells outnumbered the full ones.

    A page counts when at least eight rows end in a lone number, the numbers
    never go down, and the rows are at least half the page's rows. Entries
    that wrap onto a second line carry their number on the last line.
    """
    words = page.extract_words(keep_blank_chars=True, x_tolerance=3, y_tolerance=3)
    words = [w for w in words if w["text"].strip()]
    if len(words) < 12:
        return None
    words.sort(key=lambda w: (w["top"] + w["bottom"]) / 2)
    rows: list[list[dict]] = []
    for w in words:
        centre = (w["top"] + w["bottom"]) / 2
        if rows and centre - sum((x["top"] + x["bottom"]) / 2 for x in rows[-1]) / len(rows[-1]) <= 5:
            rows[-1].append(w)
        else:
            rows.append([w])
    for row in rows:
        row.sort(key=lambda w: w["x0"])

    width = page.width
    def lone_number(row: list[dict]) -> tuple[dict, str] | None:
        # The number sits alone at one end of the row, set apart by a gap.
        if len(row) < 2:
            return None
        for end, neighbour, side in ((row[0], row[1], "left"), (row[-1], row[-2], "right")):
            gap = neighbour["x0"] - end["x1"] if side == "left" else end["x0"] - neighbour["x1"]
            if re.fullmatch(r"\d{1,4}", end["text"].strip()) and gap >= 30:
                return end, side
        return None

    numbered = [(i, lone_number(row)) for i, row in enumerate(rows)]
    numbered = [(i, found) for i, found in numbered if found]
    if len(numbered) >= 8:
        # The page's own number, in a box in the margin, sits on whatever row
        # it is level with: a number far from where the others stand is not
        # an entry's.
        xs = sorted(found[0]["x0"] for _i, found in numbered)
        median_x = xs[len(xs) // 2]
        stray_ids = {
            id(w)
            for row in rows
            for w in row
            if re.fullmatch(r"\d{1,4}", w["text"].strip())
            and abs(w["x0"] - median_x) > 25
            and (w["x1"] < 0.12 * width or w["x0"] > 0.88 * width)
        }
        if stray_ids:
            rows = [[w for w in row if id(w) not in stray_ids] for row in rows]
            rows = [row for row in rows if row]
            numbered = [(i, lone_number(row)) for i, row in enumerate(rows)]
            numbered = [(i, found) for i, found in numbered if found]
    if len(numbered) < 8 or len(numbered) < 0.5 * len(rows) - 2:
        return None
    sides = [found[1] for _i, found in numbered]
    side = max(set(sides), key=sides.count)
    if sides.count(side) < 0.8 * len(sides):
        return None
    numbers = [int(found[0]["text"].strip()) for _i, found in numbered if found[1] == side]
    if sum(1 for a, b in zip(numbers, numbers[1:]) if b < a) > 1:
        return None

    # Every number one more than the last, on lines set as close as text: the
    # numbered lines of a reading passage, not entries of a contents page.
    if all(b - a == 1 for a, b in zip(numbers, numbers[1:])):
        return None

    # The section column: the right-hand ends of the entries fall in two
    # groups when a column of names stands beside them.
    number_ids = {id(found[0]) for _i, found in numbered if found[1] == side}
    ends = sorted(
        max(w["x1"] for w in row if id(w) not in number_ids)
        for _i, row in enumerate(rows)
        if any(id(w) not in number_ids for w in row)
    )
    boundary = None
    if len(ends) >= 4:
        gap, at = max((b - a, i) for i, (a, b) in enumerate(zip(ends, ends[1:])))
        if gap >= 30 and at + 1 >= 2 and len(ends) - at - 1 >= 2 and side == "left":
            # Names stand to the right of every entry (a right-to-left page).
            boundary = ends[at] + 1

    pending: list[str] = []
    title: list[str] = []
    items: list[tuple[str, list[str], str]] = []
    first_numbered = numbered[0][0]
    for i, row in enumerate(rows):
        found = lone_number(row)
        number = found[0]["text"].strip() if found and found[1] == side else None
        rest = [w for w in row if not (found and number and w is found[0])]
        label_words = [w for w in rest if boundary is not None and w["x0"] >= boundary]
        entry_words = [w for w in rest if w not in label_words]
        label = " ".join(w["text"] for w in label_words).strip()
        entry = " ".join(w["text"] for w in entry_words).strip()
        if i < first_numbered:
            if entry or label:
                title.append(" ".join(w["text"] for w in rest))
            continue
        if number is None:
            if entry:
                pending.append(entry)
            continue
        if not entry and not label:
            continue  # a printed page number standing on its own
        items.append((label, pending + ([entry] if entry else []), number))
        pending = []
    if not items:
        return None

    # One reading for the whole page: the short names have no vote of their own.
    texts = list(title)
    for label, entry_lines, _number in items:
        texts.append(label)
        texts.extend(entry_lines)
    fixed = _fix_hebrew_extraction("\n".join(texts), tidy=True).split("\n")
    cursor = len(title)
    lines = [t.strip() for t in fixed[:cursor]]
    if lines:
        lines.append("")
    label_now = ""
    for label, entry_lines, number in items:
        label_text = fixed[cursor].strip()
        cursor += 1
        entry_text = " ".join(t.strip() for t in fixed[cursor : cursor + len(entry_lines)])
        cursor += len(entry_lines)
        entry_text = re.sub(r" {2,}", " ", entry_text)
        if label_text and label_text != label_now:
            lines.append(f"- **{label_text}**")
            label_now = label_text
        indent = "  " if label_now else ""
        lines.append(f"{indent}- {entry_text} \u2014 {number}")
    return "\n".join(lines)


def _chars_beside(
    page: Any, box: tuple[float, float, float, float], others: list[tuple]
) -> list[dict]:
    """The page's visible characters level with `box` but outside it and
    outside every box of `others`."""

    def within(char: dict, area: tuple) -> bool:
        x, y = (char["x0"] + char["x1"]) / 2, (char["top"] + char["bottom"]) / 2
        return area[0] <= x <= area[2] and area[1] <= y <= area[3]

    return [
        char
        for char in page.chars
        if char["text"].strip()
        and within(char, (float("-inf"), box[1], float("inf"), box[3]))
        and not any(within(char, area) for area in (box, *others))
    ]


def _text_beside(page: Any, box: tuple[float, float, float, float]) -> list[str]:
    """Text to the right and to the left of a table, each as one segment."""
    left, top, right, bottom = box
    page_x0, page_top, page_x1, page_bottom = page.bbox
    top, bottom = max(top, page_top), min(bottom, page_bottom)
    out = []
    for x0, x1 in ((max(right, page_x0), page_x1), (page_x0, min(left, page_x1))):
        if x1 - x0 < 5 or bottom - top < 5:
            continue
        region = page.crop((x0, top, x1, bottom))
        text = _fix_hebrew_page_text(_strip_pua(_extract_banded_region_text(region)))
        if text:
            out.append(text)
    return out


def _is_background(shape: dict) -> bool:
    """A filled shape without an outline that is too thick to be a rule."""
    return bool(
        shape.get("object_type") == "rect"
        and shape.get("fill")
        and not shape.get("stroke")
        and shape["x1"] - shape["x0"] > 3
        and shape["bottom"] - shape["top"] > 3
    )


def _tables_from_rules(page: Any, tables: list[Any]) -> list[Any]:
    """
    Word paints a background behind every line of text in a table, and
    `find_tables` takes the edges of each for rules: a cell of twelve lines
    became twelve rows, nearly all empty. Where most cells of a table are empty
    and the page has real rules around the same area, the tables those rules
    form are used in its place.
    """

    def is_mostly_empty(table: Any) -> bool:
        cells = [cell for row in table.extract() for cell in row]
        return sum(1 for cell in cells if not (cell or "").strip()) >= 0.5 * len(cells)

    def is_around(outer: Any, inner: Any) -> bool:
        # Most of the area, not the same edges: a background can stick out.
        left, top, right, bottom = inner.bbox
        width = min(right, outer.bbox[2]) - max(left, outer.bbox[0])
        height = min(bottom, outer.bbox[3]) - max(top, outer.bbox[1])
        if width <= 0 or height <= 0:
            return False
        common = width * height
        # Both ways: the large table around a small one is not its replacement.
        return common >= 0.8 * (right - left) * (bottom - top) and common >= 0.8 * (
            outer.bbox[2] - outer.bbox[0]
        ) * (outer.bbox[3] - outer.bbox[1])

    if not any(_is_background(rect) for rect in page.rects):
        return tables
    suspects = [table for table in tables if is_mostly_empty(table)]
    if not suspects:
        return tables
    ruled = page.filter(lambda obj: not _is_background(obj)).find_tables()
    kept = []
    for table in tables:
        if any(table is suspect for suspect in suspects):
            kept += [own for own in ruled if is_around(own, table)] or [table]
        else:
            kept.append(table)
    return kept


# A cell is large enough to write in from about this width on, in points.
_WRITING_CELL_WIDTH = 60
_DRAWN_CELL_SIDE = 40
# An empty grid narrower than this, all its columns together, is no form.
_WRITING_TABLE_WIDTH = 100


def _is_drawn_grid(table: Any, data: list[list[str | None]]) -> bool:
    """
    Whether a grid of rules is a drawing: squared paper, a shape made of
    squares, a cube. Its cells are small, none is wide enough to write in, and
    they hold nothing, or here and there a number that names a part of the
    drawing. A form to fill in has at least one column wide enough for words, and
    a table of numbers has most of its cells filled. The drawing itself is a
    picture (see engine/image_export.py); as a table it was a block of empty
    cells.
    """
    cells = table.cells
    filled = [text for row in data for cell in row if (text := (cell or "").strip())]
    if not cells or len(filled) > 0.08 * len(cells) or any(len(text) > 2 for text in filled):
        return False
    # Empty and narrow as a whole: no titles, and no room to write. Or a box
    # behind a title or a picture, which gives one or two cells.
    if not filled and (
        table.bbox[2] - table.bbox[0] < _WRITING_TABLE_WIDTH or len(cells) < 3
    ):
        return True
    widths = sorted(cell[2] - cell[0] for cell in cells)
    heights = sorted(cell[3] - cell[1] for cell in cells)
    middle = len(cells) // 2
    return (
        widths[-1] < _WRITING_CELL_WIDTH
        and widths[middle] <= _DRAWN_CELL_SIDE
        and heights[middle] <= _DRAWN_CELL_SIDE
    )


def _is_scattered_labels(page: Any, content: str | None) -> bool:
    """
    Whether the tables in `content`, found from the positions of words alone, are
    the labels of drawings: nearly empty, every one, on a page with a drawn grid.
    """
    tables = [
        [(cell or "").strip() for row in _pending_tables[int(token.group(2))][0] for cell in row]
        for token in _TABLE_TOKEN_PATTERN.finditer(content or "")
    ]
    # One to three labels each; a table of numbers with gaps has more.
    if not tables or any(
        sum(map(bool, cells)) > min(3, 0.5 * len(cells)) for cells in tables
    ):
        return False
    try:
        return any(_is_drawn_grid(table, table.extract()) for table in page.find_tables())
    except Exception:
        return False


def _is_one_row_table(page: Any, table: Any, data: list[list[str | None]]) -> bool:
    """
    Whether a single ruled row is a table rather than stray shapes: at least
    two cells, side by side, each with words of its own (two letters or more),
    and no letter lying across a rule.
    """
    if len(data) != 1 or len(data[0]) < 2:
        return False
    if any(sum(ch.isalpha() for ch in cell or "") < 2 for cell in data[0]):
        return False
    left, top, right, bottom = table.bbox
    if bottom - top > 0.25 * (page.bbox[3] - page.bbox[1]):
        return False
    inner = sorted({round(cell[0], 1) for cell in table.cells} - {round(left, 1)})
    return not any(
        c["x0"] + 1 < x < c["x1"] - 1
        for c in page.chars
        if c["text"].strip() and _centre_in(c, left, top, right, bottom)
        for x in inner
    )


# Narrower than this, in points, a column between two rules holds no text.
_SLIVER_WIDTH = 8


def _with_uncelled_text(
    page: Any, table: Any, data: list[list[str | None]]
) -> list[list[str | None]]:
    """
    `data`, the text of `table`, with the text that stands in none of its cells.

    A cell needs a rule on each side. Where the rows of a table have no rule at
    its outer edge, `extract()` drops the last column without a word: a price
    list kept the children's prices and lost the adults'. The columns are taken
    from the row with the most cells, without the slivers that frame its titles.
    Unchanged when no text is outside the cells.
    """

    def middle(char: Any) -> tuple[float, float]:
        return (char["x0"] + char["x1"]) / 2, (char["top"] + char["bottom"]) / 2

    def inside(char: Any, box: Any) -> bool:
        x, y = middle(char)
        return box[0] <= x <= box[2] and box[1] <= y <= box[3]

    loose = [
        char
        for char in page.chars
        if char["text"].strip()
        and inside(char, table.bbox)
        and not any(inside(char, cell) for cell in table.cells)
    ]
    rows = [row.cells for row in table.rows]
    if not loose or len(rows) != len(data):
        return data
    full = max(rows, key=lambda cells: sum(cell is not None for cell in cells))
    columns = [
        (cell[0], cell[2]) for cell in full if cell and cell[2] - cell[0] >= _SLIVER_WIDTH
    ]
    if len(columns) < 2:
        return data

    def column_of(left: float, right: float) -> int:
        return max(
            range(len(columns)),
            key=lambda i: min(right, columns[i][1]) - max(left, columns[i][0]),
        )

    completed = []
    placed = 0
    for cells, texts in zip(rows, data):
        row: list[str | None] = [None] * len(columns)

        def put(text: str | None, left: float, right: float) -> None:
            if text and text.strip():
                at = column_of(left, right)
                row[at] = f"{row[at]}\n{text}" if row[at] else text

        drawn = [cell for cell in cells if cell]
        for cell, text in zip(cells, texts):
            if cell:
                put(text, cell[0], cell[2])
        if drawn:
            top, bottom = min(c[1] for c in drawn), max(c[3] for c in drawn)
            mine = [char for char in loose if top <= middle(char)[1] <= bottom]
            placed += len(mine)
            for at in range(len(columns)):
                own = [c for c in mine if column_of(c["x0"], c["x1"]) == at]
                if own:
                    left, right = min(c["x0"] for c in own), max(c["x1"] for c in own)
                    area = (left - 1, min(c["top"] for c in own) - 1, right + 1, max(c["bottom"] for c in own) + 1)
                    put(page.within_bbox(area, strict=False).extract_text(), left, right)
        completed.append(row)
    # Text between the rows: this is not a table with an open side.
    return completed if placed == len(loose) else data


def _blank_form(table: Any, data: list[list[str | None]]) -> list[list[str | None]] | None:
    """
    `data` on the columns most of its rows have, if it is a form to fill in: a
    full row of titles, a full column of titles, and nearly nothing else. None
    for any other table.

    Its titles are often drawn with cells of their own (two titles in one corner,
    a thin strip at the side), which gave the grid extra rows and columns.
    """
    rows = [row.cells for row in table.rows]
    if len(rows) != len(data):
        return None
    left, _top, right, _bottom = table.bbox
    shapes: Counter[tuple[int, ...]] = Counter()
    for cells in rows:
        drawn = [cell for cell in cells if cell]
        if len(drawn) >= 3 and sum(c[2] - c[0] for c in drawn) >= 0.95 * (right - left):
            shapes[tuple(round(c[0]) for c in drawn) + (round(drawn[-1][2]),)] += 1
    if not shapes:
        return None
    edges, count = shapes.most_common(1)[0]
    if count < 3:
        return None
    columns = list(zip(edges, edges[1:]))
    form: list[list[str | None]] = []
    for cells, texts in zip(rows, data):
        drawn = [(cell, text) for cell, text in zip(cells, texts) if cell]
        # A row that is not drawn all the way across goes on with the one above.
        if not form or sum(c[2] - c[0] for c, _ in drawn) >= 0.95 * (right - left):
            form.append([None] * len(columns))
        for cell, text in drawn:
            if text and text.strip():
                at = max(
                    range(len(columns)),
                    key=lambda i: min(cell[2], columns[i][1]) - max(cell[0], columns[i][0]),
                )
                form[-1][at] = f"{form[-1][at]}\n{text}" if form[-1][at] else text
    if len(form) < 4 or sum(map(bool, form[0])) < len(columns) - 1:
        return None
    body = form[1:]
    titles = [i for i in (0, len(columns) - 1) if all(row[i] for row in body)]
    others = sum(1 for row in body for cell in row if cell) - len(body)
    if len(titles) != 1 or others > 0.2 * len(body) * (len(columns) - 1):
        return None
    return form


def _without_double_rules(
    table: Any, data: list[list[str | None]]
) -> list[list[str | None]]:
    """`data` without the empty rows too low for a line of text: a double rule."""
    if len(table.rows) != len(data):
        return data
    kept = [
        texts
        for row, texts in zip(table.rows, data)
        if any((text or "").strip() for text in texts) or row.bbox[3] - row.bbox[1] >= _SLIVER_WIDTH
    ]
    return kept if len(kept) >= 2 else data


def _shaded_title_tables(page: Any) -> list[tuple[Any, list[list[str | None]]]]:
    """
    Tables with a shaded box behind each title and no rule below them, as (area,
    rows). The rules around the titles alone made a table of one row, and the
    rows under it were written as lines straight across the columns.

    The boxes give the columns. The lines below belong to the table as long as no
    word crosses from one column to the next. A line with text in all columns, or
    all but one, starts a row; what stands above the first is the end of a row
    from the page before.
    """
    bands: dict[tuple[int, int], set[tuple[float, float]]] = {}
    for rect in page.rects:
        if rect.get("fill") and 10 <= rect["bottom"] - rect["top"] <= 80:
            key = (round(rect["top"]), round(rect["bottom"]))
            bands.setdefault(key, set()).add((round(rect["x0"], 1), round(rect["x1"], 1)))
    found = []
    for (top, bottom), boxes in bands.items():
        columns = sorted(boxes)
        if (
            len(columns) < 4
            or any(abs(a[1] - b[0]) > 1.5 for a, b in zip(columns, columns[1:]))
            or columns[-1][1] - columns[0][0] < 0.5 * (page.bbox[2] - page.bbox[0])
        ):
            continue
        left, right = columns[0][0], columns[-1][1]
        # Rules or shading below the titles: a table with rows of its own.
        if any(
            obj["top"] > bottom + 3 and obj["top"] < bottom + 150
            and obj["x0"] < right and obj["x1"] > left
            for obj in page.rects + page.lines
        ):
            continue
        words = [w for w in page.extract_words() if w["top"] >= bottom - 1]
        lines: list[list[dict]] = []
        for word in sorted(words, key=lambda w: (w["top"], w["x0"])):
            if lines and word["top"] - lines[-1][0]["top"] <= 4:
                lines[-1].append(word)
            else:
                lines.append([word])

        def column_of(word: dict) -> int | None:
            for i, (x0, x1) in enumerate(columns):
                if word["x0"] >= x0 - 2 and word["x1"] <= x1 + 2:
                    return i
            return None

        body: list[tuple[float, float, set[int]]] = []
        for line in lines:
            places = {column_of(word) for word in line}
            height = max(word["bottom"] - word["top"] for word in line)
            above = body[-1][1] if body else bottom
            if None in places or line[0]["top"] - above > 3 * height:
                break
            body.append(
                (min(w["top"] for w in line), max(w["bottom"] for w in line), places)  # type: ignore[arg-type]
            )
        starts = [i for i, (_, _, places) in enumerate(body) if len(places) >= len(columns) - 1]
        if len(starts) < 2:
            continue
        spans = [(top, bottom)] + ([(body[0][0], body[starts[0]][0])] if starts[0] else [])
        spans += [
            (body[start][0], body[end][0] if end < len(body) else body[-1][1] + 1)
            for start, end in zip(starts, starts[1:] + [len(body)])
        ]
        # Half a point up, so that a row ends before the letters of the next.
        rows = [
            [
                page.crop((x0, max(y0 - 0.5, page.bbox[1]), x1, y1 - 0.5), strict=False).extract_text()
                for x0, x1 in columns
            ]
            for y0, y1 in spans
        ]
        found.append((SimpleNamespace(bbox=(left, top, right, spans[-1][1])), rows))
    return found


def _is_frame_around(outer: Any, inner: Any) -> bool:
    """Whether `outer`, of one column, only frames the table that fills it."""
    if any(sum(cell is not None for cell in row.cells) > 1 for row in outer.rows):
        return False

    def area(table: Any) -> float:
        left, top, right, bottom = table.bbox
        return (right - left) * (bottom - top)

    return area(inner) >= 0.4 * area(outer)


def _extract_page_with_line_tables(page: Any) -> str | None:
    """
    Extracts a page's content preferring pdfplumber's own line/rect-based
    table detector (`page.find_tables()`) over the word-position heuristic
    in `_extract_form_content_from_words`. When a table has actual visible
    border lines (common in official/government documents), the geometry
    is unambiguous, and pdfplumber's detector uses it directly -- far more
    reliable than inferring table structure from word-alignment statistics
    alone. Found via a real Hebrew Ministry of Education document: a
    bordered 4-column schedule table came out as ~100 fragmented,
    unordered lines through the word-position heuristic (it never
    recognized the page as tabular at all), while `page.find_tables()`
    correctly grouped every cell on the first try.

    Text outside any detected table's bounding box is extracted through
    the existing multi-column-aware plain-text path
    (`_extract_region_text`) and combined with the table(s) top-to-bottom
    by vertical position. Returns None (letting the caller fall back to
    `_extract_form_content_from_words`, then plain text) when no table
    with real row/column structure is found -- most pages have no lines
    at all, and this must not affect them.
    """
    try:
        tables = _tables_from_rules(page, page.find_tables())
    except Exception:
        return None
    grids = _find_rule_segment_grids(page)

    # Only trust tables with genuine row/column structure -- a single
    # row or column is more likely a stray rect than an actual table.
    # Also skip tables whose cells are themselves dense multi-paragraph
    # text (many embedded newlines) rather than short tabular entries --
    # confirmed as a real, serious regression on a Hebrew curriculum PDF
    # with grading-rubric matrices (cells with up to 15 embedded lines of
    # prose each): the whole-cell-as-one-line RTL fix this function
    # relies on (`_markdown_table_from_cells`) is a poor match for that
    # much text packed into "one line," and produced far worse results
    # (violations roughly 10x) than the existing multi-column-aware
    # plain-text path this same document was already handled well by.
    # This heuristic was validated against exactly one short-cell
    # bordered table (a school-year schedule) and should stay scoped to
    # that kind of table, not prose-heavy matrices that merely happen to
    # have drawn borders.
    found: list[tuple[Any, list[list[str | None]]]] = []
    newline_counts: list[int] = []
    # Mostly empty on purpose, so the density of their cells says nothing.
    forms: list[Any] = []
    for table in tables:
        # A table inside another one is not a table of its own: a highlighted
        # run of text is drawn as a filled rectangle, and the detector reads
        # each as a small table of two or three cells. On a Hebrew curriculum
        # annex (a three-column table, every cell partly highlighted) there
        # were five of these inside each real table. They also drowned out
        # the real table's own cells in the density count below.
        if any(
            other is not table
            and other.bbox[0] <= table.bbox[0] + 2
            and other.bbox[1] <= table.bbox[1] + 2
            and other.bbox[2] >= table.bbox[2] - 2
            and other.bbox[3] >= table.bbox[3] - 2
            and (other.bbox != table.bbox or id(other) < id(table))
            and not _is_frame_around(other, table)
            for other in tables
        ):
            continue
        try:
            data = table.extract()
        except Exception:
            continue
        if _is_drawn_grid(table, data):
            continue
        form = _blank_form(table, data)
        if form is not None:
            forms.append(table)
        data = form or _with_uncelled_text(page, table, _without_double_rules(table, data))
        # One row is normally a stray rect, except when it is the tail of a
        # row that a page break cut: a ruled table running down most of the
        # page with several columns (the curriculum annex's last page of
        # the algebra table is exactly this, 3 columns x 1 row, 692pt tall).
        page_height = page.bbox[3] - page.bbox[1]
        tail_of_split_row = (
            len(data) == 1
            and len(data[0]) >= 3
            and table.bbox[3] - table.bbox[1] >= 0.5 * page_height
        )
        if (
            len(data) >= 2 or tail_of_split_row or _is_one_row_table(page, table, data)
        ) and len(data[0]) >= 2:
            found.append((table, data))
            newline_counts += [
                cell.count("\n") for row in data for cell in row if cell
            ]
    if newline_counts:
        avg_newlines = sum(newline_counts) / len(newline_counts)
        # The plain-text column path is only a better home for such a table
        # when the page really is running text in columns. Otherwise the
        # page falls through to the word-position heuristic, which cannot
        # read a ruled table whose cells hold several lines each: it split
        # a three-column table into ten sparse columns, each header word
        # reversed and the cells' lines interleaved.
        if avg_newlines > 1.0 or max(newline_counts) > 5:
            # Dense cells: the plain-text path reads these better, unless
            # the page has nothing to offer in its place. A page that is
            # not running text in columns falls through to the
            # word-position heuristic, which cannot read a ruled table
            # whose cells hold several lines each: it split a three-column
            # table into ten sparse columns, each header word reversed and
            # the cells' lines interleaved. So on such a page a dense table
            # is kept when it is plainly a real one: inside the page and
            # mostly filled. The tables that must still go are the layout
            # grids of a design tool, which run past the page's edge and are
            # nearly all empty (measured: an InDesign booklet at 1.04 x 1.05
            # of the page and 90% empty cells, a policy document at 1.37
            # times the page's height and 67% empty; against 0.70 x 0.75
            # and 24% empty for the curriculum annex this was found on).
            if _has_flowing_text_columns(page):
                found = []
            else:
                page_left, page_top, page_right, page_bottom = page.bbox
                found = [
                    (table, data)
                    for table, data in found
                    if table.bbox[0] >= page_left - 2
                    and table.bbox[1] >= page_top - 2
                    and table.bbox[2] <= page_right + 2
                    and table.bbox[3] <= page_bottom + 2
                    and (
                        any(table is form for form in forms)
                        or sum(1 for row in data for cell in row if not cell)
                        < _DENSE_TABLE_MAX_EMPTY_FRACTION * sum(len(row) for row in data)
                    )
                ]

    for area, rows in _shaded_title_tables(page):
        found = [
            (table, data)
            for table, data in found
            if table.bbox[3] <= area.bbox[1] + 2 or table.bbox[1] >= area.bbox[3] - 2
        ]
        found.append((area, rows))

    # A frame with more text beside it than inside is a drawing at the page's
    # edge, not a table: on a policy document the thumb tab with the page
    # number, as tall as the page, replaced the whole text of every even page.
    areas = [tuple(table.bbox) for table, _ in found]
    found = [
        (table, data)
        for table, data in found
        if len(_chars_beside(page, tuple(table.bbox), areas))
        <= sum(len("".join((cell or "").split())) for row in data for cell in row)
    ]

    # (top, bottom, the box's text, left, right) for each table, in page order.
    boxes: list[tuple[float, float, str, float, float]] = []
    has_column_sums = False
    for columns, rows in grids:
        if len(rows) <= 3:
            # The sum lines of two or three exercises written in columns look
            # like the rules of one box around the digits between them.
            box = page.crop((columns[0], rows[0], columns[-1], rows[-1]))
            if _is_digit_grid(box.chars):
                has_column_sums = True
                continue
            # A heading row over a single row of text: columns of prose in
            # a box, not a table.
            text = _extract_layout_box_text(page, columns, rows[0], rows[-1])
        else:
            settings = {
                "vertical_strategy": "explicit",
                "explicit_vertical_lines": columns,
                "horizontal_strategy": "explicit",
                "explicit_horizontal_lines": rows,
            }
            try:
                grid_tables = page.find_tables(settings)
            except Exception:
                continue
            if not grid_tables:
                continue
            # A shaded band between two rules is a row with nothing in it.
            text = _markdown_table_from_cells(
                [row for row in grid_tables[0].extract() if any(row)]
            )
        boxes.append((rows[0], rows[-1], text, columns[0], columns[-1]))
    grid_spans = [(box[0], box[1]) for box in boxes]
    for table, data in found:
        top, bottom = table.bbox[1], table.bbox[3]
        if not any(top < span_bottom and bottom > span_top for span_top, span_bottom in grid_spans):
            boxes.append(
                (top, bottom, _markdown_table_from_cells(data), table.bbox[0], table.bbox[2])
            )
    if not boxes:
        if has_column_sums:
            # Read line by line: the word-position tables that would be tried
            # next split the digits into columns again.
            return _fix_hebrew_page_text(_strip_pua(_extract_banded_region_text(page))) or None
        return None

    # Uses `page.bbox` rather than literal 0/page.height for the same
    # reason as `_detect_row_bands` -- a page whose CropBox origin isn't
    # at y=0 would otherwise crop out of bounds and raise, silently
    # downgrading the whole document via the caller's broad fallback.
    page_x0, page_top, page_x1, page_bottom = page.bbox
    boxes.sort(key=lambda box: box[0])
    segments: list[str] = []
    cursor = page_top
    areas = [(left, top, right, bottom) for top, bottom, _text, left, right in boxes]
    for top, bottom, box_text, left, right in boxes:
        if top > cursor + 2:
            region = page.crop((page_x0, cursor, page_x1, top))
            text = _fix_hebrew_page_text(_strip_pua(_extract_banded_region_text(region)))
            if text:
                segments.append(text)
        if box_text:
            segments.append(box_text)
        # The regions above and below a table span the page; what stands beside
        # it is in neither of them.
        area = (left, top, right, bottom)
        others = [other for other in areas if other != area]
        level_with_another = any(o[1] < bottom and o[3] > top for o in others)
        if not level_with_another and _chars_beside(page, area, others):
            segments += _text_beside(page, area)
        cursor = max(cursor, bottom)

    if cursor < page_bottom - 2:
        region = page.crop((page_x0, cursor, page_x1, page_bottom))
        text = _fix_hebrew_page_text(_strip_pua(_extract_banded_region_text(region)))
        if text:
            segments.append(text)

    return "\n\n".join(segments) or None


# In points: about an em of body text.
_MAX_JUSTIFIED_WORD_GAP = 10


def _is_option_row(raw_text: str) -> bool:
    """
    Whether a row, in the order it is drawn, is the answers of a multiple-choice
    question: `א.`, `ב.`, `ג.` from right to left, each with its own text.
    """
    markers = re.findall(r"(?:^|\s)(?:\.([א-ח])|([א-ח])\.)(?=\s|$)", raw_text)
    letters = "".join(a or b for a, b in markers)[::-1]
    return len(letters) >= 3 and "אבגדהוזח".startswith(letters)


# A number or a bullet in front of a line of a list, in a column of its own.
_LIST_MARK_CELL_RE = re.compile(r"^(?:[(.]?(?:\d{1,2}|[א-ת])[.)]|[•●▪○◦■\-–*\uf0b7\uf0a7])$")


_CUT_AT_SIGN_RE = re.compile(r"^[=+\u00d7\u00f7\u00b7\u22c5\u2219\u2212]\s*[\dA-Za-z(\u2610]|[\w)\u2610]\s*[+\u00d7\u00f7\u00b7\u22c5\u2219\u2212]$")


def _is_table_by_position(rows: list[list[str]]) -> bool:
    """
    Whether rows cut into cells by the positions of words alone are a table.

    A justified line, a list, the labels of a drawing and two answers on a line
    have gaps too. A table has columns that go on: at least two that are filled
    in most of its rows, not counting the marks of a list. Two such columns are
    enough only with words in them and three rows; three need two rows.
    """
    rows = [[cell.strip() for cell in row] for row in rows if any(c.strip() for c in row)]
    if len(rows) < 2:
        return False
    # A letter-spaced title: nearly every word is one letter.
    words = " ".join(cell for row in rows for cell in row).split()
    if sum(len(w) == 1 and w.isalpha() for w in words) >= 0.7 * len(words):
        return False
    # Exercises cut in two at their signs: `5\u00b3` | `= [ ]`.
    cut = sum(
        1 for row in rows
        if any(_CUT_AT_SIGN_RE.search(cell) for cell in row) and sum(map(bool, row)) > 1
    )
    if cut >= 0.5 * len(rows):
        return False
    steady = 0
    for column in zip(*rows):
        filled = [cell for cell in column if cell]
        marks = sum(1 for cell in filled if _LIST_MARK_CELL_RE.match(cell))
        if len(filled) >= 0.6 * len(rows) and marks < 0.5 * len(filled):
            steady += 1
    if steady >= 3:
        return True
    worded = sum(1 for row in rows if any(re.search(r"[^\W\d_]{2}", cell) for cell in row))
    return steady == 2 and len(rows) >= 3 and worded >= 0.5 * len(rows)


def _extract_form_content_from_words(page: Any) -> str | None:
    """
    Extract form-style content from a PDF page by analyzing word positions.
    This handles borderless forms/tables where words are aligned in columns.

    Returns markdown with proper table formatting:
    - Tables have pipe-separated columns with header separator rows
    - Non-table content is rendered as plain text

    Returns None if the page doesn't appear to be a form-style document,
    indicating that pdfminer should be used instead for better text spacing.
    """
    words = page.extract_words(
        keep_blank_chars=True, x_tolerance=3, y_tolerance=3
    )
    if not words:
        return None

    # Group words by their Y position (rows)
    y_tolerance = 5
    rows_by_y: dict[float, list[dict]] = {}
    for word in words:
        y_key = round(word["top"] / y_tolerance) * y_tolerance
        if y_key not in rows_by_y:
            rows_by_y[y_key] = []
        rows_by_y[y_key].append(word)

    # Sort rows by Y position
    sorted_y_keys = sorted(rows_by_y.keys())
    page_width = page.width if hasattr(page, "width") else 612

    # First pass: analyze each row
    row_info: list[dict] = []
    for y_key in sorted_y_keys:
        row_words = sorted(rows_by_y[y_key], key=lambda w: w["x0"])
        if not row_words:
            continue

        first_x0 = row_words[0]["x0"]
        last_x1 = row_words[-1]["x1"]
        line_width = last_x1 - first_x0
        raw_row_text = _strip_pua(" ".join(w["text"] for w in row_words))
        # `combined_text` drives layout decisions (e.g. `is_paragraph` below
        # compares its length), so it must not be tidied; `display_text` is
        # what actually gets written out.
        combined_text = _fix_hebrew_extraction(raw_row_text)
        display_text = _fix_hebrew_extraction(raw_row_text, tidy=True)

        # Count distinct x-position groups (columns)
        x_positions = [w["x0"] for w in row_words]
        x_groups: list[float] = []
        for x in sorted(x_positions):
            if not x_groups or x - x_groups[-1] > 50:
                x_groups.append(x)

        # Determine row type
        # A narrow page holds fewer than 60 characters to the line, and
        # justification stretches its word gaps until the words look like
        # columns. Columns of a table stand further apart than that.
        inked = [w for w in row_words if w["text"].strip()]
        word_spaced = all(
            b["x0"] - a["x1"] <= _MAX_JUSTIFIED_WORD_GAP
            for a, b in zip(inked, inked[1:])
        )
        is_paragraph = line_width > page_width * 0.55 and (
            len(combined_text) > 60 or (word_spaced and len(combined_text) > 35)
        )

        # Check for MasterFormat-style partial numbering (e.g., ".1", ".2")
        # These should be treated as list items, not table rows
        has_partial_numbering = False
        if row_words:
            first_word = row_words[0]["text"].strip()
            if PARTIAL_NUMBERING_PATTERN.match(first_word):
                has_partial_numbering = True

        row_info.append(
            {
                "y_key": y_key,
                "words": row_words,
                "text": combined_text,
                "display_text": display_text,
                "x_groups": x_groups,
                "is_paragraph": is_paragraph,
                "num_columns": len(x_groups),
                "has_partial_numbering": has_partial_numbering,
                "raw_text": raw_row_text,
                "is_options": _is_option_row(raw_row_text),
            }
        )

    # The rows vote together on their direction, as the lines of a plain page
    # do: a row of three short answers has too little to go by on its own.
    if any(info["is_options"] for info in row_info):
        together = _fix_hebrew_extraction(
            "\n".join(info["raw_text"].replace("\t", " ") for info in row_info), tidy=True
        ).split("\n")
        if len(together) == len(row_info):
            for info, text in zip(row_info, together):
                info["display_text"] = re.sub(r"(?<=\S) {2,}", " ", text).strip()

    # Collect ALL x-positions from rows with 3+ columns (table-like rows)
    # This gives us the global column structure
    all_table_x_positions: list[float] = []
    for info in row_info:
        if info["num_columns"] >= 3 and not info["is_paragraph"] and not info["is_options"]:
            all_table_x_positions.extend(info["x_groups"])

    if not all_table_x_positions:
        # Answers spaced across the page look like columns to the plain-text
        # path, which read all the first answers, then all the second ones.
        if any(info["is_options"] for info in row_info):
            return "\n".join(info["display_text"] for info in row_info)
        return None

    # A table has at least two rows. One line of display lettering (a title
    # with spaced-out words) has several x positions and nothing under it.
    if sum(
        1
        for info in row_info
        if info["num_columns"] >= 3 and not info["is_paragraph"] and info["text"].strip()
    ) < 2:
        return None

    # Compute adaptive column clustering tolerance based on gap analysis
    all_table_x_positions.sort()

    # Calculate gaps between consecutive x-positions
    gaps = []
    for i in range(len(all_table_x_positions) - 1):
        gap = all_table_x_positions[i + 1] - all_table_x_positions[i]
        if gap > 5:  # Only significant gaps
            gaps.append(gap)

    # Determine optimal tolerance using statistical analysis
    if gaps and len(gaps) >= 3:
        # Use 70th percentile of gaps as threshold (balances precision/recall)
        sorted_gaps = sorted(gaps)
        percentile_70_idx = int(len(sorted_gaps) * 0.70)
        adaptive_tolerance = sorted_gaps[percentile_70_idx]

        # Clamp tolerance to reasonable range [25, 50]
        adaptive_tolerance = max(25, min(50, adaptive_tolerance))
    else:
        # Fallback to conservative value
        adaptive_tolerance = 35

    # Compute global column boundaries using adaptive tolerance
    global_columns: list[float] = []
    for x in all_table_x_positions:
        if not global_columns or x - global_columns[-1] > adaptive_tolerance:
            global_columns.append(x)

    # Adaptive max column check based on page characteristics
    # Calculate average column width
    if len(global_columns) > 1:
        content_width = global_columns[-1] - global_columns[0]
        avg_col_width = content_width / len(global_columns)

        # Forms with very narrow columns (< 30px) are likely dense text
        if avg_col_width < 30:
            return None

        # Compute adaptive max based on columns per inch
        # Typical forms have 3-8 columns per inch
        columns_per_inch = len(global_columns) / (content_width / 72)

        # If density is too high (> 10 cols/inch), likely not a form
        if columns_per_inch > 10:
            return None

        # Adaptive max: allow more columns for wider pages
        # Standard letter is 612pt wide, so scale accordingly
        adaptive_max_columns = int(20 * (page_width / 612))
        adaptive_max_columns = max(15, adaptive_max_columns)  # At least 15

        if len(global_columns) > adaptive_max_columns:
            return None
    else:
        # Single column, not a form
        return None

    # Now classify each row as table row or not
    # A row is a table row if it has words that align with 2+ of the global columns
    for info in row_info:
        if info["is_paragraph"] or info["is_options"]:
            info["is_table_row"] = False
            continue

        # Rows with partial numbering (e.g., ".1", ".2") are list items, not table rows
        if info["has_partial_numbering"]:
            info["is_table_row"] = False
            continue

        # Count how many global columns this row's words align with
        aligned_columns: set[int] = set()
        for word in info["words"]:
            word_x = word["x0"]
            for col_idx, col_x in enumerate(global_columns):
                if abs(word_x - col_x) < 40:
                    aligned_columns.add(col_idx)
                    break

        # If row uses 2+ of the established columns, it's a table row
        info["is_table_row"] = len(aligned_columns) >= 2

    # Find table regions (consecutive table rows)
    table_regions: list[tuple[int, int]] = []  # (start_idx, end_idx)
    i = 0
    while i < len(row_info):
        if row_info[i]["is_table_row"]:
            start_idx = i
            while i < len(row_info) and row_info[i]["is_table_row"]:
                i += 1
            end_idx = i
            table_regions.append((start_idx, end_idx))
        else:
            i += 1

    # Check if enough rows are table rows (at least 20%)
    total_table_rows = sum(end - start for start, end in table_regions)
    if len(row_info) > 0 and total_table_rows / len(row_info) < 0.2:
        return None

    # Build output - collect table data first, then format with proper column widths
    result_lines: list[str] = []
    num_cols = len(global_columns)

    # Helper function to extract cells from a row
    def extract_cells(info: dict) -> list[str]:
        cells: list[str] = ["" for _ in range(num_cols)]
        for word in info["words"]:
            word_x = word["x0"]
            # Find the correct column using boundary ranges
            assigned_col = num_cols - 1  # Default to last column
            for col_idx in range(num_cols - 1):
                col_end = global_columns[col_idx + 1]
                if word_x < col_end - 20:
                    assigned_col = col_idx
                    break
            word_text = _strip_pua(word["text"])
            if cells[assigned_col]:
                cells[assigned_col] += " " + word_text
            else:
                cells[assigned_col] = word_text
        # Deliberately fixed one cell at a time (not combined row-wise
        # like _markdown_table_from_cells): tried combining them for the
        # same cross-cell majority-voting reasoning, but on this word-
        # position heuristic's output -- rows often mix real content
        # cells with sparse numeric/symbol fragments -- a row-level
        # majority computed from just one or two decisive cells proved
        # unreliable and mis-flipped otherwise-fine sibling cells,
        # regressing two previously-clean real documents (a curriculum
        # PDF and a math worksheet) meaningfully. An isolated indecisive
        # cell here is left as extracted rather than risk that.
        return [_fix_hebrew_extraction(cell) for cell in cells]

    # Only on Hebrew pages: the rule was measured on them, and other pages come
    # here only when the layout engine failed.
    if _page_letter_counts[1] and _page_letter_counts[0] >= 0.5 * _page_letter_counts[1]:
        table_regions = [
            (start, end)
            for start, end in table_regions
            if _is_table_by_position([extract_cells(info) for info in row_info[start:end]])
        ]
        if not table_regions:
            if any(info["is_options"] for info in row_info):
                return "\n".join(info["display_text"] for info in row_info)
            return None

    # Process rows, collecting table data for proper formatting
    idx = 0
    while idx < len(row_info):
        info = row_info[idx]

        # Check if this row starts a table region
        table_region = None
        for start, end in table_regions:
            if idx == start:
                table_region = (start, end)
                break

        if table_region:
            start, end = table_region
            # Collect all rows in this table
            table_data: list[list[str]] = []
            for table_idx in range(start, end):
                cells = extract_cells(row_info[table_idx])
                table_data.append(cells)

            if table_data:
                total_cells = sum(len(row) for row in table_data)
                filled_cells = sum(
                    1 for row in table_data for cell in row if cell.strip()
                )
                fill_ratio = filled_cells / total_cells if total_cells else 0

                if fill_ratio < 0.2:
                    # Grids/answer boxes meant for hand-filling (common in
                    # worksheet-style PDFs -- multiplication grids, blank
                    # tic-tac-toe-style boards, fill-in-the-blank tables)
                    # get misdetected as data tables by the column-alignment
                    # heuristic above but are almost entirely empty cells.
                    # Rendering that as a full pipe-table is pure structural
                    # noise -- dozens of blank "|     |     |     |" rows
                    # that bury whatever real content sits nearby, and on a
                    # worksheet-heavy document can dominate the whole
                    # output. Below this fill ratio, skip the table framing
                    # and just emit any actual cell content (e.g. a stray
                    # "x" mark) as plain text, dropping empty rows entirely
                    # -- a real, denser grid full of X's/answers stays well
                    # above this threshold and still renders as a table.
                    result_lines.append(_defer_table(table_data, sparse=True))
                else:
                    result_lines.append(_defer_table(table_data))

            idx = end  # Skip to end of table region
        else:
            # Check if we're inside a table region (not at start)
            in_table = False
            for start, end in table_regions:
                if start < idx < end:
                    in_table = True
                    break

            if not in_table:
                # Non-table content
                result_lines.append(info["display_text"])
            idx += 1

    return "\n".join(result_lines)


def _extract_tables_from_words(page: Any) -> list[list[list[str]]]:
    """
    Extract tables from a PDF page by analyzing word positions.
    This handles borderless tables where words are aligned in columns.

    This function is designed for structured tabular data (like invoices),
    not for multi-column text layouts in scientific documents.
    """
    words = page.extract_words(
        keep_blank_chars=True, x_tolerance=3, y_tolerance=3
    )
    if not words:
        return []

    # Group words by their Y position (rows)
    y_tolerance = 5
    rows_by_y: dict[float, list[dict]] = {}
    for word in words:
        y_key = round(word["top"] / y_tolerance) * y_tolerance
        if y_key not in rows_by_y:
            rows_by_y[y_key] = []
        rows_by_y[y_key].append(word)

    # Sort rows by Y position
    sorted_y_keys = sorted(rows_by_y.keys())

    # Find potential column boundaries by analyzing x positions across all rows
    all_x_positions = []
    for words_in_row in rows_by_y.values():
        for word in words_in_row:
            all_x_positions.append(word["x0"])

    if not all_x_positions:
        return []

    # Cluster x positions to find column starts
    all_x_positions.sort()
    x_tolerance_col = 20
    column_starts: list[float] = []
    for x in all_x_positions:
        if not column_starts or x - column_starts[-1] > x_tolerance_col:
            column_starts.append(x)

    # Need at least 3 columns but not too many (likely text layout, not table)
    if len(column_starts) < 3 or len(column_starts) > 10:
        return []

    # Find rows that span multiple columns (potential table rows)
    table_rows = []
    for y_key in sorted_y_keys:
        words_in_row = sorted(rows_by_y[y_key], key=lambda w: w["x0"])

        # Assign words to columns
        row_data = [""] * len(column_starts)
        for word in words_in_row:
            # Find the closest column
            best_col = 0
            min_dist = float("inf")
            for i, col_x in enumerate(column_starts):
                dist = abs(word["x0"] - col_x)
                if dist < min_dist:
                    min_dist = dist
                    best_col = i

            word_text = _strip_pua(word["text"])
            if row_data[best_col]:
                row_data[best_col] += " " + word_text
            else:
                row_data[best_col] = word_text

        row_data = [_fix_hebrew_extraction(cell) for cell in row_data]

        # Only include rows that have content in multiple columns
        non_empty = sum(1 for cell in row_data if cell.strip())
        if non_empty >= 2:
            table_rows.append(row_data)

    # Validate table quality - tables should have:
    # 1. Enough rows (at least 3 including header)
    # 2. Short cell content (tables have concise data, not paragraphs)
    # 3. Consistent structure across rows
    if len(table_rows) < 3:
        return []

    # Check if cells contain short, structured data (not long text)
    long_cell_count = 0
    total_cell_count = 0
    for row in table_rows:
        for cell in row:
            if cell.strip():
                total_cell_count += 1
                # If cell has more than 30 chars, it's likely prose text
                if len(cell.strip()) > 30:
                    long_cell_count += 1

    # If more than 30% of cells are long, this is probably not a table
    if total_cell_count > 0 and long_cell_count / total_cell_count > 0.3:
        return []

    return [table_rows]


# A pointed letter standing alone before more Hebrew: the first piece of a
# word that extraction split after a vowel point (`נִ פְ עַל`). Real text has
# few one-letter pointed words; `convert_driver.py` measures the same thing.
_SPLIT_POINTED_WORD_RE = re.compile(
    "(?<![" + _HEBREW_LETTER_RANGES + _HEBREW_MARKS + "])[" + _HEBREW_LETTER_RANGES + "]"
    "[" + _HEBREW_MARKS + "]+ (?=[" + _HEBREW_LETTER_RANGES + "])"
)


def _split_pointed_word_count(text: str) -> int:
    return len(_SPLIT_POINTED_WORD_RE.findall(text))


def _non_blank_line_count(text: str) -> int:
    return sum(1 for line in text.split("\n") if line.strip())


_STRETCHED_SPACE_RE = re.compile(r"(?<=\S)  +(?=\S)")


def _stretched_space_count(text: str) -> int:
    """
    Runs of two or more spaces inside a line. pdfminer writes the extra width
    of a justified line as extra spaces (`בעבר  הילדים  שיחקו`), and once a
    text has them on most lines it has not read the page the way the per-page
    pass has.
    """
    return len(_STRETCHED_SPACE_RE.findall(text))


_RUNNING_HEADER_WORD_RE = re.compile(r"[^\W\d_]{2,}")


def _single_cell_table_text(line: str) -> str | None:
    """Text of a one-cell pipe row, or None for a real multi-column row."""
    stripped = line.strip()
    if stripped.startswith("|") and stripped.endswith("|") and stripped.count("|") == 2:
        return stripped[1:-1].strip()
    return None


def _repeated_margin_labels(labels_by_page: dict[int, list[str]]) -> set[str]:
    """
    The side labels that stand on a third of the pages (and at least three):
    the document's name set sideways in the margin. Like a running header,
    repeated text that no one reads twice; unlike one it is not at the edge of
    the page text, so `_drop_running_headers` never saw it.
    """
    # A short document keeps its label: on a three-page exam specification the
    # year in the margin is information, not furniture.
    if len(labels_by_page) < 8:
        return set()
    pages_with: dict[str, int] = {}
    for labels in labels_by_page.values():
        for label in {label.strip() for label in labels if label.strip()}:
            pages_with[label] = pages_with.get(label, 0) + 1
    need = max(4, len(labels_by_page) // 3)
    return {label for label, pages in pages_with.items() if pages >= need}


def _drop_label_lines(chunk: str, repeated: set[str], own_labels: list[str]) -> str:
    """
    The page text without the lines that are a repeated side label: where the
    label stood in this page's margin, or at the edge of the page text (a
    turned page, whose label is no longer sideways). The same words in the
    middle of a page, or on the title page, are text.
    """
    lines = chunk.split("\n")
    filled = [i for i, line in enumerate(lines) if line.strip()]
    # A sparse page (a title page) has every line at its edge.
    edge = set(filled[:2] + filled[-2:]) if len(filled) >= 8 else set()
    own = {label.strip() for label in own_labels}
    kept = [
        line
        for i, line in enumerate(lines)
        if line.strip() not in repeated or (line.strip() not in own and i not in edge)
    ]
    return "\n".join(kept).strip("\n")


_PRINTED_PAGE_NUMBER_RE = re.compile(
    r"^(?:([0-9]{1,4})|[-–—]\s*([0-9]{1,4})\s*[-–—])$"
)


def _printed_page_number(line: str) -> int | None:
    match = _PRINTED_PAGE_NUMBER_RE.match(line.strip())
    return int(match.group(1) or match.group(2)) if match else None


def _drop_page_numbers(pages: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """
    The pages without their printed page number: a line of digits alone, which
    is the page's sequence number plus a constant (a chapter lifted out of a
    book starts at 151). The constant is the one most pages agree on, and only
    that number is removed from a page, so a figure standing alone in the
    text is kept. Needs at least four pages agreeing: with fewer there is no
    telling a page number from a number.
    """
    offsets: dict[int, int] = {}
    for n, chunk in pages:
        for line in chunk.split("\n"):
            printed = _printed_page_number(line)
            if printed is not None:
                offset = printed - n
                offsets[offset] = offsets.get(offset, 0) + 1
    if not offsets:
        return pages
    offset, votes = max(offsets.items(), key=lambda item: item[1])
    if votes < 4 or votes < 0.3 * len(pages):
        return pages
    result = []
    for n, chunk in pages:
        wanted = n + offset
        lines = chunk.split("\n")
        for i, line in enumerate(lines):
            if _printed_page_number(line) == wanted:
                del lines[i]
                break
        result.append((n, "\n".join(lines).strip("\n")))
    return result


def _running_header_key(line: str) -> tuple[str, ...] | None:
    """
    The words of a line that could be a running header, in a fixed order, or
    None for a line too short to tell from text. The page number comes out
    of the key, and so does the order: the same header came out with its
    number first on one page and last on the next, and with the section name
    on either side of the rest.
    """
    if line.lstrip().startswith("|"):
        return None
    words = _RUNNING_HEADER_WORD_RE.findall(line)
    if len(words) < 4 or sum(len(word) for word in words) < 15:
        return None
    return tuple(sorted(words))


def _drop_running_headers(chunks: list[str]) -> list[str]:
    """
    The page texts without their running headers and footers, the line that
    says who made the document and what it is called at the top of every
    page, followed by the page number. It is repeated text that no one reads
    twice, and in the output it cut each page's text off from the page after.

    A line is one when it is at the edge of its page (one of the first or last
    two lines), has the same words (`_running_header_key`) as the edge lines
    of at least a third of the pages, and at least three. Edge only, because
    the same long line in the middle of pages is content: an instruction
    repeated on every worksheet.

    The same letters in another order are the same header: a title can come out
    mirrored on some pages. A shorter line (a "Contents" button) is one when it
    is at the edge of at least half of the pages, and at least six.
    """
    if len(chunks) < 4:
        return chunks
    edge_keys: list[dict[int, tuple[str, ...]]] = []
    pages_with_key: dict[tuple[str, ...], int] = {}
    for chunk in chunks:
        lines = chunk.split("\n")
        filled = [i for i, line in enumerate(lines) if line.strip()]
        keys = {}
        for i in set(filled[:2] + filled[-2:]):
            key = _running_header_key(lines[i])
            if key is not None:
                keys[i] = key
        edge_keys.append(keys)
        for key in set(keys.values()):
            pages_with_key[key] = pages_with_key.get(key, 0) + 1
    repeated = {
        key for key, pages in pages_with_key.items() if pages >= max(3, len(chunks) // 3)
    }
    edge_letters: list[dict[int, str]] = []
    pages_with_letters: dict[str, int] = {}
    for chunk in chunks:
        lines = chunk.split("\n")
        filled = [i for i, line in enumerate(lines) if line.strip()]
        letters = {}
        for i in set(filled[:2] + filled[-2:]):
            line = lines[i]
            if line.startswith("\x00"):
                continue
            if line.startswith("|"):
                line = _single_cell_table_text(line)
                if line is None:
                    continue
                letters[i] = "table:" + _letters_key(line)
            else:
                letters[i] = "text:" + _letters_key(line)
        edge_letters.append(letters)
        for key in set(letters.values()):
            pages_with_letters[key] = pages_with_letters.get(key, 0) + 1
    repeated_letters = {
        key
        for key, pages in pages_with_letters.items()
        if len(key) >= 4 and pages >= max(6, len(chunks) / 2)
    }
    for chunk, keys in zip(chunks, edge_keys):
        lines = chunk.split("\n")
        repeated_letters |= {"text:" + _letters_key(lines[i]) for i, key in keys.items() if key in repeated}
    if not repeated and not repeated_letters:
        return chunks
    result = []
    for chunk, keys, letters in zip(chunks, edge_keys, edge_letters):
        lines = chunk.split("\n")
        kept = [
            line
            for i, line in enumerate(lines)
            if keys.get(i) not in repeated and letters.get(i) not in repeated_letters
        ]
        result.append("\n".join(kept).strip("\n"))
    return result


def _drop_repeated_single_cell_rows(chunks: list[str]) -> list[str]:
    """Drops boxed page titles even when extraction places them mid-page."""
    if len(chunks) < 4:
        return chunks
    per_page = [
        {
            _letters_key(text)
            for line in chunk.splitlines()
            if (text := _single_cell_table_text(line))
        }
        for chunk in chunks
    ]
    counts: dict[str, int] = {}
    for keys in per_page:
        for key in keys:
            if len(key) >= 4:
                counts[key] = counts.get(key, 0) + 1
    repeated = {
        key
        for key, count in counts.items()
        if count >= 4 and count >= 0.25 * len(chunks)
    }
    if not repeated:
        return chunks
    cleaned = []
    for chunk in chunks:
        kept = []
        for line in chunk.splitlines():
            text = _single_cell_table_text(line)
            if text is None or _letters_key(text) not in repeated:
                kept.append(line)
        cleaned.append("\n".join(kept).strip("\n"))
    return cleaned


def _letters_key(line: str) -> str:
    """
    The letters of a line in sorted order. A header in a display font comes out
    reversed and spaced differently from page to page; its letters stay.
    """
    return "".join(sorted(c for c in line if c.isalpha()))


def _geometric_edge_lines(page: Any) -> list[tuple[int, str]]:
    """
    Small text in the outer seven percent of a page, as `(vertical_slot, text)`.

    The slot, not the decoded words, identifies recurring furniture. This
    matters when a damaged font turns the same footer into a different-looking
    string on every page. Large chapter headings near the edge are excluded;
    a lone number remains eligible because it is commonly the page number.
    """
    page_top, page_bottom = page.bbox[1], page.bbox[3]
    height = page_bottom - page_top
    if height <= 0:
        return []
    try:
        words = page.extract_words(
            keep_blank_chars=False,
            x_tolerance=3,
            y_tolerance=2,
            extra_attrs=["size"],
        )
    except Exception:
        return []
    sizes = [float(c.get("size", 0)) for c in page.chars if c.get("size")]
    if not sizes:
        return []
    body_size = sorted(sizes)[len(sizes) // 2]
    rows: list[list[dict]] = []
    for word in sorted(words, key=lambda w: ((w["top"] + w["bottom"]) / 2, w["x0"])):
        centre = (word["top"] + word["bottom"]) / 2
        if rows:
            previous = sum((w["top"] + w["bottom"]) / 2 for w in rows[-1]) / len(rows[-1])
        else:
            previous = -1000
        if rows and abs(centre - previous) <= 3:
            rows[-1].append(word)
        else:
            rows.append([word])
    found = []
    for row in rows:
        centre = sum((w["top"] + w["bottom"]) / 2 for w in row) / len(row)
        position = (centre - page_top) / height
        if not (position <= 0.07 or position >= 0.93):
            continue
        text = " ".join(w["text"].strip() for w in row if w["text"].strip())
        if not text:
            continue
        size = sum(float(w.get("size", body_size)) for w in row) / len(row)
        extreme = position <= 0.025 or position >= 0.975
        if size <= 0.9 * body_size or extreme or re.fullmatch(r"\d{1,4}", text):
            fixed = _fix_hebrew_page_text(_strip_pua(text)).strip()
            if fixed:
                found.append((round(position * 100), fixed))
    return found


def _drop_geometric_furniture(
    pages: list[tuple[int, str]], edge_lines: dict[int, list[tuple[int, str]]]
) -> list[tuple[int, str]]:
    """Drops each page's own edge line when its coordinate slot recurs."""
    pages_at_slot: dict[int, set[int]] = {}
    for number, candidates in edge_lines.items():
        for slot, _text in candidates:
            pages_at_slot.setdefault(slot, set()).add(number)
    need = max(4, math.ceil(0.25 * len(pages)))
    recurring = {slot for slot, numbers in pages_at_slot.items() if len(numbers) >= need}
    if not recurring:
        return pages
    result = []
    for number, chunk in pages:
        candidates = [text for slot, text in edge_lines.get(number, []) if slot in recurring]
        keys = {_letters_key(text) for text in candidates if _letters_key(text)}
        numbers = {text.strip() for text in candidates if text.strip().isdigit()}
        kept = [
            line
            for line in chunk.split("\n")
            if _letters_key(line) not in keys and line.strip().lstrip("# ").strip() not in numbers
        ]
        result.append((number, "\n".join(kept).strip("\n")))
    return result


def _alternating_header_keys(tops: list[tuple[int, str]]) -> set[str]:
    """
    Which page-top lines are running headers of a book that prints its title on
    one side of the spread and the chapter's title on the other.

    `tops` holds `(page_number, _letters_key(first line))` for every page, in
    page order. Returns the keys to remove from the top of their pages.
    """
    pages_of: dict[str, list[int]] = {}
    for number, key in tops:
        if key:
            pages_of.setdefault(key, []).append(number)
    headers = set()
    for key, numbers in pages_of.items():
        if len(numbers) < 4:
            continue
        # A header is missing from chapter openings and blank pages, so not
        # every gap is 2; a heading that recurs in the text has few such gaps.
        gaps = [b - a for a, b in zip(numbers, numbers[1:])]
        if sum(gap == 2 for gap in gaps) >= 0.6 * len(gaps):
            headers.add(key)
    return headers


def _drop_alternating_headers(pages: list[tuple[int, str]]) -> list[tuple[int, str]]:
    """The pages without the headers `_alternating_header_keys` names."""
    split = [(n, chunk.lstrip("\n").split("\n")) for n, chunk in pages]
    headers = _alternating_header_keys(
        [(n, _letters_key(lines[0])) for n, lines in split]
    )
    result = []
    opened: set[str] = set()
    for n, lines in split:
        key = _letters_key(lines[0])
        # The first one stays: a chapter's opening page carries the title that
        # its running header repeats, and it is the only place it is a heading.
        if key in headers and key in opened:
            lines = lines[1:]
        opened.add(key)
        result.append((n, "\n".join(lines).strip("\n")))
    return result


def _page_heading_candidates(page: Any) -> tuple[list[tuple[str, float, bool, str | None]], dict[float, int]]:
    """
    The lines of a page that are set in one size and weight, as
    `(letters, size, bold)`, and how many characters each size has. A line is
    cut where the baseline moves by more than two points; a line whose
    characters differ in size or weight (two columns side by side, a bold
    label before its text) is left out, it cannot be a heading.

    `letters` is the line's letters in sorted order, so that the line can be
    found again in the text whatever order extraction gave its words.
    """
    chars = [
        c
        for c in page.chars
        if c.get("upright", True) and c["text"][:1].isalnum()
    ]
    sizes: dict[float, int] = {}
    for c in chars:
        size = round(c["size"] * 2) / 2
        sizes[size] = sizes.get(size, 0) + 1
    chars.sort(key=lambda c: c["bottom"])
    lines: list[list[dict]] = []
    for c in chars:
        if lines and c["bottom"] - lines[-1][-1]["bottom"] <= 2:
            lines[-1].append(c)
        else:
            lines.append([c])
    all_chars = [c for c in page.chars if c.get("upright", True)]
    candidates = []
    for line in lines:
        line_sizes = {round(c["size"] * 2) / 2 for c in line}
        bold_flags = {"bold" in c["fontname"].lower() for c in line}
        if len(line_sizes) != 1 or len(bold_flags) != 1 or len(line) > 100:
            continue
        key = "".join(sorted(c["text"] for c in line))
        candidates.append(
            (key, line_sizes.pop(), bold_flags.pop(), _logical_hebrew_line(line, all_chars))
        )
    return candidates, sizes


_PLAIN_HEBREW_LINE = re.compile("[\u05d0-\u05ea\u05b0-\u05c7 \\-'\"\u05f3\u05f4,.:?!()]+")


def _logical_hebrew_line(line: list[dict], page_chars: list[dict]) -> str | None:
    """
    A heading line read the way the eye reads it, for a line of Hebrew only
    (letters, spaces and plain punctuation): the characters right to left. Its
    text came out of the page's line reading backwards when the other lines
    around it voted the other way, as a heading above a table does
    (`הרומה תמרב` for `ברמת המורה`). None for a line with digits or Latin
    letters, whose runs would come out reversed by a plain right-to-left sort.
    """
    top = min(c["top"] for c in line) - 2
    bottom = max(c["bottom"] for c in line) + 2
    left = min(c["x0"] for c in line) - 1
    right = max(c["x1"] for c in line) + 1
    chars = [
        c for c in page_chars
        if top <= c["top"] and c["bottom"] <= bottom and left <= c["x0"] and c["x1"] <= right
    ]
    if not chars:
        return None
    chars.sort(key=lambda c: -c["x0"])
    size = max(c["size"] for c in chars)
    text = ""
    previous = None
    for c in chars:
        if previous is not None and c["text"] != " " and not text.endswith(" "):
            if previous["x0"] - c["x1"] > 0.25 * size:
                text += " "
        text += c["text"]
        previous = c
    text = text.strip()
    if not text or not _PLAIN_HEBREW_LINE.fullmatch(text) or not _RTL_CHAR_PATTERN.search(text):
        return None
    return re.sub(r" {2,}", " ", text)


def _page_paragraph_starts(page: Any) -> list[str]:
    """
    The lines of a page that begin a paragraph, as sorted letters (the key of
    `_page_heading_candidates`). Lines of one paragraph sit at the page's usual
    line gap; a paragraph is set apart by a clearly larger one. "Usual" is
    measured on the page itself (the median gap), so a loosely or tightly set
    document needs no setting, and a page where every line is set apart
    (a list, a poem) shows no paragraph at all.
    """
    chars = [
        c
        for c in page.chars
        if c.get("upright", True) and c["text"][:1].isalnum()
    ]
    chars.sort(key=lambda c: c["bottom"])
    lines: list[list[dict]] = []
    for c in chars:
        if lines and c["bottom"] - lines[-1][-1]["bottom"] <= 2:
            lines[-1].append(c)
        else:
            lines.append([c])
    if len(lines) < 6:
        return []
    spans = [(min(c["top"] for c in l), max(c["bottom"] for c in l)) for l in lines]
    gaps = [max(spans[i][0] - spans[i - 1][1], 0.0) for i in range(1, len(lines))]
    usual = sorted(gaps)[len(gaps) // 2]
    starts = []
    for index, gap in enumerate(gaps, start=1):
        if gap >= max(usual * 2, usual + 4) and len(lines[index]) <= 100:
            starts.append("".join(sorted(c["text"] for c in lines[index])))
    return starts


def _mark_paragraphs(chunk: str, starts: list[str]) -> str:
    """The page text with an empty line before each line in `starts`."""
    if not starts:
        return chunk
    wanted: dict[str, int] = {}
    for key in starts:
        wanted[key] = wanted.get(key, 0) + 1
    out: list[str] = []
    for line in chunk.split("\n"):
        text = line.strip()
        key = "".join(sorted(ch for ch in text if ch.isalnum()))
        # An empty line inside a table would end it.
        if text and wanted.get(key) and out and out[-1].strip() and text[0] != "|":
            wanted[key] -= 1
            out.append("")
        out.append(line)
    return "\n".join(out)


def _mark_headings(
    chunk: str,
    candidates: list[tuple[str, float, bool, str | None]],
    body_size: float,
    heading_sizes: list[float],
) -> str:
    """
    The page text with `#` in front of each line that is a heading. A line is
    one when it is set clearly larger than the text of the document (the
    level follows its size, the largest `#`, at most `###`), or when it is a
    short line, all bold, in the size of the text: `במליאה`, `בקבוצות`, `מהלך
    המשחק:` (`####`). The line is found in the text by its letters
    (`_page_heading_candidates`); a line the extraction rewrote does not
    match, and then stays as it was.
    """
    wanted: dict[str, list[str]] = {}
    logical_of: dict[str, str] = {}
    for key, size, bold, logical in candidates:
        # One letter is a drop cap or a label, not a heading.
        if len(key) < 2:
            continue
        if size >= body_size * 1.2:
            level = min(heading_sizes.index(round(size)) + 1, 3) if round(size) in heading_sizes else 3
            wanted.setdefault(key, []).append("#" * level)
        elif bold and size >= body_size * 0.95 and 2 <= len(key) <= 40:
            wanted.setdefault(key, []).append("####")
        else:
            continue
        if logical:
            logical_of[key] = logical
    if not wanted:
        return chunk
    lines = chunk.split("\n")
    for i, line in enumerate(lines):
        text = line.strip()
        if not text or text.startswith(("|", "#", "- ", "*")) or text[0].isdigit() and text[1:2] in ".)":
            continue
        key = "".join(sorted(ch for ch in text if ch.isalnum()))
        marks = wanted.get(key)
        if marks:
            # A bold word that ends a sentence, or a contents entry, is not a
            # heading of its own.
            if marks[0] == "####" and (
                text.endswith(".")
                or "…" in text
                or text.startswith(("•", "–", "-"))
                or len(text.split()) > 9
            ):
                continue
            # The line read backwards: the page's reading of it was
            # decided by the lines around it, not by its own letters.
            logical = logical_of.get(key)
            if logical and text != logical:
                letters = "".join(ch for ch in text if ch.isalnum())
                if letters == "".join(ch for ch in logical if ch.isalnum())[::-1]:
                    text = logical
            lines[i] = marks.pop(0) + " " + text
    return "\n".join(_tidy_headings(lines))


def _tidy_headings(lines: list[str]) -> list[str]:
    """
    The page's lines with its headings made sense of:

    - A page of mostly headings (half the lines, eight or more) is a diagram
      or a slide, its labels set large; none of them is a heading.
    - A title set over two lines (`# ליווי אישי` / `# בתהליך צמיחה`) is one
      heading; only the two largest levels, and only short ones.
    """
    marked = [i for i, line in enumerate(lines) if re.match(r"#{1,4} ", line)]
    filled = sum(1 for line in lines if line.strip())
    if len(marked) >= 8 and len(marked) >= 0.5 * filled:
        return [re.sub(r"^#{1,4} ", "", line) for line in lines]
    merged: list[str] = []
    for line in lines:
        match = re.match(r"(#{1,2}) (.+)", line)
        if merged and match:
            before = re.match(r"(#{1,2}) (.+)", merged[-1])
            if (
                before
                and before.group(1) == match.group(1)
                and len(before.group(2).split()) + len(match.group(2).split()) <= 8
            ):
                merged[-1] = f"{before.group(1)} {before.group(2)} {match.group(2)}"
                continue
        merged.append(line)
    return merged


def _join_letter_spaced_words(text: str) -> str:
    """
    A heading set with a space between its letters, `מ ב ו א`, as the word:
    every letter reads as a word of its own. Only a line made of nothing else,
    and not the letters in alphabet order, which is a list (`א ב ג ד`).
    """
    def join(match: "re.Match[str]") -> str:
        prefix, line = re.fullmatch(r"((?:#+ )?)(.*)", match.group(0)).groups()  # type: ignore[union-attr]
        letters = line.split()
        if all(a < b for a, b in zip(letters, letters[1:])):
            return match.group(0)
        return prefix + line.replace(" ", "")

    return re.sub(
        r"(?m)^(?:#+ )?[ \t]*[א-ת](?: [א-ת]){2,}[ \t]*$", join, text
    )


class PdfConverter(DocumentConverter):
    """
    Converts PDFs to Markdown.
    Supports extracting tables into aligned Markdown format (via pdfplumber).
    Falls back to pdfminer if pdfplumber is missing or fails.
    """

    def accepts(
        self,
        file_stream: BinaryIO,
        stream_info: StreamInfo,
        **kwargs: Any,
    ) -> bool:
        mimetype = (stream_info.mimetype or "").lower()
        extension = (stream_info.extension or "").lower()

        if extension in ACCEPTED_FILE_EXTENSIONS:
            return True

        for prefix in ACCEPTED_MIME_TYPE_PREFIXES:
            if mimetype.startswith(prefix):
                return True

        return False

    def convert(
        self,
        file_stream: BinaryIO,
        stream_info: StreamInfo,
        **kwargs: Any,
    ) -> DocumentConverterResult:
        if _dependency_exc_info is not None:
            raise MissingDependencyException(
                MISSING_DEPENDENCY_MESSAGE.format(
                    converter=type(self).__name__,
                    extension=".pdf",
                    feature="pdf",
                )
            ) from _dependency_exc_info[1].with_traceback(
                _dependency_exc_info[2]
            )  # type: ignore[union-attr]

        assert isinstance(file_stream, io.IOBase)

        # Read file stream into BytesIO for compatibility with pdfplumber
        pdf_bytes = io.BytesIO(file_stream.read())

        try:
            # Single pass: check every page for form-style content.
            # Pages with tables/forms get rich extraction; plain-text
            # pages are collected separately. page.close() is called
            # after each page to free pdfplumber's cached objects and
            # keep memory usage constant regardless of page count.
            markdown_chunks: list[str] = []
            chunk_pages: list[int] = []
            last_page_markdown.clear()
            _document_bracket_votes[:] = [0, 0]
            _document_letter_counts[:] = [0, 0]
            _pending_tables.clear()
            _column_sums.clear()
            _column_sum_areas.clear()
            last_unaligned_sum_pages.clear()
            _slanted_texts.clear()
            last_possible_sum_pages.clear()
            form_page_count = 0
            # Pages laid out as columns of running text; see the engine
            # choice after the loop.
            column_page_count = 0
            # Letters were corrected on the page itself; pdfminer reads the
            # file again and would bring the wrong ones back.
            repaired_glyphs = False
            numbered_pages: set[int] = set()
            plain_page_indices: list[int] = []
            # Tracked independently of markdown_chunks because
            # markdown_chunks is discarded entirely below when no page
            # has form-style content (the whole-document pdfminer
            # fallback is used instead) -- these notes must survive that.
            image_page_counts: dict[int, int] = {}
            # Per page, the lines that could be headings, and across the
            # document how many characters each font size has: the size of
            # the text is only known once every page has been read.
            heading_candidates: dict[int, list[tuple[str, float, bool, str | None]]] = {}
            document_sizes: dict[float, int] = {}
            paragraph_starts: dict[int, list[str]] = {}
            # 1-based page numbers whose layout-aware extraction path
            # raised and fell back to a plain per-page re-extraction --
            # surfaced as a validation warning by convert_driver.py so a
            # silently-degraded page doesn't look identical to a clean
            # conversion.
            degraded_page_numbers: list[int] = []
            labels_by_page: dict[int, list[str]] = {}
            edge_lines_by_page: dict[int, list[tuple[int, str]]] = {}

            with pdfplumber.open(pdf_bytes) as pdf:
                for page_idx, raw_page in enumerate(pdf.pages):
                    _page_direction[0] = None
                    raw_page = _stand_page_upright(pdf, raw_page)
                    page = raw_page
                    margin_labels: list[str] = []
                    passages: list[dict] = []
                    try:
                        edge_lines_by_page[page_idx + 1] = _geometric_edge_lines(
                            raw_page
                        )
                        repaired_glyphs |= _name_symbol_font_signs(raw_page)
                        repaired_glyphs |= _drop_letters_drawn_twice(raw_page)
                        repaired_glyphs |= _write_powers(raw_page)
                        _left_sums[0] = 0
                        _lifted_sizes.clear()
                        slanted_blocks = _lift_slanted_text(raw_page)
                        # Before the fractions: `4` over the rule of a step
                        # and `1 3` below it are not 4/1.
                        repaired_glyphs |= _lift_long_divisions(raw_page)
                        repaired_glyphs |= _fold_stacked_fractions(raw_page)
                        repaired_glyphs |= _lift_column_sums(raw_page)
                        repaired_glyphs |= _write_blank_boxes(raw_page)
                        repaired_glyphs |= _write_blank_rules(raw_page)
                        _level_item_letters(raw_page)
                        _close_exercise_gaps(raw_page)
                        if _left_sums[0] or _unaligned_sums(raw_page):
                            last_unaligned_sum_pages.append(page_idx + 1)
                        elif _unaligned_sums(raw_page, ruled=False) or _sums_without_sign(raw_page):
                            last_possible_sum_pages.append(page_idx + 1)
                        passages = _find_passages(raw_page)
                        footnote_blocks = _lift_footnotes(raw_page)
                        note_blocks = _once(slanted_blocks + _lift_tilted_notes(raw_page))
                        note_blocks += _lift_shaded_boxes(raw_page, passages)
                        note_blocks += footnote_blocks
                        margin_labels = _lift_margin_labels(raw_page)
                        labels_by_page[page_idx + 1] = list(margin_labels)
                        margin_labels = margin_labels + note_blocks
                        _mark_list_tabs(raw_page)
                        _split_letter_mark_chars(raw_page)
                        _snap_marks_to_letters(raw_page)
                        _align_mixed_size_baselines(raw_page)
                        page = _drop_overlapped_spaces(raw_page)
                        try:
                            candidates, page_sizes = _page_heading_candidates(page)
                            heading_candidates[page_idx + 1] = candidates
                            paragraph_starts[page_idx + 1] = _page_paragraph_starts(page)
                            for size, count in page_sizes.items():
                                document_sizes[size] = document_sizes.get(size, 0) + count
                            for size in _lifted_sizes:
                                size = round(size * 2) / 2
                                document_sizes[size] = document_sizes.get(size, 0) + 1
                        except Exception:
                            pass  # no headings for this page, nothing else lost
                        _page_letter_counts[:] = _letter_counts(
                            "".join(c["text"] for c in page.chars)
                        )
                        _document_letter_counts[0] += _page_letter_counts[0]
                        _document_letter_counts[1] += _page_letter_counts[1]
                        _set_page_direction(page)
                        page_content = None
                        if passages:
                            # Found again: the steps above moved or removed
                            # some of the characters the first search kept.
                            passages = _find_passages(page)
                            if passages:
                                page_content = _extract_page_with_passages(page, passages)
                        if page_content is None:
                            page_content = _extract_contents_page(page)
                        if page_content is None:
                            page_content = _extract_page_with_line_tables(page)
                        if page_content is None:
                            if _has_flowing_text_columns(page):
                                column_page_count += 1
                            else:
                                page_content = _extract_form_content_from_words(page)
                                if _is_scattered_labels(page, page_content):
                                    page_content = None
                        image_count = len(raw_page.images)
                        if image_count > 0:
                            image_page_counts[page_idx + 1] = image_count

                        if page_content is not None:
                            form_page_count += 1
                            if page_content.strip():
                                markdown_chunks.append(page_content)
                        else:
                            plain_page_indices.append(page_idx)
                            text = _extract_plain_page_text(page)
                            if text and text.strip():
                                fixed_text = _fix_hebrew_page_text(_strip_pua(text.strip()))
                                markdown_chunks.append(fixed_text)
                    except Exception:
                        # A single page's layout-aware extraction (bands,
                        # gutters, line-tables) can hit an edge case the
                        # heuristics above don't yet handle -- confirmed
                        # in practice via a page whose CropBox origin
                        # wasn't at y=0, which raised inside
                        # `_detect_row_bands`. Before this per-page
                        # isolation, that single page's exception
                        # propagated out of this whole loop and silently
                        # downgraded the ENTIRE document (all pages, not
                        # just the one) to the much cruder
                        # whole-document pdfminer fallback below --
                        # confirmed as the actual root cause of an
                        # otherwise-fine 145-page document converting
                        # badly throughout. Falling back to just this
                        # page's own plain `extract_text()` contains the
                        # damage to the one page that triggered it.
                        degraded_page_numbers.append(page_idx + 1)
                        try:
                            text = page.extract_text(
                                x_tolerance=_word_gap_tolerance(page)
                            )
                            if text and text.strip():
                                fixed_text = _fix_hebrew_page_text(
                                    _strip_pua(text.strip())
                                )
                                markdown_chunks.append(fixed_text)
                        except Exception:
                            pass  # this page's text is lost, but the rest of the document isn't

                    # Part of the page's own text, not a chunk of its own: the
                    # chunks are counted as pages, and three extra ones made a
                    # three-page document's footer a running header.
                    if any(passage["numbers"] for passage in passages):
                        numbered_pages.add(page_idx + 1)
                    if margin_labels:
                        own = markdown_chunks[len(chunk_pages):]
                        del markdown_chunks[len(chunk_pages):]
                        markdown_chunks.append("\n\n".join(own + margin_labels))
                    # Whatever this page added to the chunks belongs to it.
                    chunk_pages.extend(
                        [page_idx + 1] * (len(markdown_chunks) - len(chunk_pages))
                    )
                    raw_page.close()  # Free cached page data immediately

            # If no pages had form-style content, use pdfminer for
            # the whole document (better text spacing for prose) -- unless
            # the per-page text is the more trustworthy of the two:
            #
            # - a page was read as columns. pdfminer knows nothing of the
            #   column order worked out above, so switching to it would
            #   throw that away for the whole document;
            # - pdfminer shatters the text. A PDF that positions every word
            #   separately comes out of it one or two words to a line (a
            #   3-page document became 1,062 lines instead of 130). Nothing
            #   about such a file says so in advance, so the two results are
            #   compared: far more lines for the same text means fragments;
            # - pdfminer splits pointed words. It reads a gap after each
            #   zero-width vowel point as a space (`נִ פְ עַל`), which the
            #   per-page text no longer does (`_snap_marks_to_letters`).
            _page_direction[0] = None
            resolved_pages = [
                (
                    page_number,
                    _order_line_ranges(
                        _resolve_deferred_tables(chunk), page_number in numbered_pages
                    ),
                )
                for page_number, chunk in zip(chunk_pages, markdown_chunks)
            ]
            resolved_pages = [(n, chunk) for n, chunk in resolved_pages if chunk.strip()]
            resolved_pages = _drop_geometric_furniture(
                resolved_pages, edge_lines_by_page
            )
            resolved_pages = [(n, chunk) for n, chunk in resolved_pages if chunk.strip()]
            repeated_labels = _repeated_margin_labels(labels_by_page)
            if repeated_labels:
                resolved_pages = [
                    (n, _drop_label_lines(chunk, repeated_labels, labels_by_page.get(n, [])))
                    for n, chunk in resolved_pages
                ]
            resolved_pages = _drop_page_numbers(resolved_pages)
            resolved_pages = [(n, chunk) for n, chunk in resolved_pages if chunk.strip()]
            resolved_pages = [
                (n, chunk)
                for (n, _chunk), chunk in zip(
                    resolved_pages,
                    _drop_repeated_single_cell_rows(
                        _drop_running_headers([chunk for _n, chunk in resolved_pages])
                    ),
                )
                if chunk.strip()
            ]
            resolved_pages = _drop_alternating_headers(resolved_pages)
            resolved_pages = [(n, chunk) for n, chunk in resolved_pages if chunk.strip()]
            resolved_pages = [
                (n, _mark_paragraphs(chunk, paragraph_starts.get(n, [])))
                for n, chunk in resolved_pages
            ]
            if document_sizes:
                body_size = max(document_sizes, key=lambda size: document_sizes[size])
                heading_sizes = sorted(
                    {
                        round(size)
                        for found in heading_candidates.values()
                        for _key, size, _bold, _logical in found
                        if size >= body_size * 1.2
                    },
                    reverse=True,
                )
                resolved_pages = [
                    (
                        n,
                        _mark_headings(
                            chunk, heading_candidates.get(n, []), body_size, heading_sizes
                        ),
                    )
                    for n, chunk in resolved_pages
                ]
            resolved_pages = [
                (n, _write_column_sums(chunk.replace(_FRACTION_SLASH, "/")))
                for n, chunk in resolved_pages
            ]
            markdown_chunks = [chunk for _n, chunk in resolved_pages]
            last_page_markdown[:] = resolved_pages
            page_markdown = "\n\n".join(markdown_chunks).strip()
            if (
                form_page_count == 0
                and column_page_count == 0
                and not repaired_glyphs
                and not os.environ.get("MARKITDOWN_PDF_FORCE_PAGES")
            ):
                pdf_bytes.seek(0)
                markdown = _fix_hebrew_page_text(
                    _strip_pua(pdfminer.high_level.extract_text(pdf_bytes))
                )
                if _non_blank_line_count(markdown) > 1.5 * _non_blank_line_count(
                    page_markdown
                ) or _split_pointed_word_count(markdown) > _split_pointed_word_count(
                    page_markdown
                ) or _stretched_space_count(markdown) > 2 * _stretched_space_count(
                    page_markdown
                ) + 5:
                    markdown = page_markdown
            else:
                markdown = page_markdown
            if markdown is not page_markdown:
                last_page_markdown.clear()

        except Exception:
            # Fallback if pdfplumber fails
            last_page_markdown.clear()
            pdf_bytes.seek(0)
            markdown = _fix_hebrew_page_text(
                _strip_pua(pdfminer.high_level.extract_text(pdf_bytes))
            )

        # Fallback if still empty
        if not markdown:
            last_page_markdown.clear()
            pdf_bytes.seek(0)
            markdown = _fix_hebrew_page_text(
                _strip_pua(pdfminer.high_level.extract_text(pdf_bytes))
            )

        # Post-process to merge MasterFormat-style partial numbering with following text
        markdown = _merge_partial_numbering_lines(_join_letter_spaced_words(markdown))
        markdown = _swap_reversed_brackets(markdown)

        # Images (diagrams, illustrations, or numerals/content drawn as
        # graphics rather than text) are invisible to every text-extraction
        # path above -- there is no text layer to recover them from
        # without OCR. Silently skipping them makes the Markdown output
        # look like a faithful copy of the document when it isn't; a
        # summary of how many were skipped, and on which pages, at least
        # makes that gap visible instead of invisible.
        if image_page_counts:
            total_images = sum(image_page_counts.values())
            images_plural = "s" if total_images != 1 else ""
            pages_plural = "s" if len(image_page_counts) != 1 else ""
            page_list = ", ".join(
                f"p.{page}: {count}" for page, count in sorted(image_page_counts.items())
            )
            markdown += (
                f"\n\n---\n\n*This document contains {total_images} image{images_plural} "
                f"across {len(image_page_counts)} page{pages_plural} not represented "
                "above -- visual content such as diagrams, illustrations, or numerals "
                "drawn as graphics isn't recoverable as text without OCR. Per-page "
                f"counts: {page_list}.*"
            )

        # Surface per-page fallback recovery the same way as the image
        # note above -- a page that hit the try/except in the loop got a
        # cruder extraction than the rest of the document (no band/column/
        # table awareness), so it deserves a visible flag rather than
        # looking identical to a normal conversion.
        if degraded_page_numbers:
            pages_plural = "s" if len(degraded_page_numbers) != 1 else ""
            page_list = ", ".join(f"p.{p}" for p in sorted(degraded_page_numbers))
            markdown += (
                f"\n\n---\n\n*{len(degraded_page_numbers)} page{pages_plural} "
                f"({page_list}) hit an internal error during layout-aware extraction "
                "and fell back to plain text extraction for that page only -- text on "
                "those pages may be less reliably ordered than the rest of this "
                "document.*"
            )

        return DocumentConverterResult(markdown=markdown)
