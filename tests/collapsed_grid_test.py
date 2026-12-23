#!/usr/bin/env python3
"""A grid that is not a table is undone in place, and the page around it stays.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/collapsed_grid_test.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine"))
import convert_driver as driver  # noqa: E402

FAULTS = []


def check(name: str, passed: bool, shown: object = "") -> None:
    print("PASS" if passed else "FAIL", name)
    if not passed:
        FAULTS.append(name)
        print("    ", shown)


REAL = "| צבע | גודל |\n| --- | --- |\n| אדום | קטן |\n| כחול | גדול |"
GRID = (
    "| | | | דוגמאות: | |\n| --- | --- | --- | --- | --- |\n"
    "| | | | | מדדו את אורך השולחן |\n| | | | | רשמו את התוצאה במחברת |"
)
PAGE = f"לפניכם שתי משימות על מדידה.\n\n{REAL}\n\n{GRID}\n\nמה גיליתם? כתבו משפט אחד."


text, pages, undone = driver._recover_sparse_layout_pages(PAGE, [(1, PAGE)])
check("the page is reported", undone == [1], undone)
check("lines keep the order of their words", "לפניכם שתי משימות על מדידה." in text, text)
check("a real table on the page stays", REAL in text, text)
check(
    "the grid becomes lines, in order",
    "דוגמאות:\nמדדו את אורך השולחן\nרשמו את התוצאה במחברת" in text,
    text,
)
check("the page and the document agree", pages == [(1, text)], pages)

form = "| שאלה | סוג | הנחיה | טווח |\n| --- | --- | --- | --- |\n| | | | |\n| 21 | פתוחה | תשובה מלאה | 0-2 |"
check("full rows and blank rows are a table", not driver._mostly_empty_table_rows(form))
torn = "| | | | 1 |\n| --- | --- | --- | --- |\n| | | 2 | |\n| | 3 | | |"
check("rows with one stray cell are not", len(driver._mostly_empty_table_rows(torn)) == 3)

good = "\n".join(["הילדים יצאו אל החצר.", "מה ראיתם שם? ספרו לנו.", "לדוגמה: שני עצים גבוהים.", "רשמו את התשובה, ואז המשיכו."])
turned = "\n".join([".החצר אל יצאו הילדים", "?שם ראיתם מה", ":גבוהים עצים שני", ";התשובה את רשמו"])
check("lines written from their last word need review", driver._validate(turned)[1], driver._validate(turned))
check("and the warning says why", any("last word" in w for w in driver._validate(turned)[0]))
check("ordinary lines do not", not driver._validate(good)[1], driver._validate(good))

print("\nall passed" if not FAULTS else f"\n{len(FAULTS)} FAILED")
sys.exit(bool(FAULTS))
