#!/usr/bin/env python3
"""Tests for workbook pages: numbered reading passages in shaded boxes, labels
in the margin, multiple-choice rows, one-row ruled tables, letters drawn twice.
The PDF is written here, letter by letter, so no document is needed.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/workbook_layout_test.py"""
import io
import re
import sys

from markitdown import MarkItDown

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else f"\n{detail}")
    if not cond:
        failures.append(name)


LETTERS = "אבגדהוזחטיךכלםמןנסעףפץצקרשת"
CODES = {letter: 0xC0 + i for i, letter in enumerate(LETTERS)}
CHAR = 6  # every letter is half of 12 points wide


def visual(text):
    """The order in which a right-to-left line is drawn, left to right."""
    turned = text[::-1].translate(str.maketrans("()", ")("))
    # A range such as 9-8 is given here as it looks on the page.
    return re.sub(r"\d+(-\d+)?", lambda m: m.group()[::-1], turned)


class Page:
    def __init__(self):
        self.ops = []

    def box(self, left, top, right, bottom, fill="0.93 0.94 0.94 rg", paint="f"):
        self.ops.append(f"q {fill} {left} {800 - bottom} {right - left} {bottom - top} re {paint} Q")

    def text(self, right, top, text, font="F1", drawn=1):
        """Draws a Hebrew line that starts at `right`."""
        shown = visual(text)
        codes = "".join(f"{CODES.get(c) or ord(c):02X}" for c in shown)
        left = right - CHAR * len(shown)
        for _ in range(drawn):
            self.ops.append(f"BT /{font} 12 Tf {left} {800 - top - 10} Td <{codes}> Tj ET")


