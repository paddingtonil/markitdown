#!/usr/bin/env python3
"""Tests for the page-level clean-up used when the text layer and OCR are merged
(engine/convert_driver.py). Usage: build/python-runtime/bin/python3 tests/merge_cleanup_test.py"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
import convert_driver as cd  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


FOOTER = "חוברת הנחיות 1045 — מיצ\"ב פנימי במדע וטכנולוגיה לכיתה ה', התשע\"א"
WORDS = ["אלף", "בית", "גימל", "דלת", "היי", "ויו"]
pages = {
    n: f"פסקה ראשונה על {w} בחוברת.\n\nפסקה שנייה עם טקסט שונה לגמרי על {w}{w}.\n\n{n}\n{FOOTER}"
    for n, w in zip(range(10, 16), WORDS)
}
pages[16] = f"### 16\n{FOOTER}\n\n# פרק ב': הנחיות להעברת המבחן\n\nגוף הפרק."
cleaned = cd._strip_page_furniture(pages)
check("running footer removed from every page", all("חוברת הנחיות 1045" not in c for c in cleaned.values()))
check("bare page numbers next to the footer removed", all(not any(l.strip() in {str(n), f"### {n}"} for l in cleaned[n].splitlines()) for n in cleaned))
check("body text kept", "פסקה שנייה עם טקסט שונה לגמרי על גימלגימל." in cleaned[12] and "גוף הפרק." in cleaned[16] and "# פרק ב'" in cleaned[16])

# Page numbers whose running footer is already gone, and a number that is not one.
lone = {n: f"פסקה על {w} בלבד.\n\n### {n + 2}" for n, w in zip(range(10, 16), WORDS)}
lone[16] = "התשובה היא\n\n100"
cleaned = cd._strip_page_furniture(lone)
check("lone page numbers removed", all("#" not in cleaned[n] for n in range(10, 16)), cleaned)
check("another number at a page's end is kept", cleaned[16].endswith("100"), cleaned[16])

# A line that appears on only a couple of pages is content, not furniture.
few = {1: "ראשון\n\nשורה חוזרת בשתי עמודים בלבד", 2: "שורה חוזרת בשתי עמודים בלבד\n\nשני", 3: "שלישי", 4: "רביעי", 5: "חמישי"}
check("a line on two pages is kept", cd._strip_page_furniture(few) == few, cd._strip_page_furniture(few))

check("glued bullet becomes a list item", cd._tidy_text_layer_bullets("•הודעה לתלמידים: מומלץ") == "- הודעה לתלמידים: מומלץ")
check("bullet in a heading is dropped", cd._tidy_text_layer_bullets("### •עבודה נעימה!") == "### עבודה נעימה!")
check("empty bullet lines vanish", cd._tidy_text_layer_bullets("א\n• •\nב") == "א\nב", cd._tidy_text_layer_bullets("א\n• •\nב"))
check("bullets in table cells untouched", cd._tidy_text_layer_bullets("| •נושא | ב |") == "| •נושא | ב |")

table = lambda n: "\n".join(["| a | b |", "| --- | --- |"] + [f"| {i} | x |" for i in range(n)])
check("table collapsed to far fewer rows than OCR reads is not trusted", cd._table_collapsed(table(3), table(30)))
check("a text-layer table with as many rows is trusted", not cd._table_collapsed(table(30), table(20)))
check("no table in OCR means nothing collapsed", not cd._table_collapsed(table(3), "טקסט"))

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
