#!/usr/bin/env python3
"""Tests for exporting a PDF's pictures to a folder (engine/image_export.py).
Usage: build/python-runtime/bin/python3 tests/image_export_test.py"""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
import image_export as ie  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


check("a picture on 4 pages of a long document is furniture", ie._is_furniture({1, 2, 3, 4}, 20, 4))
check("on 3 pages it is content", not ie._is_furniture({1, 2, 3}, 20, 4))
check("a short document has no furniture", not ie._is_furniture({1, 2, 3, 4}, 6, 4))
check("the same place and size to the nearest 4 points is one slot",
      ie._slot((100, 200, 207, 464)) == ie._slot((101, 201, 208, 465)))
check("another place is another slot", ie._slot((100, 200, 207, 466)) != ie._slot((300, 200, 407, 466)))
check("spaces and brackets of a folder name are escaped",
      ie._link("a b (1)") == "a%20b%20%281%29")

def _pdf_with_pictures(boxes, drawn="", pages=1):
    """
    A PDF (pages of 600 x 800 points) with a grey picture at each (x, y, w, h), y
    from the bottom, and `drawn`, page content with the font /F1, on every page.
    """
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [3 0 R {' '.join(f'{5 + len(boxes) + i} 0 R' for i in range(pages - 1))}] /Count {pages} >>".encode(),
    ]
    names = " ".join(f"/Im{i} {5 + i} 0 R" for i in range(len(boxes)))
    content = "".join(f"q {w} 0 0 {h} {x} {y} cm /Im{i} Do Q\n" for i, (x, y, w, h) in enumerate(boxes)).encode()
    content += drawn.encode()
    objects.append(
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R "
        f"/Resources << /XObject << {names} >> /Font << /F1 << /Type /Font /Subtype /Type1 "
        f"/BaseFont /Helvetica >> >> >> >>".encode()
    )
    objects.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"endstream")
    for i in range(len(boxes)):
        data = bytes([100 + i * 20]) * 64
        objects.append(
            b"<< /Type /XObject /Subtype /Image /Width 8 /Height 8 /ColorSpace /DeviceGray "
            b"/BitsPerComponent 8 /Length 64 >>\nstream\n" + data + b"\nendstream"
        )
    objects += [objects[2]] * (pages - 1)
    out = b"%PDF-1.4\n"
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + body + b"\nendobj\n"
    start = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, start)
    return out


with tempfile.TemporaryDirectory() as tmp:
    synthetic = Path(tmp) / "pictures.pdf"
    synthetic.write_bytes(_pdf_with_pictures([
        (100, 700, 200, 80),   # in the header band
        (100, 400, 200, 150),  # body illustration
        (100, 20, 200, 50),    # in the footer band
        (400, 300, 30, 30),    # a small icon in the body
    ]))
    found = ie.find_content_images(str(synthetic))
    check("only the illustration of the body is kept", len(found) == 1 and found[0]["bbox"][1] > 200, found)


# Drawings made of lines have no picture in the file: they are found on the page.
def _grid(x, y, columns, rows, side=17):
    lines = [f"{x + i * side} {y} m {x + i * side} {y + rows * side} l S" for i in range(columns + 1)]
    lines += [f"{x} {y + i * side} m {x + columns * side} {y + i * side} l S" for i in range(rows + 1)]
    return "\n".join(lines) + "\n"


def _words(x, y, *lines):
    return "".join(f"BT /F1 12 Tf {x} {y - 20 * i} Td ({line}) Tj ET\n" for i, line in enumerate(lines))


def _drawings_of(drawn, boxes=(), pages=1):
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "drawn.pdf"
        path.write_bytes(_pdf_with_pictures(list(boxes), drawn, pages))
        return [[round(v) for v in item["bbox"]] for item in ie.find_content_images(str(path))]


_cube = ("200 400 60 60 re S 220 420 60 60 re S 200 400 m 220 420 l S 260 400 m 280 420 l S "
         "200 460 m 220 480 l S 260 460 m 280 480 l S\n")
_text = _words(100, 600, "Here is a drawing of a cube with", "eight corners and twelve edges")
found = _drawings_of(_cube + _text)
check("a drawn cube is a picture", len(found) == 1 and abs(found[0][0] - 200) < 3 and abs(found[0][3] - 400) < 3, found)
found = _drawings_of(_grid(100, 300, 6, 5) + _text)
check("squared paper is a picture", len(found) == 1 and abs(found[0][2] - 202) < 3, found)
found = _drawings_of(_grid(100, 300, 5, 5) + _grid(215, 300, 5, 5) + _text)
check("two drawings side by side are one picture", len(found) == 1 and found[0][2] - found[0][0] > 190, found)
found = _drawings_of(_cube + _words(205, 388, "B") + _text)
check("the letter under a drawing is in its picture", len(found) == 1 and found[0][3] > 410, found)
check("a line to write on is no picture", _drawings_of("100 400 m 400 400 l S 100 370 m 400 370 l S\n" + _text) == [])
check("an empty frame is no picture", _drawings_of("100 300 300 120 re S\n" + _text) == [])
check("a frame around text is no picture", _drawings_of("90 560 300 70 re S\n" + _text) == [])
check("a table with words is no picture",
      _drawings_of(_grid(100, 300, 3, 3, 80) + "".join(_words(110 + 80 * c, 330 + 80 * r, "word") for c in range(3) for r in range(3))) == [])
check("a grey paper clip is no picture", _drawings_of("0.6 G 0.6 g 200 400 60 60 re f\n" + _text) == [])
check("a drawing that repeats on every page is decoration", _drawings_of(_cube + _text, pages=9) == [])
check("squared paper on every page is not", len(_drawings_of(_grid(100, 300, 6, 5) + _text, pages=9)) == 9)
found = _drawings_of(_cube, boxes=[(190, 390, 110, 110)])
check("a drawing on top of a picture is not listed twice", len(found) == 1, found)

