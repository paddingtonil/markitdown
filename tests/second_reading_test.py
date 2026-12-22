#!/usr/bin/env python3
"""Tests for engine/second_reading.py, its use in the OCR path, and benchmark.py.
Usage: build/python-runtime/bin/python3 tests/second_reading_test.py"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "engine"), str(ROOT / "tests")]
import benchmark  # noqa: E402
import convert_driver as cd  # noqa: E402
import ocr_pages as op  # noqa: E402
import second_reading as sr  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


LETTERS = "אבגדהוזחטיכלמנסעפצקרשת"
VOCABULARY = [a + b + "מל" for a in LETTERS[:10] for b in LETTERS[:10]]
PAGES = [" ".join(VOCABULARY[i * 10 : i * 10 + 40]) for i in range(6)]
LAYER = [" ".join(reversed(page.split())) for page in PAGES]

check("a layer that agrees is trusted", sr.is_trusted(LAYER, PAGES))
check("a layer of wrong letters is not", not sr.is_trusted([p.replace("מל", "קר") for p in LAYER], PAGES))
check("no layer is not trusted", not sr.is_trusted([""] * 6, PAGES))
check("a matching book reports nothing", sr.report(sr.compare(LAYER, PAGES))[1:] == (None, []))

lost = PAGES[:2] + ["CAGL NACCIN"] + PAGES[3:]
note, warning, where = sr.report(sr.compare(LAYER, lost))
check("a lost page is found", where == [3] and warning, where)

noise = LAYER[:]
noise[1] += " " + " ".join(f"jj{a}{b}" for a in "abcdefgh" for b in "abcdefgh")
check("noise in the layer is not lost text", sr.report(sr.compare(noise, PAGES))[2] == [])

broken_pointed = LAYER[:]
broken_pointed[2] = "מילה ְּקַּז " + broken_pointed[2]
pointed_matches = sr.compare(broken_pointed, lost)
check("a page with detached hidden-layer points cannot force OCR",
      pointed_matches[2].total == 0 and not pointed_matches[2].lost_text,
      pointed_matches[2])

# The OCR reads page 3 wrong at its own choice, and right when turned by 2.
original = op.read_page
op.read_page = lambda ocr, gray, turn=None: (PAGES[2] if turn == 2 else "CAGL", False)
pages, doubtful = lost[:], {3}
op._reread_lost_pages(None, lambda index: None, pages, LAYER, doubtful)
op.read_page = original
check("a lost page is read again and repaired", pages == PAGES and not doubtful, pages[2][:40])

# A heading word that both readings have is never "corrected".
body = "\n\n".join(["הילדים הלכו אל נוער הגדולה בבוקר וגם חזרו משם בערב עם הרבה סיפורים חדשים"] * 6)
check("without a second reading the twin wins", cd._repair_display_fonts([body, "## נוצר"])[1] == "## נוער")
check("a word both readings have is kept",
      cd._repair_display_fonts([body, "## נוצר"], ["נוצר"])[1] == "## נוצר")

# Benchmark.
text = "\n".join(PAGES)
check("a perfect result loses nothing", benchmark.score(LAYER, text) == (0.0, 100.0), benchmark.score(LAYER, text))
words = text.split()
mixed = " ".join(words[i] for k in range(7) for i in range(k, len(words), 7))
check("mixed-up columns lower only the order",
      benchmark.score(LAYER, mixed)[0] == 0 and benchmark.score(LAYER, mixed)[1] < 60, benchmark.score(LAYER, mixed))
good = {"lost": 2.0, "order": 95.0, "unread": 5, "sparse": 10, "review": False}
check("same numbers are not worse", benchmark.worse(good, good) == [])
check("more lost words are worse", benchmark.worse({**good, "lost": 4.0}, good) == ["lost"])
check("lower order is worse", benchmark.worse({**good, "order": 90.0}, good) == ["order"])
check("a better result is not worse", benchmark.worse({**good, "lost": 1.0, "unread": 0}, good) == [])
check("unmeasurable is worse", "lost" in benchmark.worse({**good, "lost": None}, good))

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
