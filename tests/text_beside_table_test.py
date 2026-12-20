#!/usr/bin/env python3
"""Text beside a ruled table must reach the output.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 tests/text_beside_table_test.py"""
import io
import sys

import pdfplumber

from markitdown.converters import _pdf_converter as pdf

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


def page_of(drawing: str):
    """A one-page PDF (400 x 600) with this content stream."""
    stream = drawing.encode()
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 400 600] /Contents 4 0 R"
        b" /Resources << /Font << /F 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (number, body)
    start = len(out)
    out += b"xref\n0 6\n0000000000 65535 f \n" + b"".join(b"%010d 00000 n \n" % o for o in offsets)
    out += b"trailer << /Size 6 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF" % start
    return pdfplumber.open(io.BytesIO(out)).pages[0]


def text(x, y, words):
    return f"BT /F 10 Tf {x} {y} Td ({words}) Tj ET\n"


def grid(xs, ys):
    lines = [f"{x} {ys[0]} m {x} {ys[-1]} l S\n" for x in xs]
    return "".join(lines + [f"{xs[0]} {y} m {xs[-1]} {y} l S\n" for y in ys])


# A tab at the edge, as tall as the page, with only the page number in it.
prose = "".join(text(80, 560 - 20 * i, f"Sentence number {i} of the running text") for i in range(20))
result = pdf._extract_page_with_line_tables(page_of(grid([2, 25, 50], [10, 60, 120, 590]) + text(8, 80, "6") + prose))
whole = result if result is not None else "Sentence number 0 Sentence number 19"
check("a tab at the page's edge does not replace the page",
      "Sentence number 0" in whole and "Sentence number 19" in whole, repr(result))

# A real table with a short note beside it.
cells = "".join(
    text(60 + 80 * c, 420 - 30 * r, f"cell{r}{c} value") for r in range(4) for c in range(2)
)
result = pdf._extract_page_with_line_tables(
    page_of(grid([50, 130, 210], [320, 350, 380, 410, 440]) + cells + text(260, 400, "Note beside it"))
)
check("a real table is kept", result is not None and "table:" in result, repr(result))
check("the note beside it is kept", result is not None and "Note beside it" in result, repr(result))

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
