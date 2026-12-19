#!/usr/bin/env python3
"""Document-construction metrics for a PDF conversion (dev tool).

Usage: python3 tests/quality_metrics.py <pdf> [markdown-file]
Without a markdown file it runs the dev engine (build/python-runtime + engine/).
Reports word recall against the PDF's own text layer (pdftotext) and structure
defects: bare page-number headings, repeated running lines, reversed brackets,
mostly-empty table rows, headings count.
"""
import collections, json, re, subprocess, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

def norm(s):
    s = re.sub(r"[֑-ׇ‎‏‪-‮]", "", s)
    return re.findall(r"[א-תA-Za-z0-9]+", s)

def convert(pdf):
    p = subprocess.run([str(ROOT / "build/python-runtime/bin/python3"), str(ROOT / "engine/convert_driver.py"), pdf],
                       capture_output=True, text=True, timeout=900)
    d = json.loads(p.stdout)
    return d["markdown"], d

def pages_text(pdf):
    n = int(re.search(r"Pages:\s+(\d+)", subprocess.run(["pdfinfo", pdf], capture_output=True, text=True).stdout).group(1))
    return [subprocess.run(["pdftotext", "-f", str(i), "-l", str(i), pdf, "-"], capture_output=True, text=True).stdout
            for i in range(1, n + 1)]

def metrics(pdf, md):
    pages = pages_text(pdf)
    src = [w for t in pages for w in norm(t)]
    have = collections.Counter(norm(md)); found = 0
    for w in src:
        if have[w] > 0:
            have[w] -= 1; found += 1
    big = lambda ws: collections.Counter(zip(ws, ws[1:]))
    ob = big(norm(md)); weak = []
    for i, t in enumerate(pages, 1):
        b = big(norm(t)); tot = sum(b.values())
        if tot and 100 * sum(min(c, ob[k]) for k, c in b.items()) / tot < 50:
            weak.append(i)
    lines = md.splitlines()
    rep = collections.Counter(l.strip() for l in lines if 3 <= len(l.strip()) <= 60 and not l.startswith(("|", "#")))
    return {
        "source_words": len(src),
        "word_recall_pct": round(100 * found / max(1, len(src)), 1),
        "weak_pages(<50% bigram)": weak,
        "headings": sum(bool(re.match(r"#+ ", l)) for l in lines),
        "page_number_headings": sum(bool(re.match(r"#+ \d{1,4}$", l)) for l in lines),
        "lines_repeated>=8x": sum(1 for c in rep.values() if c >= 8),
        "reversed_brackets": sum(bool(re.search(r"\)[A-Za-z0-9 ,.]+\(", l)) for l in lines),
        "table_rows_3+_empty": sum(1 for l in lines if l.startswith("|") and sum(1 for c in l.split("|")[1:-1] if not c.strip()) >= 3),
    }

if __name__ == "__main__":
    pdf = sys.argv[1]
    md = Path(sys.argv[2]).read_text(encoding="utf-8") if len(sys.argv) > 2 else convert(pdf)[0]
    if len(sys.argv) <= 2:
        Path(sys.argv[1]).with_suffix(".quality.md").write_text(md, encoding="utf-8") if False else None
    print(json.dumps(metrics(pdf, md), ensure_ascii=False, indent=1))
