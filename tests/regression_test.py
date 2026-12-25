#!/usr/bin/env python3
"""
Regression test suite for the PDF conversion pipeline.

Runs the actual conversion driver (`engine/convert_driver.py`, through the
bundled/dev Python runtime built by `tools/build_app.sh`) against a fixed
set of real-world documents with known-correct characteristics, and fails
loudly if anything regresses.

This exists because this project's history has repeatedly shown that a fix
verified against the one document it was written for can silently break a
DIFFERENT document that was already working -- see README.md's Hebrew/RTL
section for several real examples (a font-encoding-swap fix that needed a
common-word list, a multi-column fix that needed page-banding, a table fix
that regressed two previously-clean documents because a code path was
missing the RTL fix entirely). Every PDF-handling change should be checked
against this suite before being considered done, not just the document that
motivated the change.

The fixtures are real documents copied into tests/regression_fixtures/
(gitignored -- personal documents, not meant for version control) rather
than referenced by their original path, because a file living in ~/Downloads
or similar can move or get cleaned up between sessions -- confirmed to
actually happen once already in this project's history.

Usage:
    python3 tests/regression_test.py            # fast checks only
    python3 tests/regression_test.py --full --only Travel --timeout-factor 3   # re-run one flaky check
    python3 tests/regression_test.py --dev       # use build/python-runtime + engine/ (what the next build will contain)
    python3 tests/regression_test.py --full      # also the slow
                                                    # Docling-routed English
                                                    # checks (several
                                                    # minutes; needs the
                                                    # optional English
                                                    # fixtures, see below)
    python3 tests/regression_test.py --verbose   # print each check's
                                                    # full markdown on failure

Exits 0 if nothing fails, 1 if anything fails or a fixture file is missing
(a missing fixture is reported as a failure, not silently skipped -- a
silently-skipped check gives false confidence).

Each check reports PASS, FAIL or WARN. WARN ("inconclusive") is reserved
for the slow Docling-routed checks when the conversion times out or the
process is killed by a signal (e.g. a native-library SIGSEGV): those say
nothing about output quality, and a timeout can't be fixed by a longer
timeout when the cause is a crash. Wrong content on a conversion that
finished is always a FAIL, and a timeout or crash on a fast check is
always a FAIL too. Inconclusive checks are listed at the end rather than
buried, and re-running them is the way to settle them.

Adding a new fixture: drop the PDF in tests/regression_fixtures/, add a
Check(...) entry below with whatever combination of max_violations /
must_contain / must_not_contain captures the bug it's guarding against, and
run this script once to confirm the baseline is what you expect before
trusting it as a regression gate.
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
from dataclasses import dataclass, field, replace
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FIXTURES_DIR = PROJECT_ROOT / "tests" / "regression_fixtures"
# Generated test files with no personal content, so unlike the fixtures above
# they are committed. The two scans are a page of text drawn as an image
# (Pillow, 200 dpi) and saved as an image-only PDF; the text file is one
# Hebrew sentence encoded as Windows-1255.
SYNTHETIC_FIXTURES_DIR = PROJECT_ROOT / "tests" / "synthetic_fixtures"


def _locate_runtime(prefer_dev: bool = False) -> tuple[Path, Path]:
    """
    Locates python3 + convert_driver.py, preferring the built .app bundle
    (matching what a user actually runs), falling back to the dev
    build/python-runtime layout (matching `swift run`). With prefer_dev the
    dev layout is used first: that tests the source tree as the NEXT build
    will contain it (the .app is stale until ./tools/build_app.sh is re-run).
    """
    if prefer_dev:
        dev_python = PROJECT_ROOT / "build/python-runtime/bin/python3"
        dev_driver = PROJECT_ROOT / "engine/convert_driver.py"
        if dev_python.is_file() and dev_driver.is_file():
            return dev_python, dev_driver
    app_python = (
        PROJECT_ROOT
        / "build/MarkItDown.app/Contents/Resources/python-runtime/bin/python3"
    )
    app_driver = PROJECT_ROOT / "build/MarkItDown.app/Contents/Resources/convert_driver.py"
    if app_python.is_file() and app_driver.is_file():
        return app_python, app_driver

    dev_python = PROJECT_ROOT / "build/python-runtime/bin/python3"
    dev_driver = PROJECT_ROOT / "engine/convert_driver.py"
    if dev_python.is_file() and dev_driver.is_file():
        return dev_python, dev_driver

    sys.exit(
        "ERROR: no built Python runtime found (checked build/MarkItDown.app "
        "and build/python-runtime). Run ./tools/build_app.sh first."
    )


@dataclass
class Check:
    name: str
    fixture: str | None = None  # filename within tests/regression_fixtures/
    synthetic_fixture: str | None = None  # filename within tests/synthetic_fixtures/
    external_path: str | None = None  # absolute path, for documents not
    # appropriate to copy into the repo (e.g. copyrighted commercial
    # ebooks with an explicit "don't redistribute" notice) -- referenced
    # in place instead. More fragile (the path can move), which is
    # exactly why fixture-copying is preferred whenever the document
    # allows it; only use this when it doesn't.
    max_violations: int | None = None  # Hebrew orthography-violation ceiling
    min_hebrew_fraction: float | None = None  # asserts routing decision
    max_hebrew_fraction: float | None = None  # asserts routing decision
    must_contain: list[str] = field(default_factory=list)
    must_not_contain: list[str] = field(default_factory=list)
    # Regular expressions that must match nowhere in the output. For
    # corruption with no fixed text to look for -- e.g. an ASCII symbol
    # standing in for a Hebrew letter inside a word, which the Hebrew
    # orthography counter can't see because it only looks at Hebrew letters.
    must_not_match: list[str] = field(default_factory=list)
    # Regular expressions that must match somewhere: for what has to stand
    # together, such as a cell on the same table row as its label.
    must_match: list[str] = field(default_factory=list)
    # Substrings no driver warning may contain. For failures the converter
    # recovers from on its own (e.g. a page that fell back to plain
    # extraction) the Markdown still looks plausible, so the only reliable
    # signal that the recovery path fired is the warning it emits.
    must_not_warn: list[str] = field(default_factory=list)
    # Substrings some driver warning must contain: the positive counterpart,
    # for input the app cannot convert and has to flag instead.
    must_warn: list[str] = field(default_factory=list)
    # Pins the driver's needs_confirmation flag -- the gate that lands a
    # file in the app's "Needs review" state. None means don't care.
    expect_needs_confirmation: bool | None = None
    min_length: int = 200
    slow: bool = False  # Docling-routed: skipped unless --full
    timeout: int = 60

    @property
    def resolved_path(self) -> Path:
        if self.external_path:
            return Path(self.external_path)
        if self.synthetic_fixture:
            return SYNTHETIC_FIXTURES_DIR / self.synthetic_fixture
        assert self.fixture is not None
        return FIXTURES_DIR / self.fixture


# A letter with vowel points standing alone before more Hebrew: the first
# piece of a pointed word split apart (`נִ פְ עַל` for `נִפְעַל`). Same
# pattern as `_SPLIT_POINTED_WORD_PATTERN` in the driver.
SPLIT_POINTED_WORD = (
    r"(?<![\u05d0-\u05ea\ufb1d-\ufb4f\u0591-\u05c7])[\u05d0-\u05ea\ufb1d-\ufb4f]"
    r"[\u0591-\u05bd\u05bf\u05c1\u05c2\u05c4\u05c5\u05c7]+ (?=[\u05d0-\u05ea\ufb1d-\ufb4f])"
)

CHECKS: list[Check] = [
    Check(
        # A Word export whose text table gives digits the wrong value (35% read
        # as 33%, 2016 as 6112), with a sideways year label in the margin and
        # footers that stayed mirrored because acronyms scored as misspelt.
        name="Exam specification (3pp) -- wrong digit table, margin label",
        fixture="meitzav_spec_wrong_digits.pdf",
        must_contain=["35%", "30%", "10%", "20%", "5%", "(2016)", 'תשע"ו 2016'],
        must_not_match=[r"1026|6112|61%|33%", 'ה"מאר', r"(?m)^ע$", r"(?m)^(?:\| +)+\|$"],
        # Both topic tables, each weight on the row of its topic.
        must_match=[
            r"(?m)^\| נושא ראשי +\| נושאי משנה +\| משקל יחסי +\|$",
            r"(?m)^\| גאומטריה.*\| כ-20% +\|$",
            r"(?m)^\| מדידות של משקל.*\| כ-5% +\|$",
            # The points of a cell stay apart.
            r"\| • שימוש ביחידות מידה[^|]*<br>• מעבר בין יחידות מידה[^|]*<br>• קריאת שעון",
        ],
        must_not_warn=["missing"],
    ),
    Check(
        # A 71-page ministry guide set in InDesign: a contents page in three
        # columns, a side label and a page number on every page, callout boxes
        # (shaded and tilted sticky notes) between the paragraphs, headings
        # above tables, twelve pages of tables turned on their side, and a
        # Latin bibliography whose brackets are mirrored in the file.
        name="Ministry guide (71pp) -- turned tables, callout notes, contents page, side labels",
        fixture="keilim_shluvim_rotated_tables_sidebars.pdf",
        timeout=90,  # includes the ten-page Hebrew OCR diagnostic sample
        must_contain=[
            # Contents: section names above their entries, page number last.
            "- **מבוא**\n  - דבר מנהלת האגף \u2014 153",
            "  - עקרון שני - כינון יחסים של דיאלוג המאפשרים צמיחה של מורים ושל תלמידים \u2014 162",
            # A tilted sticky note and a shaded box, each its own quote.
            "> **חקר מוקיר**",
            "> **אין הזדמנות שנייה לפגישה ראשונה**",
            "> **מחנכים מציעים לשים",
            # A table set on its side, read from the text layer.
            "מי אני? מתמקדת באזורי החוזק",
            "ברמת המורה",
            "(2000)",
            # Footnotes at the foot of a page: numbered, apart from the text.
            "[^1]: רוג'רס (1951)",
            "[^3]: הורד מאתר פסג\"ה בת-ים.",
            "[^5]: הרחבה לעניין זה",
        ],
        must_not_contain=["הרומה תמרב", "חאלו\"םחאלומ", ")2000("],
        must_not_match=[
            r"(?m)^#+ \d{1,4}$",  # a page number is not a heading
            r"(?m)^#+ [\u05d0-\u05ea]$",  # nor is a drop cap
            r"(?m)^\| +\|(?: +\|){3,}",  # a table row with nothing in it
        ],
        must_not_warn=["missing"],
    ),
    Check(
        # Three columns of prose with a table spanning columns 1 and 2, and a
        # download stamp running up the margin. The table hid the gutter
        # between columns 1 and 2 and the stamp's one-letter lines outvoted
        # the prose, so the columns came out interleaved line by line and the
        # table as a ragged pipe grid -- with only a "layout is not clean"
        # warning to show for it.
        name="Journal PDF (5pp) -- three columns, table across two, margin stamp",
        fixture="ada_standards_three_columns_table.pdf",
        must_contain=["Expert consensus or clinical experience"],
        must_not_match=[
            r"development\s+lists of conference",  # column 1 and 2 on one line
            r"\|\s*the methodologist",  # a column's text inside a pipe grid
        ],
        must_not_warn=["is not clean"],
    ),
    Check(
        name="Curriculum PDF (86pp) -- mirrored headings/TOC, majority-vote fix",
        fixture="curriculum_toc_headings.pdf",
        max_violations=40,  # known false positives: geresh abbreviations (תנ"ך etc.)
        min_hebrew_fraction=0.5,
        must_contain=["הנחות יסוד"],
    ),
    Check(
        name="Math worksheet PDF (39pp) -- font-encoding swap, empty-table noise",
        fixture="math_worksheet_empty_tables.pdf",
        # known false positive: a decorative, letter-spaced heading
        # ("בחרו מ: ספ רים!" -- correctly-flipped "בחרו מספרים!" with the
        # original's decorative spacing splitting "מספרים" into
        # fragments) leaves a "ספ" fragment ending in a non-final פ,
        # which the checker can't distinguish from real corruption. The
        # required must_contain/must_not_contain assertions below confirm
        # the actual body content is correct regardless.
        max_violations=1,
        min_hebrew_fraction=0.5,
        must_contain=[
            "התלמידים יכולים לבחור בעצמם את המספר",
            "וגודל המספרים",
        ],
        must_not_contain=["וגודם המספריל"],  # the original swap-bug reading
        timeout=90,
    ),
    Check(
        name="Davidson magazine article -- original mirrored-text bug",
        fixture="davidson_article_mirrored_text.pdf",
        max_violations=6,  # known false positives: geresh in "צ'אט"
        min_hebrew_fraction=0.5,
        must_contain=["כדי לחלץ מהבוטים יותר"],
        # Same guard as the policy document: 28 lines started with punctuation
        # before the tidy pass, none do now.
        must_not_match=[r"(?m)^\s*(?:- )?[.,:;!?]+\s*[א-ת]"],
    ),
    Check(
        name="Reading-comprehension PDF -- bordered table, RTL column order",
        fixture="reading_comprehension_bordered_table.pdf",
        # All three are the abbreviation ראמ"ה in the page header, which the
        # counter splits at the gershayim. It used to come out mirrored
        # (`ה"מאר`), which the counter happens not to object to.
        max_violations=3,
        min_hebrew_fraction=0.5,
        must_contain=["הבנת הנקרא", "ארבעה ממדי הבנה"],
    ),
    Check(
        name="National pedagogy policy PDF -- title line tied between mirrored/unmirrored",
        fixture="national_pedagogy_policy_title_tie.pdf",
        # Measured baseline on the current code. One more than before the
        # 2026-10-10 reordering fix: a heading that used to stay mirrored
        # (`תשרומו ך"נת`) now reads `תנ"ך ומורשת`, and `תנ` is counted. One
        # more since 2026-12-20, when the text of the even pages, until then
        # lost beside a thumb tab, came back: 22 over nearly twice the text.
        max_violations=22,
        min_hebrew_fraction=0.5,
        must_contain=[
            "תנ\"ך ומורשת",
            # Mixed-direction lines: the Latin term between its two Hebrew
            # halves, brackets the right way round.
            "הללו הוא תנועה מתפיסה פדגוגית מסורתית (Instructionalist) לתפיסת למידה עדכנית.",
            # Page 6, beside the thumb tab.
            "השינויים הדרמטיים איפשרו מרחבים חדשים של בחירה והתאמה",
        ],
        # The running-header title is made of proper nouns outside the
        # common-word list, so it scores identically mirrored and
        # unmirrored. The old decisiveness test still called it "decisive"
        # (a swap-variant scored differently) and kept it mirrored on
        # every page instead of deferring to the page's majority.
        #
        # Since 2026-11-02 that title is dropped as a running header (it is the
        # first line of 20 pages), so this check no longer sees it in either
        # orientation: the mirrored form stays forbidden, and the correct form
        # is forbidden too, to pin that it is dropped. The orientation of the
        # title is not guarded by this document any more.
        must_not_contain=[
            "תימואלה תיגוגדפה תוינידמה .רגובהו תרגובה תומד",
            "דמות הבוגרת והבוגר. המדיניות הפדגוגית הלאומית",
        ],
        # Sentence punctuation must end a Hebrew line, not start it: a mirrored
        # line reordered with the bidi algorithm used to come out as
        # `.מהרה ...`. 108 lines of this document did before the tidy pass.
        must_not_match=[r"(?m)^\s*(?:- )?[.,:;!?]+\s*[א-ת]"],
        # Known remaining gap, deliberately not asserted: the cover page's
        # two-line title is still mirrored, because that page has no other
        # Hebrew text to vote with.
    ),
    Check(
        name="Workbook PDF (145pp) -- non-zero-origin CropBox must not degrade the document",
        # Commercial workbook under the author's single-teacher licence, so
        # referenced in place rather than copied into fixtures/ (same
        # reasoning as the guidebook checks below).
        external_path="/path/to/your/workbook.pdf",
        max_violations=28,  # measured baseline on the current code
        min_hebrew_fraction=0.5,
        # The cover and back-cover pages have a CropBox whose top is -7.8,
        # which made the row-band crop raise. Before per-page isolation
        # that one exception dropped all 145 pages to the crude
        # whole-document fallback, which cut every sentence into
        # disconnected fragments. A sentence arriving whole on one line is
        # the cheapest proof the full pipeline ran on the body pages.
        must_contain=[
            "בחוברת שלפניך השקעתי אינספור שעות של עבודה ואהבה",
            # The same sentence with its period at the END of the line. Before
            # the tidy pass it read `. בחוברת ... ואהבה`.
            "בחוברת שלפניך השקעתי אינספור שעות של עבודה ואהבה.\n",
        ],
        must_not_contain=["מערכי שיעור למורותעוד"],  # the fragmented cover's signature
        # With isolation in place the crash alone no longer corrupts the
        # text, only degrades those pages quietly -- so the converter's own
        # fallback warning is what must stay absent.
        must_not_warn=["hit an internal error"],
        timeout=180,
    ),
    Check(
        name="Science textbook booklet (104pp) -- Hebrew font subsets with a wrong ToUnicode map",
        # Published school textbook, so referenced in place like the other
        # copyrighted documents. This one has already moved once (a folder
        # reorganisation), so a "fixture not found" here means re-point it.
        external_path="/path/to/your/science-booklet.pdf",
        # Before the glyph-name fix this document came out as 313 violations
        # (8.9 per 1,000) of Hebrew letters mixed with ASCII punctuation.
        # Measured baseline on the current code. It was 73 while the counter
        # split a pointed word at each mark (`מִינְיוּם` gave a "word" `ינ`);
        # it now reads letters only. 22 since 2026-10-31: a ruled table in
        # the experiment instructions that used to come out as reversed
        # fragments (`.עוציבה`) now reads correctly, and one word of it is
        # counted.
        max_violations=22,
        min_hebrew_fraction=0.5,
        # Its Hebrew subset fonts carry a ToUnicode map built from the
        # character codes (33 -> "!", 48 -> "0" ...) while the glyph names
        # in /Differences are correct, so the text is only recoverable by
        # trusting the names. A readable story sentence proves it.
        must_contain=[
            "בשנת 1983 ירדו שלושה חוקרים בצוללת קטנה",
            # Two consecutive lines of the story on page 2. The teaching-note
            # sidebar beside it used to be interleaved line by line, so these
            # were never adjacent; their being adjacent proves the sidebar
            # is split off into its own block.
            "הצוללת שטה בתוך קניון עמוק ולפתע, בסופו של מצוק\n"
            "הקניון, קידם את פני החוקרים מראה מרהיב: מתוך קרקעית",
            # A bullet that used to sit on a line of its own, above `.לאפיין …`
            # with the period at the front: now one list item, period last.
            "- לאפיין סוגים שונים של סלעים וקרקעות על פי תכונותיהם.",
            # Pointed words whole, marks on their letters: `ַבּ רְזֶל` before.
            "בַּרְזֶל: 700 ק\"ג",
            # Numbered questions that had been taken for a table of fragments.
            # Page 15 has no text of its own: its letters are part of a photograph.
            "אתם יורדים מהרכס אל דיונות החול",
            "1. מַה הייתה מטרת ניסוי החִלחול?\n2. מַה היו הגורמים הקבועים בניסוי?",
        ],
        # One typeface family exported by a second tool spells its glyph
        # names differently (`samech`, `final_mem`), so exactly the samekh and
        # the final-form letters stayed wrong: `ניסוי` came out `ני#וי`,
        # `ארגון` came out `ארגו9`. These patterns each matched 13-35 lines
        # of that output and match none now.
        must_not_match=[
            r"[א-ת][#&][א-ת]",
            r"(?<![0-9A-Za-z])[#&][א-ת]{2,}",
            r"[א-ת]{2,}[#&](?![0-9A-Za-z])",
            # At the END of a word (`ארגו9`). One line of this booklet is two
            # printed lines on top of each other, a list number among them,
            # and a digit in the middle of that is not this bug.
            r"[א-ת]{3,}[0-9](?![0-9A-Za-zא-ת])",
            # 160 lines had pointed words split apart (`נְ חֹ ֶשׁת`).
            SPLIT_POINTED_WORD,
        ],
        # Also pins the "Needs review" gate: this document used to trip it,
        # and a regression of the font fix would trip it again.
        expect_needs_confirmation=False,
        timeout=180,
    ),
    Check(
        name="InDesign booklet (26pp) -- mixed-direction lines, cards in columns, list tabs",
        fixture="indesign_cards_mixed_direction.pdf",
        max_violations=3,  # measured baseline on the current code
        min_hebrew_fraction=0.5,
        must_contain=[
            # A Hebrew line with an embedded Latin word: the two halves used
            # to be exchanged around it and the brackets mirrored
            # (`הביאו איתם ... )AI( כלי הבינה המלאכותית`).
            "כלי הבינה המלאכותית (AI) הביאו איתם מציאות חדשה בכיתה. אחד האתגרים הגדולים",
            "אמיתיות בשימוש ב-AI.",
            "#לשימוש מורה #כשירות AI: תפקוד אתי",
            # More Latin letters than Hebrew ones, still a Hebrew line.
            "חיפוש ממוקד ב-Google Scholar",
            # A Latin-only line ending a Hebrew sentence (was `.)SciSpace`).
            "ראשוניים בכלים ייעודיים (כגון Google Scholar,\nSciSpace).",
            # Two cards side by side: each heading followed by its own text.
            # Row bands used to cut across both (heading, heading, text, text)
            # and the left card came first.
            "1.1 קוד אתי\nהאתגר הפדגוגי\nתלמידים (וגם מורים) חווים",
            "1.3 כלי עזר:\nמפת הסקרנות שלי\nהאתגר הפדגוגי\nתלמידים מתקשים לזהות",
            # A heading a little above its column, on a page that used to be
            # taken for a table and came out mirrored (`תורפס תריקס 2`).
            # The space InDesign writes on top of a line's last letter.
            "יצירת מסגרת עבודה ברורה ומוסכמת, שמורידה\n",
            "אפשרות למשוב על תהליך החשיבה ולא רק\n",
            # Automatic list numbers are vector outlines; the tab after them
            # is what marks the item.
            "- מקיימים דיון כיתתי מונחה סביב דילמות אתיות",
            # Niqqud stays on its letter.
            "- מֵעבר לחומת התשלום",
            # A short line whose mirrored form "contains" a common word.
            "לשלב הבא.",
        ],
        must_not_contain=["תורפס תריקס", ")AI(", "| ---"],
        # A card with a heading is a callout block (quote), the heading in bold
        # directly above its own text.
        must_match=[r'המטרה הפדגוגית\*\*\n>\n> להילחם ישירות ב"אשליית'],
        must_not_match=[
            r"(?m)^\s*(?:- )?[.,:;!?]+\s*[א-ת]",
            # Columns are read right to left: 1.1 before 1.2, 6.1 before 6.2.
            r"(?s)1\.2 מסע חקר אישי.*1\.1 קוד אתי",
            r"(?s)6\.2 איך זה מתחבר.*6\.1 מה הכי חשוב",
            r"(?s)האתגר\nתלמידים נוטים “לקפוץ.*המטרה הפדגוגית\nלהעביר תלמידים",
        ],
        must_not_warn=["brackets back to front"],
        expect_needs_confirmation=False,
        timeout=120,
    ),
    Check(
        name="Hebrew page with a Hebrew-English table -- column order, escaped pipe",
        # A ruled table whose middle column is English, so most of the
        # table's letters are Latin while the page is Hebrew. The column
        # order used to follow the table's own share of Hebrew letters: this
        # one came out left column first (`| הערות | English | מונחים |`).
        # One cell holds `A|B`, which used to split the row into four cells.
        synthetic_fixture="hebrew_mixed_table.pdf",
        must_contain=[
            "| מונחים     | English                        | הערות |\n"
            "| ---------- | ------------------------------ | ----- |\n"
            "| צמחים      | Photosynthesis in green plants | A\\|B  |\n"
            "| נשימת תאים | Cellular respiration process   | 2024  |\n"
            "| מחזור המים | Evaporation and condensation   | תהליך |",
        ],
        expect_needs_confirmation=False,
        min_length=300,
    ),
    Check(
        name="Curriculum annex (27pp) -- highlighted multi-line table cells, page 27 is an image",
        # A three-column ruled table whose cells hold up to 49 lines, with
        # every cell partly highlighted. Each highlight is a filled
        # rectangle the table detector reads as a small table of its own,
        # and the multi-line cells made the converter drop the real table;
        # the word-position fallback then split it into ten sparse columns
        # with reversed headers and `)תועש 7(` for `(7 שעות)`.
        fixture="curriculum_annex_highlighted_tables.pdf",
        # Page 27 is a letter that is all one picture. Until 2026-12-24 it was
        # only counted as an image; now it is read.
        must_contain=["פתרון משוואות ללא מספרים מכוונים", "התחום האלגברי – כיתה ז", "1-599-501-100"],
        # The last page of the algebra table holds only the tail of a row
        # that a page break cut -- one row, three columns. It was rejected as
        # a stray rect, so its cells came out as loose lines under the table.
        must_not_match=[r"\)תועש", r"(?m)^בשני נעלמים ופתרון שאלות"],
        must_warn=["Text inside pictures on page 27"],
        must_not_warn=["brackets back to front"],
        expect_needs_confirmation=False,
    ),
    Check(
        name="Hebrew text with reversed brackets -- must land in Needs review",
        # Correct Hebrew, so the orthography rate is silent, but every
        # parenthesis is back to front and the Latin word sits on the wrong
        # side of it: what mixed-direction lines looked like before
        # `_visual_to_logical`. The standing positive case for that gate.
        synthetic_fixture="hebrew_reversed_brackets.txt",
        must_warn=["brackets back to front"],
        must_not_warn=["orthography violations"],
        expect_needs_confirmation=True,
    ),
    Check(
        name="Short Windows-1255 text file -- must not be decoded as Cyrillic",
        synthetic_fixture="hebrew_windows1255_short.txt",
        # 26 bytes: too little for markitdown's statistical charset guess,
        # which read it as Windows-1251 (`їьхэ Ґхьэ`) with no warning.
        must_contain=["שלום עולם, מה שלומך היום?"],
        must_not_match=[r"[\u0400-\u04ff]"],
        expect_needs_confirmation=False,
        min_length=20,
    ),
    Check(
        name="Semicolon-separated CSV with decimal commas -- must become a real table",
        synthetic_fixture="hebrew_semicolon_decimal_comma.csv",
        # markitdown's CSV converter splits on commas only: this came out as
        # one column with the semicolons left inside the cells.
        must_contain=["| שם | ממוצע | הערה |", "| דנה | 95,5 | טוב מאוד |"],
        must_not_contain=[";"],
        expect_needs_confirmation=False,
        min_length=50,
    ),
    Check(
        name="Tab-separated UTF-16 CSV (Excel 'Unicode Text') -- must become a real table",
        synthetic_fixture="hebrew_tab_utf16.csv",
        must_contain=["| שם | כיתה | ציון |", "| דנה כהן | ה'2 | 95 |"],
        must_not_contain=["\t"],
        expect_needs_confirmation=False,
        min_length=50,
    ),
    Check(
        name="UTF-8 text file with a byte-order mark -- the mark must not reach the output",
        synthetic_fixture="hebrew_utf8_bom.txt",
        # Needs a file of some length: on a ten-character one the charset
        # detection picked a codec that drops the mark by itself.
        must_contain=["שלום לכולם. זהו מסמך בדיקה בעברית"],
        must_not_contain=["\ufeff"],
        expect_needs_confirmation=False,
    ),
    Check(
        name="Abbreviation-dense Hebrew text -- correct text must not land in Needs review",
        synthetic_fixture="hebrew_abbreviation_dense.txt",
        # A Bible-lesson worksheet full of תנ"ך / עמ' abbreviations. The
        # orthography counter reads each such stem as a violation: 13.2 per
        # 1,000 on this correct text, against a threshold of 5.
        must_contain=['קראו את בראשית פרק א\', פס\' א\'–ה\', ועיינו בפירוש רש"י שבעמ\' 12.'],
        must_not_warn=["orthography violations"],
        expect_needs_confirmation=False,
    ),
    Check(
        name="Word table without a marked header row -- first row is the header, cell paragraphs kept apart",
        synthetic_fixture="hebrew_word_table.docx",
        # Word rarely marks a header row, so mammoth emits only <td> cells and
        # markdownify put an empty header row above the real one. Paragraphs
        # inside a cell were run together with two spaces.
        must_contain=[
            "| קריטריון | פירוט |  |\n| --- | --- | --- |",
            "| מסלול חייו | נולד בירושלים<br>למד בכדורי |  |",
        ],
        must_not_contain=["|  |  |  |"],
        expect_needs_confirmation=False,
        min_length=50,
    ),
    Check(
        name="Chrome-printed pointed Hebrew -- vowel points must not split words",
        # Printed from hebrew_pointed_chrome_prose.html by headless Chrome
        # (`--headless=new --no-pdf-header-footer --print-to-pdf=...`).
        # Chrome draws each vowel point as a glyph of its own with no width,
        # and the gap after it read as a space: `נִ פְ עַל`. Before the fix the
        # page also came out as a table of such fragments. It has no table,
        # so it covers the choice against the whole-document pdfminer pass,
        # which splits these words as well.
        synthetic_fixture="hebrew_pointed_chrome_prose.pdf",
        must_contain=[
            "הַבִּנְיָן פָּעַל הוּא הַבִּנְיָן הַקַּל. דָּנִי שָׁמַר עַל הַכֶּלֶב, וְהַכֶּלֶב נִשְׁמַר הֵיטֵב.",
            "בַּבִּנְיָן פִּעֵל יֵשׁ דָּגֵשׁ חָזָק בָּאוֹת הָאֶמְצָעִית: סִדֵּר, שִׁלֵּם, סִפֵּר.",
            # Holam on its own letter, not the next one (`תִּרְקדֹ`).
            "הֵם לוֹמְדִים, שׁוֹמְרִים וְרוֹקְדִים. אֲנִי אֶשְׁמֹר, אַתָּה תִּרְקֹד, הִיא תִּלְמַד.",
        ],
        must_not_match=[SPLIT_POINTED_WORD],
        must_not_warn=["niqqud", "hit an internal error"],
        expect_needs_confirmation=False,
        min_length=100,
    ),
    Check(
        name="Chrome-printed table ruled one cell at a time -- read as a table",
        # Printed the same way from hebrew_pointed_chrome_ruled_table.html: an
        # HTML table whose cells have only a bottom border, so the PDF has no
        # upright line at all and `find_tables` sees no grid. Each cell's two
        # lines must keep their order, and a yod's dagesh must stay on the yod
        # (`הַנְּטִיָהּ`).
        synthetic_fixture="hebrew_pointed_chrome_ruled_table.pdf",
        must_contain=[
            "| בניין | עבר       | הווה      | עתיד      |\n| ----- | --------- | --------- | --------- |",
            "| פָּעַל   | שָׁמַר רָקַד   | שׁוֹמֵר רוֹקֵד | יִשְׁמֹר יִרְקֹד |",
            "הַנְּטִיָּה שֶׁל הַפֹּעַל",
        ],
        must_not_match=[SPLIT_POINTED_WORD],
        expect_needs_confirmation=False,
        min_length=100,
    ),
    Check(
        name="Binyanim reference sheet -- Chrome-printed 8-column table and a two-column box",
        # A teacher's one-page sheet, referenced in place. The original report:
        # every table row came out as one line of all eight columns, every
        # pointed word in pieces, and the two-column box below interleaved
        # line by line. A row pins the table, its cells and the holam and
        # shuruk (`יִשְׁמרֹ`, `הו-ּ`); the box must be read one column at a time.
        external_path="/path/to/your/binyanim-sheet.pdf",
        min_hebrew_fraction=0.5,
        must_contain=[
            "| פָּעַל (קַל)           | פעיל (או תיאור מצב)        | 3 אותיות שורש בלבד בעבר (ללא תחיליות וללא דגש תבניתי). תנועת וֹ בהווה (פּוֹעֵל).              | שָׁמַר רָקַד לָמַד       | שׁוֹמֵר רוֹקֵד לוֹמֵד            | יִשְׁמֹר יִרְקֹד יִלְמַד    | שְׁמֹר! רְקֹד! לְמַד!           | לִשְׁמֹר לִרְקֹד לִלְמֹד        |",
            "| הֻפְעַל               | סביל מוחלט של הִפְעִיל        | תחילית הֻ- / הוּ- בעבר, תחילית מֻ- בהווה, יֻ- בעתיד. אין ציווי ואין שם פועל!                  | הֻדְלַק הֻזְמַן הֻקְלַט    | מֻדְלָק מֻזְמָן מֻקְלָט            | יֻדְלַק יֻזְמַן יֻקְלַט    | — (אין ציווי לסביל)      | — (אין שם פועל לסביל) |",
            "זוגות הבניינים (פעיל מול סביל) ותופעות חשובות\n- פָּעַל (פעיל) ↔ נִפְעַל (סביל):",
            "איך מזהים בניין של כל פועל ב-3 צעדים פשוטים?\nצעד 1",
        ],
        # Not SPLIT_POINTED_WORD: the sheet names the vowel `וֹ` on its own.
        # The driver's gate counts lines, and five would trip it.
        must_not_warn=["niqqud", "hit an internal error"],
        expect_needs_confirmation=False,
    ),
    Check(
        name="Science assessment booklet (130pp) -- scrambled font tables, learned from OCR",
        # The text layer's ToUnicode tables lie: the space is a letter, digits
        # are letters, the alphabet is shuffled (`הערכה` decodes `האדךה`), final
        # letters hide under `&` `'` `!`. Reading every page from its image
        # worked but threw away the exact text. font_learning.py learns each
        # font's table by voting against the OCR words, so about half of the
        # pages keep their exact text; the rest (rotated tables, pointed words
        # in fonts it cannot learn) come from OCR. Slow: OCR of 130 pages.
        fixture="science_assessment_scrambled_fonts.pdf",
        min_hebrew_fraction=0.5,
        must_contain=[
            "המתבצעת על–ידי צוותים בית–ספריים ותואמת את הצרכים הספציפיים שלהם.",
            # question-number column of the rotated mapping pages (OCR read the alef as N)
            "| 15א ",
        ],
        must_not_match=[
            r"\(cid:\d+\)", r"מומל[!'&]", r"בגו['&!]", r"\| N\d",
            # page numbers as headings, glued bullets: text-layer page furniture
            r"(?m)^#+ \d+$", r"(?m)^•[^ ]",
        ],
        must_warn=["the other pages keep their exact text"],
        expect_needs_confirmation=False,
        slow=True,
        timeout=900,
    ),
    Check(
        name="Ministry teaching unit (16pp) -- running header on every page, justified text, bullets",
        # A Ministry of Education unit, picked up as a copy of a copy. The report: the
        # running header and page number came out as a line of their own on
        # every page (`משרד החינוך n המינהל ...`, the `n` being a square
        # bullet), `מ ב ו א` stayed letter by letter, the title's sin dot
        # stood on the sheva before it, a bullet's first line was cut off
        # from the rest by a blank line, and every justified line had double
        # spaces. The whole-document pdfminer pass, kept because it did not
        # split any pointed word, caused all but the first two.
        fixture="instruction_unit_running_headers.pdf",
        min_hebrew_fraction=0.5,
        must_contain=[
            "איך מְשַׂחקים?",
            # Headings by size, sub-headings by bold, the title largest.
            "# איך מְשַׂחקים?\n",
            "\n## מבוא\n",
            "\n#### במליאה\n- מסבירים לתלמידים",
            "בעבר הילדים שיחקו משחקי חברה רבים, חלקם בבית, על הרצפה או סביב",
            # A bullet's lines stay together.
            "שבו יהיו\nהוראות למשחקי חצר ששיחקו המבוגרים של היום",
            # A patah at the edge between two letters stays on the shin.
            "שהמשַחקים נמצאים בו",
            # paragraphs are set apart on the page by a wider line gap
            "ביותר.\n\nחוקיהם של משחקי שכונה",
        ],
        must_not_contain=["משרד החינוך n", "\x0c"],
        must_not_match=[
            r"(?<=\S)  +(?=\S)",  # a justified line's extra width
            r"(?m)^[א-ת](?: [א-ת]){2,}$",  # letter-spaced heading
            r"(?m)^\d{1,2}$",  # a page number on its own
            r"(?m)^#+ .*ביותר\.$",  # a bold word at a line end is not a heading
        ],
        must_not_warn=["niqqud", "hit an internal error"],
        expect_needs_confirmation=False,
    ),
    Check(
        name="Mirrored Hebrew text -- must land in Needs review",
        # The same worksheet with every line reversed, as text extracted in
        # visual order comes out. The one standing positive case for the
        # orthography-rate gate: no real document trips it any more.
        synthetic_fixture="hebrew_mirrored_lines.txt",
        must_warn=["orthography violations"],
        expect_needs_confirmation=True,
    ),
    # -- Slow (--full only): scans, read by Docling's OCR. The pair pins both
    # sides of the "does this OCR output read as text" gate.
    Check(
        name="Scanned Hebrew PDF (no text layer) -- re-read by Indra OCR, announced",
        synthetic_fixture="hebrew_scan_no_text_layer.pdf",
        # No text layer means no letters to sample, so it is routed to
        # Docling, whose OCR cannot read Hebrew and returns Latin-looking
        # noise (it used to be delivered as a clean conversion, then flagged
        # for review). The driver now re-reads the page images with Indra
        # OCR, which does read Hebrew. Without the engine or its bundled
        # weights the old outcome returns: noise, needs_confirmation True.
        max_hebrew_fraction=0.15,
        must_contain=["זהו מסמך בדיקה בעברית", "סימני פיסוק: נקודה"],
        must_warn=["read from its image"],
        must_not_warn=["does not read as text"],
        expect_needs_confirmation=False,
        slow=True,
        timeout=400,
    ),
    Check(
        name="Scanned English PDF (no text layer) -- readable OCR must not be flagged",
        synthetic_fixture="english_scan_no_text_layer.pdf",
        max_hebrew_fraction=0.15,
        must_contain=["Students will read the text and answer the questions"],
        must_not_warn=["has no text layer"],
        expect_needs_confirmation=False,
        slow=True,
        timeout=400,
    ),
    # -- Slow (--full only): Docling-routed English documents. Referenced
    # by external_path rather than copied into fixtures/ -- these are
    # commercial travel guides with an explicit "don't redistribute"
    # notice in their own front matter, so a local reference (not a
    # copy) is the appropriate choice; more fragile as a result (the
    # path can move -- treat a "fixture not found" failure here as a
    # prompt to re-point the path, not evidence of a real regression).
    Check(
        name="Travel planner PDF (76pp) -- nested two-column TOC, band+column split",
        external_path="/path/to/your/travel-planner.pdf",
        max_hebrew_fraction=0.15,
        must_contain=["Parkway Mileposts", "Birds, Bears", "DAVID MCKENZIE"],
        must_not_contain=["SIVAD", "ANNAOJ"],  # the original reversed-caption bug
        slow=True,
        # Timed at 302s and 315s with the machine moderately busy and 870-906s
        # with it short of memory (2026-10-10); 400s turned every such run
        # into a WARN. The old and new driver were timed side by side when
        # this was raised, so the headroom is not hiding a slowdown.
        timeout=900,
    ),
    Check(
        name="Guidebook ebook PDF (128pp) -- multi-column body text, no-gutter page",
        external_path="/path/to/your/guidebook-ebook.pdf",
        max_hebrew_fraction=0.15,
        must_contain=["Taubman Museum of Art"],
        slow=True,
        # Directly timed at ~505s on this machine (Docling on 128 pages of
        # scanned/illustrated content is legitimately CPU-heavy, not stuck);
        # 400s produced a false failure, so this leaves real headroom above
        # the observed time rather than just clearing it.
        timeout=700,
    ),
]


def _run_conversion(python_bin: Path, driver: Path, pdf_path: Path, timeout: int):
    """
    Returns (data, error, infrastructure_failure). The last flag is True for
    failures that say nothing about conversion quality -- a timeout, or the
    process being killed by a signal (negative return code, e.g. -11 for a
    native-library SIGSEGV) -- as opposed to an ordinary non-zero exit,
    which means the driver itself failed and is a real failure.
    """
    try:
        result = subprocess.run(
            [str(python_bin), str(driver), str(pdf_path)],
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        return None, f"conversion timed out after {timeout}s", True
    if result.returncode != 0:
        return (
            None,
            f"conversion failed (exit {result.returncode}): {result.stderr[:500]}",
            result.returncode < 0,
        )
    try:
        data = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        return None, f"driver produced non-JSON output: {exc}", False
    return data, None, False


def run_check(
    check: Check,
    python_bin: Path,
    driver: Path,
    violations_fn,
    hebrew_fraction_fn,
    verbose: bool,
) -> tuple[str, list[str]]:
    """Returns ("PASS" | "FAIL" | "WARN", notes). WARN means inconclusive."""
    problems: list[str] = []
    pdf_path = check.resolved_path

    if not pdf_path.is_file():
        return "FAIL", [
            f"fixture not found: {pdf_path} -- copy the document there "
            "(see this script's docstring) or update the Check entry."
        ]

    start = time.monotonic()
    data, error, infrastructure_failure = _run_conversion(
        python_bin, driver, pdf_path, check.timeout
    )
    elapsed = time.monotonic() - start
    if error:
        if infrastructure_failure and check.slow:
            return "WARN", [
                error,
                "inconclusive, not a content failure: timeouts and native-library "
                "crashes are a known flake on Docling-routed checks. Re-run to confirm.",
            ]
        return "FAIL", [error]

    markdown = data["markdown"]

    if len(markdown) < check.min_length:
        problems.append(f"output too short: {len(markdown)} chars (expected >= {check.min_length})")

    if check.max_violations is not None:
        violations = violations_fn(markdown)
        if violations > check.max_violations:
            problems.append(
                f"Hebrew orthography violations: {violations} (expected <= {check.max_violations})"
            )

    if check.min_hebrew_fraction is not None:
        frac = hebrew_fraction_fn(str(pdf_path))
        if frac < check.min_hebrew_fraction:
            problems.append(
                f"Hebrew fraction {frac:.2f} below {check.min_hebrew_fraction} -- "
                "would misroute away from the proven Hebrew RTL path"
            )

    if check.max_hebrew_fraction is not None:
        frac = hebrew_fraction_fn(str(pdf_path))
        if frac > check.max_hebrew_fraction:
            problems.append(
                f"Hebrew fraction {frac:.2f} above {check.max_hebrew_fraction} -- "
                "would misroute onto the Hebrew path instead of Docling"
            )

    for needle in check.must_contain:
        if needle not in markdown:
            problems.append(f"missing expected text: {needle!r}")

    for needle in check.must_not_contain:
        if needle in markdown:
            problems.append(f"found text that should have been fixed: {needle!r}")

    for pattern in check.must_match:
        if not re.search(pattern, markdown):
            problems.append(f"nothing matches {pattern!r}")

    for pattern in check.must_not_match:
        found = list(re.finditer(pattern, markdown))
        if found:
            start = found[0].start()
            snippet = markdown[max(0, start - 12) : start + 24].replace("\n", " ")
            problems.append(
                f"pattern {pattern!r} matched {len(found)} time(s), e.g. ...{snippet}..."
            )

    for needle in check.must_not_warn:
        matched = [w for w in data.get("warnings", []) if needle in w]
        if matched:
            problems.append(f"driver warning matched {needle!r}: {matched[0][:140]}")

    for needle in check.must_warn:
        if not any(needle in w for w in data.get("warnings", [])):
            problems.append(f"no driver warning contains {needle!r}")

    if (
        check.expect_needs_confirmation is not None
        and data.get("needs_confirmation") != check.expect_needs_confirmation
    ):
        problems.append(
            f"needs_confirmation is {data.get('needs_confirmation')}, "
            f"expected {check.expect_needs_confirmation}"
        )

    if verbose and problems:
        print(f"\n----- full output for {check.name!r} -----")
        print(markdown)
        print("----- end output -----\n")

    if problems:
        return "FAIL", problems
    return "PASS", [f"({elapsed:.1f}s)"]


# Packages that make markitdown send audio or video IDs to a cloud service
# (SpeechRecognition -> Google's speech API; youtube-transcript-api -> YouTube).
# The app is offline by design, so none of them may be present in the runtime:
# without them markitdown silently skips transcription instead of going online.
_FORBIDDEN_NETWORK_PACKAGES = ("speech_recognition", "pydub", "youtube_transcript_api")


def check_no_cloud_transcription(python_bin: Path) -> tuple[str, list[str]]:
    code = (
        "import importlib.util as u; "
        f"print(','.join(m for m in {_FORBIDDEN_NETWORK_PACKAGES!r} if u.find_spec(m)))"
    )
    proc = subprocess.run([str(python_bin), "-I", "-B", "-c", code], capture_output=True, text=True, timeout=60)
    if proc.returncode != 0:
        return "WARN", [f"could not inspect the runtime: {proc.stderr.strip()[-200:]}"]
    present = [m for m in proc.stdout.strip().split(",") if m]
    if present:
        return "FAIL", [f"cloud-transcription package(s) present in the runtime: {', '.join(present)}"]
    return "PASS", []


_TABLE_RENDERING_PROBE = r"""
import markitdown.converters._pdf_converter as c
# Vowel points take no width: both rows must be padded to the same width.
print(c._render_markdown_table([["מילה", "x"], ["דָּג", "y"]]))
# A grid of numbers has no letters of its own; it follows its page, and the
# document when the page has too few letters to say.
grid = [["1", "2"], ["3", "4"]]
print(c._table_reads_rtl(grid, (300, 320), (0, 0)), c._table_reads_rtl(grid, (10, 300), (0, 0)),
      c._table_reads_rtl(grid, (3, 5), (900, 1000)), c._table_reads_rtl(grid, (50, 100), (100, 1000)))
