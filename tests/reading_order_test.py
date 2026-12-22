#!/usr/bin/env python3
"""Tests for the warning about text that came out in the wrong order.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/reading_order_test.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine"))
import completeness
import convert_driver
import diagnostics
import reading_order

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


LINES = [
    "בשוב המשרת לארמון סיפר לציפור את הסיפור",
    "לאחר יום ניגשה הנסיכה לכלוב וראתה",
    "על המשרתים כעסה מאוד והאשימה אותם",
    "היא לקחה בידיה כלי גדול מזכוכית",
    "ואז קמה והתעופפה לחופש מעל הגגות",
    "כל אנשי העיר הביטו עד שנעלמה",
    "ומאז איש לא שמע שוב קולה",
    "רק הזקן ידע לאן ולא גילה",
]


def column(lines, left=100, right=500, top=700):
    return [(left, top - 20 * i, right, top - 20 * i - 12, completeness.words(line)) for i, line in enumerate(lines)]


runs = column(LINES)
check("text in order is clean", reading_order.judge_page(runs, "\n".join(LINES))[::2] == (0, 0))
moved, pairs, _ = reading_order.judge_page(runs, "\n".join(LINES[5:] + LINES[:5]))
check("a passage moved to the end is seen", (moved, pairs) == (15, 28) and pairs >= reading_order._MIN_PAIRS
      and moved > reading_order._MAX_MOVED_SHARE * pairs, (moved, pairs))
turned = [" ".join(word[::-1] for word in LINES[1].split())] + LINES[2:]
check("words written backwards are seen", reading_order.judge_page(runs, "\n".join(LINES[:1] + turned))[2] >= 4)
two = column(LINES[:4], 300, 500) + column(LINES[4:], 50, 250)
check("a second column read after the first is in order", reading_order.judge_page(two, "\n".join(LINES))[0] == 0)
backwards_file = [(*run[:4], [word[::-1] for word in run[4]]) for run in runs]
check("a page whose own text is stored backwards is not judged",
      reading_order.judge_page(backwards_file, "\n".join(LINES)) == (0, 0, 0))

# The warning itself.
def warn(found, route=()):
    original = reading_order.suspicious_pages
    reading_order.suspicious_pages = lambda path, pages: found
    try:
        return convert_driver._check_reading_order("x.pdf", list(route))
    finally:
        reading_order.suspicious_pages = original


check("nothing found, nothing said", warn(([], [])) == (None, False))
text, review = warn(([], [3, 4]))
check("backwards words name their pages and ask for a review", "3\u20134" in text and review, text)
text, review = warn(([8], []))
check("moved lines name their page without a review", "page 8" in text and not review, text)
check("the log has a kind for it", diagnostics.classify([text])[0] == ["reading_order"])
check("a page read from its image is not compared", warn(([8], [8]), ["indra"]) == (None, False))

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
