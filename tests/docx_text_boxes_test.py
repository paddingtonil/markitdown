#!/usr/bin/env python3
"""Tests for text boxes in Word files whose fallback is only a picture, and for
signs stored as symbols in equations.
Usage: build/python-runtime/bin/python3 tests/docx_text_boxes_test.py"""
import io
import sys
import zipfile

from markitdown import MarkItDown

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


NAMES = " ".join(
    f'xmlns:{prefix}="{uri}"'
    for prefix, uri in {
        "w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main",
        "mc": "http://schemas.openxmlformats.org/markup-compatibility/2006",
        "m": "http://schemas.openxmlformats.org/officeDocument/2006/math",
        "wps": "http://schemas.microsoft.com/office/word/2010/wordprocessingShape",
        "v": "urn:schemas-microsoft-com:vml",
    }.items()
)
TYPES = (
    '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
    '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
    '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-'
    'officedocument.wordprocessingml.document.main+xml"/></Types>'
)
RELS = (
    '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
    '<Relationship Id="r1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
    'relationships/officeDocument" Target="word/document.xml"/></Relationships>'
)


def p(inner):
    return f"<w:p>{inner}</w:p>"


def r(text):
    return f"<w:r><w:t>{text}</w:t></w:r>"


def box(inner):
    return f"<wps:wsp><wps:txbx><w:txbxContent>{inner}</w:txbxContent></wps:txbx></wps:wsp>"


def drawing(choice, fallback="<mc:Fallback><w:pict/></mc:Fallback>"):
    return (
        f'<w:r><mc:AlternateContent><mc:Choice Requires="wps"><w:drawing>{choice}</w:drawing>'
        f"</mc:Choice>{fallback}</mc:AlternateContent></w:r>"
    )


def markdown(body):
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w") as archive:
        archive.writestr("[Content_Types].xml", TYPES)
        archive.writestr("_rels/.rels", RELS)
        archive.writestr("word/document.xml", f"<w:document {NAMES}><w:body>{body}</w:body></w:document>")
    file.seek(0)
    return MarkItDown().convert_stream(file, file_extension=".docx").text_content


got = markdown(p(r("לפני") + drawing(box(p(r("עבודת קיץ"))) + box(p(r("במתמטיקה"))))) + p(r("אחרי")))
check("the text of a drawing is kept", got.split() == ["לפני", "עבודת", "קיץ", "במתמטיקה", "אחרי"], repr(got))
check("each box is a paragraph", "עבודת קיץ\n\nבמתמטיקה" in got, repr(got))

readable = "<mc:Fallback><w:pict><v:textbox><w:txbxContent>%s</w:txbxContent></v:textbox></w:pict></mc:Fallback>"
got = markdown(p(drawing(box(p(r("מטרת המשימה"))), readable % p(r("מטרת המשימה")))))
check("a readable fallback is not doubled", got.count("מטרת") == 1, repr(got))

got = markdown(p(drawing(box(p(r("תיבה"))), "")))
check("a drawing with no fallback at all", got.strip() == "תיבה", repr(got))

got = markdown(p(drawing(box(p(r("חיצונית")) + p(drawing(box(p(r("פנימית")))))))))
check("a box inside a box comes out once", got.count("חיצונית") == 1 and got.count("פנימית") == 1, repr(got))

got = markdown(p(drawing(box(p("<m:oMath><m:r><m:t>3x+2</m:t></m:r></m:oMath>")))))
check("an equation in the box is converted", got.strip() == "$3x+2$", repr(got))

got = markdown(p(r("טקסט") + drawing(box(p("")))))
check("an empty box adds nothing", got.strip() == "טקסט", repr(got))

def sign(code):
    return f'<m:r><w:sym w:font="Symbol" w:char="{code}"/></m:r>'


def number(text):
    return f"<m:r><m:t>{text}</m:t></m:r>"


for code, mark in [("F0B8", "÷"), ("F0B4", "×"), ("F0B9", "\\ne")]:
    got = markdown(p(f"<m:oMath>{number(8703)}{sign(code)}{number(177)}</m:oMath>"))
    parts = got.strip().strip("$").split(mark)
    check(f"{mark} stored as a symbol is kept", [x.strip() for x in parts] == ["8703", "177"], repr(got))
got = markdown(p('<m:oMath><m:r><m:t>8</m:t><w:sym w:font="Symbol" w:char="F0B4"/><m:t>7</m:t></m:r></m:oMath>'))
check("text after a sign in the same run is kept", "8" in got and "7" in got, repr(got))

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
