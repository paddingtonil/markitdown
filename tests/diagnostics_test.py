#!/usr/bin/env python3
"""Tests for engine/diagnostics.py and its hook in convert_driver.py.
Usage: build/python-runtime/bin/python3 tests/diagnostics_test.py"""
import json, os, subprocess, sys, tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
import diagnostics as d  # noqa: E402

failures = []
def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond: failures.append(name)

tmp = Path(tempfile.mkdtemp())
log = tmp / "sub" / "d.jsonl"
os.environ["MARKITDOWN_DIAGNOSTICS_FILE"] = str(log)
os.environ.pop("MARKITDOWN_DIAGNOSTICS", None)

SECRET = "סוד-משפחתי-1234"
warnings = [
    f'3 lines contain a symbol such as # or & where a Hebrew letter should be (for example: "{SECRET}") -- a sign of x.',
    "This document's Hebrew text shows 12.5 orthography violations per 1,000 letters, well above ...",
    "7 image(s) across 4 page(s) (pages 1-4) are visual content (diagrams) that couldn't be converted to text",
    "Something brand new the classifier has never seen",
]
kinds, counts = d.classify(warnings)
check("kinds classified", kinds == ["symbol_for_hebrew_letter", "hebrew_orthography", "images_not_converted", "other"], kinds)
check("counts parsed", counts == {"images": 7, "pages_with_images": 4, "bad_lines": 3}, counts)

kinds, _ = d.classify([
    "Some exercises could not be read with certainty from the picture on page 3 ...",
    "Letters in the formulas on page 2 came out as digits or signs ...",
    "Text inside pictures on page 4 was read with offline text recognition ...",
    "There is text inside pictures on page 5 that could not be read ...",
])
check("exercise and picture kinds", kinds == ["unsure_exercises", "formula_letters", "picture_text", "unread_picture_text"], kinds)

secret_file = tmp / f"{SECRET}.pdf"; secret_file.write_bytes(b"x" * 3000)
d.record(str(secret_file), outcome="needs_review", warnings=warnings, route=["docling", "repair"])
raw = log.read_text(encoding="utf-8")
check("entry written, dirs created", len(raw.splitlines()) == 1)
check("no filename, path, or quoted content in log", SECRET not in raw and str(tmp) not in raw and "for example" not in raw, raw)
e = json.loads(raw)
check("fields", e["ext"] == ".pdf" and e["size_class"] == "<=4KB" and e["hebrew_rate"] == 12.5 and e["route"] == ["docling", "repair"], e)

d.record(str(secret_file), outcome="ok")
check("clean conversions are not logged", len(log.read_text().splitlines()) == 1)
os.environ["MARKITDOWN_DIAGNOSTICS"] = "0"
d.record(str(secret_file), outcome="failed")
check("opt-out honored", len(log.read_text().splitlines()) == 1)
del os.environ["MARKITDOWN_DIAGNOSTICS"]

(tmp / "blocker").write_text("a file, not a folder")
os.environ["MARKITDOWN_DIAGNOSTICS_FILE"] = str(tmp / "blocker" / "x.jsonl")
try:
    d.record(str(secret_file), outcome="failed"); check("unwritable log never raises", True)
except Exception as exc:
    check("unwritable log never raises", False, repr(exc))
os.environ["MARKITDOWN_DIAGNOSTICS_FILE"] = str(log)

d._MAX_BYTES = 2000
for _ in range(40): d.record(str(secret_file), outcome="warned", warnings=["x"], route=["markitdown"])
check("log is trimmed to stay small", log.stat().st_size < 4000, log.stat().st_size)
text = d.summarize(d.load(str(log)))
check("summary lists outcome and problem tables", "By outcome" in text and "By problem" in text and "other" in text, text)
check("summary of empty log", d.summarize([]) .startswith("No problem"))

# --- through the real driver
py = ROOT / "build/python-runtime/bin/python3"
drv = ROOT / "engine/convert_driver.py"
fx = ROOT / "tests/synthetic_fixtures"
def run(path, **env):
    e2 = {**os.environ, "MARKITDOWN_DIAGNOSTICS_FILE": str(tmp / "drv.jsonl"), **env}
    return subprocess.run([str(py), str(drv), str(path)], capture_output=True, text=True, env=e2)
clean = tmp / "clean.txt"; clean.write_text("Hello world.\n\nA plain paragraph.\n")
r = run(clean)
check("clean file converts and logs nothing", r.returncode == 0 and not (tmp / "drv.jsonl").exists(), r.stderr[-200:])
r = run(fx / "hebrew_reversed_brackets.txt")
lines = (tmp / "drv.jsonl").read_text().splitlines() if (tmp / "drv.jsonl").exists() else []
entry = json.loads(lines[-1]) if lines else {}
check("flagged file logs content-free entry", r.returncode == 0 and entry.get("outcome") in ("warned", "needs_review") and "reversed_brackets" in entry.get("kinds", []) and "hebrew_reversed_brackets" not in lines[-1], (r.stderr[-200:], lines))
n = len(lines)
r = run(tmp / "missing.txt")
lines = (tmp / "drv.jsonl").read_text().splitlines()
check("failed conversion logged", r.returncode == 1 and len(lines) == n + 1 and json.loads(lines[-1])["outcome"] == "failed", lines[-1:])
r = run(fx / "hebrew_reversed_brackets.txt", MARKITDOWN_DIAGNOSTICS="0")
check("driver respects opt-out", len((tmp / "drv.jsonl").read_text().splitlines()) == n + 1)

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
