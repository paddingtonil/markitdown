#!/usr/bin/env python3
"""Damage that passed without a warning: columns written in turn, Hebrew lines the
order check could not compare, vowel points on the wrong letter, a scan with a few words.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/silent_damage_test.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine"))
import convert_driver as driver
import diagnostics
import reading_order as order

FAULTS = 0


def check(name, passed, shown=""):
    global FAULTS
    FAULTS += not passed
    print("PASS" if passed else "FAIL", name, "" if passed else shown)


LETTERS = "אבגדהוזחטילמסעפקרשת"


def line(n):
    """Four Hebrew words found nowhere else."""
    return [LETTERS[n % 19] + LETTERS[(n * 7 + k) % 19] + LETTERS[k] + LETTERS[(n // 19 + k) % 19] for k in range(4)]


def column(first, count, left, right, top=700, turned=False):
    return [(left, top - 16 * i, right, top - 16 * i - 11, line(first + i)[:: -1 if turned else 1]) for i in range(count)]


def text(numbers):
    return "\n".join(" ".join(line(n)) for n in numbers)


torn = getattr(order, "torn_lines", lambda runs, markdown: (0, 0))
judge = getattr(order, "judge_runs", order.judge_page)
is_torn = getattr(order, "_is_torn", lambda a, b: False)
# The second column stands a few points lower, as columns of a newspaper do.
two = column(0, 12, 300, 500) + column(20, 12, 60, 260, top=694)
mixed = [n for i in range(12) for n in (i, 20 + i)]
check("columns written in turn are seen", is_torn(*torn(two, text(mixed))), torn(two, text(mixed)))
check("columns one after the other are not", torn(two, text([*range(12), *range(20, 32)]))[0] == 0)
level = column(0, 12, 300, 500) + column(20, 12, 60, 260)
check("rows read across are not", torn(level, text(mixed))[0] == 0)

# pdfium gives a Hebrew line from left to right, or one word at a time.
turned = column(0, 10, 100, 500, turned=True)
moved, pairs, _ = judge(turned, text([*range(6, 10), *range(6)]))
check("a moved passage is seen in turned lines", pairs >= order._MIN_PAIRS and moved > 0.2 * pairs, (moved, pairs))
words = [
    (400 - 60 * k, top, 450 - 60 * k, bottom, [word])
    for _, top, _, bottom, whole in column(0, 10, 100, 500)
    for k, word in enumerate(whole)
]
moved, pairs, _ = judge(words, text([*range(6, 10), *range(6)]))
check("and in lines given word by word", pairs >= order._MIN_PAIRS and moved > 0.2 * pairs, (moved, pairs))
boxed = text(range(3, 10)) + "\n> " + text(range(3)).replace("\n", "\n> ")
check("a box moved on purpose is not", judge(turned, boxed)[0] == 0, judge(turned, boxed))

pages = getattr(driver, "_pages_with_torn_points", lambda pages: [])
good = "שָׁלוֹם יְלָדִים, הַיּוֹם נִלְמַד עַל הַיָּם וְעַל הַדָּגִים. " * 4
bad = "שָׁלוֹם ליְלָדיםִ, היַּוֹםַ נִ לְמַד עַל הַיםָּ וְ עַל הַדָ גִים. " * 4
check("points on the wrong letter name their page", pages([(1, good), (2, bad)]) == [2], pages([(1, good), (2, bad)]))
maqaf = "חיסור מ־450 ועוד ל־0, כלומר ב־6 ימים או ה־21 בחודש. " * 4
check("a letter joined to a number by a maqaf is not a torn point", pages([(1, maqaf)]) == [], pages([(1, maqaf)]))

scans = getattr(driver, "_picture_pages_with_little_text", lambda covered, pages: [])
check("a scan with a few words names its page",
      scans({1, 2}, [(1, "כותרת קצרה"), (2, "מילים רבות מאוד " * 30), (3, "קצר")]) == [1])
kinds = {
    "unaligned_sums": "An exercise written in columns (such as a long division) on page 3 may have lost its columns or its sign.",
    "scanned_sums": "Exercises written in columns on page 3 were read from a picture. A digit may be wrong.",
    "possible_sums": "There may be an exercise in columns on page 3, without a rule or an operation sign.",
    "torn_points": "Vowel points stand on the wrong letter, or cut a word, on page 2. Compare with the original.",
    "little_text": "Page 1 is a picture with little text of its own. What is written in the picture is not in the result.",
}
for kind, warning in kinds.items():
    check(f"the log has a kind for {kind}", diagnostics.classify([warning])[0] == [kind], diagnostics.classify([warning]))
sys.exit(bool(FAULTS))
