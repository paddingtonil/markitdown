"""
XML files converted on their own.

An XML file that holds a document (paragraphs, headings, tables) becomes
Markdown without its tags. One that holds data keeps its names and values, as a
code block. Feeds and XHTML are left to markitdown, which has readers for them.

Programs that export a Hebrew PDF often store the text backwards, letter by
letter from the left. That is recognised by final letters at the start of words;
the text, and the order of the table columns, are then turned around.
"""

from __future__ import annotations

import re

_LEFT_TO_MARKITDOWN = {"rss", "feed", "RDF", "html"}
_TABLE_ROWS = {"row", "tr"}
_TABLE_CELLS = {"cell", "td", "th", "entry"}
_HEADING = re.compile(r"h([1-6])$")
_DOCUMENT_TAGS = {"table", "p", "para", "paragraph"}
_INLINE = {"b", "i", "u", "em", "strong", "span", "a", "font", "sub", "sup", "small", "mark"}
# Backwards text breaks the final-letter rule in every few words; correct text
# hardly ever does.
_MIN_VIOLATIONS = 3


def _root(path: str):
    from lxml import etree

    # The file is untrusted: no entity expansion, no network access.
    parser = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)
    return etree.parse(path, parser).getroot()


def _name(element) -> str:
    return element.tag.rpartition("}")[2] if isinstance(element.tag, str) else ""


def _is_backwards(text: str) -> bool:
    from markitdown.converters._pdf_converter import _hebrew_orthography_violations as violations

    as_stored = violations(text)
    return as_stored >= _MIN_VIOLATIONS and as_stored > 3 * violations(text[::-1])


def _turned(text: str) -> str:
    from markitdown.converters import _pdf_converter as pdf

    return "\n".join(
        pdf._reattach_hebrew_marks(pdf._visual_to_logical(line, rtl_context=True) or line)
        for line in text.split("\n")
    )


def _clean(text: str, backwards: bool) -> str:
    lines = [" ".join(line.split()) for line in text.split("\n")]
    text = "\n".join(line for line in lines if line)
    return _turned(text) if backwards else text


def _table(table, backwards: bool) -> str | None:
    """The table as Markdown, or None when it has no cells, or has text outside
    them that a table could not show."""
    from markitdown.converters._pdf_converter import _render_markdown_table

    rows, in_cells = [], 0
    for row in table.iter():
        if _name(row) not in _TABLE_ROWS:
            continue
        cells = [cell for cell in row if _name(cell) in _TABLE_CELLS]
        # A table inside a cell cannot be shown in one.
        if any(_name(inner) == "table" for cell in cells for inner in cell.iter()):
            return None
        texts = ["".join(cell.itertext()) for cell in cells]
        in_cells += sum(len("".join(text.split())) for text in texts)
        if texts:
            texts = [_clean(text, backwards).replace("\n", " ") for text in texts]
            rows.append(texts[::-1] if backwards else texts)
    if not rows or in_cells != len("".join("".join(table.itertext()).split())):
        return None
    return _render_markdown_table(rows)


def _blocks(element, backwards: bool, out: list[str]) -> None:
    heading = _HEADING.match(_name(element))
    prefix = "#" * int(heading.group(1)) + " " if heading else "- " if _name(element) == "li" else ""
    pending = [element.text or ""]

    def flush() -> None:
        text = _clean("".join(pending), backwards)
        pending.clear()
        if text:
            out.append(prefix + (text.replace("\n", " ") if prefix else text))

    for child in element:
        if _name(child) in _INLINE:
            pending.append("".join(child.itertext()))
        elif isinstance(child.tag, str):
            flush()
            table = _table(child, backwards) if _name(child) == "table" else None
            if table:
                out.append(table)
            else:
                _blocks(child, backwards, out)
        pending.append(child.tail or "")
    flush()


def convert(path: str) -> tuple[str, list[str]] | None:
    """(Markdown, warnings), or None for a file to leave to markitdown."""
    try:
        root = _root(path)
    except Exception:
        return None
    if _name(root) in _LEFT_TO_MARKITDOWN:
        return None
    names = [_name(element) for element in root.iter()]
    if not any(name in _DOCUMENT_TAGS or _HEADING.match(name) for name in names):
        from lxml import etree

        source = etree.tostring(root, encoding="unicode", with_tail=False)
        fence = "`" * max(3, 1 + max(map(len, re.findall("`+", source)), default=0))
        return f"{fence}xml\n{source}\n{fence}", []
    backwards = _is_backwards("\n".join(root.itertext()))
    out: list[str] = []
    _blocks(root, backwards, out)
    warnings = []
    if backwards:
        warnings.append(
            "The Hebrew in this file was stored backwards, so it was turned around. "
            "Such files do not record where lines break: where a paragraph or a table "
            "cell had several lines, the lines may be in the wrong order, and joined "
            "words stay joined. If you have the PDF, convert it instead and add this "
            "file to it as a helper file."
        )
    return "\n\n".join(out), warnings


def source_text(path: str) -> str:
    """All the text of the file, the right way round, for the completeness check."""
    text = "\n".join(_root(path).itertext())
    return _turned(text) if _is_backwards(text) else text