check("a word read backwards is the same key", ie._word_key("שלום") == ie._word_key("םולש"))
check("points do not change the key", ie._word_key("שָׁלוֹם") == ie._word_key("שלום"))
check("a one-letter word has no key", ie._word_key("א") is None)
_keys = [{"a1", "b1", "c1", "d1", "e1"}, {"a1", "b1", "x1", "y1", "z1"}, {"q1"}]
check("a block with most of the words is the neighbour", ie._best_block(_keys, {"a1", "b1", "c1", "d1"}) == 0)
check("a near tie is no neighbour", ie._best_block(_keys, {"a1", "b1", "m1", "n1", "o1"}) is None)
check("two fifths is enough when it stands clear",
      ie._best_block([{"a1", "b1", "c1"}, {"a1"}], {"a1", "b1", "m1", "n1", "o1"}) == 0)
check("a block that is not allowed is skipped", ie._best_block(_keys, {"a1", "b1", "c1"}, lambda i: i != 0) == 1)
check("places in page order are all kept", ie._in_page_order([(1, 5), (2, 9), (2, 7), (3, 9)]) == {0, 1, 2, 3})
check("a picture placed in another chapter is found", ie._in_page_order([(1, 5), (2, 90), (3, 9), (4, 12)]) == {0, 2, 3})
check("two of them side by side as well", ie._in_page_order([(1, 5), (2, 90), (2, 91), (3, 9), (4, 12), (5, 13)]) == {0, 3, 4, 5})

check("a page torn between two places does not let others in between",
      ie._in_page_order([(1, 5), (2, 90), (2, 7), (3, 9), (4, 12)]) == {0, 2, 3, 4})

# The paragraph over the picture of page 1 is missing from the text, and a later
# chapter has the same words: the picture goes to the other paragraph of its page.
_first = ["Alpha beaker candle", "dragon engine forest", "garden hammer island", "jungle kettle ladder", "magnet needle orange"]
_second = ["Planet quartz rocket", "saddle tunnel umbrella", "violin window xylem", "yellow zebra acorn", "basket copper dagger"]
with tempfile.TemporaryDirectory() as tmp:
    path = Path(tmp) / "chapters.pdf"
    path.write_bytes(_pdf_with_pictures([], _words(100, 700, *_first) + _words(100, 400, *_second), pages=3))
    text = "\n\n".join(["Start", " ".join(_first), "Middle", " ".join(_second)])
    under_first, under_second = (100, 200, 300, 280), (100, 500, 300, 600)
    entries = [({"page": n, "index": 1, "bbox": box}, f"PIC{n}")
               for n, box in ((1, under_second), (2, under_first), (3, under_first))]
    placed, _left = ie._place_in_text(str(path), text, entries)
    check("a picture is not put into a later chapter",
          [w for w in placed.split() if w.startswith("PIC")] == ["PIC1", "PIC2", "PIC3"], placed)
check("a missing file has no pictures", ie.count_content_images("/nonexistent.pdf") == 0)

guide = ROOT / "tests" / "regression_fixtures" / "keilim_shluvim_rotated_tables_sidebars.pdf"
if guide.exists():
    count = ie.count_content_images(str(guide))
    check("the guide's 170 pictures are mostly decoration: a few are content", 0 < count < 10, count)
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "מדריך 1_images"
        done = subprocess.run(
            [sys.executable, str(ROOT / "engine" / "convert_driver.py"), "--export-images", str(guide), str(folder)],
            capture_output=True, text=True,
        )
        result = json.loads(done.stdout.strip().splitlines()[-1]) if done.returncode == 0 else {}
        files = sorted(p.name for p in folder.glob("*.png")) if folder.exists() else []
        check("the driver saves one file per picture", result.get("count") == len(files) == count, (result.get("count"), files))
        check("the section links each file under its page",
              "## Images" in result.get("section", "")
              and "![Page 2, picture 3](%D7%9E" not in result.get("section", "")
              and all(f"_images/{name})" in result["section"] for name in files), result.get("section", "")[:200])
        check("the folder name is escaped in the link", "%20" in result.get("section", ""), result.get("section", "")[:200])
    # The pictures go into the text, beside the paragraph that is printed above them.
    converted = subprocess.run(
        [sys.executable, str(ROOT / "engine" / "convert_driver.py"), str(guide)],
        capture_output=True, text=True,
    )
    markdown = json.loads(converted.stdout)["markdown"] if converted.returncode == 0 else ""
    with tempfile.TemporaryDirectory() as tmp:
        source = Path(tmp) / "text.md"
        source.write_text(markdown, encoding="utf-8")
        done = subprocess.run(
            [sys.executable, str(ROOT / "engine" / "convert_driver.py"), "--export-images",
             str(guide), str(Path(tmp) / "g_images"), str(source)],
            capture_output=True, text=True,
        )
        result = json.loads(done.stdout.strip().splitlines()[-1]) if done.returncode == 0 else {}
        text = result.get("markdown", "")
        blocks = text.split("\n\n")
        placed = [i for i, b in enumerate(blocks) if b.startswith("![Page 15, picture")]
        check("a picture with text above it is put into the text", len(placed) == 1 and 0 < placed[0] < len(blocks) - 1, placed)
        check("a small seal is not a picture", "![Page 2, picture" not in text and "![Page 2, picture" not in result.get("section", ""),
              result.get("section", "")[:200])
        without = "\n\n".join(b for b in blocks if not b.startswith("![Page "))
        check("the text itself is not changed", without == markdown, len(without) - len(markdown))
else:
    print("SKIP the guide fixture is not here")

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
