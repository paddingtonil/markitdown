"""
Text, HTML and XML versions of a PDF, loaded together with it.

Another program's export of the same document is a second reading of it. It
never replaces the converter's text: such exports turn a shaded passage into a
table, glue words together and store Hebrew backwards. It is used to check:

  txt, html   words the export has and the result lacks; an HTML export with one
              block per page also judges the pages completeness.py cannot
  xml         tables the export has and that came out as plain text

A file that turns out to belong to another document is named and ignored.
"""

from __future__ import annotations

import os
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field

import completeness

EXTENSIONS = (".txt", ".html", ".htm", ".xml")

_NIQQUD = "\u0591-\u05c7"
# An export can tear a pointed word at its vowel points (`הקָ סְ פִּ`). Such a
# word and its neighbours say nothing about what the page holds.
_POINTED = re.compile(rf"(?:\S+[ \t])?\S*[{_NIQQUD}]\S*(?:[ \t]\S+)?")
_HEBREW = re.compile("[א-ת]")
_LETTER = re.compile(r"[^\W_]")
_PRINTED_PAGE_NUMBER = re.compile(r"^\s*-\s*\d{1,4}\s*-\s*$", re.M)
_PAGE_BLOCK = re.compile(r"(?:^|[\s_-])(?:\w*page\w*|pf)(?:$|[\s\d_-])", re.I)
# Below this share of its words in the result, a file is another document.
_SAME_DOCUMENT = 0.5
# The limits completeness.py uses for a whole document, doubled: two programs
# split words differently, which is not lost text.
_MIN_LOST_WORDS = 10
_MAX_LOSS = 0.04
_SAMPLE = 8


@dataclass
class Reading:
    name: str
    text: str = ""
    pages: list[str] = field(default_factory=list)  # one per PDF page, or none
    tables: list[list[list[str]]] = field(default_factory=list)
    error: bool = False


