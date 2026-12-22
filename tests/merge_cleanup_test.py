#!/usr/bin/env python3
"""Tests for the page-level clean-up used when the text layer and OCR are merged
(engine/convert_driver.py). Usage: build/python-runtime/bin/python3 tests/merge_cleanup_test.py"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
sys.path.insert(0, str(ROOT / "engine" / "vendor" / "markitdown" / "src"))
import convert_driver as cd  # noqa: E402
from markitdown.converters import _pdf_converter as pdf  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


FOOTER = "חוברת הנחיות 1045 — מיצ\"ב פנימי במדע וטכנולוגיה לכיתה ה', התשע\"א"
WORDS = ["אלף", "בית", "גימל", "דלת", "היי", "ויו"]
pages = {
    n: f"פסקה ראשונה על {w} בחוברת.\n\nפסקה שנייה עם טקסט שונה לגמרי על {w}{w}.\n\n{n}\n{FOOTER}"
    for n, w in zip(range(10, 16), WORDS)
}
pages[16] = f"### 16\n{FOOTER}\n\n# פרק ב': הנחיות להעברת המבחן\n\nגוף הפרק."
cleaned = cd._strip_page_furniture(pages)
check("running footer removed from every page", all("חוברת הנחיות 1045" not in c for c in cleaned.values()))
check("bare page numbers next to the footer removed", all(not any(l.strip() in {str(n), f"### {n}"} for l in cleaned[n].splitlines()) for n in cleaned))
check("body text kept", "פסקה שנייה עם טקסט שונה לגמרי על גימלגימל." in cleaned[12] and "גוף הפרק." in cleaned[16] and "# פרק ב'" in cleaned[16])

# Page numbers whose running footer is already gone, and a number that is not one.
lone = {n: f"פסקה על {w} בלבד.\n\n### {n + 2}" for n, w in zip(range(10, 16), WORDS)}
lone[16] = "התשובה היא\n\n100"
cleaned = cd._strip_page_furniture(lone)
check("lone page numbers removed", all("#" not in cleaned[n] for n in range(10, 16)), cleaned)
check("another number at a page's end is kept", cleaned[16].endswith("100"), cleaned[16])

# A line that appears on only a couple of pages is content, not furniture.
few = {1: "ראשון\n\nשורה חוזרת בשתי עמודים בלבד", 2: "שורה חוזרת בשתי עמודים בלבד\n\nשני", 3: "שלישי", 4: "רביעי", 5: "חמישי"}
check("a line on two pages is kept", cd._strip_page_furniture(few) == few, cd._strip_page_furniture(few))

check("glued bullet becomes a list item", cd._tidy_text_layer_bullets("•הודעה לתלמידים: מומלץ") == "- הודעה לתלמידים: מומלץ")
check("bullet in a heading is dropped", cd._tidy_text_layer_bullets("### •עבודה נעימה!") == "### עבודה נעימה!")
check("empty bullet lines vanish", cd._tidy_text_layer_bullets("א\n• •\nב") == "א\nב", cd._tidy_text_layer_bullets("א\n• •\nב"))
check("bullets in table cells untouched", cd._tidy_text_layer_bullets("| •נושא | ב |") == "| •נושא | ב |")

mirrored_table = """| הביבסל המאתה | סביבת חיים |
| --- | --- |
| התאמה לסביבה | ים |
| התאמה לסביבה | יבשה |"""
mirrored_fixed, mirrored_count = cd._repair_reversed_table_cells(mirrored_table)
check("a mirrored table cell is repaired only from repeated document words",
      "| התאמה לסביבה | סביבת חיים |" in mirrored_fixed and mirrored_count == 1,
      (mirrored_fixed, mirrored_count))
bracket_fixed, bracket_count = cd._repair_reversed_table_cells(
    "| עופות ) ___ - ___ ( | אוויר |"
)
check("only reversed brackets around a blank table range are mirrored",
      "עופות ( ___ - ___ )" in bracket_fixed and bracket_count == 1,
      (bracket_fixed, bracket_count))
standalone_rows = "\n\n".join(
    [f"תוכן {word}\n\n| לומדים להצליח |\n\nסיום {word}" for word in WORDS[:4]]
)
standalone_fixed, standalone_keys = cd._drop_repeated_standalone_cell_rows(standalone_rows)
check("a repeated standalone one-cell row is removed after OCR merge",
      "| לומדים להצליח |" not in standalone_fixed and standalone_keys,
      (standalone_fixed, standalone_keys))

table = lambda n: "\n".join(["| a | b |", "| --- | --- |"] + [f"| {i} | x |" for i in range(n)])
check("table collapsed to far fewer rows than OCR reads is not trusted", cd._table_collapsed(table(3), table(30)))
check("a text-layer table with as many rows is trusted", not cd._table_collapsed(table(30), table(20)))
check("no table in OCR means nothing collapsed", not cd._table_collapsed(table(3), "טקסט"))

# A completeness failure is page-specific. When it starts OCR, the pages it
# named must actually take the OCR reading; otherwise the merge simply returns
# the same incomplete text that triggered recovery.
text_pages = [(1, "text one"), (2, "text two"), (3, "text three")]
ocr_pages = [(1, "ocr one"), (2, "ocr two"), (3, "ocr three")]
forced = cd._merge_text_layer_and_ocr(text_pages, ocr_pages, force_ocr_pages={2})
check("a page with independently detected missing text takes OCR",
      forced == "text one\n\nocr two\n\ntext three", forced)
quality_blocked = cd._merge_text_layer_and_ocr(
    [(1, "טכסס " * 80)],
    [(1, "טקסט " * 80)],
    quality_model=cd._hebrew_language_model([(1, "טקסט " * 80)]),
    allow_quality_replacement=False,
)
check("quality-only OCR replacement needs document-level evidence",
      quality_blocked == ("טכסס " * 80).strip(), quality_blocked)

check("justification gaps collapse outside tables and code",
      cd._normalize_stretched_spaces("עבר  היו\n| א  ב |\n    x  y") ==
      "עבר היו\n| א  ב |\n    x  y")
numbered = cd._normalize_rtl_numbering(
    ".1 תשובה פתוחה\nאפשרות א\n1\nאפשרות ב\n2\nאפשרות ג\n3\nאפשרות ד\n4"
)
check("reversed RTL markers and trailing choice numbers become Markdown lists",
      numbered.startswith("1. תשובה פתוחה")
      and all(f"{n}. אפשרות" in numbered for n in range(1, 5)), numbered)
block_numbered = cd._normalize_rtl_numbering(
    "1\n2\n3\n4\n\nנדיבות\nתקווה\nהצלחה\nעושר"
)
check("a block of RTL choice numbers pairs with following choices",
      all(f"{n}. " in block_numbered for n in range(1, 5))
      and not any(line in {"1", "2", "3", "4"} for line in block_numbered.splitlines()),
      block_numbered)
baseline_table = "| א | ב | ג | ד | ה |\n|---|---|---|---|---|\n" + "\n".join(
    "| תוכן | ערך | עוד | נתון | מלא |" for _ in range(8)
)
damaged_table = "| א | ב | ג | ד | ה |\n|---|---|---|---|---|\n" + "\n".join(
    "| תוכן | | | | |" for _ in range(10)
)
check("candidate with many new sparse table rows is rejected",
      cd._candidate_regresses(baseline_table, damaged_table))
answer_grid = "| ניגוד | תכלית | תוספת | זמן |\n|---|---|---|---|\n| אך | | | |\n" + "| | | | |\n" * 4
check("a labelled answer grid is not reported as a collapsed table",
      not cd._mostly_empty_table_rows(answer_grid), cd._mostly_empty_table_rows(answer_grid))
blank_grid = "| | | |\n|---|---|---|\n" + "| | | |\n" * 8
check("a wholly blank writing grid is not reported as damaged",
      not cd._mostly_empty_table_rows(blank_grid), cd._mostly_empty_table_rows(blank_grid))
collapsed_grid = "| כותרת | | | |\n|---|---|---|---|\n" + "| | | טקסט | |\n" * 5
alternate_text = "כותרת\n" + "טקסט רציף וברור שנשמר משכבת הטקסט החלופית. " * 8
check("plain embedded text may replace a proven collapsed layout grid",
      cd._alternate_page_is_safer(collapsed_grid, alternate_text))
check("plain embedded text never replaces a sound table",
      not cd._alternate_page_is_safer(answer_grid, alternate_text))
check("a PDFium page number wrapped in punctuation is removed only at the edge",
      cd._drop_pdfium_edge_page_number("- -124\nטקסט\n6") == "טקסט\n6")

# Sampling spans the book but deliberately includes its opening matter, where
# title and contents fonts commonly differ from the body font.
sample = cd._stratified_pages(list(range(1, 167)))
check("OCR sample includes opening, quantile and final pages",
      len(sample) == 10 and sample[:5] == [1, 2, 3, 4, 5] and sample[-1] == 166, sample)

# A document-specific language model prefers a clean OCR page only by a clear
# margin. It keeps identical native text and refuses an OCR reading that lost
# most of a substantial page.
good = " ".join(["הטקסט הרציף בספר מסביר כיצד קוראים וכותבים בעברית"] * 12)
damaged = good.replace("טקסט", "טכסס").replace("רציף", "רכיף")
model = cd._hebrew_language_model([(2, good), (5, good), (8, good)])
check("clean OCR beats systematically damaged native Hebrew",
      cd._prefer_ocr_page(damaged, good, model))
check("equal readings keep exact native text",
      not cd._prefer_ocr_page(good, good, model))
check("an incomplete OCR page cannot replace substantial native text",
      not cd._prefer_ocr_page(damaged, "טקסט קצר", model))
strong = cd._strong_later_ocr_pages(
    {2: damaged, 10: damaged, 20: damaged},
    {2: good, 10: good, 20: good},
    set(), model, {2},
)
check("two well-covered later pages can trigger full OCR", strong == [10, 20], strong)
not_strong = cd._strong_later_ocr_pages(
    {2: damaged, 10: damaged, 20: damaged},
    {2: good, 10: good, 20: "טקסט קצר"},
    set(), model, {2},
)
check("opening and low-coverage pages cannot trigger full OCR", not_strong == [10], not_strong)

heading_doc = "# טכסט\n\n" + "\n".join(
    ["זהו טקסט ארוך שמופיע בגוף המסמך ומספק עדות ברורה למילה הנכונה בעברית."] * 6
)
heading_fixed, heading_changes = cd._repair_uncommon_heading_words(heading_doc, {"טקסט"})
check("one-letter display error is repaired from repeated body text",
      heading_fixed.startswith("# טקסט") and heading_changes == {"טכסט": "טקסט"},
      (heading_fixed, heading_changes))
late_heading = "\n".join(["שורה"] * 21 + ["# נוחות"] + [
    "זהו משפט ארוך על כוחות התלמידים והמורים שמופיע פעמים רבות בגוף המסמך." for _ in range(6)
])
late_fixed, late_changes = cd._repair_uncommon_heading_words(late_heading)
check("later legitimate chapter heading is never frequency-repaired",
      "# נוחות" in late_fixed and not late_changes, (late_fixed, late_changes))
sentence_heading = "### אם תרצו לקבל עותק נוסף תוכלו לפנות אל המחבר ולקבל עותק חדש.\n" + "\n".join(
    ["הפרק עוסק בנושא חשוב ומציג מידע מפורט לקוראים הצעירים." for _ in range(6)]
)
sentence_fixed, sentence_changes = cd._repair_uncommon_heading_words(sentence_heading)
check("a long heading sentence is not dictionary-corrected",
      "עותק" in sentence_fixed and not sentence_changes, (sentence_fixed, sentence_changes))
real_title = "# השלב החמישי\n\n" + "\n".join(
    ["הכלב הולך עם הילד והמורה מסבירה כיצד ללמוד ולהצליח."] * 6
)
real_fixed, real_changes = cd._repair_uncommon_heading_words(real_title, {"השלב", "החמישי"})
check("a valid title word named by the file is never frequency-repaired",
      real_fixed.startswith("# השלב החמישי") and not real_changes,
      (real_fixed, real_changes))
cover = cd._restore_cover_title_from_filename(
    "/tmp/נעים להמשיך מהדורה שנייה.pdf",
    "## [כותרת לא נקראה]\n\nטקסט המשנה",
)
check("an unreadable image-only cover uses the Hebrew filename",
      cover.startswith("# נעים להמשיך מהדורה שנייה\n"), cover)
check("disputed number read from a sparse cover logo is dropped",
      cd._drop_disputed_sparse_numbers("### 50\n# כותרת", "251\nכותרת", True) == "# כותרת")
check("agreed sparse number is kept",
      cd._drop_disputed_sparse_numbers("### 50\n# כותרת", "50\nכותרת", True).startswith("### 50"))

fusion_good = "הטקסט עומד במרכז המשימה ומציג מידע חשוב לקוראים"
fusion_model = cd._hebrew_language_model([(n, fusion_good) for n in range(1, 8)])
fusion_native = "הטקסט עומד במרכץ המשימה ומציג מידע חשוב לקוראים"
check("aligned OCR repairs a substantially less plausible native word",
      cd._repair_native_words_from_ocr(fusion_native, fusion_good, fusion_model) == fusion_good)
check("uncertain OCR does not rewrite native words",
      cd._repair_native_words_from_ocr(fusion_native, fusion_good, fusion_model, True) == fusion_native)
pointed_native = "שלימור פָ לְּטהָ אַּנְּ חַּת רְּווָחהָ בקול"
pointed_ocr = "שלימור פלטה אנחת רווחה בקול"
pointed_fixed = cd._repair_split_pointed_words_from_ocr(pointed_native, pointed_ocr)
check("OCR boundaries join split niqqud without replacing native letters",
      pointed_fixed == "שלימור פָלְּטהָ אַּנְּחַּת רְּווָחהָ בקול", pointed_fixed)
parenthesized = cd._repair_split_pointed_words_from_ocr(
    "שינוי חשוב (מִ פְּנהֶ) בעלילה", "שינוי חשוב (מפנה) בעלילה"
)
check("pointed boundary repair preserves surrounding punctuation",
      parenthesized == "שינוי חשוב (מִפְּנהֶ) בעלילה", parenthesized)
trusted_join = cd._repair_split_pointed_words_from_ocr(
    "### מְּ גַּ דְּלים גידולים", "מנַדלים גידולים", {"מגדלים"}
)
check("repeated native vocabulary can overrule one OCR misspelling",
      trusted_join == "### מְּגַּדְּלים גידולים", trusted_join)
sample_ocr = " ".join(["המורה קראה טקסט מנוקד לתלמידים בכיתה"] * 12)
sample_native = sample_ocr.replace("טקסט", "טֶ קְסְט")
sample_model = cd._hebrew_language_model([(n, sample_ocr) for n in range(1, 8)])
sample_repaired = cd._repair_split_pointed_words_from_ocr(
    sample_native, sample_ocr, {"טקסט"}
)
check("split niqqud is repaired before deciding that OCR is superior",
      not cd._prefer_ocr_page(sample_repaired, sample_ocr, sample_model),
      sample_repaired)
rare_split = cd._repair_split_pointed_words_from_ocr(
    "כּ שֶׁדנה חזרה", "כדנה חזרה", set()
)
check("a one-letter pointed prefix is joined even when OCR misspells the word",
      rare_split == "כּשֶׁדנה חזרה", rare_split)
no_ocr_split = cd._repair_split_pointed_words_from_ocr(
    "מִ סַּכָּנָה", "", set()
)
check("a proven one-letter pointed boundary is repaired without trusted OCR",
      no_ocr_split == "מִסַּכָּנָה", no_ocr_split)
missing_final_good = "הטקסטים נמצאים במרכזן של המשימות החשובות בספר הלימוד"
missing_final_model = cd._hebrew_language_model([(n, missing_final_good) for n in range(1, 8)])
check("OCR may restore one missing final letter with one substitution",
      "במרכזן" in cd._repair_native_words_from_ocr(
          missing_final_good.replace("במרכזן", "במרכץ"), missing_final_good, missing_final_model
      ))
ornament_page = "פסקה ארוכה בעברית שמכילה מספיק אותיות כדי לייצג עמוד מלא של תוכן ברור ונכון לקורא. " * 2 + "\n£0"
check("unseen isolated ornament is dropped",
      "£0" not in cd._drop_unseen_ornaments(ornament_page, "פסקה ארוכה בעברית"))
check("OCR-confirmed short label is kept",
      cd._drop_unseen_ornaments(ornament_page, "£0") == ornament_page)

# Dotted leaders become empty spacer columns in Indra's HTML. They represent a
# contents list, not a five-column data table.
rows = "".join(
    f"<tr><td>{i}. פרק לדוגמה</td><td></td><td></td><td></td><td>{10 + i}</td></tr>"
    for i in range(1, 10)
)
contents = cd._indra_tables_to_markdown(f"<table>{rows}</table>")
check("dotted-leader OCR grid becomes a contents list",
      contents.startswith("- 1. פרק לדוגמה — 11") and "|" not in contents, contents)

flat_contents = """## תוכן העניינים
מבוא 5 1. פרק ראשון 10 2. פרק שני 12 3. פרק שלישי 14 4. פרק רביעי 16 5. פרק חמישי 18 6. פרק שישי 20 7. פרק שביעי 22 8. פרק שמיני 24 9. פרק תשיעי 26"""
normalized_contents = cd._normalize_ocr_contents_page(flat_contents)
check("dotted-leader OCR paragraph becomes a contents list",
      cd._contents_entry_count(normalized_contents) == 10 and "- 9. פרק תשיעי — 26" in normalized_contents,
      normalized_contents)

# Coordinate recurrence, not the decoded footer words, decides what to drop.
# Each page can therefore carry a differently corrupted rendering of it.
geometric_pages = [(n, f"גוף עמוד {n}\n\nכותרת משובשת {n}") for n in range(1, 7)]
edges = {n: [(97, f"כותרת משובשת {n}")] for n in range(1, 7)}
without_edges = pdf._drop_geometric_furniture(geometric_pages, edges)
check("same footer slot drops differently decoded text",
      all("משובשת" not in chunk and "גוף" in chunk for _n, chunk in without_edges), without_edges)

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
