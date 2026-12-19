#!/usr/bin/env python3
"""Tests for the clean-up of Indra OCR tables in engine/convert_driver.py.
Usage: build/python-runtime/bin/python3 tests/indra_tables_test.py"""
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


def table(rows):
    body = "".join("<tr>" + "".join(f"<td>{c}</td>" for c in r) + "</tr>" for r in rows)
    return f"<table>{body}</table>"


def first_column(markdown):
    rows = [l for l in markdown.splitlines() if l.startswith("|") and "---" not in l]
    return [r.split("|")[1].strip() for r in rows]


# The question-number column of a Hebrew mapping table: OCR reads a bold alef
# followed by a digit as a Latin N ("1א" -> "N1") while the sibling rows with
# a bet ("1ב") come out right.
rows = [["השאלה", "נושא"], ["N1", "x"], ["1ב", "x"], ["2", "x"], ["N15", "x"], ["15ב", "x"], ["16ב", "x"]]
col = first_column(cd._indra_tables_to_markdown(table(rows)))
check("N<digits> next to <digits>ב becomes <digits>א", col == ["השאלה", "1א", "1ב", "2", "15א", "15ב", "16ב"], col)

# A page whose only lettered sibling is a single "20ב" is still repaired.
rows = [["השאלה", "נושא"], ["N20", "x"], ["20ב", "x"], ["21", "x"], ["22", "x"]]
col = first_column(cd._indra_tables_to_markdown(table(rows)))
check("one lettered sibling is enough", col == ["השאלה", "20א", "20ב", "21", "22"], col)

# A column without lettered siblings is not touched: "N5" may really be N5.
rows = [["קוד", "x"], ["N5", "x"], ["N6", "x"], ["7", "x"]]
col = first_column(cd._indra_tables_to_markdown(table(rows)))
check("column without lettered question numbers keeps N", col == ["קוד", "N5", "N6", "7"], col)

# Body text outside tables is never rewritten.
text = "מודל N15 בשוק\n\n" + table([["1ב", "x"], ["N2", "y"]])
out = cd._indra_tables_to_markdown(text)
check("text outside tables untouched", out.startswith("מודל N15 בשוק"), out[:30])

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
