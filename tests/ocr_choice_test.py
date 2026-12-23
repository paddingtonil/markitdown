#!/usr/bin/env python3
"""A clean reading of the page images must replace a text whose letters are damaged.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/ocr_choice_test.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine"))
import convert_driver as driver

FAULTS = 0


def check(name, passed):
    global FAULTS
    FAULTS += not passed
    print("PASS" if passed else "FAIL", name)


PROSE = "\n".join(f"התלמידים קראו את הסיפור וענו על שאלה מספר {n} במחברת." for n in range(40))
TORN = "| א | ב | ג | ד | ה |\n|---|---|---|---|---|\n" + "| תוכן | | | | |\n" * 12
UNDECODED = "\n".join(f"התל(cid:26)ידים קראו את (cid:20)סיפור {n}" for n in range(40))
SYMBOLS = "\n".join(f"התלמידים קראו בגו& האד# את הסיפור {n}" for n in range(40))

# What the rule protects: letters that are right are not given up for torn tables.
check("a sound text is kept when OCR tears its tables", driver._candidate_regresses(PROSE, PROSE + "\n\n" + TORN))
check("undecoded letters are not kept because of torn tables",
      not driver._candidate_regresses(UNDECODED, PROSE + "\n\n" + TORN))
check("symbols for letters are not kept because of torn tables",
      not driver._candidate_regresses(SYMBOLS, PROSE + "\n\n" + TORN))
check("an OCR with damaged letters of its own is still rejected",
      driver._candidate_regresses(UNDECODED, UNDECODED + "\n\n" + TORN))

# Fonts are learned again from all the pages, and the incomplete pages found anew.
learn = getattr(driver, "_learn_fonts_from_full_ocr", None)
if learn is None:
    check("fonts are learned again from the full OCR", False)
else:
    calls = []

    def reread(path, pages):
        calls.append(path)
        driver._TEXT_LAYER_PAGES[:] = [(1, PROSE)]
        return True

    driver._learn_fonts_and_reread = reread
    driver._missing_source_pages = lambda path, text: {9} if "(cid:" in text else set()
    check("a sample that left the letters damaged is not enough",
          learn("a.pdf", UNDECODED, True, {9}) == (True, set()) and calls == ["a.pdf"])
    check("a sample that repaired the letters is", learn("a.pdf", PROSE, True, {3}) == (True, {3}) and len(calls) == 1)
    driver._learn_fonts_and_reread = lambda path, pages: False
    check("nothing learned leaves the pages as they were", learn("a.pdf", UNDECODED, False, {9}) == (False, {9}))

warning = getattr(driver, "_rejected_ocr_warning", None)
check("a rejected OCR is reported", warning is not None and "12 almost empty" in warning(TORN))

# A page number with a running footer below it, on too few pages to be removed itself.
FOOTER = "חוברת הנחיות לכיתה ה"
LETTERS = "אבגדהוזחטיכלמנסעפצקרשת"
pages = {
    n: "\n".join(f"{LETTERS[n % 22] * 6} {LETTERS[n // 22] * 4} {LETTERS[line] * 5}" for line in range(5))
    for n in range(1, 41)
}
for n in (10, 12, 14, 16, 18):
    pages[n] += f"\n### {n}\n{FOOTER}"
pages[20] += "\n### 7\nתשובה אחת בלבד"
clean = driver._strip_page_furniture(pages)
check("a page number above a running footer is removed",
      not any(f"### {n}" in clean[n] for n in (10, 12, 14, 16, 18)) and FOOTER in clean[10])
check("a number that does not run with the pages stays", "### 7" in clean[20])
sys.exit(bool(FAULTS))