def _decode(data: bytes) -> str:
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        return data.decode("utf-16")
    for encoding in ("utf-8-sig", "cp1255"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            pass
    return data.decode("utf-8", "replace")


def _points(style: str | None, name: str) -> float:
    match = re.search(rf"(?:^|[;\s]){name}\s*:\s*(-?[\d.]+)", style or "")
    return float(match.group(1)) if match else 0.0


def _placed_lines(block) -> str | None:
    """The lines of a page whose pieces of text are placed one by one, or None
    for a page whose text simply flows."""
    rows: dict[int, list[tuple[float, str]]] = defaultdict(list)
    placed = 0
    leaves = [element for element in block.iter("span", "div", "p") if (element.text or "") != ""]
    for element in leaves:
        left = top = 0.0
        node, inner = element, True
        while node is not None and node is not block:
            style = node.get("style") or ""
            left += _points(style, "left")
            top += _points(style, "top")
            scale = re.search(r"(?:^|[;\s])transform\s*:\s*matrix\(\s*(-?[\d.]+)", style)
            if scale and not inner:
                # The scale applies to what lies inside the element, not to its own place.
                own = _points(style, "left")
                left = own + (left - own) * float(scale.group(1))
            node, inner = node.getparent(), False
        placed += bool(left or top)
        rows[round(top)].append((left, element.text))
    if not leaves or placed < 0.5 * len(leaves):
        return None
    return "\n".join(
        "".join(text for _left, text in sorted(rows[top], key=lambda piece: piece[0])) for top in sorted(rows)
    )


def _read_html(data: bytes, page_count: int) -> tuple[str, list[str]]:
    from lxml import html

    root = html.document_fromstring(_decode(data).encode("utf-8"), parser=html.HTMLParser(encoding="utf-8", huge_tree=True))
    for element in list(root.iter("script", "style", "noscript", "head", "title")):
        element.drop_tree()
    blocks: dict[str, list] = defaultdict(list)
    for element in root.iter("div", "section"):
        for name in {element.get("class") or "", re.sub(r"\d+", "", element.get("id") or "")}:
            if _PAGE_BLOCK.search(name):
                blocks[name].append(element)
    for elements in blocks.values():
        if len(elements) == page_count:
            pages = [_placed_lines(block) or _flowing_text(block) for block in elements]
            return "\n".join(pages), pages
    return _placed_lines(root) or _flowing_text(root), []


_INLINE = {"span", "a", "b", "i", "u", "em", "strong", "font", "sub", "sup", "small", "mark"}


def _flowing_text(root) -> str:
    """The text of ordinary HTML: a new line at every block, none inside a word
    that is partly bold."""
    from lxml import etree

    out = []
    for event, element in etree.iterwalk(root, events=("start", "end", "comment", "pi")):
        is_element = isinstance(element.tag, str)
        block = is_element and element.tag not in _INLINE
        if event == "start":
            out.append(("\n" if block else "") + (element.text or ""))
        else:
            out.append(("\n" if block else "") + (element.tail or "" if element is not root else ""))
    return "".join(out)


def _read_xml(data: bytes) -> tuple[str, list[list[list[str]]]]:
    from lxml import etree

    # The file is untrusted: no entity expansion, no network access.
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    root = etree.fromstring(data, parser)
    tables = []
    for table in root.iter("{*}table"):
        rows = []
        for row in table.iter("{*}row", "{*}tr"):
            cells = [" ".join("".join(cell.itertext()).split()) for cell in row.iter("{*}cell", "{*}td", "{*}th", "{*}entry")]
            if cells:
                rows.append(cells)
        if rows:
            tables.append(rows)
    return "\n".join(piece for piece in root.itertext() if piece.strip()), tables


def read(path: str, page_count: int) -> Reading:
    reading = Reading(os.path.basename(path))
    try:
        with open(path, "rb") as handle:
            data = handle.read()
        suffix = os.path.splitext(path)[1].lower()
        if suffix == ".xml":
            reading.text, reading.tables = _read_xml(data)
        elif suffix in (".html", ".htm"):
            reading.text, reading.pages = _read_html(data, page_count)
        else:
            reading.text = _decode(data)
            pages = reading.text.split("\f")
            if pages and not pages[-1].strip():
                pages.pop()
            if page_count > 1 and len(pages) == page_count:
                reading.pages = pages
    except Exception:
        reading.error = True
    return reading


def _without_repeated_lines(text: str) -> str:
    """A text without page marks still shows its running header: the same line
    again and again, digits aside. The converter removes those on purpose."""
    lines = text.splitlines()
    keys = [re.sub(r"[\d\s]+", " ", line).strip() for line in lines]
    count = Counter(keys)
    limit = max(completeness._FURNITURE_MIN_PAGES, 0.01 * len(lines))
    return "\n".join(line for line, key in zip(lines, keys) if count[key] < limit)


def _words(reading: Reading) -> list[str]:
    if reading.pages:
        text = "\n".join(completeness._without_furniture(reading.pages))
    else:
        text = _without_repeated_lines(reading.text)
    text = _PRINTED_PAGE_NUMBER.sub("", text)
    every = completeness.words(text)
    unpointed = completeness.words(_POINTED.sub(" ", text))
    # In a text that is pointed throughout there would be nothing left to compare.
    return unpointed if len(unpointed) >= 0.5 * len(every) else every


def _turned(words: list[str]) -> list[str]:
    return [word[::-1] if _HEBREW.search(word) else word for word in words]


def _known(markdown: str) -> Counter:
    plain = completeness._EMPHASIS.sub("", completeness._LINK_TARGET.sub("]", markdown)).replace("\\", "")
    return Counter(completeness.words(plain))


def _is_backwards(words: list[str], known: Counter) -> bool:
    return (Counter(_turned(words)) & known).total() > (Counter(words) & known).total()


def _split_glued(word: str, known: Counter) -> list[str] | None:
    """`סיבהותוצאה` -> [`סיבה`, `ותוצאה`]: only when every part is a word of the
    result; the split with the fewest parts. Parts must be three letters long on
    average, or almost any word could be put together from short ones."""
    best: list[list[str] | None] = [[]] + [None] * len(word)
    for end in range(2, len(word) + 1):
        for start in range(0, end - 1):
            before = best[start]
            if before is not None and known[word[start:end]]:
                if best[end] is None or len(before) + 1 < len(best[end]):
                    best[end] = before + [word[start:end]]
    split = best[-1]
    return split if split and len(word) >= 3 * len(split) else None


def _repaired(words: list[str], known: Counter) -> list[str]:
    """Undoes what exports do to spaces: words glued together and words torn
    apart. Only words the result does not know are touched, so a passage that
    is really lost keeps its words."""
    out: list[str] = []
    position = 0
    while position < len(words):
        word = words[position]
        if word.isdigit():
            # Exports turn numbers around (23, 32); the PDF's own text checks them.
            position += 1
            continue
        if known[word] or not _HEBREW.search(word):
            out.append(word)
            position += 1
            continue
        for size in (2, 3, 4):
            pieces = words[position : position + size]
            joined = next((j for j in ("".join(pieces), "".join(reversed(pieces))) if known[j]), None)
            if len(pieces) == size and joined:
                out.append(joined)
                position += size
                break
        else:
            position += 1
            # A page number or a drawn sign stuck to the word.
            bare = re.sub("[^א-ת]", "", word)
            if out and not known[bare] and (known[out[-1] + bare] or known[bare + out[-1]]):
                previous = out.pop()
                out.append(previous + bare if known[previous + bare] else bare + previous)
            elif len(bare) >= 2:
                out.extend([bare] if known[bare] else _split_glued(bare, known) or [bare])
    return out


def pages_for_check(readings: list[Reading], markdown: str) -> dict[int, str]:
    """The text of each PDF page as a helper that has pages gives it, the right
    way round and without words torn at their vowel points."""
    known = _known(markdown)
    for reading in readings:
        words = _words(reading)
        backwards = _is_backwards(words, known)
        own = Counter(_repaired(_turned(words) if backwards else words, known))
        if not reading.pages or (own & known).total() < _SAME_DOCUMENT * max(1, own.total()):
            continue
        pages = {}
        for number, text in enumerate(completeness._without_furniture(reading.pages), start=1):
            lines = _POINTED.sub(" ", _PRINTED_PAGE_NUMBER.sub("", text)).splitlines()
            found = [completeness.words(line) for line in lines]
            pages[number] = "\n".join(
                " ".join(_repaired(_turned(line) if backwards else line, known)) for line in found
            )
        return pages
    return {}


def _letters(text: str) -> Counter:
    return Counter(_LETTER.findall(re.sub(f"[{_NIQQUD}]", "", text)))


def _flattened_tables(tables, pages: list[tuple[int, str]]) -> tuple[int, list[int]]:
    """(tables found on some page, pages where one is not a table)."""
    located, flattened = 0, []
    parts = []
    for number, chunk in pages:
        rows = "\n".join(line for line in chunk.splitlines() if line.lstrip().startswith("|"))
        parts.append((number, set(completeness.words(chunk)), _letters(chunk), _letters(rows)))
    for table in tables:
        cells = [cell for row in table for cell in row]
        letters = _letters(" ".join(cells))
        # Exports also draw tables around passages and headings: one row, or
        # mostly empty cells. Those are not evidence of a table.
        if len(table) < 2 or max(map(len, table)) < 2 or letters.total() < 20:
            continue
        # A cell with nothing but a line to write on is empty too.
        if sum(bool(_LETTER.search(cell.replace("_", ""))) for cell in cells) < 0.75 * len(cells):
            continue
        words = completeness.words(" ".join(cells))
        words = set(words) | set(_turned(words))
        best = max(parts, key=lambda part: len(words & part[1]), default=None)
        if best is None or (letters & best[2]).total() < 0.95 * letters.total():
            continue
        # Half, since each word is counted both ways round. Words glued together
        # in the export are not found, so a few whole ones are enough.
        if len(words & best[1]) < max(2, 0.15 * len(words)):
            continue
        located += 1
        if (letters & best[3]).total() < 0.6 * letters.total():
            flattened.append(best[0])
    return located, sorted(set(flattened))


def compare(
    readings: list[Reading], markdown: str, pages: list[tuple[int, str]]
) -> tuple[list[str], list[str]]:
    """(notes for the completeness line, warnings)."""
    notes, warnings = [], []
    known = _known(markdown)
    for reading in readings:
        if reading.error:
            warnings.append(f"The helper file {reading.name} could not be read, so it was ignored.")
            continue
        words = _words(reading)
        if _is_backwards(words, known):
            words = _turned(words)
        words = _repaired(words, known)
        found = (Counter(words) & known).total()
        belongs = bool(words) and found >= _SAME_DOCUMENT * len(words)
        if not belongs:
            if len(_POINTED.findall(reading.text)) > 0.2 * len(words):
                # Torn pointed words look like another document's words.
                warnings.append(
                    f"The helper file {reading.name} could not be compared with this PDF "
                    "(its pointed words may be broken), so it was ignored."
                )
                continue
            warnings.append(
                f"The helper file {reading.name} does not match this PDF, so it was ignored."
            )
            continue
        parts = [f"{found:,} of {len(words):,} words found"]
        lost = len(words) - found
        if lost >= _MIN_LOST_WORDS and lost > _MAX_LOSS * len(words):
            # Unknown words first; then words the result has too few times.
            gone = Counter(words) - known
            sample = sorted(gone, key=lambda word: known[word] > 0)
            warnings.append(
                f"The helper file {reading.name} has {lost:,} words that are not in the "
                f"result. Examples: {', '.join(sample[:_SAMPLE])}"
            )
        located, flattened = _flattened_tables(reading.tables, pages)
        if located:
            parts.append(f"{located - len(flattened)} of {located} tables found")
        if flattened:
            where = completeness._numbers(flattened)
            warnings.append(
                f"The helper file {reading.name} has a table where the result has plain text: "
                f"page{'s' if len(flattened) > 1 else ''} {where}. Compare with the original."
            )
        notes.append(f"{reading.name}: {', '.join(parts)}")
    return notes, warnings