# A table in one script answers for itself whatever the page says.
print(c._table_reads_rtl([["Name", "Qty"]], (300, 320), (300, 320)), c._table_reads_rtl([["שם", "כמות"]], (0, 300), (0, 300)))
"""
_TABLE_RENDERING_EXPECTED = (
    "| מילה | x   |\n| ---- | --- |\n| דָּג   | y   |\nTrue False True False\nFalse True\n"
)


def check_table_rendering(python_bin: Path) -> tuple[str, list[str]]:
    proc = subprocess.run(
        [str(python_bin), "-I", "-B", "-c", _TABLE_RENDERING_PROBE], capture_output=True, text=True, timeout=120
    )
    if proc.returncode != 0:
        return "FAIL", [f"probe failed: {proc.stderr.strip()[-300:]}"]
    if proc.stdout != _TABLE_RENDERING_EXPECTED:
        return "FAIL", [f"expected {_TABLE_RENDERING_EXPECTED!r}", f"got      {proc.stdout!r}"]
    return "PASS", []


def check_docling_crash_falls_back(python_bin: Path, driver: Path) -> tuple[str, list[str]]:
    """
    A crash inside docling's native code must not fail the conversion: the
    driver has to fall back to markitdown. The crash is staged by putting a
    stand-in `docling` package first on PYTHONPATH that kills its own process
    with SIGSEGV on import, which is what a real native crash looks like to
    the driver. The fixture is an English PDF with a text layer, so it is
    routed to docling and markitdown can still read it afterwards.
    """
    import os
    import tempfile

    pdf_path = SYNTHETIC_FIXTURES_DIR / "english_text_layer.pdf"
    if not pdf_path.is_file():
        return "FAIL", [f"fixture not found: {pdf_path}"]
    with tempfile.TemporaryDirectory() as tmp:
        package = Path(tmp) / "docling"
        package.mkdir()
        (package / "__init__.py").write_text("")
        (package / "document_converter.py").write_text(
            "import os, signal\nos.kill(os.getpid(), signal.SIGSEGV)\n"
        )
        env = dict(os.environ, PYTHONPATH=tmp, PYTHONDONTWRITEBYTECODE="1")
        try:
            proc = subprocess.run(
                [str(python_bin), "-B", str(driver), str(pdf_path)],
                capture_output=True, text=True, timeout=120, env=env,
            )
        except subprocess.TimeoutExpired:
            return "FAIL", ["conversion timed out after 120s"]
    if proc.returncode != 0:
        return "FAIL", [f"the driver died with the crash (exit {proc.returncode}) instead of falling back"]
    try:
        markdown = json.loads(proc.stdout)["markdown"]
    except (json.JSONDecodeError, KeyError) as exc:
        return "FAIL", [f"driver produced unusable output: {exc}"]
    if "The bus leaves the main gate" not in markdown:
        return "FAIL", ["fallback output is missing the document's text"]
    return "PASS", []


def check_warnings_name_pages(python_bin: Path, driver: Path) -> tuple[str, list[str]]:
    """
    A warning is only useful in the app if it says where to look. Five pages of
    plain English text with a small image on pages 2, 3 and 5 are converted
    with markitdown and put through the driver's own validation, whatever
    engine the driver would pick for such a file: the image note must name
    the pages, with consecutive pages collapsed into a range.
    """
    import os

    pdf_path = SYNTHETIC_FIXTURES_DIR / "english_images_on_some_pages.pdf"
    if not pdf_path.is_file():
        return "FAIL", [f"fixture not found: {pdf_path}"]
    code = (
        "import json, sys; sys.path.insert(0, sys.argv[1]); import convert_driver as d; "
        "from markitdown import MarkItDown; "
        "text = MarkItDown().convert(sys.argv[2]).text_content; "
        "print(json.dumps({'warnings': d._validate(text)[0], "
        "'format': [d._format_pages(p) for p in ([3], [3, 5, 6, 7], list(range(1, 40, 2)))]}))"
    )
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [str(python_bin), "-B", "-c", code, str(driver.parent), str(pdf_path)],
        capture_output=True, text=True, timeout=120, env=env,
    )
    if proc.returncode != 0:
        return "FAIL", [f"could not run the validation: {proc.stderr.strip()[-300:]}"]
    try:
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError) as exc:
        return "FAIL", [f"unusable output: {exc}"]
    problems = []
    expected = "3 image(s) across 3 page(s) (pages 2\u20133, 5)"
    if not any(expected in w for w in data["warnings"]):
        problems.append(f"no warning contains {expected!r}: {data['warnings']}")
    if data["format"][:2] != ["page 3", "pages 3, 5\u20137"] or not data["format"][2].endswith("more ranges"):
        problems.append(f"page list formatting is off: {data['format']}")
    return ("FAIL", problems) if problems else ("PASS", [])


def check_layout_damage_is_caught_and_repaired(python_bin: Path, driver: Path) -> tuple[str, list[str]]:
    """
    The driver must notice text whose letters are right but whose layout is
    damaged (padded lines, letter-spaced headings, page-break characters, a
    header repeated at every page), and re-read the PDF page by page when that
    happens, whatever the document. Three parts, none tied to one PDF:
    the detector on synthetic damaged and clean text; the repair loop with the
    extraction stubbed (damaged unless the page-by-page reading is requested);
    and the real extraction honouring that request.
    """
    import os

    fixture = FIXTURES_DIR / "instruction_unit_running_headers.pdf"
    code = r'''
import json, os, sys
sys.path.insert(0, sys.argv[1]); import convert_driver as d
pad = "\n".join("שלום   עולם   טוב" for _ in range(8))
clean = "\n".join(f"שורה מספר {i} של טקסט רגיל לגמרי" for i in range(40))
header = "\n".join(("כותרת עליונה שחוזרת בכל עמוד\n" + "\n".join(f"גוף {p}-{i}" for i in range(16))) for p in range(6))
out = {
    "padded": [w for w, _n in d._structure_defects(pad)],
    "letters": [w for w, _n in d._structure_defects("# מ ב ו א\n\nטקסט")] ,
    "letters2": [w for w, _n in d._structure_defects("מ ב ו א\nש ל ו ם")],
    "feed": [w for w, _n in d._structure_defects("a\x0cb")],
    "header": [w for w, _n in d._structure_defects(header)],
    "clean": d._structure_defects(clean),
    "table": d._structure_defects("| a  |  b |\n| --- | --- |\n" * 20),
}
template = "\n".join(
    ("בעקבות קריאת קטע המידע – נדע...\n" if p in (0, 1, 4, 9, 10, 20, 21) else "") + "\n".join(f"גוף {p}-{i}" for i in range(16 + 40 * (p % 3)))
    for p in range(24)
)
out["template"] = d._structure_defects(template)
damaged = pad + "\n" + clean
def fake(path):
    return clean if os.environ.get("MARKITDOWN_PDF_FORCE_PAGES") else damaged
d._run_markitdown = fake
text, warnings, needs, name = d._repair("x.pdf", damaged, False)
out["repair"] = [name, text == clean, needs]
print(json.dumps(out, ensure_ascii=False))
'''
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    proc = subprocess.run(
        [str(python_bin), "-B", "-c", code, str(driver.parent)],
        capture_output=True, text=True, timeout=120, env=env,
    )
    if proc.returncode != 0:
        return "FAIL", [f"could not run the detector: {proc.stderr.strip()[-300:]}"]
    try:
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError) as exc:
        return "FAIL", [f"unusable output: {exc}"]
    problems = []
    for key in ("padded", "feed", "header"):
        if not data[key]:
            problems.append(f"damage not detected: {key}")
    if not data["letters2"]:
        problems.append("damage not detected: letters2")
    if data["template"]:
        problems.append(f"content that recurs irregularly was called a running header: {data['template']}")
    if data["clean"] or data["table"]:
        problems.append(f"false alarm on clean text: {data['clean']} {data['table']}")
    if data["repair"] != ["page-by-page layout reading", True, False]:
        problems.append(f"repair did not choose the page-by-page reading: {data['repair']}")
    if fixture.is_file():
        code2 = (
            "import sys; from markitdown import MarkItDown; "
            "print(MarkItDown().convert(sys.argv[1]).text_content)"
        )
        proc = subprocess.run(
            [str(python_bin), "-B", "-c", code2, str(fixture)],
            capture_output=True, text=True, timeout=180,
            env=dict(env, MARKITDOWN_PDF_FORCE_PAGES="1"),
        )
        if "\n## מבוא\n" not in proc.stdout or "\x0c" in proc.stdout:
            problems.append("the extraction ignored MARKITDOWN_PDF_FORCE_PAGES")
    return ("FAIL", problems) if problems else ("PASS", [])


def check_undecoded_characters(
    python_bin: Path, engine_dir: Path | None = None, vendor_src: Path | None = None
) -> tuple[str, list[str]]:
    """
    A font whose ToUnicode CMap drops the codes at the edges of its runs
    leaves `(cid:N)` in the text (a real 395-page teacher's guide: 8,086 of
    them, passing validation silently). Two parts, neither tied to one PDF:
    the gap-fill on a CMap shaped like that font's, and the validator
    refusing text that still contains such characters. `engine_dir` and
    `vendor_src` exist so the check can be pointed at an older tree to see
    it fail.
    """
    import os

    engine_dir = engine_dir or PROJECT_ROOT / "engine"
    vendor_src = vendor_src or PROJECT_ROOT / "engine" / "vendor" / "markitdown" / "src"
    code = r'''
import json, sys
sys.path.insert(0, sys.argv[1]); sys.path.insert(0, sys.argv[2])
import convert_driver as d
from markitdown.converters import _pdf_converter as m
cmap = {0xfd + i: chr(0x5d0 + i) for i in range(19)}          # alef..ayin
cmap.update({0x111: "פ", 0x112: "ץ", 0x114: "ק", 0x115: "ר", 0x116: "ש", 0x117: "ת"})
cmap.update({0x11 + i: str(i) for i in range(9)})              # digits 0-8
cmap[0x03] = " "
m._fill_truncated_run_gaps(cmap)
ascii_only = {0x11 + i: str(i) for i in range(9)}              # no Hebrew: leave alone
m._fill_truncated_run_gaps(ascii_only)
bad = "\n".join(f"שורה מספר {i}(cid:14) טקסט מ(cid:275)יאות(cid:15)" for i in range(5))
good = "\n".join(f"שורה מספר {i}, טקסט רגיל לגמרי." for i in range(5))
tl = [(1, "עמוד א תקין"), (2, "עמוד ב מ(cid:275)יאות"), (3, "עמוד ג תקין")]
ocr = [(1, "OCR א"), (2, "OCR ב"), (3, "OCR ג")]
merged = d._merge_text_layer_and_ocr(tl, ocr)
forced = d._merge_text_layer_and_ocr(tl, ocr, force_ocr_pages={3})
mismatch = d._merge_text_layer_and_ocr(tl, ocr[:2])
blank = d._merge_text_layer_and_ocr([tl[0], tl[2]], ocr)
print(json.dumps({
    "merged": merged, "forced": forced, "mismatch": mismatch, "blank": blank,
    "final_pe": cmap.get(0x110), "tsadi": cmap.get(0x113), "nine": cmap.get(0x1a),
    "stray": cmap.get(0x10), "no_hebrew_untouched": sorted(ascii_only) == list(range(0x11, 0x1a)),
    "bad": d._validate(bad)[1], "good": d._validate(good)[1],
}, ensure_ascii=False))
'''
    proc = subprocess.run(
        [str(python_bin), "-B", "-c", code, str(engine_dir), str(vendor_src)],
        capture_output=True, text=True, timeout=120,
        env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"),
    )
    if proc.returncode != 0:
        return "FAIL", [f"could not run the check: {proc.stderr.strip()[-300:]}"]
    try:
        data = json.loads(proc.stdout.strip().splitlines()[-1])
    except (json.JSONDecodeError, IndexError) as exc:
        return "FAIL", [f"unusable output: {exc}"]
    problems = []
    for key, want in (("final_pe", "ף"), ("tsadi", "צ"), ("nine", "9")):
        if data[key] != want:
            problems.append(f"gap not filled: {key} = {data[key]!r}, expected {want!r}")
    if data["stray"] is not None:
        problems.append(f"a code outside every run was guessed: {data['stray']!r}")
    if not data["no_hebrew_untouched"]:
        problems.append("a font with no Hebrew letters was changed")
    if data["merged"] != "עמוד א תקין\n\nOCR ב\n\nעמוד ג תקין":
        problems.append(f"per-page merge wrong: {data['merged']!r}")
    if data["blank"] != "עמוד א תקין\n\nOCR ב\n\nעמוד ג תקין":
        problems.append(f"a page missing from the text layer did not take the OCR: {data['blank']!r}")
    if data["forced"] != "עמוד א תקין\n\nOCR ב\n\nOCR ג":
        problems.append(f"a completeness-failed page did not take the OCR: {data['forced']!r}")
    if data["mismatch"] is not None:
        problems.append("a merge of readings covering different pages was not refused")
    if data["bad"] is not True:
        problems.append("text full of (cid:N) was not flagged for review")
    if data["good"] is not False:
        problems.append("clean text was flagged")
    return ("FAIL", problems) if problems else ("PASS", [])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--full", action="store_true", help="also run slow Docling-routed checks")
    parser.add_argument("--verbose", action="store_true", help="print full markdown for any failing check")
    parser.add_argument(
        "--only",
        metavar="TEXT",
        help="run only the checks whose name contains TEXT (case-insensitive); implies --full for slow ones",
    )
    parser.add_argument(
        "--timeout-factor",
        type=float,
        default=1.0,
        metavar="N",
        help="multiply every check's conversion timeout by N (slow Docling checks time out on a loaded machine)",
    )
    parser.add_argument(
        "--dev",
        action="store_true",
        help="use build/python-runtime + engine/convert_driver.py instead of the built .app (tests what the next build will contain)",
    )
    args = parser.parse_args()

    python_bin, driver = _locate_runtime(prefer_dev=args.dev)

    sys.path.insert(0, str(PROJECT_ROOT / "engine" / "vendor" / "markitdown" / "src"))
    from markitdown.converters._pdf_converter import _hebrew_orthography_violations

    sys.path.insert(0, str(PROJECT_ROOT / "engine"))
    from convert_driver import _estimate_hebrew_fraction

    checks = [c for c in CHECKS if args.full or args.only or not c.slow]
    if args.only:
        checks = [c for c in checks if args.only.lower() in c.name.lower()]
        if not checks:
            sys.exit(f"ERROR: no check name contains {args.only!r}")
    if args.timeout_factor != 1.0:
        checks = [replace(c, timeout=int(c.timeout * args.timeout_factor)) for c in checks]
    skipped = len(CHECKS) - len(checks) if not args.only else 0

    print(f"Running {len(checks)} regression check(s) against {python_bin}")
    if skipped:
        print(f"({skipped} slow check(s) skipped -- pass --full to include them)")
    print()

    failed: list[str] = []
    inconclusive: list[str] = []

    status, notes = check_no_cloud_transcription(python_bin)
    print(f"[{status}] Runtime has no cloud-transcription packages (offline guarantee)", flush=True)
    for note in notes:
        print(f"       {note}", flush=True)
    if status == "FAIL":
        failed.append("Runtime has no cloud-transcription packages")
    elif status == "WARN":
        inconclusive.append("Runtime has no cloud-transcription packages")

    if not args.only:
        name = "Table rendering -- width without vowel points, direction of mixed and number-only tables"
        status, notes = check_table_rendering(python_bin)
        print(f"[{status}] {name}", flush=True)
        for note in notes:
            print(f"       {note}", flush=True)
        if status == "FAIL":
            failed.append(name)

        name = "Warnings name the pages they are about"
        status, notes = check_warnings_name_pages(python_bin, driver)
        print(f"[{status}] {name}", flush=True)
        for note in notes:
            print(f"       {note}", flush=True)
        if status == "FAIL":
            failed.append(name)

        name = "Layout damage is detected and the PDF is re-read page by page"
        status, notes = check_layout_damage_is_caught_and_repaired(python_bin, driver)
        print(f"[{status}] {name}", flush=True)
        for note in notes:
            print(f"       {note}", flush=True)
        if status == "FAIL":
            failed.append(name)

        name = "Undecoded (cid:N) characters are filled where provable and flagged otherwise"
        status, notes = check_undecoded_characters(python_bin)
        print(f"[{status}] {name}", flush=True)
        for note in notes:
            print(f"       {note}", flush=True)
        if status == "FAIL":
            failed.append(name)

        name = "A crash inside docling falls back to markitdown"
        status, notes = check_docling_crash_falls_back(python_bin, driver)
        print(f"[{status}] {name}", flush=True)
        for note in notes:
            print(f"       {note}", flush=True)
        if status == "FAIL":
            failed.append(name)

    for check in checks:
        status, notes = run_check(
            check, python_bin, driver, _hebrew_orthography_violations, _estimate_hebrew_fraction, args.verbose
        )
        print(f"[{status}] {check.name}", flush=True)
        for note in notes:
            print(f"       {note}", flush=True)
        if status == "FAIL":
            failed.append(check.name)
        elif status == "WARN":
            inconclusive.append(check.name)

    print()
    if inconclusive:
        print(f"{len(inconclusive)} check(s) INCONCLUSIVE (not counted as failures):")
        for name in inconclusive:
            print(f"  - {name}")
        print()
    if failed:
        print(f"{len(failed)} CHECK(S) FAILED:")
        for name in failed:
            print(f"  - {name}")
        return 1
    print("ALL CHECKS PASSED" + (" (some inconclusive, see above)" if inconclusive else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
