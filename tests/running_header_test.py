#!/usr/bin/env python3
"""Tests for running headers and footers in the per-page PDF reading.
Usage: build/python-runtime/bin/python3 tests/running_header_test.py"""
import sys

from markitdown.converters import _pdf_converter as pdf

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


# A footer that separates the book's name from the page number with "|", on
# alternating sides for odd and even pages.
NAME = "מדריך למורה - במבט חדש"
WORDS = ["אלף", "בית", "גימל", "דלת", "היי", "ויו"]
pages = [
    f"פסקה על {w} בספר.\n\nעוד טקסט על {w}{w}.\n\n"
    + (f"{NAME} | {n}" if n % 2 else f"{n} | {NAME}")
    for n, w in enumerate(WORDS, start=1)
]
cleaned = pdf._drop_running_headers(pages)
check("footer with a | separator is removed", all(NAME not in c for c in cleaned), cleaned)
check("body text is kept", all(f"עוד טקסט על {w}{w}." in c for w, c in zip(WORDS, cleaned)))

rows = [f"טקסט {w}\n\n| שם הפריט בטבלה | כמות לכל קבוצה |" for w in WORDS]
check("a table row repeated on every page is kept", pdf._drop_running_headers(rows) == rows)

boxed = [f"| לומדים להצליח |\n\nטקסט שונה על {w}" for w in WORDS]
boxed_cleaned = pdf._drop_running_headers(boxed)
check("a repeated one-cell table row at the page edge is furniture",
      all("לומדים להצליח" not in page for page in boxed_cleaned), boxed_cleaned)

boxed_middle = [f"פתיחה {w}\n\n| לומדים להצליח |\n\nסיום {w}" for w in WORDS]
middle_cleaned = pdf._drop_repeated_single_cell_rows(boxed_middle)
check("a repeated one-cell page title is removed even from the middle",
      all("לומדים להצליח" not in page for page in middle_cleaned), middle_cleaned)

cover_and_rows = ["לומדים להצליח\nכותרת משנה"] + boxed[1:]
cover_cleaned = pdf._drop_running_headers(cover_and_rows)
check("a plain cover title is not removed with boxed running titles",
      cover_cleaned[0].startswith("לומדים להצליח"), cover_cleaned[0])

numbered = [(n, f"טקסט {w}\n\n- {n} -") for n, w in enumerate(WORDS, start=5)]
numbered_cleaned = pdf._drop_page_numbers(numbered)
check("hyphen-wrapped printed page numbers are removed",
      all(f"- {n} -" not in page for n, page in numbered_cleaned), numbered_cleaned)

# The same header mirrored on some pages, and a short button on every page.
title = "דמות הבוגרת והבוגר. המדיניות הפדגוגית הלאומית"
pages = [
    f"תוכן העניינים\n{title if n % 3 else title[::-1]}\nטקסט שונה על {w} בלבד\nשורה אחרונה על {w}"
    for n, w in enumerate("נמלים דבורים עצים נהרות הרים ציפורים דגים פרחים כוכבים".split())
]
cleaned = pdf._drop_running_headers(pages)
check("a mirrored running header is dropped too", not any("תומד" in c or "דמות" in c for c in cleaned), cleaned[0])
check("a short line on every page is dropped", not any("העניינים" in c for c in cleaned), cleaned[0])
check("the pages' own lines stay", all("טקסט שונה" in c and "שורה אחרונה" in c for c in cleaned), cleaned[0])

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
