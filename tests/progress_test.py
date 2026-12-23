#!/usr/bin/env python3
"""The progress lines: never backwards, honest about time, and nothing on stdout.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/progress_test.py"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent / "engine"
sys.path.insert(0, str(ENGINE))
import progress  # noqa: E402

now = [0.0]


def run(plan, stage, pages, seconds_per_page, setup=0.0):
    """Goes through a step; returns the (fraction, seconds left) after each page."""
    seen = []
    plan.start(stage, pages)
    now[0] += setup
    plan.update(0)
    for done in range(1, pages + 1):
        now[0] += seconds_per_page
        plan.update(done)
        seen.append((plan.fraction, plan.seconds_left()))
    return seen


# An OCR far slower than usual: the estimate follows the real pace.
plan = progress.Plan([("ocr", 100)], clock=lambda: now[0])
seen = run(plan, "ocr", 100, 6.0)
assert seen[1][1] is None, "no time before three pages"
for done in (20, 50, 90):
    real = (100 - done) * 6.0
    assert abs(seen[done - 1][1] - real) <= 0.15 * real, (done, seen[done - 1], real)
assert 0.45 < seen[49][0] < 0.55, seen[49]

# Unexpected OCR: the bar neither jumps back nor stands still, and the time grows.
plan = progress.Plan([("text", 50), ("sample", 10), ("links", 50), ("pictures", 50)], clock=lambda: now[0])
seen = run(plan, "text", 50, 0.35) + run(plan, "sample", 10, 2.0, setup=3)
before = seen[-1]
seen += run(plan, "ocr", 50, 2.0, setup=3)
assert seen[61][1] > before[1] + 60, (before, seen[61])
assert seen[-1][0] > before[0] + 0.1, (before, seen[-1])
seen += run(plan, "links", 50, 0.15) + run(plan, "pictures", 50, 0.1)
fractions = [f for f, _ in seen]
assert fractions == sorted(fractions) and fractions[-1] > 0.98, fractions

# A damaged text (a 166-page scan, repaired five times, then read by OCR): announced
# ahead, the repairs leave the bar room for the OCR, which is most of the work.
plan = progress.Plan([("text", 166), ("sample", 10), ("links", 166), ("pictures", 166)], clock=lambda: now[0])
run(plan, "text", 166, 0.35)
plan.expect([("text", 166)] * 5 + [("ocr", 166)])
for _ in range(5):
    seen = run(plan, "text", 166, 0.35)
assert seen[-1][0] < 0.8, seen[-1]
assert seen[-1][1] > 300, "the time counts the OCR before it starts"
plan.drop("ocr")
assert plan.fraction > seen[-1][0], "what is not needed moves the bar forward"

# A worker that crashed and starts over does not pull the bar back.
plan = progress.Plan([("layout", 10)], clock=lambda: now[0])
high = run(plan, "layout", 6, 4.0)[-1][0]
plan.update(0, 10)
assert plan.fraction == high

# The real driver, on a small Hebrew-free text path: lines on stderr, one JSON on stdout.
script = f"""
import sys; sys.path.insert(0, {str(ENGINE)!r})
import convert_driver as d
d.progress._MIN_INTERVAL = 0  # every page, however fast
d._sample_pdf_letters = lambda path: (5000, 5000)
sys.argv = ['x', sys.argv[1]]
d.main()
"""
with tempfile.TemporaryDirectory() as folder:
    path = str(Path(folder) / "secret-name.pdf")
    drawing = "BT /F 11 Tf 50 750 Td (Nothing but a line of text.) Tj ET"
    kids = " ".join(f"{4 + n} 0 R" for n in range(5))
    parts = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        f"<< /Type /Pages /Kids [{kids}] /Count 5 >>",
        f"<< /Length {len(drawing)} >>\nstream\n{drawing}\nendstream",
    ] + [
        "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents 3 0 R"
        " /Resources << /Font << /F << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >> >>"
    ] * 5
    data, offsets = b"%PDF-1.4\n", []
    for number, part in enumerate(parts, 1):
        offsets.append(len(data))
        data += f"{number} 0 obj\n{part}\nendobj\n".encode()
    table = len(data)
    data += f"xref\n0 {len(parts) + 1}\n0000000000 65535 f \n".encode()
    data += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    data += f"trailer << /Size {len(parts) + 1} /Root 1 0 R >>\nstartxref\n{table}\n%%EOF".encode()
    Path(path).write_bytes(data)

    def convert(value):
        env = {**os.environ, "MARKITDOWN_PROGRESS": value, "MARKITDOWN_DIAGNOSTICS": "0"}
        done = subprocess.run([sys.executable, "-B", "-c", script, path], env=env, capture_output=True, text=True)
        lines = [l for l in done.stderr.splitlines() if l.startswith(progress.PREFIX)]
        return json.loads(done.stdout), lines

    quiet, lines = convert("0")
    assert not lines, lines
    result, lines = convert("1")
    assert result == quiet, "progress must not change the result"
    assert "secret-name" not in "".join(lines)
    events = [json.loads(l[len(progress.PREFIX):]) for l in lines]
    stages = [e["stage"] for e in events]
    assert {"text", "links", "pictures"} <= set(stages), stages
    for stage in ("text", "links", "pictures"):
        assert {e["page"] for e in events if e["stage"] == stage} == {1, 2, 3, 4, 5}, (stage, events)
    fractions = [e["fraction"] for e in events]
    assert fractions == sorted(fractions) and 0 < fractions[-1] < 1, fractions
    assert all(e["pages"] == 5 for e in events), events

# The hook the page count of the text layer hangs on still exists and is still used.
from markitdown.converters import _pdf_converter  # noqa: E402
import inspect  # noqa: E402

assert "_stand_page_upright(pdf, raw_page)" in inspect.getsource(_pdf_converter.PdfConverter.convert)
print("progress: ok")
