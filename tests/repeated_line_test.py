#!/usr/bin/env python3
"""Tests for the "repeated line, like a page header" warning.
Usage: build/python-runtime/bin/python3 tests/repeated_line_test.py"""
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


NOTE = "הערה: הבהרות מתודיות ממוקדות משולבות בספר התלמיד."


def flagged(befores):
    """Whether NOTE is reported when each repeat follows the given line."""
    chunks = []
    for n, before in enumerate(befores):
        filler = "\n".join(f"שורת טקסט {n} מספר {i} בפרק" for i in range(20))
        chunks.append(f"{filler}\n{before}\n\n{NOTE}")
    return any("repeated" in what for what, _ in cd._structure_defects("\n".join(chunks)))


HEADING = "### הבהרות מתודיות"
check("a note under the same heading every time is content", not flagged([HEADING] * 6))
check("a line after running text is still a header", flagged(["המשך המשפט מהעמוד"] * 6))
check("a line after different headings is still reported",
      flagged([f"### פרק {w}" for w in ["אלף", "בית", "גימל", "דלת", "היי", "ויו"]]))
check("one repeat elsewhere is still reported", flagged([HEADING] * 5 + ["טקסט רגיל"]))

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
