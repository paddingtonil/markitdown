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

def _pdf_with_pictures(boxes):
    """A one-page PDF (600 x 800 points) with a grey picture at each (x, y, w, h), y from the bottom."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
    ]
    names = " ".join(f"/Im{i} {5 + i} 0 R" for i in range(len(boxes)))
    content = "".join(f"q {w} 0 0 {h} {x} {y} cm /Im{i} Do Q\n" for i, (x, y, w, h) in enumerate(boxes)).encode()
    objects.append(
        f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Contents 4 0 R "
        f"/Resources << /XObject << {names} >> >> >>".encode()
    )
    objects.append(b"<< /Length %d >>\nstream\n" % len(content) + content + b"endstream")
    for i in range(len(boxes)):
        data = bytes([100 + i * 20]) * 64
        objects.append(
            b"<< /Type /XObject /Subtype /Image /Width 8 /Height 8 /ColorSpace /DeviceGray "
            b"/BitsPerComponent 8 /Length 64 >>\nstream\n" + data + b"\nendstream"
        )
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

check("a word read backwards is the same key", ie._word_key("שלום") == ie._word_key("םולש"))
check("points do not change the key", ie._word_key("שָׁלוֹם") == ie._word_key("שלום"))
check("a one-letter word has no key", ie._word_key("א") is None)
_keys = [{"a1", "b1", "c1", "d1", "e1"}, {"a1", "b1", "x1", "y1", "z1"}, {"q1"}]
check("a block with most of the words is the neighbour", ie._best_block(_keys, {"a1", "b1", "c1", "d1"}) == 0)
check("a near tie is no neighbour", ie._best_block(_keys, {"a1", "b1", "m1", "n1", "o1"}) is None)
check("two fifths is enough when it stands clear",
      ie._best_block([{"a1", "b1", "c1"}, {"a1"}], {"a1", "b1", "m1", "n1", "o1"}) == 0)
check("a block that is not allowed is skipped", ie._best_block(_keys, {"a1", "b1", "c1"}, lambda i: i != 0) == 1)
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
