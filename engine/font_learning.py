#!/usr/bin/env python3
"""
Learns a PDF font's code-to-letter table from OCR text.

Some PDFs carry a text layer that cannot be trusted: the fonts' ToUnicode
tables map the space to a letter, digits to letters, and shuffle the
alphabet itself, so the same word decodes differently from the page image.
OCR reads the pixels and gets the words right (without exact vowel points or
perfect tables), which gives this module something to learn from: every
word the text layer stores is a sequence of glyph codes, every word OCR read
is a candidate, and a glyph code that keeps landing on the same letter across
thousands of words is that letter. It is a substitution cipher with a known
vocabulary (the same document's OCR), solved by voting.

Only used after the normal conversion failed validation and OCR ran anyway,
and only adopted for a font where the learned table decodes the document's
words back into the OCR vocabulary far better than the table the file ships
with, so a healthy font is never touched.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict

HEBREW_LETTERS = "אבגדהוזחטיךכלםמןנסעףפץצקרשת"
_NIQQUD = re.compile("[֑-ׇ]")
_WORD = re.compile("[א-ת]+")

_MIN_TOKEN = 3  # shorter words are too ambiguous to vote with
_MAX_TOKEN = 14
_MIN_MASS = 3.0  # total vote weight a code needs before it may be assigned
_MIN_SHARE = 0.0  # minimum share of the vote (off: the margin below decides)
_MIN_MARGIN = 2.0  # the winning letter must beat the runner-up this many times
_ROUNDS = 8
# Adoption: the learned table must decode this much of the font's words, and
# nearly all of those must be real vocabulary words.
_MIN_DECODABLE = 0.6
_MIN_HIT_RATE = 0.9
# A font whose shipped table already decodes this well is left alone.
_HEALTHY_HIT_RATE = 0.9
_MIN_FONT_TOKENS = 300


def _pattern(sequence) -> tuple:
    seen: dict = {}
    return tuple(seen.setdefault(item, len(seen)) for item in sequence)


class Vocabulary:
    """The words of some texts, indexed by their letter-repetition pattern."""

    def __init__(self, texts) -> None:
        self.counts: Counter = Counter(
            word
            for text in texts
            for word in _WORD.findall(_NIQQUD.sub("", text))
            if len(word) >= 2
        )
        self.index: dict[tuple, list[tuple[str, int]]] = defaultdict(list)
        for word, count in self.counts.items():
            self.index[_pattern(word)].append((word, count))

    def __contains__(self, word: str) -> bool:
        return word in self.counts


def solve_font(
    tokens: Counter, vocab: Vocabulary, reserved=frozenset(), fixed: dict[int, str] | None = None
) -> dict[int, str]:
    """
    `tokens`: glyph-code tuples as the text layer stores them (a Hebrew word
    is stored in visual order, last letter first) -> how often. Returns the
    codes that could be assigned a letter with confidence. `reserved` codes
    (punctuation, digits) are never letters: they are stripped from the ends
    of a word, and a word with one inside is not used. `fixed` codes already
    have a trusted letter: they constrain the words and are never changed, so
    only the codes missing from a mostly-right table are learned.
    """
    fixed = dict(fixed or {})
    work = []
    for stored, frequency in tokens.items():
        start, end = 0, len(stored)
        while start < end and stored[start] in reserved:
            start += 1
        while end > start and stored[end - 1] in reserved:
            end -= 1
        stored = stored[start:end]
        if not _MIN_TOKEN <= len(stored) <= _MAX_TOKEN or any(c in reserved for c in stored):
            continue
        logical = stored[::-1]
        candidates = vocab.index.get(_pattern(logical))
        if candidates:
            work.append((logical, frequency, candidates))

    assigned: dict[int, str] = dict(fixed)
    for _ in range(_ROUNDS):
        votes: dict[int, Counter] = defaultdict(Counter)
        for logical, frequency, candidates in work:
            fitting = [
                (word, count)
                for word, count in candidates
                if all(assigned.get(code, word[i]) == word[i] for i, code in enumerate(logical))
            ]
            if not fitting:
                continue
            total = sum(count for _, count in fitting)
            for word, count in fitting:
                weight = frequency * count / total
                for code, letter in zip(logical, word):
                    votes[code][letter] += weight
        decided: dict[int, str] = dict(fixed)
        for code, tally in votes.items():
            if code in fixed:
                continue
            ranked = tally.most_common(2)
            letter, top = ranked[0]
            runner_up = ranked[1][1] if len(ranked) > 1 else 0.0
            mass = sum(tally.values())
            if mass >= _MIN_MASS and top / mass >= _MIN_SHARE and top >= _MIN_MARGIN * runner_up:
                decided[code] = letter
        if decided == assigned:
            break
        assigned = decided
    return assigned


_FINAL_LETTERS = "ךםןףץ"
_MIN_SUFFIX_VOTES = 8


def learn_final_letters(
    tokens: Counter, vocab: Vocabulary, assigned: dict[int, str], punctuation
) -> dict[int, str]:
    """
    Some tables give a final letter the code of a punctuation mark: `מומל!` is
    `מומלץ`, `בגו'` is `בגוף`. Such a code stands at the end of words whose
    letters are all known; when the word without it is not a word but the word
    with a final letter is, that code is that letter. A code that mostly
    follows complete words is real punctuation and is left alone.
    """
    votes: dict[int, Counter] = defaultdict(Counter)
    legit: Counter = Counter()
    for stored, frequency in tokens.items():
        logical = stored[::-1]
        if len(logical) < 4 or logical[-1] not in punctuation:
            continue
        if not all(code in assigned for code in logical[:-1]):
            continue
        stem = "".join(assigned[code] for code in logical[:-1])
        if stem in vocab:
            legit[logical[-1]] += frequency
            continue
        for letter in _FINAL_LETTERS:
            if stem + letter in vocab:
                votes[logical[-1]][letter] += frequency
    found: dict[int, str] = {}
    for code, tally in votes.items():
        ranked = tally.most_common(2)
        letter, top = ranked[0]
        runner_up = ranked[1][1] if len(ranked) > 1 else 0
        if top >= _MIN_SUFFIX_VOTES and top >= 2 * runner_up and top >= 2 * legit[code]:
            found[code] = letter
    return found


def agreement(tokens: Counter, mapping: dict[int, str], vocab: Vocabulary) -> tuple[float, float]:
    """
    (share of the words `mapping` can decode completely, share of those that
    are vocabulary words), weighted by how often each word occurs.
    """
    total = decodable = hits = 0
    for stored, frequency in tokens.items():
        if len(stored) < _MIN_TOKEN:
            continue
        total += frequency
        try:
            word = "".join(mapping[code] for code in reversed(stored))
        except KeyError:
            continue
        decodable += frequency
        if word in vocab:
            hits += frequency
    return (decodable / total if total else 0.0, hits / decodable if decodable else 0.0)


def reserved_codes(original: dict, widths: dict) -> set[int]:
    """
    Codes that are punctuation or digits, never letters: those the shipped
    table maps to an ASCII non-letter, plus codes of the digit width sitting
    in the run of known digits (a table that lies turns the digits 0-3 and 5
    into letters; their equal advance width and their place between the
    digits that it got right give them away).
    """
    reserved = {
        code for code, char in original.items()
        if isinstance(char, str) and len(char) == 1 and char.isascii() and not char.isalpha()
        and char != " "
        # `#`, `&` and `@` are what a table says for a letter it cannot place
        # (the app's own validator reads them that way), so they stay learnable.
        and char not in "#&@"
    }
    digits = [c for c, ch in original.items() if isinstance(ch, str) and len(ch) == 1 and ch.isascii() and ch.isdigit()]
    if len(digits) >= 3:
        counted = [round(widths[c]) for c in digits if widths.get(c)]
        if counted:
            digit_width = max(set(counted), key=counted.count)
            for code in range(min(digits) - 6, max(digits) + 1):
                # Only a code the table calls a letter is a lie to correct; a
                # code it does not know at all may well be a letter (a final mem
                # has the digits' width in some fonts).
                if (
                    _hebrew(original.get(code))
                    and widths.get(code)
                    and abs(widths[code] - digit_width) <= 3
                ):
                    reserved.add(code)
    return reserved


# -- Reading the text layer's glyph codes ---------------------------------------


def _hebrew(char) -> bool:
    return isinstance(char, str) and len(char) == 1 and "א" <= char <= "ת"


def extract_font_tokens(path: str, page_numbers: list[int] | None = None):
    """
    Walks the PDF's text lines with pdfminer and returns, per font, the words
    as glyph-code tuples. pdfminer is made to hand back the glyph code itself
    (as a private-use character) instead of the unreliable decoded letter.
    Returns {font_key: {"tokens": Counter, "original": {code: char}, "spaces": set,
    "widths": {code: advance}}}.
    """
    from markitdown.converters._pdf_converter import font_learning_key
    from pdfminer import pdffont
    from pdfminer.high_level import extract_pages
    from pdfminer.layout import LAParams, LTAnno, LTChar, LTTextLine

    classes = [pdffont.PDFCIDFont, pdffont.PDFSimpleFont]
    saved = {cls: cls.to_unichr for cls in classes}
    pairs: list[tuple[str, int]] = []
    pair_id: dict[tuple[str, int], int] = {}
    originals: dict[str, dict[int, str | None]] = defaultdict(dict)
    advances: dict[str, dict[int, float]] = defaultdict(dict)

    def make_to_unichr(original_to_unichr):
        def to_unichr(self, cid):  # type: ignore[no-untyped-def]
            key = font_learning_key(self)
            pair = (key, cid)
            number = pair_id.get(pair)
            if number is None:
                number = len(pairs)
                pair_id[pair] = number
                pairs.append(pair)
                advances[key][cid] = (getattr(self, "widths", None) or {}).get(cid, 0)
                try:
                    originals[key][cid] = original_to_unichr(self, cid)
                except Exception:
                    originals[key][cid] = None
            return chr(0xF0000 + number)

        return to_unichr

    def text_lines(layout_object):
        if isinstance(layout_object, LTTextLine):
            yield layout_object
        elif hasattr(layout_object, "__iter__"):
            for child in layout_object:
                yield from text_lines(child)

    lines: list[list[int]] = []  # pair numbers, -1 where the layout inserted a space
    for cls in classes:
        cls.to_unichr = make_to_unichr(saved[cls])
    try:
        selected = (
            {number - 1 for number in page_numbers if number >= 1}
            if page_numbers is not None
            else None
        )
        for page in extract_pages(path, page_numbers=selected, laparams=LAParams()):
            for line in text_lines(page):
                numbers = []
                for item in line:
                    if isinstance(item, LTChar):
                        text = item.get_text()
                        if len(text) == 1 and 0xF0000 <= ord(text) < 0xF0000 + len(pairs):
                            numbers.append(ord(text) - 0xF0000)
                        else:
                            numbers.append(-1)
                    elif isinstance(item, LTAnno):
                        numbers.append(-1)
                lines.append(numbers)
    finally:
        for cls in classes:
            cls.to_unichr = saved[cls]

    frequency: dict[str, Counter] = defaultdict(Counter)
    for numbers in lines:
        for number in numbers:
            if number >= 0:
                key, cid = pairs[number]
                frequency[key][cid] += 1
    spaces: dict[str, set[int]] = {}
    for key, counter in frequency.items():
        # The space is the font's most frequent code by a clear margin (about
        # one character in six), whatever its table calls it. Codes the table
        # also calls a space are believed only if they have that code's
        # advance width (one font calls two letters "space"). Without a clear
        # winner (a short run of text), glyph 3 -- the space in TrueType
        # subsets -- if it is among the most frequent codes, else whatever the
        # table calls a space.
        found: set[int] = set()
        widths = advances[key]
        total = sum(counter.values())
        ranked = counter.most_common(2)
        base = None
        if total >= 300 and ranked[0][1] / total >= 0.13 and (
            len(ranked) < 2 or ranked[0][1] >= 1.3 * ranked[1][1]
        ):
            base = ranked[0][0]
        elif 3 in counter and 3 in {cid for cid, _ in counter.most_common(5)}:
            base = 3
        if base is not None:
            found.add(base)
        for cid, char in originals[key].items():
            if char != " " or cid == base:
                continue
            if base is not None and widths.get(base):
                if abs(widths.get(cid, 0) - widths[base]) <= 0.25 * widths[base]:
                    found.add(cid)
            elif base is None:
                found.add(cid)
        spaces[key] = found

    tokens: dict[str, Counter] = defaultdict(Counter)
    for numbers in lines:
        current: list[int] = []
        current_key = None

        def flush() -> None:
            if current and current_key is not None:
                tokens[current_key][tuple(current)] += 1
            current.clear()

        for number in numbers:
            if number < 0:
                flush()
                current_key = None
                continue
            key, cid = pairs[number]
            if key != current_key:
                flush()
                current_key = key
            if cid in spaces[key]:
                flush()
                continue
            mark = originals[key].get(cid)
            if isinstance(mark, str) and len(mark) == 1 and "\u0591" <= mark <= "\u05c7":
                continue  # vowel points and cantillation sit inside words, they are not letters
            current.append(cid)
        flush()

    return {
        key: {"tokens": tokens[key], "original": originals[key], "spaces": spaces[key], "widths": advances[key]}
        for key in frequency
    }


def learn(
    path: str, ocr_texts, page_numbers: list[int] | None = None
) -> dict[str, dict]:
    """
    Learned tables for the fonts of `path` whose shipped table fails and whose
    learned one decodes the document's words back into what OCR read. Returns
    {font_key: {"letters": {code: letter}, "spaces": [codes]}}, possibly empty.
    """
    vocab = Vocabulary(ocr_texts)
    if not vocab.counts:
        return {}
    learned: dict[str, dict] = {}
    for key, font in extract_font_tokens(path, page_numbers=page_numbers).items():
        tokens: Counter = font["tokens"]
        original = font["original"]
        weight = sum(tokens.values())
        if weight < _MIN_FONT_TOKENS:
            continue
        characters = [char for char in original.values() if char]
        if not characters or sum(map(_hebrew, characters)) < 0.3 * len(characters):
            continue
        shipped = {cid: char for cid, char in original.items() if _hebrew(char)}
        shipped_decodable, shipped_hits = agreement(tokens, shipped, vocab)
        reserved = reserved_codes(original, font["widths"])
        if shipped_decodable >= _MIN_DECODABLE and shipped_hits >= _HEALTHY_HIT_RATE:
            # A table that is right where it speaks may still be missing codes
            # (a final mem, a letter dropped from the CMap): learn only those.
            letters = solve_font(tokens, vocab, reserved, fixed=shipped)
            letters.update(learn_final_letters(tokens, vocab, letters, reserved))
            if len(letters) > len(shipped):
                decodable, hits = agreement(tokens, letters, vocab)
                if decodable > shipped_decodable and hits >= shipped_hits - 0.03:
                    learned[key] = {"letters": letters, "spaces": sorted(font["spaces"])}
            continue
        letters = solve_font(tokens, vocab, reserved)
        letters.update(learn_final_letters(tokens, vocab, letters, reserved))
        decodable, hits = agreement(tokens, letters, vocab)
        if decodable >= _MIN_DECODABLE and hits >= _MIN_HIT_RATE:
            learned[key] = {"letters": letters, "spaces": sorted(font["spaces"])}
    return learned
