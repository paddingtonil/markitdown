"""
Restores what a PDF carries outside its plain text, which neither engine keeps:

- hyperlinks, stored as annotations (a rectangle plus an address);
- code blocks, recognisable by their monospaced font, which a layout engine can
  flatten into one paragraph or break apart at a page boundary.

Both are read with pdfplumber and written into the finished Markdown. The two
texts differ in spacing, dashes and escaping, so they are matched on letters and
digits only (see `_index_markdown`). Anything that cannot be matched safely is
left as it was; a link that finds no place is listed at the end, so no address
is lost.
"""

from __future__ import annotations

import re
import statistics
import unicodedata

import progress

_MONOSPACE_FONT = re.compile(
    r"mono(?!type)|courier|consol|menlo|monaco|inconsolata|sourcecode|firacode",
    re.IGNORECASE,
)
# Share of a line's characters that must be monospaced for it to count as code.
# Below 1.0 so one symbol drawn from a fallback font does not split a block;
# high enough that prose with an inline `identifier` never qualifies.
_CODE_LINE_SHARE = 0.9
# Shorter runs are usually inline code that happened to wrap onto its own line.
_MIN_CODE_LINES = 3
# Narrowest block, in characters, whose line breaks can come from wrapping.
_MIN_WRAP_WIDTH = 50
_HEADING = re.compile(r"\s*#{1,6}\s")
# A line starting a heading, list item, quote, table row or fence.
_NEW_ELEMENT = re.compile(r"#{1,6}\s|[-*+•]\s|\d+[.)]\s|>|\||```")
# Share of the page height, at top and bottom, where running headers, footers
# and page numbers sit. Such a line must not split a block that crosses pages.
_MARGIN_SHARE = 0.07
# A document set mostly in a monospaced font (typewriter style) is prose, and
# fencing it would turn the whole result into code.
_MAX_CODE_SHARE_OF_DOCUMENT = 0.8
# Letters and digits compared at each end of a code block to find it.
_ANCHOR_LENGTH = 30
# How far the matched stretch may differ in length from the block.
_LENGTH_TOLERANCE = 0.1
# Letters before a link's text, used to tell repeated words apart.
_CONTEXT_LENGTH = 20
_SAFE_SCHEMES = ("http://", "https://", "mailto:")
_FENCE_LABELS = {
    "markdown", "python", "bash", "shell", "json", "yaml", "xml", "html",
    "javascript", "typescript", "swift", "java", "sql", "text", "plaintext",
}
_HEBREW = re.compile(r"[א-ת]")
_ENTITY = re.compile(r"&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z]+);")
_EXISTING_LINK = re.compile(r"\[[^\]\n]*\]\([^)\n]*\)")
_FENCED = re.compile(r"^```[^\n]*\n.*?^```[ \t]*$", re.MULTILINE | re.DOTALL)


def _key(text: str) -> str:
    """The letters and digits of `text`, case folded."""
    return "".join(
        c for c in unicodedata.normalize("NFKC", text).casefold() if c.isalnum()
    )


def _index_markdown(markdown: str) -> tuple[str, list[int]]:
    """`_key` of the Markdown, with each key character's offset in the original.
    HTML entities are skipped: the "lt" in "&lt;" is not text."""
    key: list[str] = []
    offsets: list[int] = []
    i = 0
    while i < len(markdown):
        entity = _ENTITY.match(markdown, i)
        if entity:
            i = entity.end()
            continue
        for c in _key(markdown[i]):
            key.append(c)
            offsets.append(i)
        i += 1
    return "".join(key), offsets


# ---------------------------------------------------------------- code blocks


def _is_code_line(chars: list[dict]) -> bool:
    visible = [c for c in chars if not c["text"].isspace()]
    if not visible:
        return False
    mono = sum(1 for c in visible if _MONOSPACE_FONT.search(c["fontname"]))
    return mono >= _CODE_LINE_SHARE * len(visible)


def _line_text(chars: list[dict], left: float, width: float) -> str:
    """Rebuilds a monospaced line from glyph positions, keeping indentation and
    runs of spaces, which ordinary text extraction collapses."""
    out = ""
    edge = left
    for c in sorted((c for c in chars if not c["text"].isspace()), key=lambda c: c["x0"]):
        gap = c["x0"] - edge
        if gap > 0.5 * width:
            out += " " * round(gap / width)
        out += c["text"]
        edge = c["x1"]
    return out


