#!/usr/bin/env python3
"""
A page for approving the references of page_benchmark.py by eye.

    build/python-runtime/bin/python3 -B tests/page_review.py            # writes review.html
    build/python-runtime/bin/python3 -B tests/page_review.py --approve name1 name2

review.html shows each page beside its reference. It stays in
tests/page_fixtures/ with the pages: they are not ours to publish. The choices
are kept in the browser, and "copy" gives them as text.
"""

import argparse
import html
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from page_benchmark import _DRAFT, _FURNITURE, _ROW, _RULE, PAGES  # noqa: E402

TEMPLATE = """<!doctype html><html lang="he" dir="rtl"><meta charset="utf-8"><title>אישור תמלולי ייחוס</title>
<style>
body{font:16px/1.6 -apple-system,"Arial Hebrew",Arial,sans-serif;margin:0;background:#f4f4f2;color:#222}
header{position:sticky;top:0;background:#fff;border-bottom:1px solid #ccc;padding:10px 20px;z-index:1}
section{display:grid;grid-template-columns:1fr 1fr;gap:16px;margin:20px;padding:16px;background:#fff;border:1px solid #ddd}
section>h2,section>footer{grid-column:1/-1;margin:0}h2{font-size:18px}
img{width:100%;border:1px solid #ddd}article{overflow-x:auto}article p{margin:4px 0}
article table{border-collapse:collapse;margin:8px 0}td{border:1px solid #888;padding:4px 8px;vertical-align:top;min-width:40px;height:22px}
.note{color:#666;font-size:14px}textarea{width:100%;height:56px;font:inherit}label{margin-inline-end:20px}
</style>
<header><b>אישור תמלולי ייחוס</b> · <span id="done"></span> · <button id="copy">העתקת התוצאות</button>
<div class="note">האם התמלול משמאל נאמן לעמוד שמימין: כל הטקסט, הסדר, הטבלאות והרשימות? הטקסט האפור אינו נמדד.</div></header>
@@
<script>
const all=[...document.querySelectorAll('section')],key='page-review';
let state={};try{state=JSON.parse(localStorage[key]||'{}')}catch(e){}
function show(){document.getElementById('done').textContent=Object.values(state).filter(s=>s.v).length+' מתוך '+all.length+' נבדקו'}
all.forEach(s=>{const n=s.id,c=state[n]=state[n]||{};const save=()=>{try{localStorage[key]=JSON.stringify(state)}catch(e){}show()};
s.querySelectorAll('input').forEach(i=>{i.checked=c.v===i.value;i.onchange=()=>{c.v=i.value;save()}});
const t=s.querySelector('textarea');t.value=c.t||'';t.oninput=()=>{c.t=t.value;save()}});
document.getElementById('copy').onclick=async e=>{const text=all.map(s=>{const c=state[s.id];return c.v?s.id+': '+c.v+(c.t?' – '+c.t:''):null}).filter(Boolean).join('\\n');
try{await navigator.clipboard.writeText(text);e.target.textContent='הועתק'}catch(x){prompt('העתיקו את הטקסט:',text)}};show();
</script></html>"""


# A run without Hebrew. An exercise in it reads from left to right, and the
# browser would otherwise put its signs in the order of the Hebrew around it.
_POINT = r"[A-Z]?\([-–−]?[\d.]+ ?, ?[-–−]?[\d.]+\)"
# Without this the sign, which has no direction, moves to the right of its letters.
_ANGLE = r"[∢∠][A-Z]+"
_RUN = re.compile(" ?" + _POINT + "|" + _ANGLE + r"|(?:[A-Za-z0-9_()+–−=×:<>≠/^·.!-]|(?<=\d)[,*](?=\w)| (?=[^א-ת]))+")
_SIGN = re.compile(r"[+=×<>≠^·]|\d:\d|\d/\d|" + _POINT + "|" + _ANGLE)


def inline(text: str) -> str:
    def exercise(run: re.Match) -> str:
        core = run[0].strip(" .:").removeprefix("- ")
        if not _SIGN.search(core):
            return run[0]
        return run[0].replace(core, f"\u2066{core}\u2069", 1)

    text = re.sub(r"<!--(.*?)-->", r"[\1]", text)
    text = "<br>".join(_RUN.sub(exercise, part) for part in text.split("<br>"))
    text = re.sub(r"&lt;br&gt;", "<br>", html.escape(text))
    return re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)


def render(markdown: str) -> str:
    body, _, furniture = markdown.replace(_DRAFT, "").partition(_FURNITURE)
    out, rows = [], []
    for line in [*body.strip().splitlines(), ""]:
        if _ROW.match(line):
            if not _RULE.match(line) or "-" not in line:
                cells = re.split(r"(?<!\\)\|", line.strip()[1:-1])
                rows.append("<tr>" + "".join(f"<td>{inline(c.strip())}</td>" for c in cells) + "</tr>")
            continue
        if rows:
            side = "" if re.search("[א-ת]", "".join(rows)) else ' dir="ltr"'
            out.append(f"<table{side}>" + "".join(rows) + "</table>")
            rows = []
        if heading := re.match(r"(#+)\s+(.*)", line):
            level = min(len(heading[1]) + 2, 6)
            out.append(f"<h{level}>{inline(heading[2])}</h{level}>")
        elif line.startswith("<!--"):
            out.append(f'<p class="note">[{html.escape(line[4:-3].strip())}]</p>')
        elif line.strip():
            # A dash before a number would look like a minus.
            line, listed = re.subn(r"^\s*- ", "• ", line)
            ltr = re.search(r"[^\W_]", line) and not listed and not re.search("[א-ת]| , ", line)
            ltr = ltr or re.match(_POINT, line)
            side = "ltr" if ltr else "rtl"
            out.append(f'<p dir="{side}">{inline(line)}</p>')
    if furniture.strip():
        out.append(f'<p class="note">{html.escape(furniture.strip())}</p>')
    return "\n".join(out)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--approve", nargs="+", metavar="NAME", default=[])
    args = parser.parse_args()
    for name in args.approve:
        path = PAGES / f"{name}.md"
        path.write_text(path.read_text(encoding="utf-8").replace(_DRAFT + "\n", "", 1), encoding="utf-8")
        print(f"approved {name}")
    if args.approve:
        return 0

    import pypdfium2

    images = PAGES / "images"
    images.mkdir(exist_ok=True)
    sections = []
    for reference in sorted(PAGES.glob("*.md")):
        text = reference.read_text(encoding="utf-8")
        if _DRAFT not in text:
            continue
        name = reference.stem
        page = pypdfium2.PdfDocument(str(reference.with_suffix(".pdf")))[0]
        page.render(scale=1100 / page.get_width()).to_pil().convert("RGB").save(images / f"{name}.jpg", quality=80)
        choices = "".join(
            f'<label><input type="radio" name="{name}" value="{v}"> {v}</label>' for v in ("מאושר", "לתקן")
        )
        sections.append(
            f'<section id="{name}"><h2 dir="ltr">{name}</h2><img src="images/{name}.jpg" alt="">'
            f"<article>{render(text)}</article><footer>{choices}"
            f'<textarea placeholder="מה לתקן? (לא חובה)"></textarea></footer></section>'
        )
    target = PAGES / "review.html"
    target.write_text(TEMPLATE.replace("@@", "\n".join(sections)), encoding="utf-8")
    print(f"{target}: {len(sections)} drafts")
    return 0


if __name__ == "__main__":
    sys.exit(main())
