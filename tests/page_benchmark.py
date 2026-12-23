#!/usr/bin/env python3
"""
How many pages come out usable, judged against a transcription made by eye.

benchmark.py compares a book with the words stored in its PDF. Those words carry
no structure, so a table broken into headings scores 99% there. This compares
one page at a time with a reference written in Markdown from the page image, and
so sees tables, lists, blanks to fill in and headings.

    build/python-runtime/bin/python3 -B tests/page_benchmark.py
    build/python-runtime/bin/python3 -B tests/page_benchmark.py --only honey
    build/python-runtime/bin/python3 -B tests/page_benchmark.py --add book.pdf 12 name

Pages: tests/page_fixtures/ (gitignored: the pages are not ours to publish). Each is a one-page PDF, `name.pdf`, and its reference, `name.md`. A
reference starts with "<!-- draft -->" until a person has compared it with the
page. Drafts are measured, but not counted in the totals.

In a reference, a picture is described in a comment, <!-- picture: ... -->, which
is not compared. A table cell that holds nothing but a picture matches any cell:
the labels in a drawing have no order to compare. Text after <!-- furniture --> (page headers and footers, page
numbers) may be in the result or not: the engine removes it on purpose.

A page alone has no neighbours, so what the engine learns from the whole
document (running headers, for one) is not measured here.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
import unicodedata
from bisect import bisect_left
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))

import completeness  # noqa: E402
import reading_order  # noqa: E402

PAGES = ROOT / "tests" / "page_fixtures"
_DRAFT = "<!-- draft -->"
_FURNITURE = "<!-- furniture -->"
_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# Stands for a drawing in a table cell. Private use, so it is no letter or word.
_DRAWING = "\ue000"
_ROW = re.compile(r"^\s*\|.*\|\s*$")
_RULE = re.compile(r"^[\s|:-]+$")
_ITEM = re.compile(r"^\s*(?:[-*]\s+)?(\d{1,2}|[א-ת])\s?\\?[.)]\s+(.*)")
_HEADING = re.compile(r"^#+\s+(.*)")
_BLANK = re.compile(r"(?:\\?_){3,}")
# The note the engine adds at the end about pictures. Not part of the page.
_IMAGE_NOTE = re.compile(r"\n---\s*\n+\*This document contains .*", re.DOTALL)
# Marks that are not text: line breaks in a cell, bold (which can start inside a
# word), link addresses, and the engine's list of links it could not place.
_BREAK = re.compile(r"<br\s*/?>")
_BOLD = re.compile(r"\*\*")
_ADDRESS = re.compile(r"(?<=\])\(\S+?\)(?!\))")
_LOOSE_LINKS = re.compile(r"\n\*\*Links not placed in the text\*\*\n(?:\s*- .*\n?)*")
# A sign counts only before a number: in 3-4 and in ל-20 it is a hyphen.
_NUMBER = re.compile(r"(?:(?<!\w)[-–−])?\d+(?:[.,]\d+)*")
# Below this share of equal cells, two tables are not the same table.
_SAME_TABLE = 0.3


@dataclass
class PageScore:
    """What differs between a converted page and its reference.

    Shares are in percent, and 100 where the reference has nothing of the kind.
    """

    words: float  # words of the reference that are in the result
    extra: int  # words of the result that are not on the page
    numbers: int  # numbers of the reference that are missing, or have another value or sign
    order: float  # text that is in the same order as in the reference
    backwards: int  # Hebrew words written with their letters reversed
    cells: float  # table cells with the right text in the right place
    false_tables: int  # tables that are not on the page
    items: float  # numbered or lettered items that still start a line
    blanks: float  # lines to write on
    headings: float  # headings that are still headings
    false_headings: int  # headings that are not on the page


def _squeeze(text: str) -> str:
    """Letters and digits only: spacing and marks are not compared."""
    return "".join(c for c in completeness._MARKS.sub("", text) if c.isalnum())


def _tables(markdown: str) -> list[list[list[str]]]:
    tables, rows = [], []
    for line in [*markdown.splitlines(), ""]:
        if _ROW.match(line):
            if not _RULE.match(line) or "-" not in line:
                cells = re.split(r"(?<!\\)\|", line.strip()[1:-1])
                rows.append([_DRAWING if c.strip() == _DRAWING else _squeeze(c) for c in cells])
        elif rows:
            tables.append(rows)
            rows = []
    return tables


def _same_cells(reference: list[list[str]], result: list[list[str]]) -> float:
    """Share of cells that are equal. A missing or added row or column counts
    against it, and so does text in a cell that should be empty."""
    height = max(len(reference), len(result))
    width = max(len(row) for row in [*reference, *result])

    def cell(table, row, column):
        if row < len(table) and column < len(table[row]):
            return table[row][column]
        return None

    # Two empty cells are equal, but say nothing about tables that differ in shape.
    same = sum(
        cell(result, r, c) is not None and cell(reference, r, c) in (_DRAWING, cell(result, r, c))
        for r in range(height)
        for c in range(width)
    )
    return same / (height * width)


def _compare_tables(reference: str, result: str) -> tuple[float, int]:
    wanted, found = _tables(reference), _tables(result)
    got = size = 0.0
    for table in wanted:
        cells = sum(map(len, table))
        size += cells
        scores = [_same_cells(table, other) for other in found]
        if scores and max(scores) >= _SAME_TABLE:
            got += cells * max(scores)
            found.pop(scores.index(max(scores)))
    return (100 * got / size if size else 100.0), len(found)


def _share(wanted: list, found: list) -> float:
    if not wanted:
        return 100.0
    return 100 * (Counter(wanted) & Counter(found)).total() / len(wanted)


def _order(reference: list[str], result: list[str]) -> float:
    """Share of the text that is in the same order: the longest run of three-word
    keys that only moves forward, out of those whose words were all found. A key
    that is nowhere in the result counts against it: when every line is written
    from its last word, no key is found at all."""
    ours, theirs = reading_order._places(result), reading_order._places(reference)
    have = set(result)
    keys = [k for k, v in theirs.items() if len(v) == 1 and len(ours.get(k, ())) < 2 and have.issuperset(k)]
    at = [ours[k][0] for k in keys if k in ours]
    tails: list[int] = []
    for place in at:
        index = bisect_left(tails, place)
        tails[index : index + 1] = [place]
    return 100 * len(tails) / len(keys) if keys else 100.0


def measure(reference: str, result: str) -> PageScore:
    # 𝑥 and x, or ² and 2, are the same to a reader.
    reference, result = (unicodedata.normalize("NFKC", t) for t in (reference, result))
    reference, _, furniture = reference.partition(_FURNITURE)
    result = _ADDRESS.sub("", _LOOSE_LINKS.sub("\n", result))
    reference, result = (_BOLD.sub("", _BREAK.sub(" ", t)) for t in (reference, result))
    reference = re.sub(r"(?<=\|)\s*<!-- picture:[^|\n]*?-->\s*(?=\|)", _DRAWING, reference)
    reference, furniture = _COMMENT.sub("", reference), _COMMENT.sub("", furniture)
    result = _COMMENT.sub("", _IMAGE_NOTE.sub("", result))
    wanted, found = completeness.words(reference), completeness.words(result)
    missing, added = Counter(wanted) - Counter(found), Counter(found) - Counter(wanted)
    unexpected = added - Counter(completeness.words(furniture))
    backwards = sum(
        min(count, missing[word[::-1]])
        for word, count in added.items()
        if word != word[::-1] and re.search("[א-ת]", word)
    )

    def numbers(text):
        return Counter(re.sub("[–−]", "-", n) for n in _NUMBER.findall(text))

    def lines(pattern, text):
        return [m for m in map(pattern.match, text.splitlines()) if m]

    def items(text):
        return [(m[1], tuple(completeness.words(m[2])[:3])) for m in lines(_ITEM, text)]

    def headings(text):
        return [_squeeze(m[1]) for m in lines(_HEADING, text)]

    cells, false_tables = _compare_tables(reference, result)
    return PageScore(
        words=_share(wanted, found),
        extra=unexpected.total(),
        numbers=(numbers(reference) - numbers(result)).total(),
        order=_order(wanted, found),
        backwards=backwards,
        cells=cells,
        false_tables=false_tables,
        items=_share(items(reference), items(result)),
        blanks=_share(_blanks(reference), _blanks(result)),
        headings=_share(headings(reference), headings(result)),
        false_headings=(
            Counter(headings(result)) - Counter(headings(reference + furniture))
        ).total(),
    )


def _blanks(text: str) -> list[str]:
    return ["_"] * len(_BLANK.findall(text))


def is_page_usable(score: PageScore) -> bool:
    """Could a teacher use this page as it is, without opening the original?"""
    # Wrong in a way the reader may not notice, or must rebuild by hand.
    if score.numbers or score.backwards or score.false_tables or score.cells < 95:
        return False
    # Text lost, invented or out of place. Not 100: spacing splits a few words.
    if score.words < 97 or score.order < 95 or score.extra > 10:
        return False
    # Quick to put right, so only a page full of them is damaged.
    return (
        score.items >= 90
        and score.blanks >= 80
        and score.headings >= 50
        and score.false_headings <= 2
    )


def flagged(result: dict) -> bool:
    """Whether the app told the user that something may be wrong. The note about
    pictures appears on nearly every worksheet, so it does not count."""
    return result["needs_confirmation"] or any(
        "visual content" not in warning for warning in result["warnings"]
    )


def convert(pdf: Path) -> dict | None:
    run = subprocess.run(
        [sys.executable, "-B", str(ROOT / "engine" / "convert_driver.py"), str(pdf)],
        capture_output=True,
        text=True,
        env={
            **os.environ,
            "MARKITDOWN_DIAGNOSTICS": "0",
            # The vendored source, not the copy installed in the runtime.
            "PYTHONPATH": str(ROOT / "engine/vendor/markitdown/src"),
        },
    )
    return json.loads(run.stdout) if run.returncode == 0 else None


def add(source: str, number: int, name: str) -> None:
    import pypdfium2

    PAGES.mkdir(parents=True, exist_ok=True)
    target = PAGES / f"{name}.pdf"
    if target.exists():
        raise SystemExit(f"{target} already exists")
    page = pypdfium2.PdfDocument.new()
    page.import_pages(pypdfium2.PdfDocument(source), [number - 1])
    page.save(str(target))
    print(f"{target}\nNow write {name}.md beside it, starting with {_DRAFT}")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="")
    parser.add_argument("--add", nargs=3, metavar=("PDF", "PAGE", "NAME"))
    args = parser.parse_args()
    if args.add:
        add(args.add[0], int(args.add[1]), args.add[2])
        return 0

    pages = [p for p in sorted(PAGES.glob("*.pdf")) if args.only in p.name]
    pages = [p for p in pages if p.with_suffix(".md").exists()]
    if not pages:
        print(f"no pages with a reference in {PAGES}", file=sys.stderr)
        return 2
    columns = list(PageScore.__dataclass_fields__)
    print(f"{'page':<24}" + "".join(f"{c:>15}" for c in columns) + f"{'usable':>9}{'flagged':>9}")
    approved = usable = silent = 0
    for page in pages:
        reference = page.with_suffix(".md").read_text(encoding="utf-8")
        result = convert(page)
        if result is None:
            # The app shows a failed conversion, so it is unusable but not silent.
            print(f"{page.stem[:23]:<24}  conversion failed")
            verdict, told = False, True
        else:
            score = measure(reference, result["markdown"])
            verdict, told = is_page_usable(score), flagged(result)
            cells = "".join(f"{round(getattr(score, c)):>15}" for c in columns)
            print(f"{page.stem[:23]:<24}{cells}{str(verdict):>9}{str(told):>9}", flush=True)
        if _DRAFT not in reference:
            approved += 1
            usable += verdict
            silent += not verdict and not told
    print(f"\n{len(pages)} pages, {approved} with an approved reference")
    if approved:
        print(f"usable {100 * usable / approved:.0f}%, damaged without a warning {100 * silent / approved:.0f}%")
    return 0


if __name__ == "__main__":
    sys.exit(main())