def _is_soft_wrap(previous: str, line: str, width: int) -> bool:
    """
    True when `line` is the rest of `previous`, broken only because the page ran
    out of room, so the two should be joined with a space. `previous` and `line`
    are neighbouring printed lines of one code block (indentation included);
    `width` is the length of the block's longest line.
    """
    # A narrow block never reached the page's edge, so its breaks are typed.
    if width < _MIN_WRAP_WIDTH or not previous.strip() or not line.strip():
        return False
    # Wrapped text restarts at the margin and does not open a new element.
    if line[0].isspace() or _NEW_ELEMENT.match(line):
        return False
    if _HEADING.match(previous) or previous.rstrip().endswith(("{", "}", ";")):
        return False
    # Had the next word fitted above, the layout would have put it there.
    return len(previous) + 1 + len(line.split()[0]) > width


def _format_block(lines: list[dict]) -> str:
    """The text of one code block from its printed lines."""
    widths = [c["x1"] - c["x0"] for l in lines for c in l["chars"] if c["text"].strip()]
    char_width = statistics.median(widths)
    left = min(l["x0"] for l in lines)
    steps = [
        b["top"] - a["top"]
        for a, b in zip(lines, lines[1:])
        if a["page"] == b["page"]
    ]
    pitch = min(steps) if steps else 0
    texts = [_line_text(l["chars"], left, char_width) for l in lines]
    longest = max(len(t) for t in texts)

    out = [texts[0]]
    for i in range(1, len(lines)):
        blank = 0
        if pitch and lines[i]["page"] == lines[i - 1]["page"]:
            blank = max(round((lines[i]["top"] - lines[i - 1]["top"]) / pitch) - 1, 0)
        if not blank and _is_soft_wrap(texts[i - 1], texts[i], longest):
            out[-1] += " " + texts[i].lstrip()
        else:
            out.extend([""] * blank)
            out.append(texts[i])
    return "\n".join(out)


def _find_code_blocks(pages: list[list[dict]]) -> list[str]:
    """Runs of consecutive monospaced lines, continuing across page breaks."""
    runs: list[list[dict]] = [[]]
    total = code = 0
    for lines in pages:
        for line in lines:
            is_code = _is_code_line(line["chars"])
            if line.get("in_margin") and not is_code:
                continue
            total += 1
            if is_code:
                code += 1
                runs[-1].append(line)
            elif runs[-1]:
                runs.append([])
    if not total or code > _MAX_CODE_SHARE_OF_DOCUMENT * total:
        return []
    blocks = [_format_block(run) for run in runs if len(run) >= _MIN_CODE_LINES]
    return [b for b in blocks if not _HEBREW.search(b)]


def _fence_block(markdown: str, block: str) -> str:
    """Replaces the stretch of `markdown` holding `block` with a fenced copy of
    it. Unchanged when the stretch cannot be identified with confidence."""
    wanted = _key(block)
    if len(wanted) < 2 * _ANCHOR_LENGTH:
        return markdown
    key, offsets = _index_markdown(markdown)
    start = key.find(wanted[:_ANCHOR_LENGTH])
    if start < 0:
        return markdown
    tail = key.find(wanted[-_ANCHOR_LENGTH:], start)
    if tail < 0:
        return markdown
    end = tail + _ANCHOR_LENGTH
    if abs((end - start) - len(wanted)) > _LENGTH_TOLERANCE * len(wanted):
        return markdown

    first, last = offsets[start], offsets[end - 1] + 1
    line_start = markdown.rfind("\n", 0, first) + 1
    line_end = markdown.find("\n", last)
    line_end = len(markdown) if line_end < 0 else line_end
    before = markdown[line_start:first]
    after = markdown[last:line_end]
    label = ""
    words = re.findall(r"[A-Za-z]+", before)
    if len(words) == 1 and words[0].lower() in _FENCE_LABELS:
        label, before = words[0].lower(), ""
    if not _key(before):
        before = ""
    if not _key(after):
        after = ""
    left, right = markdown[:line_start], markdown[line_end:]
    # The engine may already have fenced the text (with its lines lost).
    for fence in _FENCED.finditer(markdown):
        if fence.start() < first and last <= fence.end():
            left, right = markdown[: fence.start()], markdown[fence.end() :]
            before = after = ""

    # A fence longer than any run of backticks inside keeps the block whole.
    ticks = "`" * max([3] + [len(t) + 1 for t in re.findall(r"`{3,}", block)])
    parts = [
        left.rstrip(),
        before.strip(),
        f"{ticks}{label}\n{block}\n{ticks}",
        after.strip(),
        right.lstrip("\n"),
    ]
    return "\n\n".join(p for p in parts if p)


# ---------------------------------------------------------------------- links


