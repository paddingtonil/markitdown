#!/usr/bin/env python3
"""Tests for the completeness check on Word documents.
Usage: build/python-runtime/bin/python3 tests/completeness_test.py"""
import sys
import tempfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
import completeness  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def part(root, text):
    return f'<w:{root} xmlns:w="{W}"><w:p><w:r><w:t>{text}</w:t></w:r></w:p></w:{root}>'


def report(body, markdown, footnote=None):
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "source.docx"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("word/document.xml", part("document", body))
            if footnote:
                archive.writestr("word/footnotes.xml", part("footnotes", footnote))
        return completeness.report(completeness.measure(str(path), markdown))


BODY = "אחת שתיים שלוש ארבע חמש שש שבע שמונה"

_, summary, _ = report(BODY, BODY)
check("a full result names no words", "not found:" not in summary, summary)

_, summary, _ = report(BODY, BODY, footnote="הערת שוליים")
check("a lost footnote is noticed", "6 of" not in summary and "8 of 10" in summary, summary)

_, summary, _ = report(BODY, BODY + " הערת שוליים", footnote="הערת שוליים")
check("a kept footnote is counted", "10 of 10" in summary, summary)

verdict, _, warning = report(BODY, BODY.replace("שבע", ""))
check("one missing word flags a Word document", verdict == "missing" and "שבע" in (warning or ""), (verdict, warning))

verdict, _, warning = report(BODY, BODY)
check("a complete Word document is not flagged", verdict == "verified" and warning is None, (verdict, warning))



# --- Word files whose text is all there, written in another way ---
def xml_report(paragraphs, markdown):
    names = ('xmlns:w="%s" xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math" '
             'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"' % W)
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "source.docx"
        with zipfile.ZipFile(path, "w") as archive:
            archive.writestr("word/document.xml", f"<w:document {names}><w:body>{paragraphs}</w:body></w:document>")
        coverage = completeness.measure(str(path), markdown)
        return [word for unit in coverage.units for word in unit.sample]


def run(text):
    return f"<w:r><w:t>{text}</w:t></w:r>"


def math(*runs):
    return "<m:oMath>" + "".join(f"<m:r><m:t>{r}</m:t></m:r>" for r in runs) + "</m:oMath>"


FIVE = "אחת שתיים שלוש ארבע חמש "
SYM = '<w:r><w:sym w:font="Symbol" w:char="F044"/></w:r>'
for name, source, result in [
    ("a number before a LaTeX command", math("2(", "3", "+5x", ")"), r"$2\left(3+5x\right)$"),
    ("a number and a letter in two runs", math("3", "ab"), "$3ab$"),
    ("a number and a power", math("15") + math("xy"), "$$15xy^{2}$$"),
    ("plain text between two equations", math("1") + run(" 32x ") + math("2"), "$$1$$ 32x $$2$$"),
    ("a triangle sign stored as a symbol", run("כי") + SYM + run("DBM"), "כי ΔDBM"),
    ("a multiplication sign stored as a symbol", run("32") + SYM + run("45"), "32×45"),
    ("a link that starts inside a word", run("ב") + run("מרחב"), "ב[<u>מרחב</u>](https://example.org)"),
    ("a picture beside a word", run("דנה"), "![תמונה](data:image/png;base64...)דנה"),
    ("letters with a picture between them", run("XX") + "<w:r><a:blip/></w:r>" + run("YY"), "XX![](p.png)YY"),
]:
    lost = xml_report(f"<w:p>{run(FIVE)}{source}</w:p>", FIVE + result)
    check(f"not reported as lost: {name}", lost == [], lost)
for name, source, result, word in [
    ("a number gone from an equation", math("15x+37"), r"$15x\right$", "37"),
    ("the text of a link", run("ב") + run("מרחב"), "ב[](https://example.org)", "במרחב"),
    ("a path is not an equation", run(r"C:\Users"), "C:", "users"),
]:
    lost = xml_report(f"<w:p>{run(FIVE)}{source}</w:p>", FIVE + result)
    check(f"still reported as lost: {name}", lost == [word], lost)

# A web page's second reading is noisier, so the general limits still apply.
with tempfile.TemporaryDirectory() as folder:
    page = Path(folder) / "source.html"
    page.write_text(f"<p>{BODY}</p>", encoding="utf-8")
    verdict, summary, _ = completeness.report(
        completeness.measure(str(page), BODY.replace("שבע", ""))
    )
check("one missing word does not flag a web page", verdict == "verified", verdict)
check("a missing word is named even below the warning limit", "not found: שבע" in summary, summary)

check(
    "a PDF reading with detached vowel points is not a completeness reference",
    completeness._MAX_FLOATING_MARKS == 0
    and len(completeness._FLOATING_MARK.findall("מילה ְּקַּז")) == 1,
)

_, _, warning = report(BODY, "אחת שתיים שלוש ארבע חמש")
check("the warning lists every missing example", all(w in warning for w in ["שש", "שבע", "שמונה"]), warning)


def pdf_report(pages, markdown):
    """The verdict on a PDF whose second reading is `pages`."""
    kept = completeness._READERS[".pdf"]
    completeness._READERS[".pdf"] = ("page", lambda path: pages)
    try:
        coverage = completeness.measure("source.pdf", markdown)
    finally:
        completeness._READERS[".pdf"] = kept
    assert not coverage.unjudged, "the page was not compared at all"
    return coverage.missing


# Long enough for a page with two joined numbers to stay a usable reference.
LINE = " ".join(["אחת שתיים שלוש ארבע חמש שש שבע שמונה תשע עשר עוד מילים כאן בשביל האורך"] * 4)
check("a number joined to a Hebrew prefix is not a lost word",
      pdf_report([LINE + " 50ל 100ה"], LINE + " ל־50 ה־100") == 0)
check("a number that is gone still is", pdf_report([LINE + " 509ל"], LINE + " ל־") == 1)
check("a word the second reading cut is not lost",
      pdf_report([LINE + " היק פי"], LINE + " היקפי") == 0)
check("two words that are gone still are", pdf_report([LINE + " היק פי"], LINE) == 2)
bodies = [LINE.replace("אחת", w) for w in ("כחול", "אדום", "ירוק", "צהוב")]
check("a footer on three of four pages is furniture",
      pdf_report([bodies[0]] + [b + "\nhttp ymath haifa" for b in bodies[1:]], " ".join(bodies)) == 0)
check("a pointed first letter that moved to the end is not lost",
      pdf_report([LINE + " רטטוש סבירוה"], LINE + " שַרטטו הַסבירו") == 0)
check("the angle sign of a formula font is not a lost letter",
      pdf_report([LINE + " BCAB BA"], LINE + " ∢CAB A∢") == 0)
check("an angle that is gone still is", pdf_report([LINE + " BCAB"], LINE + " ∢DEF") == 1)
print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
