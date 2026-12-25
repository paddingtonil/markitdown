#!/usr/bin/env python3
"""Tests for spaces that Word stores inside formatting (a bold space between two
words) and for words that formatting splits in two.
Usage: build/python-runtime/bin/python3 tests/inline_space_test.py"""
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
import completeness  # noqa: E402
from markitdown.converters._markdownify import _CustomMarkdownify  # noqa: E402

failures = []


def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond:
        failures.append(name)


def markdown(html):
    return _CustomMarkdownify().convert(html).strip()


# A space that carries formatting of its own must still separate the words.
for tag in ["strong", "b", "em", "i", "u", "s", "del", "sup", "sub"]:
    got = markdown(f"<p>להיכנס<{tag}> </{tag}>לאתר</p>")
    check(f"space inside <{tag}> is kept", got == "להיכנס לאתר", repr(got))
got = markdown('<p>להיכנס<a href="https://example.org"> </a>לאתר</p>')
check("space inside a link is kept", got == "להיכנס לאתר", repr(got))
# So must a line break at the edge of the formatted text.
for tag in ["strong", "em", "s", "sup", "u"]:
    for html in (f"<{tag}>כיתה ז<br/></{tag}>הנושאים", f"כיתה ז<{tag}><br/>הנושאים</{tag}>"):
        got = markdown(f"<p>{html}</p>")
        check(f"line break inside <{tag}> is kept", got.count("\n") == 1, repr(got))
got = markdown('<p><a href="https://example.org">כיתה ז<br/></a>הנושאים</p>')
check("line break inside a link is kept", got.count("\n") == 1 and "](https://example.org)" in got, repr(got))
check("empty formatting adds nothing", markdown("<p>אב<strong></strong>גד</p>") == "אבגד")
check("bold words still marked", markdown("<p>א <strong>במבט </strong>ב</p>") == "א **במבט** ב")


def lost(source, converted):
    """Source words that the completeness check does not find."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "source.html"
        path.write_text(f"<html><body><p>{source}</p></body></html>", encoding="utf-8")
        return completeness.measure(str(path), converted).missing


FILL = "אחת שתיים שלוש ארבע חמש "
check("word split by bold is found", lost(FILL + "למשימת", FILL + "ל**משימת**") == 0)
check("word split by underline is found", lost(FILL + "מדעי", FILL + "<u>מד</u>עי") == 0)
check("glued words are still reported", lost(FILL + "להיכנס לאתר", FILL + "להיכנסלאתר") == 2)
check("literal asterisk still separates words", lost(FILL + "אב*גד", FILL + "אב\\*גד") == 0)

print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
