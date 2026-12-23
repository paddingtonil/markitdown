#!/usr/bin/env python3
"""The page benchmark must see the damage that a word count cannot."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from page_benchmark import is_page_usable, measure  # noqa: E402

PAGE = """# משימה ראשונה
1. לפניכם ארבע כוסות עם מים.
2. ארגנו את המידע בטבלה.

| תכונות | סוג 1 | סוג 2 |
| --- | --- | --- |
| צבע | | |
| ריח | | |
| טעם | | |

3. מה למדתם? ________
"""

same = measure("<!-- draft -->\n" + PAGE, PAGE)
assert (same.words, same.order, same.cells, same.items, same.blanks, same.headings) == (100,) * 6, same
assert (same.extra, same.backwards, same.false_tables, same.false_headings) == (0,) * 4, same

# The engine's own note about pictures is not a fault, nor is spacing in a cell.
note = "\n---\n\n*This document contains 4 images across 1 pages not represented above.*\n"
assert measure(PAGE, PAGE + note) == same
assert measure(PAGE, PAGE.replace("סוג 1", "סוג1")).cells == 100

# A footer may stay or go. A described picture is not missing text.
footed = PAGE + "<!-- picture: a cup -->\n<!-- furniture -->\nמשרד החינוך 12\n"
assert measure(footed, PAGE) == same
assert measure(footed, PAGE + "משרד החינוך 12\n") == same
assert measure(PAGE, PAGE + "משרד החינוך 12\n").extra == 3

# A blank table broken into headings: every word is there.
broken = measure(PAGE, PAGE.split("| תכונות")[0] + "#### תכונות סוג 1 סוג 2\n#### צבע\n#### ריח\n#### טעם\n3. מה למדתם? ________\n")
assert broken.words == 100 and broken.cells == 0 and broken.false_headings == 4, broken

# A list read as a table.
listed = measure(PAGE, PAGE.replace("1. לפניכם ארבע כוסות עם מים.", "| 1. | לפניכם ארבע כוסות עם מים. |"))
assert listed.false_tables == 1 and round(listed.items) == 67 and listed.cells == 100, listed

# One column lost from the table.
narrow = measure(PAGE, PAGE.replace(" סוג 2 |", "").replace("| | |", "| |").replace("| --- | --- | --- |", "| --- | --- |"))
assert 50 < narrow.cells < 80, narrow

assert measure(PAGE, PAGE.replace("ארגנו", "ונגרא")).backwards == 1
assert measure(PAGE, PAGE.replace("________", "")).blanks == 0
first, second = "1. לפניכם ארבע כוסות עם מים.", "2. ארגנו את המידע בטבלה."
moved = measure(PAGE, PAGE.replace(first, "@").replace(second, first).replace("@", second))
assert moved.words == 100 and moved.order < 100, moved

# Every line written from its last word: all the words, none in place.
turned = measure(PAGE, "\n".join(" ".join(reversed(line.split())) for line in PAGE.splitlines()))
assert turned.words == 100 and turned.order < 10, turned

# Labels of a drawing in a table cell have no order to compare; other cells do.
drawn = "| 1 | <!-- picture: a pool --> | |\n| --- | --- | --- |\n| 2 | גינה | |\n"
labelled = drawn.replace("<!-- picture: a pool -->", "5x + 3 4x + 3")
assert measure(drawn, labelled).cells == 100
assert measure(drawn, labelled.replace("גינה", "")).cells < 100

# Letters of a formula font are the same letters.
assert measure("| x2 |\n| --- |\n", "| 𝑥² |\n| --- |\n").cells == 100

# Marks, link addresses and line breaks in a cell are not words.
marked = "ש**ברא** את [הסרטון הבא](https://example.org/watch?v=ab)\n\n| צבע<br>וריח |\n| --- |\n"
loose = "\n**Links not placed in the text**\n\n- דף: <http://example.org/>\n"
plain = measure("שברא את הסרטון הבא\n\n| צבע וריח |\n| --- |\n", marked + loose)
assert (plain.words, plain.extra, plain.cells) == (100, 0, 100), plain

# One wrong digit, or a minus on the wrong side, is a wrong exercise.
sums = "קבוצות בנות 3-4 תלמידים, הנקודה (–18 , 0) וגם 2.5 ל-20\n"
assert measure(sums, sums.replace("–", "-")).numbers == 0
for wrong in (("3-4", "3-8"), ("–18", "18–"), ("2.5", "25")):
    assert measure(sums, sums.replace(*wrong)).numbers == 1, wrong
    assert not is_page_usable(measure(sums, sums.replace(*wrong)))

# A heading that became a plain line is a nuisance; the rest is damage.
assert is_page_usable(same)
assert is_page_usable(measure(PAGE + "# סיכום\n", PAGE + "סיכום\n"))
for damaged in (broken, listed, narrow, moved):
    assert not is_page_usable(damaged), damaged

print("page benchmark: ok")
