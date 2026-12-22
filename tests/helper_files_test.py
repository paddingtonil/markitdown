#!/usr/bin/env python3
"""Tests for txt, html and xml files loaded together with their PDF.
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/helper_files_test.py"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
import completeness
import helper_files

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


LINES = [
    "בשוב המשרת לארמון סיפר לציפור את הסיפור המוזר",
    "לאחר יום ניגשה הנסיכה לכלוב וראתה ציפור ישנה",
    "על המשרתים כעסה מאוד והאשימה אותם בכל הדברים",
    "היא לקחה בידיה כלי גדול מזכוכית והלכה לדרכה",
    "ואז קמה והתעופפה לחופש מעל הגגות של העיר הגדולה",
]
LOST = "רק הזקן שגר בקצה הכפר ידע לאן נעלמה ולא גילה זאת לאיש מתושבי המקום הסקרנים"
TABLE = [["סיבה", "תוצאה"], ["גשם חזק", "שיטפון ברחוב"], ["חום כבד", "יובש בשדות"]]
RESULT = "\n".join(LINES)
folder = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))


def write(name, text, encoding="utf-8"):
    path = folder / name
    path.write_bytes(text.encode(encoding))
    return str(path)


def compare(path, markdown=RESULT, page_count=1):
    return helper_files.compare([helper_files.read(path, page_count)], markdown, [(1, markdown)])


# --- txt
notes, warnings = compare(write("same.txt", RESULT, "utf-8-sig"))
check("a matching txt confirms the result", notes and "same.txt" in notes[0] and not warnings, (notes, warnings))
notes, warnings = compare(write("visual.txt", "\n".join(line[::-1] for line in LINES)))
check("a txt stored backwards is read the right way round", notes and not warnings, (notes, warnings))
notes, warnings = compare(write("old.txt", RESULT, "cp1255"))
check("a Windows-1255 txt is read", notes and not warnings, (notes, warnings))
notes, warnings = compare(write("more.txt", RESULT + "\n" + LOST))
check("text only the helper has is reported with examples", len(warnings) == 1 and "הזקן" in warnings[0], warnings)
notes, warnings = compare(write("other.txt", "מסמך אחר לגמרי שעוסק בנושא שונה ואין לו שום קשר אל הקובץ הזה כאן"))
check("a file of another document is named and not used", not notes and "other.txt" in warnings[0] and "ignored" in warnings[0], warnings)


# --- html
def positioned(pages):
    """The way PDF converters write HTML: each letter in its place."""
    out = "<html><body>"
    for lines in pages:
        out += '<div class="ssdpage">'
        for i, line in enumerate(lines):
            for x, letter in enumerate(line[::-1]):
                out += f'<div style="position:absolute; left:10pt; top:{20 * i}pt"><span style="position:absolute; left:{6 * x}pt">{letter}</span></div>'
        out += "</div>"
    return out + "</body></html>"


reading = helper_files.read(write("two.html", positioned([LINES[:3], LINES[3:]])), 2)
pages = helper_files.pages_for_check([reading], RESULT)
check("letters placed one by one become words again, page by page",
      set(completeness.words(LINES[4])) <= set(completeness.words(pages.get(2, ""))), pages)
reading = helper_files.read(write("three.html", positioned([LINES[:3], LINES[3:]])), 3)
check("html with another number of pages is not matched to pages", not helper_files.pages_for_check([reading], RESULT))
notes, warnings = compare(write("plain.html", "<style>x{}</style>" + "".join(f"<p>{line}</p>" for line in LINES)))
check("an ordinary html file is compared as a whole", notes and not warnings, (notes, warnings))

inline = helper_files.read(write("inline.html", "<p>ה<b>ציפור</b> עפה</p><p>לדרכה</p><!-- הערה -->"), 1).text
check("a word that is partly bold stays one word, and blocks stay apart",
      completeness.words(inline) == ["הציפור", "עפה", "לדרכה"], repr(inline))
pointed = "\n".join(" ".join("ְ".join(word) for word in line.split()) for line in LINES)
notes, warnings = compare(write("pointed.txt", pointed), pointed)
check("a text pointed throughout is still compared", notes and not warnings, (notes, warnings))
notes, warnings = compare(write("torn.txt", pointed.replace("ְ", "ְ ")), pointed)
check("torn pointed words are not called another document", not notes and "could not be compared" in warnings[0], warnings)

running = "\n".join(f"{line}\nחוברת העבודה של {n} כל הזכויות שמורות להוצאה" for n, line in enumerate(LINES))
notes, warnings = compare(write("running.txt", running))
check("a running header the converter removed is not called missing", notes and not warnings, (notes, warnings))
glued = "\n".join(line.replace(" ", "") for line in LINES)
notes, warnings = compare(write("glued.txt", glued))
check("words an export glued together are not called missing", notes and not warnings, (notes, warnings))
torn = RESULT.replace("הציפור", "הצי פור").replace("לציפור", "לצי פור").replace("המשרת", "המש רת")
notes, warnings = compare(write("split.txt", torn))
check("words an export tore apart are not called missing",
      notes and not warnings and "הצי" not in str(helper_files._repaired(completeness.words(torn), helper_files._known(RESULT))), (notes, warnings))
notes, warnings = compare(write("glued_lost.txt", glued + "\n" + LOST))
check("lost text is still found beside glued words", len(warnings) == 1 and "הזקן" in warnings[0], warnings)

# --- xml
rows = "".join("<row>" + "".join(f"<cell>{cell[::-1].replace(' ', '')}</cell>" for cell in row) + "</row>" for row in TABLE)
xml = write("tables.xml", f"<document><page/><page><table>{rows}</table></page></document>")
flat = RESULT + "\n" + "\n".join(" ".join(row) for row in TABLE)
table = RESULT + "\n| סיבה | תוצאה |\n| --- | --- |\n| גשם חזק | שיטפון ברחוב |\n| חום כבד | יובש בשדות |"
notes, warnings = compare(xml, table)
check("a table that is a table in the result is confirmed", notes and not warnings, (notes, warnings))
notes, warnings = compare(xml, flat)
check("a table that came out as plain text is reported with its page",
      len(warnings) == 1 and "table" in warnings[0] and "page 1" in warnings[0], warnings)
lines = "<document><page><table><row><cell>סיבה גשם חזק</cell><cell>שיטפון ברחוב תוצאה</cell></row><row><cell>____</cell><cell>____</cell></row></table></page></document>"
notes, warnings = compare(write("blank.xml", lines), flat)
check("cells that are only lines to write on do not make a table", not any("has a table" in w for w in warnings), warnings)
stranger = "<d><page><table><row><cell>" + "</cell><cell>".join(["חוק הבשם", "תצוגה הס"]) + "</cell></row><row><cell>שיטפון דבש</cell><cell>רובח ישבו</cell></row></table><p>מסמך אחר שעוסק בנושא שונה לגמרי ואין לו קשר</p></page></d>"
notes, warnings = compare(write("stranger.xml", stranger), table)
check("an xml of another document is ignored even if its tables look alike", not notes and "ignored" in warnings[0], (notes, warnings))
broken = write("broken.xml", "<document><page>")
notes, warnings = compare(broken)
check("a file that cannot be read is named", not notes and "broken.xml" in warnings[0], warnings)
secret = write("secret.txt", "סודסודי")
evil = write("evil.xml", f'<!DOCTYPE d [<!ENTITY x SYSTEM "file://{secret}">]><d><t>&x;</t></d>')
check("an xml file cannot pull in another file", "סודסודי" not in helper_files.read(evil, 1).text)

# --- completeness: a page pdfium cannot judge is judged by the helper
original = completeness._READERS[".pdf"]
completeness._READERS[".pdf"] = ("page", lambda path: ["\n".join(LINES[:3]), ""])
try:
    before = completeness.measure("x.pdf", RESULT)
    after = completeness.measure("x.pdf", RESULT, {2: "\n".join(LINES[3:])})
    lost = completeness.measure("x.pdf", RESULT, {2: LOST})
finally:
    completeness._READERS[".pdf"] = original
check("without a helper the page stays unchecked", before.unjudged == [2])
check("with a helper it is checked", completeness.judge(after)[0] == "verified", after)
check("and lost text on it is found", completeness.judge(lost) == ("missing", [2]), lost)

# --- the driver
fixture = ROOT / "tests/synthetic_fixtures/hebrew_pointed_chrome_prose.pdf"
run = lambda *args: subprocess.run([sys.executable, "-B", str(ROOT / "engine/convert_driver.py"), *map(str, args)],
                                   capture_output=True, text=True, env={**os.environ, "MARKITDOWN_DIAGNOSTICS": "0"})
alone = json.loads(run(fixture).stdout)
helped = run(fixture, "--helpers", folder / "other.txt")
result = json.loads(helped.stdout or '{"warnings": [], "markdown": ""}')
check("the driver takes helper files and leaves the text alone",
      result["markdown"] == alone["markdown"] and any("other.txt" in w for w in result["warnings"]), helped.stderr[-300:])
own = write("own.txt", alone["markdown"])
result = json.loads(run(fixture, "--helpers", own).stdout or '{"completeness": ""}')
check("a matching helper is named on the completeness line", "own.txt" in result["completeness"], result["completeness"])

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
