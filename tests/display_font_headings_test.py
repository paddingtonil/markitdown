#!/usr/bin/env python3
"""Tests for the repair of Indra OCR's display-font headings in
engine/convert_driver.py.
Usage: build/python-runtime/bin/python3 tests/display_font_headings_test.py"""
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


PARA = "הילדים נהנו מאוד מכל פעילות שנערכה בכיתה במהלך השנה וגם למדו הרבה דברים חדשים ומעניינים"
BODY = "\n\n".join([PARA] * 4)  # enough Hebrew letters and >=3 paragraph lines


def run(*extra_pages, body=BODY):
    return cd._repair_display_fonts([body] + list(extra_pages))


out = run("## פצילות\n\nשורה קצרה פצילות")
check("display-font word corrected in heading", "## פעילות" in out[1], out[1])
check("display-font word corrected in short line", "שורה קצרה פעילות" in out[1], out[1])
check("paragraph text untouched", out[0] == BODY, out[0])

# A word that also appears in a paragraph is a real word: never changed.
real = "ילדים נהנו מאוד מכל הצציר שנערך בכיתה במהלך השנה וגם למדו הרבה דברים חדשים"
body = BODY + "\n\n" + real
out = cd._repair_display_fonts([body, "## הצציר"])
check("real word that appears in a paragraph is kept", out[1] == "## הצציר", out[1])

# A misread that also leaks into a few paragraphs (subtitles, list items) is
# corrected everywhere when the true word is 5x as common in paragraphs.
leak = "ילדים נהנו מאוד מכל פצילות שנערכה בכיתה במהלך השנה וגם למדו הרבה דברים חדשים"
out = cd._repair_display_fonts([BODY + "\n\n" + PARA + "\n\n" + leak, "## פצילות"])
check("misread in a paragraph is corrected when twin is 5x as common",
      "פצילות" not in out[0] and "פצילות" not in out[1] and leak.replace("פצילות", "פעילות") in out[0], out[0][-40:])

# A legitimate pair with similar counts is left alone.
def line(word):
    return f"הילדים הלכו אל {word} הגדולה בבוקר וגם חזרו משם בערב עם הרבה סיפורים חדשים"
pair = "\n\n".join([line("העיר")] * 3 + [line("הציר")] * 2)
out = cd._repair_display_fonts([BODY + "\n\n" + pair, "הציר"])
check("legitimate twin pair with similar counts untouched",
      out[0].count("הציר") == 2 and out[1] == "הציר", out[1])

# Only ayin read as tsadi is a misreading. A real word with an ayin whose
# tsadi twin is common (עיור/ציור, העד/הצד) is never turned into the twin.
rev = "\n\n".join([line("הצד")] * 5)
out = cd._repair_display_fonts([BODY + "\n\n" + rev, "## העד"])
check("ayin word is not changed to its tsadi twin", out[1] == "## העד", out[1])

# A real word with a tsadi (בצד "aside") whose ayin twin is only a little more
# common is kept: the twin must dominate by 5x.
side = "\n\n".join([line("בעד")] * 3 + [line("בצד")] * 1)
out = cd._repair_display_fonts([BODY + "\n\n" + side, "בצד"])
check("tsadi word with a twin only 3x as common is kept", out[1] == "בצד", out[1])

# The same counts, but the word is also seen in a heading (display font): fixed.
out = cd._repair_display_fonts([BODY + "\n\n" + side, "## בצד"])
check("same word seen in a heading is corrected", out[1] == "## בעד", out[1])

# A correct word that no heading contains is never replaced, however common its
# ayin twin is in the book (seen in a real schoolbook: נוצר became נוער).
made = "השאלה היא באיזו תקופה נוצר כל אחד מן הביטויים האלה ומה משמעותו בלשון ימינו"
youth = "\n\n".join([line("נוער")] * 12)
out = cd._repair_display_fonts([BODY + "\n\n" + youth + "\n\n" + made, "נוצר"])
check("body word rarer than its twin is kept", made in out[0] and out[1] == "נוצר", out)
check("and no correction is reported", not cd._display_font_repairs, cd._display_font_repairs)

out = run("## InfoMed\n\nטקסט")
check("Latin title is kept", "## InfoMed" in out[1], out[1])

# Letter-spaced titles.
words = "בחירת הקסדה המתאימה"
spaced = "## " + " ".join(words.replace(" ", ""))
out = cd._join_spaced_letters([f"הכותרת {words} באה בעמוד", spaced, "## א ב ג ד ה ו ז"])
check("letter-spaced title is joined into the book's words", out[1] == "## " + words, out[1])
check("letters that form no known words are left", out[2] == "## א ב ג ד ה ו ז", out[2])

# Warnings.
index = "\n".join(["| א | ב | ג | ד |", "| --- | --- | --- | --- |", "|  | כותרת |  |  |"]
                  + ["| 1 | שם | חטיבה | 90 |"] * 9)
check("section titles of a full table are not reported", cd._mostly_empty_table_rows(index) == [])
broken = "\n".join(["| א |  |  |  |", "| --- | --- | --- | --- |"] + ["|  | מילה |  |  |"] * 5)
check("a mostly empty table is reported", len(cd._mostly_empty_table_rows(broken)) == 6)

out = run("## 12 ABC\n\nטקסט")
check("heading without Hebrew becomes placeholder", "## [כותרת לא נקראה]" in out[1], out[1])

out = run("## \n\nטקסט\n#\nעוד")
check("empty heading dropped", "#" not in out[1] and "טקסט" in out[1], out[1])

latin = ["## Chapter 1\n\n" + "Plain English paragraph text that goes on for a good while. " * 20, "## ###"]
check("non-Hebrew document untouched", cd._repair_display_fonts(latin) == latin)

# A scan with no text layer comes out as only the "images not converted" note:
# that must send the file to Indra (needs_confirmation), while a text PDF with
# a few pictures must not.
def note(images, pages):
    return (
        f"\n\n*Note: This document contains {images} images across {pages} pages "
        "not represented above. Per-page counts: p.1: 1.*"
    )


scan = note(184, 184)
warnings, needs = cd._validate(scan)
check("image-note-only output needs the page images read", needs is True, (warnings, needs))
check("the image warning is still given", any("image(s)" in w for w in warnings), warnings)

text_pdf = ("הילדים נהנו מאוד מכל פעילות שנערכה בכיתה במהלך השנה. " * 40) + note(3, 3)
check("text PDF with a few images does not need it", cd._validate(text_pdf)[1] is False)

# Numerals drawn as graphics with some text (a math worksheet: ~17 letters a page).
sheet = ("שאלה " * 4 * 38) + note(4573, 38)
check("worksheet with some text does not need it", cd._validate(sheet)[1] is False)

few = "כותרת קצרה" + note(2, 40)
check("fewer images than pages does not need it", cd._validate(few)[1] is False)

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
