#!/usr/bin/env python3
"""
How many exercises of maths books come out right, whole and in place.

benchmark.py counts words and page_benchmark.py tables and lists; both gave a
good mark to a workbook whose exercises could not be used: `6 + 8 : 2 × 3` had
become `2 x 3: +`. Here an exercise counts only when all of it is there, in
order, after its own label (`א.`).

    PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B \\
        tests/exercise_benchmark.py [--show] [--set NAME]

Reads tests/page_fixtures/exercises.json (gitignored: the books are not ours to
publish): [{"pdf": path, "pages": {"6": ["6+8:2×3", ...]}, "set": name, "route":
"image" or "text"}], transcribed by eye. "image" pages are read from their picture,
"text" pages by the converter. The sets whose name begins with "blind" were
transcribed before the code had seen them: they tell how a new book will fare.
A blank to fill in, whatever its shape, is `_`.
"""

import json
import re
import sys
import unicodedata
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
FIXTURE = ROOT / "tests" / "page_fixtures" / "exercises.json"


def normal(text: str) -> str:
    """The text without what may differ between two right transcriptions."""
    text = text.replace("\\times", "×").replace("\\_", "_").replace("∙", "·").replace("⋅", "·").replace("∶", ":")
    # A power, whichever way it is written: 5², 5<sup>2</sup>, 5^{2}.
    text = re.sub("[⁰¹²³⁴⁵⁶⁷⁸⁹ⁿ]+", lambda m: "^" + unicodedata.normalize("NFKC", m.group()), text)
    text = re.sub(r"<sup>(.*?)</sup>|\^\{(.*?)\}", lambda m: "^" + (m.group(1) or m.group(2) or ""), text)
    text = unicodedata.normalize("NFKC", text)
    # What stands in the next cell does not touch this one.
    text = re.sub(r"</t[dhr]>|<br>|\|", "\n", text)
    text = re.sub(r"</?[a-zA-Z][^<>\n]*>|[$*#\\{}]|&nbsp;", " ", text)
    text = re.sub(r"(?<![a-zA-Z])[xX](?![a-zA-Z])", "×", text)
    text = re.sub("[\u2010-\u2015\u2212]", "-", text)
    text = re.sub("[\u25a1\u25ef\u25cb\u2b1c\u2610]|_(?:[ _]*_)?", "_", text)
    text = re.sub("[\u200e\u200f\u2066-\u2069]", "", text)
    # A space matters only between two digits: 3 1/5 is not 31/5. A new line ends
    # an exercise.
    text = re.sub(r"[ \t]*\n\s*", ";", text.strip())
    text = re.sub(r"(\^\d+)\s+(?=\d)", r"\1;", text)  # after a power nothing is unclear
    return re.sub(r"(?<=\d)\s+(?=\d)", "~", text).replace(" ", "")


def right(wanted: str, page: str) -> bool:
    wanted = normal(wanted)
    # Nothing of it may be missing at either end. A letter begins a new piece.
    before = r"(?<![\d/~+×=])" if re.match(r"[\d_]", wanted) else ""
    if re.match(r"\d\.\d", wanted):  # the number of a question may follow one
        before = r"(?<![\d/+×=])"
    return bool(re.search(rf"{before}{re.escape(wanted)}(?!\d|[/+×]|~\d+(?!\.))", normal(page)))


def typeset(path: str, numbers: list[int]) -> list[str]:
    """Each page, converted as a file of its own."""
    import tempfile

    import pypdfium2
    from markitdown import MarkItDown

    out = []
    source = pypdfium2.PdfDocument(path)
    for number in numbers:
        with tempfile.TemporaryDirectory() as folder:
            single = pypdfium2.PdfDocument.new()
            single.import_pages(source, [number - 1])
            single.save(f"{folder}/page.pdf")
            out.append(MarkItDown().convert(f"{folder}/page.pdf").markdown)
    return out


def main() -> int:
    import indra_ocr

    import convert_driver
    import ocr_pages

    only = sys.argv[sys.argv.index("--set") + 1] if "--set" in sys.argv else None
    kit = None
    score: dict[str, list[int]] = {}
    for book in json.loads(FIXTURE.read_text(encoding="utf-8")):
        name = book.get("set", "workbook")
        if only and only not in name:
            continue
        numbers = sorted(map(int, book["pages"]))
        if book.get("route") == "text":
            pages = typeset(book["pdf"], numbers)
        else:
            kit = kit or indra_ocr.load(path=convert_driver._locate_indra_model_dir(), mode="ocr", threads=4)
            pages = ocr_pages.read_pdf(kit, book["pdf"], numbers)[0]
        tally = score.setdefault(name, [0, 0])
        for number, page in zip(numbers, pages):
            wanted = book["pages"][str(number)]
            wrong = [w for w in wanted if not right(w, page)]
            tally[0] += len(wanted) - len(wrong)
            tally[1] += len(wanted)
            if wrong:
                print(f"{Path(book['pdf']).stem[:30]}, page {number}: missing {wrong}")
                if "--show" in sys.argv:
                    print(page + "\n")
    for name, (good, total) in score.items():
        print(f"{name}: {good} of {total} exercises right ({good / total:.0%})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
