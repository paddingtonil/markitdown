#!/usr/bin/env python3
"""Tests for turning a list item's tab into a bullet.
Usage: build/python-runtime/bin/python3 tests/list_tab_test.py"""
import sys
from types import SimpleNamespace

from markitdown.converters import _pdf_converter as pdf

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


def char(text, x0, x1):
    return {"text": text, "x0": x0, "x1": x1, "top": 100.0, "bottom": 112.0}


def tab_after_marking(*extra):
    tab = char("\t", 526.16, 530.02)
    pdf._mark_list_tabs(SimpleNamespace(chars=[char("ה", 513.9, 521.6), tab, *extra]))
    return tab["text"]


check("a tab with no drawn marker becomes a bullet", tab_after_marking() == "•")
# InDesign can write the bullet as text, with the tab lying on top of it.
got = tab_after_marking(char("•", 526.04, 532.92))
check("a tab under a bullet that is already text adds nothing", got == "\t", repr(got))

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
