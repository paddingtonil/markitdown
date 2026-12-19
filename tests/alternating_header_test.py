#!/usr/bin/env python3
"""Headers that alternate between the book title and the chapter title.
Usage: build/python-runtime/bin/python3 tests/alternating_header_test.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine/vendor/markitdown/src"))
from markitdown.converters._pdf_converter import _drop_alternating_headers  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


def word(n):
    return chr(1488 + n // 22) + chr(1488 + n % 22)


# Pages 1-40: even pages carry the book title, odd pages a chapter title that
# comes out in two different letter orders.
pages = []
for n in range(1, 41):
    top = "ההוראה כסיפור" if n % 2 == 0 else ("דמיון ולמידה", "הדימלו ןוימד")[n % 4 == 1]
    pages.append((n, f"{top}\nbody {word(n)}\nmore {word(n)}"))
# A section heading that happens to open four pages far apart is content.
for i in (2, 8, 14, 20):
    n, chunk = pages[i]
    pages[i] = (n, "4. סיכום:\n" + chunk.split("\n", 1)[1])

# The page that opens a chapter carries the same words as its headers.
pages.insert(0, (0, "דמיון ולמידה\nopening text"))

result = dict(_drop_alternating_headers(pages))
check("book title removed", "כסיפור" not in result[4], result[4])
check("chapter opening keeps its title", result[0].startswith("דמיון"), result[0])
check("chapter title removed in both letter orders",
      result[1].startswith("body") and result[5].startswith("body"), (result[1], result[5]))
check("recurring section heading stays", result[3].startswith("4. סיכום:"), result[3])
check("body stays", all("body" in c and "more" in c for n, c in result.items() if n))
sys.exit(1 if failures else 0)
