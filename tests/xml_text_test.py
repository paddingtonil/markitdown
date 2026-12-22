#!/usr/bin/env python3
"""Tests for XML files converted on their own (engine/xml_text.py).
Usage: PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/xml_text_test.py"""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
folder = Path(tempfile.mkdtemp(dir=os.environ.get("TMPDIR")))
failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


def convert(name, xml):
    path = folder / name
    path.write_text(xml, encoding="utf-8")
    done = subprocess.run([sys.executable, "-B", str(ROOT / "engine/convert_driver.py"), str(path)],
                          capture_output=True, text=True, env={**os.environ, "MARKITDOWN_DIAGNOSTICS": "0"})
    return json.loads(done.stdout) if done.stdout else {"markdown": "", "warnings": [done.stderr[-200:]], "completeness": ""}


def cells(line):
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def table(rows):
    return "<table>" + "".join("<row>" + "".join(f"<cell>{c}</cell>" for c in row) + "</row>" for row in rows) + "</table>"


ROWS = [["סיבה", "תוצאה"], ["גשם חזק ירד היום", "הרחובות בעיר (הגדולה) הוצפו מים"], ["חום כבד", "השדות של הכפרים יבשים"]]

out = convert("short.xml", "<a><b>שלום</b></a>")
check("a very short xml converts", "שלום" in out["markdown"], out)
out = convert("doc.xml", f"<document><page/><page><h2>כותרת</h2><p>פסקה <b>ראשו</b>נה</p>{table(ROWS)}<p>סוף</p></page></document>")
text = out["markdown"]
check("no tags are left", "<" not in text, text)
check("a heading, and a partly bold word in one piece", "## כותרת" in text and "פסקה ראשונה" in text, text)
lines = [line for line in text.splitlines() if line.startswith("|")]
check("a table becomes a Markdown table in its own order", len(lines) == 4 and cells(lines[0]) == ROWS[0] and cells(lines[2]) == ROWS[1], text)
check("the order of the file is kept", text.index("ראשונה") < text.index("סיבה") < text.index("סוף"), text)
check("its words are checked", "Completeness checked" in out["completeness"], out["completeness"])

backwards = [[cell[::-1] for cell in reversed(row)] for row in ROWS]
out = convert("backwards.xml", f"<document><page>{table(backwards)}</page></document>")
lines = [line for line in out["markdown"].splitlines() if line.startswith("|")]
check("backwards Hebrew is turned around, columns too", len(lines) == 4 and [cells(l) for l in (lines[0], *lines[2:])] == ROWS, out["markdown"])
check("and the user is told", any("backwards" in w for w in out["warnings"]), out["warnings"])
check("and asked to review it, since the order of lines is a guess", out.get("needs_confirmation") is True, out)
check("and it is still checked", "Completeness checked" in out["completeness"], out["completeness"])

out = convert("settings.xml", '<config><server port="8080">main</server><limit value="5"/></config>')
check("a data file keeps its names and values, as code", 'port="8080"' in out["markdown"] and "```xml" in out["markdown"], out["markdown"])
out = convert("feed.xml", '<?xml version="1.0"?><rss version="2.0"><channel><title>News feed</title><item><title>First</title><description>Body text</description></item></channel></rss>')
check("a feed is still read as a feed", "First" in out["markdown"] and "<item>" not in out["markdown"] and "```" not in out["markdown"], out["markdown"])
out = convert("lost.xml", "<document><table>" + "מילים שעומדות בתוך טבלה אבל מחוץ לכל תא ולכן עלולות ללכת לאיבוד " + "<row><cell>א ב</cell><cell>גד</cell></row></table></document>")
check("text beside the cells of a table is not lost", "לאיבוד" in out["markdown"], out)
(folder / "secret.txt").write_text("סודסודי")
out = convert("evil.xml", f'<!DOCTYPE d [<!ENTITY x SYSTEM "file://{folder}/secret.txt">]><document><p>טקסט &x;</p></document>')
check("an xml file cannot pull in another file", "סודסודי" not in out["markdown"], out["markdown"])

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
