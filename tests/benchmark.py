#!/usr/bin/env python3
"""
The same numbers for every test book, after every change.

regression_test.py asks whether known bugs stay fixed. This asks how good each
conversion is, so a change that helps one book and harms another shows up, and
progress can be read off a table.

    build/python-runtime/bin/python3 tests/benchmark.py            # compare with the baseline
    build/python-runtime/bin/python3 tests/benchmark.py --update   # accept the numbers as the new baseline
    build/python-runtime/bin/python3 tests/benchmark.py --only science

Books: every PDF in tests/regression_fixtures/ (gitignored). Add a book by
copying it there and running --update. The baseline holds numbers and file
names only, no text.

Each book is compared with the words stored in the PDF itself:
  lost    words of the book that are not in the result, in percent. Never 0 on a
          scan, whose stored words have reading errors of their own; what counts
          is the change.
  order   neighbouring words of the book that are still neighbours, in percent.
          Falls when columns or table cells are mixed up.
  unread  headings marked as unreadable
  sparse  table rows that are almost empty
  images  whether the text was read from page images, not taken from the file
  review  whether the app would put the file in "Needs review"
A "-" means that the PDF's stored words cannot be used (wrong font tables).
Exit code 1 when a book got worse.
"""

import argparse
import json
import subprocess
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
BOOKS = ROOT / "tests" / "regression_fixtures"
BASELINE = ROOT / "tests" / "benchmark_baseline.json"
# How much a number may move before it counts (timeouts and OCR are not exact).
TOLERANCE = {"lost": 0.2, "order": 0.5, "unread": 0, "sparse": 3}
# Below this share of words found, the stored words are not the printed ones.
USABLE_FROM = 50.0


def score(pages: list[str], markdown: str) -> tuple[float | None, float | None]:
    """(lost %, order %) of `markdown` against the words of the source pages."""
    import completeness

    source = [completeness.words(page) for page in pages]
    result = completeness.words(markdown)
    total = sum(map(len, source))
    if not total:
        return None, None

    def share(ours: Counter, theirs: Counter) -> float:
        return 100 * (ours & theirs).total() / max(1, theirs.total())

    def pairs(lines: list[list[str]]) -> Counter:
        # Either direction: many PDFs store a Hebrew line from its last word.
        return Counter(tuple(sorted(p)) for line in lines for p in zip(line, line[1:]))

    have = Counter(result)
    found = share(have, Counter(word for page in source for word in page))
    # Some PDFs store the letters of a Hebrew word backwards.
    if found < USABLE_FROM:
        source = [[word[::-1] for word in page] for page in source]
        found = share(have, Counter(word for page in source for word in page))
    if found < USABLE_FROM:
        return None, None
    by_line = [completeness.words(line) for page in pages for line in page.splitlines()]
    order = max(
        share(pairs([result]), pairs(by_line)),
        share(pairs([result]), pairs([[w[::-1] for w in line] for line in by_line])),
    )
    return round(100 - found, 2), round(order, 2)


def measure(book: Path) -> dict:
    import completeness
    import convert_driver

    start = time.time()
    run = subprocess.run(
        [sys.executable, "-B", str(ROOT / "engine" / "convert_driver.py"), str(book)],
        capture_output=True,
        text=True,
    )
    if run.returncode:
        return {"failed": True}
    result = json.loads(run.stdout)
    markdown = result["markdown"]
    lost, order = score(completeness._pdf_units(str(book)), markdown)
    return {
        "lost": lost,
        "order": order,
        "unread": markdown.count(convert_driver._UNREADABLE_HEADING),
        "sparse": len(convert_driver._mostly_empty_table_rows(markdown)),
        "images": any("offline text recognition" in w and not w.startswith("Text inside pictures") for w in result["warnings"]),
        "review": result["needs_confirmation"],
        "seconds": round(time.time() - start),
    }


def worse(now: dict, before: dict) -> list[str]:
    """Names of the numbers that got worse than the baseline."""
    if now.get("failed"):
        return [] if before.get("failed") else ["failed"]
    if before.get("failed"):
        return []
    out = []
    for name, allowed in TOLERANCE.items():
        old, new = before.get(name), now.get(name)
        if old is None:
            continue
        # A number that can no longer be measured is a loss, not a pass.
        if new is None or (old - new if name == "order" else new - old) > allowed:
            out.append(name)
    for name in ("images", "review"):
        if now.get(name) and before.get(name) is False:
            out.append(name)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--update", action="store_true")
    parser.add_argument("--only", default="")
    args = parser.parse_args()

    books = [b for b in sorted(BOOKS.glob("*")) if b.suffix.lower() == ".pdf" and args.only in b.name]
    if not books:
        print(f"no books in {BOOKS}", file=sys.stderr)
        return 2
    baseline = json.loads(BASELINE.read_text(encoding="utf-8")) if BASELINE.exists() else {}
    columns = ("lost", "order", "unread", "sparse", "images", "review", "seconds")
    print(f"{'book':<48}" + "".join(f"{c:>16}" for c in columns))
    regressed = False
    for book in books:
        now, before = measure(book), baseline.get(book.name)
        cells = []
        for column in columns:
            value = now.get(column)
            text = "-" if value is None else str(value)
            if before and before.get(column) != value and column != "seconds":
                text = f"{before.get(column)} > {text}"
            cells.append(f"{text:>16}")
        faults = worse(now, before) if before else []
        regressed |= bool(faults)
        note = "  WORSE: " + ", ".join(faults) if faults else ("" if before else "  new")
        print(f"{book.stem[:47]:<48}" + "".join(cells) + note, flush=True)
        if args.update:
            baseline[book.name] = {k: v for k, v in now.items() if k != "seconds"}
    if args.update:
        BASELINE.write_text(
            json.dumps(baseline, ensure_ascii=False, indent=1, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        return 0
    return 1 if regressed else 0


if __name__ == "__main__":
    sys.exit(main())
