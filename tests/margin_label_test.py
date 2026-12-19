#!/usr/bin/env python3
"""Tests for Hebrew acronyms, sideways margin labels, and the completeness
check on a PDF whose digits the converter corrected.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 tests/margin_label_test.py"""
import sys
from pathlib import Path

from markitdown.converters import _pdf_converter as pdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import completeness

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


for word in ('ראמ"ה', 'מיצ"ב', 'דוא"ל', 'סה"כ', 'תנ"ך'):
    check(f"the acronym {word} is correct Hebrew",
          pdf._hebrew_orthography_violations(word) == 0)
check("a reversed acronym still looks wrong",
      pdf._hebrew_orthography_violations('ב"צימ') > 0)
check("a quoted word keeps the final-letter rule",
      pdf._hebrew_orthography_violations('"שלומ"') > 0)

footer = 'І rama@education.gov.il :ל"אוד І הדימלה תורישב הדידמ – ה"מאר'
fixed = pdf._fix_hebrew_page_text(footer)
check("a mirrored footer line on its own is turned round",
      fixed.startswith('ראמ"ה – מדידה'), fixed)


def char(text, x0, top, sideways):
    matrix = (0.0, 1.0, -1.0, 0.0) if sideways else (1.0, 0.0, 0.0, 1.0)
    return {"text": text, "x0": x0, "x1": x0 + 10, "top": top, "matrix": matrix}


class page_of:
    """Like pdfplumber's page, `chars` is a view of `objects`."""
    bbox = (0, 0, 595, 842)

    def __init__(self, chars):
        self.objects = {"char": chars}

    chars = property(lambda self: self.objects["char"])


# Read upwards, so the lowest character is the leftmost of the visual line.
label = [char(c, 51, 770 - 6 * i, True) for i, c in enumerate('2016 ו"עשת')]
body = [char("א", 100 + i, 200, False) for i in range(200)]
page = page_of(body + label)
lines = pdf._lift_margin_labels(page)
check("a sideways margin label comes out as one line", lines == ['תשע"ו 2016'], lines)
check("and leaves the page", len(page.chars) == len(body), len(page.chars))

middle = [char(c, 300, 500 - 6 * i, True) for i, c in enumerate("abc")]
page = page_of(body + middle)
check("sideways text inside the page is left alone",
      pdf._lift_margin_labels(page) == [] and len(page.chars) == len(body) + 3)

# A page that is mostly sideways is stood upright first (`_stand_page_upright`);
# a label is lifted from a page with up to 40% sideways text.
mostly = [char("a", 20, 800 - i, True) for i in range(300)]
page = page_of(body + mostly)
check("a page with much sideways text is left alone",
      pdf._lift_margin_labels(page) == [] and len(page.chars) == 500)

completeness._READERS[".fake"] = ("page", lambda path: ["alpha beta gamma delta " * 5 + "33 61 1026"])
coverage = completeness.measure("x.fake", "alpha beta gamma delta " * 5 + "35 20 2016")
check("a page number the two readings spell differently is not missing text",
      coverage.missing == 0, coverage.missing)
coverage = completeness.measure("x.fake", "alpha beta gamma delta " * 5)
check("a number that is gone is still missing", coverage.missing == 3, coverage.missing)

completeness._READERS[".fake"] = ("page", lambda path: ["alpha beta gamma delta " * 5 + "הראמ במיצ לדוא"])
coverage = completeness.measure("x.fake", "alpha beta gamma delta " * 5 + 'ראמ"ה מיצ"ב דוא"ל')
check("an acronym the second reading rotated is not missing text",
      coverage.missing == 0, coverage.missing)

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