def _read_links(page) -> list[tuple[str, str, str]]:
    """(text before, linked text, address) for each link on the page, in reading
    order. A link wrapped over two lines is reported once."""
    found: list[dict] = []
    for link in sorted(page.hyperlinks, key=lambda l: (round(l["top"]), l["x0"])):
        # Some producers leave stray punctuation in front of the address.
        uri = (link.get("uri") or "").strip().lstrip(": ")
        if not uri.lower().startswith(_SAFE_SCHEMES):
            continue

        def inside(c, link=link):
            x = (c["x0"] + c["x1"]) / 2
            y = (c["top"] + c["bottom"]) / 2
            return link["x0"] <= x <= link["x1"] and link["top"] <= y <= link["bottom"]

        chars = [c for c in page.chars if inside(c)]
        text = "".join(c["text"] for c in sorted(chars, key=lambda c: c["x0"]))
        context = ""
        if chars:
            head = min(chars, key=lambda c: c["x0"])
            context = "".join(
                c["text"]
                for c in page.chars
                if abs(c["top"] - head["top"]) < 2 and c["x1"] <= head["x0"] + 0.5
            )
        previous = found[-1] if found else None
        if (
            previous
            and previous["uri"] == uri
            and 0 < link["top"] - previous["top"] < 2 * (link["bottom"] - link["top"])
        ):
            previous["text"] += " " + text
            previous["top"] = link["top"]
            continue
        found.append({"context": context, "text": text, "uri": uri, "top": link["top"]})
    return [(f["context"], f["text"], f["uri"]) for f in found]


def _add_links(markdown: str, links: list[tuple[str, str, str]]) -> str:
    unplaced: list[tuple[str, str]] = []
    cursor = 0  # offset in the Markdown just after the last link placed
    for context, text, uri in links:
        address = uri.replace(" ", "%20").replace("(", "%28").replace(")", "%29")
        key, offsets = _index_markdown(markdown)
        blocked = [m.span() for p in (_FENCED, _EXISTING_LINK) for m in p.finditer(markdown)]
        wanted = _key(text)
        # pdfplumber returns Hebrew in the order it is drawn, left to right.
        variants = [wanted] + ([wanted[::-1]] if _HEBREW.search(wanted) else [])
        prefix = _key(context)[-_CONTEXT_LENGTH:]
        span = None
        for needle, lead in [(v, p) for p in (prefix, "") for v in variants if v]:
            spots = []
            at = key.find(lead + needle)
            while at >= 0:
                first = offsets[at + len(lead)]
                last = offsets[at + len(lead) + len(needle) - 1] + 1
                if "\n" not in markdown[first:last] and not any(
                    first < e and s < last for s, e in blocked
                ):
                    spots.append((first, last))
                at = key.find(lead + needle, at + 1)
            if spots:
                # Links come in reading order; wrap round if the engine
                # reordered the page.
                span = next((s for s in spots if s[0] >= cursor), spots[0])
                break
        if span is None:
            if f"]({address})" not in markdown and f"<{address}>" not in markdown:
                # Unmatched Hebrew is still in drawing order (backwards), so
                # only the address is listed.
                label = "" if _HEBREW.search(text) else " ".join(text.split())
                unplaced.append((label, address))
            continue
        first, last = span
        # Matching stops at the last letter; take the bracket that closes one
        # opened inside the linked words.
        while (
            markdown[first:last].count("(") > markdown[first:last].count(")")
            and markdown[last : last + 1] == ")"
        ):
            last += 1
        inserted = f"[{markdown[first:last]}]({address})"
        markdown = markdown[:first] + inserted + markdown[last:]
        cursor = first + len(inserted)

    if unplaced:
        rows = [
            f"- {text}: <{address}>" if text else f"- <{address}>"
            for text, address in dict.fromkeys(unplaced)
        ]
        markdown = (
            markdown.rstrip()
            + "\n\n**Links not placed in the text**\n\n"
            + "\n".join(rows)
            + "\n"
        )
    return markdown


def restore(path: str, markdown: str) -> str:
    """`markdown` with the PDF's code blocks fenced and its links put back."""
    import pdfplumber

    pages: list[list[dict]] = []
    links: list[tuple[str, str, str]] = []
    with pdfplumber.open(path) as pdf:
        for number, page in enumerate(progress.track("links", pdf.pages)):
            lines = page.extract_text_lines(return_chars=True)
            top, bottom = page.height * _MARGIN_SHARE, page.height * (1 - _MARGIN_SHARE)
            pages.append(
                [
                    {
                        **line,
                        "page": number,
                        "in_margin": line["bottom"] <= top or line["top"] >= bottom,
                    }
                    for line in lines
                ]
            )
            links.extend(_read_links(page))
            page.close()  # release the page's parsed objects
    for block in _find_code_blocks(pages):
        markdown = _fence_block(markdown, block)
    return _add_links(markdown, links)
