#!/usr/bin/env python3
"""The review page must show exercises in the direction in which they are printed.
Usage: build/python-runtime/bin/python3 -B tests/page_review_test.py"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from page_review import render  # noqa: E402

FAULTS = []


def check(name: str, passed: bool, shown: str) -> None:
    print("PASS" if passed else "FAIL", name)
    if not passed:
        FAULTS.append(name)
        print("    ", ascii(shown))


shown = render("A(2, −3) , B(0.5, −4) , C(−2, −3)")
check("a row of points reads from the left", 'dir="ltr"' in shown, shown)
shown = render("12:4= , 20:5= , 36:9=")
check("a row of exercises starts at the right", 'dir="rtl"' in shown, shown)

shown = render("- 13+22=15+__")
check("a list mark is not a minus", "- " not in shown and "• \u206613+22=15+__\u2069" in shown and 'dir="rtl"' in shown, shown)
shown = render("- כמה הם 13+22?")
check("a list item in Hebrew keeps its mark", "• כמה" in shown, shown)

shown = render("האם הישר חוצה את זווית ∢KLM?")
check("the angle sign stays left of its letters", "\u2066∢KLM\u2069?" in shown, shown)

shown = render("| | 2 | _ |\n| --- | --- | --- |\n| + | _ | 4 |\n")
check("a table of numbers reads from the left", '<table dir="ltr">' in shown, shown)
shown = render("| צבע | 2 |\n| --- | --- |\n")
check("a table in Hebrew reads from the right", "ltr" not in shown, shown)

print("\nall passed" if not FAULTS else f"\n{len(FAULTS)} FAILED")
sys.exit(bool(FAULTS))
