#!/usr/bin/env python3
"""The driver's own path through a PDF, with the slow engines replaced by stubs.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/driver_flow_test.py"""
import contextlib
import io
import json
import os
import sys
import tempfile
from pathlib import Path

import pypdfium2

os.environ["MARKITDOWN_DIAGNOSTICS"] = "0"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "engine"))
import convert_driver as driver  # noqa: E402
from markitdown.converters import _pdf_converter  # noqa: E402

LINES = [f"Milepost {n}: a quiet overlook above the valley and the river." for n in range(30)]
FULL = "\n\n".join(LINES)


def convert(text: str, lost_pages: set[int], ocr: str | None) -> tuple[dict, list[str]]:
    """What the app would receive for an English PDF that docling read as `text`."""
    asked = []
    driver._sample_pdf_letters = lambda path: (0, 5000)
    driver._convert_via_docling_subprocess = lambda path: text
    driver._missing_source_pages = lambda path, text: lost_pages
    driver._read_with_indra = lambda path: asked.append(path) or ocr
    with tempfile.TemporaryDirectory() as folder:
        path = str(Path(folder) / "guide.pdf")
        page = pypdfium2.PdfDocument.new()
        page.new_page(400, 600)
        page.save(path)
        sys.argv = ["convert_driver.py", path]
        printed = io.StringIO()
        with contextlib.redirect_stdout(printed):
            assert driver.main() == 0
    return json.loads(printed.getvalue()), asked


# A sound document never reaches the page images.
result, asked = convert(FULL, set(), None)
assert "Milepost 29" in result["markdown"] and not asked, result

# Lost text sends any PDF to the page images. The sample that looks for damaged
# fonts runs on Hebrew only, and the step after it crashed without its answer.
result, asked = convert("\n\n".join(LINES[:20]), {1}, FULL)
assert asked and "Milepost 5" in result["markdown"], result

# The same when the page images could not be read.
result, asked = convert(FULL, {1}, None)
assert asked and "Milepost 29" in result["markdown"] and result["needs_confirmation"], result

# Pages that are pictures of Hebrew, over text some other OCR wrote in the wrong
# alphabet: the Hebrew reading is delivered, although squared paper on its pages
# was read as a table. That table had made the driver keep the gibberish.
GIBBERISH = "\n\n".join(f"CCLL L ULK SXILL LACL SUGUL CUL {n}" for n in range(40))
HEBREW = "\n\n".join(f"חשבו כמה תלמידים לומדים בכיתה מספר {n} והציגו את דרך הפתרון." for n in range(30))
GRID = "| מקום לחישובים | | | |\n| --- | --- | --- | --- |\n" + "| | | | |\n" * 20 + "| | 75 x 23 = | | |"
driver._covered_pages = lambda path, numbers=None: {1}


def scan(sample: str, ocr: str | None, fractions: set[int] = frozenset()) -> tuple[dict, list[str]]:
    driver._read_indra_pages = lambda path, numbers: ([(n, sample) for n in numbers], set())
    driver._fraction_pages = set(fractions)
    _pdf_converter.last_page_markdown[:] = [(1, ocr or "")]
    return convert(GIBBERISH, {1}, ocr)


result, _ = scan(HEBREW, HEBREW + "\n\n" + GRID)
assert "CCLL" not in result["markdown"] and "בכיתה מספר 29" in result["markdown"], result
assert "75 x 23 =" in result["markdown"] and "|" not in result["markdown"], result
assert not result["needs_confirmation"] and any("from its image" in w for w in result["warnings"]), result

# Lost fractions are named, and many of them send the file to review.
result, _ = scan(HEBREW, HEBREW, {1})
assert result["needs_confirmation"] and any("on page 1. Some may be missing" in w for w in result["warnings"]), result

# Pictures of English text stay with docling, and so does a scan Indra cannot read.
result, asked = scan(FULL, None)
assert "CCLL" in result["markdown"], result
result, asked = scan(HEBREW, None)
assert asked and "CCLL" in result["markdown"] and result["needs_confirmation"], result

print("driver flow: ok")
