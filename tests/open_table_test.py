#!/usr/bin/env python3
"""A ruled table whose last column has no outer rule must keep that column.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/open_table_test.py"""
import io
import sys

import pdfplumber
from markitdown.converters import _pdf_converter as converter


def pdf(drawing: str) -> io.BytesIO:
    """One page, 400 by 300 points, with Helvetica as /F."""
    parts = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 300] /Contents 4 0 R"
        " /Resources << /Font << /F << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>",
        f"<< /Length {len(drawing)} >>\nstream\n{drawing}\nendstream",
    ]
    out, places = "%PDF-1.4\n", []
    for number, part in enumerate(parts, 1):
        places.append(len(out))
        out += f"{number} 0 obj\n{part}\nendobj\n"
    table = "".join(f"{place:010d} 00000 n \n" for place in places)
    out += f"xref\n0 5\n0000000000 65535 f \n{table}trailer << /Size 5 /Root 1 0 R >>\nstartxref\n{len(out)}\n%%EOF"
    return io.BytesIO(out.encode("latin-1"))


def line(x0, y0, x1, y1):
    return f"{x0} {y0} m {x1} {y1} l S\n"


def text(x, y, words):
    return f"BT /F 10 Tf {x} {y} Td ({words}) Tj ET\n"


# Two titles in frames of their own, with slivers beside them, over two columns.
ROWS = [250, 230, 210, 190, 170]
SLIVERS = [50, 55, 145, 150, 155, 245, 250]
drawing = "".join(line(50, y, 250, y) for y in ROWS)
drawing += "".join(line(x, 230, x, 250) for x in SLIVERS)
drawing += line(50, 170, 50, 230) + line(150, 170, 150, 230)
closed = drawing + line(250, 170, 250, 230)
words = text(60, 236, "adult") + text(165, 236, "child")
for y, (adult, child) in zip((216, 196, 176), (("20", "10"), ("24", "15"), ("242", "125"))):
    words += text(90, y, adult) + text(190, y, child)

FAULTS = 0
for name, rules in (("open", drawing), ("closed", closed)):
    page = pdfplumber.open(pdf(rules + words)).pages[0]
    shown = converter._resolve_deferred_tables(converter._extract_page_with_line_tables(page) or "")
    rows = [[c.strip() for c in row.strip("|").split("|")] for row in shown.splitlines() if row.startswith("|") and "--" not in row]
    kept = [[cell for cell in row if cell] for row in rows]
    passed = kept == [["adult", "child"], ["20", "10"], ["24", "15"], ["242", "125"]]
    if name == "open":
        passed = passed and all(len(row) == 2 for row in rows)
    print("PASS" if passed else "FAIL", f"every column of the {name} table")
    if not passed:
        FAULTS += 1
        print(shown)
sys.exit(bool(FAULTS))
