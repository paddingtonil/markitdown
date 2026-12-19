#!/usr/bin/env python3
"""Justified lines on a narrow page are not the columns of a table.
Usage: build/python-runtime/bin/python3 tests/justified_prose_test.py"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine/vendor/markitdown/src"))
from markitdown.converters._pdf_converter import _extract_form_content_from_words  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


class Page:
    width = 354

    def __init__(self, rows):
        self.words = [
            {"x0": x, "x1": x + width, "top": 80 + 25 * i, "text": text}
            for i, row in enumerate(rows)
            for x, width, text in row
        ]

    def extract_words(self, **_):
        return self.words


# Seven words, five points apart, filling 240 of 354 points.
prose = [(62 + 35 * i, 30, "מילים") for i in range(7)]
result = _extract_form_content_from_words(Page([prose] * 8))
check("justified prose is not a table", result is None or "table:" not in result, result)

# Three short cells, far apart, on every row.
table = [(62, 30, "שם"), (170, 30, "כיתה"), (260, 30, "ציון")]
result = _extract_form_content_from_words(Page([table] * 8))
check("a spaced-out table stays a table", result is not None and "table:" in result, result)
sys.exit(1 if failures else 0)