def pdf(pages):
    cmap = "/CIDInit /ProcSet findresource begin 12 dict begin begincmap\n1 begincodespacerange <00> <FF> endcodespacerange\n"
    entries = [f"<{i:02X}> <{i:04X}>" for i in range(0x20, 0x7F)]
    entries += [f"<{code:02X}> <{ord(letter):04X}>" for letter, code in CODES.items()]
    for start in range(0, len(entries), 100):
        part = entries[start : start + 100]
        cmap += f"{len(part)} beginbfchar\n" + "\n".join(part) + "\nendbfchar\n"
    cmap += "endcmap end end"
    symbols = "1 begincodespacerange <00> <FF> endcodespacerange 1 beginbfchar <59> <F059> endbfchar"
    widths = " ".join(["500"] * 256)

    def stream(body):
        return f"<< /Length {len(body)} >>\nstream\n{body}\nendstream"

    def font(name, unicode_map):
        return (f"<< /Type /Font /Subtype /TrueType /BaseFont /{name} /FirstChar 0 /LastChar 255 "
                f"/Widths [{widths}] /ToUnicode {unicode_map} 0 R /FontDescriptor << /Type /FontDescriptor "
                f"/FontName /{name} /Flags 4 /Ascent 800 /Descent -200 /CapHeight 700 /ItalicAngle 0 /StemV 80 "
                "/FontBBox [0 -200 500 800] >> >>")

    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "", font("Body", 5), font("AAAAAA+Webdings", 6),
               stream(cmap), stream(symbols)]
    kids = []
    for page in pages:
        objects.append(stream("\n".join(page.ops)))
        objects.append("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 800] /Resources << /Font "
                       f"<< /F1 3 0 R /F2 4 0 R >> >> /Contents {len(objects)} 0 R >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.4\n", []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{at:010d} 00000 n \n".encode() for at in offsets)
    return out + f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF".encode()


def convert(*pages):
    cover = Page()
    cover.text(540, 80, "חוברת עבודה לכיתה")
    result = MarkItDown().convert_stream(io.BytesIO(pdf([cover, *pages])), file_extension=".pdf")
    return result.markdown


def in_order(text, *parts):
    at = -1
    for part in parts:
        at = text.find(part, at + 1)
        if at < 0:
            return False
    return True


PASSAGE = [
    "בשוב המשרת לארמון סיפר לציפור את הסיפור המוזר",
    "לאחר יום ניגשה הנסיכה לכלוב וראתה את הציפור",
    "על המשרתים כעסה מאוד והאשימה אותם בכל הדברים",
    "היא לקחה את הציפור והניחה אותה בחצר הגדולה",
    "ואז קמה הציפור והתעופפה לחופש שלה מעל הגגות",
    "כל אנשי הארמון הביטו בה עד שנעלמה בין העננים",
    "ומאז איש לא ראה אותה וגם לא שמע את קולה היפה",
    "רק המשרת הזקן ידע לאן עפה ולא סיפר זאת לאיש",
    "וכך נגמר הסיפור על הציפור שרצתה להיות חופשייה",
]

# A numbered passage between its instruction and its questions.
page = Page()
page.text(540, 80, "קראו את הקטע שלפניכם וענו על השאלות")
page.box(130, 110, 500, 310)
for i, line in enumerate(PASSAGE):
    page.text(490, 120 + 20 * i, line)
    page.text(530, 120 + 20 * i, str(i + 1))
page.text(540, 340, "למה מתכוון המשרת בשורה הראשונה")
page.text(540, 370, "חופשייה (9-8) היא מילה בשורות 9-7 שבקטע")
got = convert(page)
check("a passage stays between its instruction and its questions",
      in_order(got, "קראו את הקטע", PASSAGE[0], PASSAGE[8], "למה מתכוון"), got)
check("every line keeps its number",
      all(f"{i} {line}" in got for i, line in enumerate(PASSAGE, start=1)), got)
check("a range of lines starts at the smaller number", "(8-9)" in got and "בשורות 7-9" in got, got)
check("a numbered passage is not a table of contents", "—" not in got, got)

# The same, with a label beside each paragraph and a number every fifth line.
page = Page()
page.box(60, 80, 400, 280)
for i, line in enumerate(PASSAGE):
    page.text(390, 90 + 20 * i, line)
page.text(430, 170, "5")
for top, number in ((90, 1), (190, 2)):
    page.text(540, top, f"פסקה ({number})")
    page.text(540, top + 18, "נושא הפסקה:")
    page.text(540, top + 36, "__________")
page.text(540, 320, "מה סיפר המשרת לציפור")
got = convert(page)
check("margin labels do not break the passage's lines",
      "\n".join(PASSAGE[:4]) in got and "\n".join(PASSAGE[5:]) in got, got)
check("a label stands before its own paragraph",
      in_order(got, "פסקה (1)", PASSAGE[0], PASSAGE[4], "פסקה (2)", PASSAGE[5]), got)
check("a line number stands on its line", f"5 {PASSAGE[4]}" in got, got)
check("the label's own lines stay together",
      re.search(r"פסקה \(1\)\W+נושא הפסקה", got) is not None, got)

# The page opens in the middle of a paragraph, under the rest of its label.
page = Page()
page.box(60, 80, 400, 280)
for i, line in enumerate(PASSAGE):
    page.text(390, 90 + 20 * i, line)
page.text(430, 170, "5")
page.text(540, 90, "נושא הפסקה:")
page.text(540, 150, "פסקה (3)")
page.text(540, 168, "נושא הפסקה:")
got = convert(page)
check("the rest of a label does not shift the labels after it",
      re.search(r"פסקה \(3\) נושא הפסקה:", got) is not None, got)

# A shaded box beside running text is still a note, not part of the text.
page = Page()
for i, line in enumerate(PASSAGE):
    page.text(560, 90 + 20 * i, line[:36])
page.box(40, 100, 280, 230)
for i, line in enumerate(PASSAGE[3:8]):
    page.text(270, 110 + 20 * i, line[:30])
table = Page()
for left, right in ((300, 420), (180, 300), (60, 180)):
    for top in (110, 140):
        table.box(left, top, right, top + 30, "0 G 0.5 w", "S")
        table.text(right - 15, top + 8, "ציון מקור")
got = convert(page, table)  # with no table in it, the file is not read page by page
check("a box beside running text is lifted out whole", "> " in got, got)

# Multiple choice.
page = Page()
for i in range(4):
    page.text(540, 100 + 80 * i, "מה פירוש המילה הזאת בשורה הראשונה?")
    for right, option in ((540, "א. לא אהבו"), (400, "ב. לא הסכימו"), (250, "ג. היו שמחים")):
        page.text(right, 125 + 80 * i, option)
got = convert(page)
check("answer options are one line, in order",
      len(re.findall(r"א\. לא אהבו\s+ב\. לא הסכימו\s+ג\. היו שמחים", got)) == 4, got)
check("a question with options is not a table", "|" not in got, got)

# A ruled table of one row.
page = Page()
page.text(540, 80, "תפקידי הנקודתיים")
for left, right, top_line, bottom_line in ((300, 420, "ציון מקור", "או משפט"), (180, 300, "הערת אגב", "של הכותב"),
                                           (60, 180, "תוספת הסבר", "או פירוש")):
    page.box(left, 110, right, 160, "0 G 0.5 w", "S")
    page.text(right - 15, 115, top_line)
    page.text(right - 15, 135, bottom_line)
page.text(540, 200, "כתבו דוגמה לכל תפקיד")
got = convert(page)
row = next((line for line in got.splitlines() if line.startswith("|")), "")
check("a ruled table of one row keeps its cells whole",
      in_order(row, "ציון מקור", "או משפט", "הערת אגב", "של הכותב", "תוספת הסבר", "או פירוש"), got)

# A borderless table whose cells are too short to show which way round they are.
page = Page()
for i, line in enumerate(PASSAGE[:6]):
    page.text(540, 80 + 20 * i, line)
for i, cells in enumerate((("סיבה", "תוצאה", "השוואה"), ("בעיה", "הצעה", "דוגמה"), ("כותרת", "פתיחה", "חזרה"))):
    for right, cell in zip((520, 340, 160), cells):
        page.text(right, 240 + 25 * i, cell)
got = convert(page)
check("one-word cells follow the direction of their page",
      all(word in got for word in ("סיבה", "תוצאה", "השוואה", "הצעה", "חזרה")), got)
converter = sys.modules["markitdown.converters._pdf_converter"]
line = "והאחרות הוצעו לפרופ' סוקניק למכירה"
check("a shortened word does not turn its line round",
      converter._fix_hebrew_extraction(line[::-1] + "\n" + PASSAGE[0][::-1]).startswith(line))

# Bold made by printing the letters twice; a heart; a list of line numbers.
page = Page()
page.text(540, 80, "אחת הסיבות לכך היא הפעילות", drawn=2)
page.text(540, 110, "שימו")
page.text(505, 107, "Y", font="F2")  # larger than the text, so it stands higher
page.text(490, 110, "לתוספת שבסוף המשפטים האלה")
page.text(540, 140, "ראו את ההסבר (שורות 5, 10) בטקסט")
page.text(540, 170, "ובמקום אחר (שורות 4, 8, 15) בטקסט")
got = convert(page)
check("letters printed twice are read once", got.count("אחת הסיבות לכך היא הפעילות") == 1, got)
check("a heart drawn as a letter is kept", "שימו ♥ לתוספת" in got, got)
check("a list of numbers is read from the right",
      "(שורות 5, 10)" in got and "(שורות 4, 8, 15)" in got, got)

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
