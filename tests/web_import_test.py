#!/usr/bin/env python3
"""
Tests for engine/web_import.py. Serves fixture pages from a throwaway local
HTTP server, so nothing leaves the machine.

Usage: build/python-runtime/bin/python3 tests/web_import_test.py
"""
import gzip
import json
import os
import subprocess
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engine"))
sys.path.insert(0, str(ROOT / "engine" / "vendor" / "markitdown" / "src"))
import web_import as w  # noqa: E402

HEB = "<!doctype html><html lang=he dir=rtl><head><meta charset=utf-8><title>שלום עולם</title></head><body><nav>תפריט ראשי</nav><main><h1>כותרת</h1><p>זהו <b>טקסט</b> בעברית.</p><a href='/en'>English</a></main><footer>זכויות</footer></body></html>"
EN = "<html><head><title>English</title></head><body><article><h2>Hello</h2><ul><li>one</li><li>two</li></ul></article></body></html>"
WIN1255 = "<html><head><meta http-equiv='Content-Type' content='text/html; charset=windows-1255'><title>ישן</title></head><body><p>שלום</p></body></html>".encode("windows-1255")

def sitemap(*locs, index=False):
    tag = "sitemap" if index else "url"
    root = "sitemapindex" if index else "urlset"
    body = "".join(f"<{tag}><loc>{l}</loc></{tag}>" for l in locs)
    return f'<?xml version="1.0"?><{root} xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">{body}</{root}>'.encode()

DOCS = "<html><head><title>Docs</title></head><body><main><p>text</p><a href='/files/a.pdf'>a</a> <a href='b.docx#x'>b</a> <a href='http://cdn.invalid/c.xlsx'>c</a> <a href='/he'>page</a> <a href='/files/a.pdf'>dup</a></main></body></html>"
PARTIAL = "<html><body><main><p>short</p></main><div><p>" + "תוכן חשוב מחוץ לאזור הראשי. " * 30 + "</p></div></body></html>"

SPA = "<html><head><title>SPA</title></head><body><main><h1>Unit</h1><p>static text</p><app-verses></app-verses><app-chapter-info></app-chapter-info><my-icon><img src='x.png'></my-icon></main></body></html>"

SHELL = "<html><head><title>Shell</title></head><body><div id='root'></div><script src='app.js'></script></body></html>"
RENDERED_SPA = "<html><head><title>SPA</title></head><body><main><h1>Unit</h1><p>static text</p><app-chapter-info><p>תקציר הפרק: ברכת הכוהנים.</p></app-chapter-info></main></body></html>"
RENDERED_SHELL = "<html><head><title>Shell</title></head><body><div id='root'><h1>Built</h1><p>" + "טקסט שנבנה בדפדפן. " * 20 + "</p></div></body></html>"

def route(path, base):
    routes = {
        "/he": (200, "text/html; charset=utf-8", HEB.encode()),
        "/en": (200, "text/html", EN.encode()),
        "/old": (200, "text/html", WIN1255),
        "/docs/index": (200, "text/html", DOCS.encode()),
        "/partial": (200, "text/html; charset=utf-8", PARTIAL.encode()),
        "/shell": (200, "text/html", SHELL.encode()),
        "/spa": (200, "text/html", SPA.encode()),
        "/pdf": (200, "application/pdf", b"%PDF-1.4"),
        "/robots.txt": (200, "text/plain", b"User-agent: *\nDisallow: /private\n"),
        "/private": (200, "text/html", EN.encode()),
        "/sm.xml": (200, "application/xml", sitemap(base + "/he", base + "/en", "http://other.invalid/x")),
        "/idx.xml": (200, "application/xml", sitemap(base + "/sm1.xml", index=True)),
        "/sm1.xml": (200, "application/xml", sitemap(base + "/old", base + "/he")),
        "/sm.gz": (200, "application/gzip", gzip.compress(sitemap(base + "/en"))),
        "/evil.xml": (200, "application/xml", b'<!DOCTYPE x [<!ENTITY a "b">]><urlset><url><loc>&a;</loc></url></urlset>'),
    }
    return routes.get(path, (404, "text/plain", b"no"))

class Handler(BaseHTTPRequestHandler):
    hits: list = []
    def log_message(self, *a): pass
    def do_GET(self):
        Handler.hits.append(self.path)
        code, ctype, body = route(self.path, f"http://127.0.0.1:{self.server.server_port}")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.end_headers()
        self.wfile.write(body)

failures = []
def check(name, cond, detail=""):
    print(("PASS" if cond else "FAIL"), name, "" if cond else detail)
    if not cond: failures.append(name)

import urllib.error, urllib.parse
try:
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    B = f"http://127.0.0.1:{server.server_port}"
    REAL_SERVER = True
except PermissionError:
    # Sandbox without local port binding: replace only the transport.
    print("NOTE: cannot bind a local port; using a fake transport (urllib itself is NOT exercised)")
    server, B, REAL_SERVER = None, "http://127.0.0.1:9", False
    def fake_fetch(url):
        if not w._is_web_url(url):
            raise ValueError("only http and https addresses can be imported")
        parts = urllib.parse.urlsplit(url)
        Handler.hits.append(parts.path)
        code, ctype, body = route(parts.path, B)
        if code != 200:
            raise urllib.error.HTTPError(url, code, "x", {}, None)
        charset = ctype.partition('charset=')[2] or None
        return body, ctype.split(';')[0].strip(), charset
    w._fetch = fake_fetch
tmp = tempfile.mkdtemp()
def out(n): return os.path.join(tmp, n)

# --- pure functions
urls, kids = w.parse_sitemap(sitemap("http://a/1", "http://a/2"))
check("urlset parsed", urls == ["http://a/1", "http://a/2"] and not kids)
urls, kids = w.parse_sitemap(sitemap("http://a/s.xml", index=True))
check("sitemapindex parsed", kids == ["http://a/s.xml"] and not urls)
check("gzip sitemap", w.parse_sitemap(gzip.compress(sitemap("http://a/1")))[0] == ["http://a/1"])
for bad, label in ((b"<html/>", "non-sitemap"), (b"<<<", "broken xml"), (b'<!DOCTYPE x [<!ENTITY a "b">]><urlset/>', "DOCTYPE")):
    try: w.parse_sitemap(bad); check(f"rejects {label}", False)
    except ValueError: check(f"rejects {label}", True)

taken = set()
a = w.url_to_filename("https://a.com/blog/post-1/", taken)
b = w.url_to_filename("https://a.com/blog/post-1", taken)
c = w.url_to_filename("https://a.com/%D7%A9%D7%9C%D7%95%D7%9D.html", taken)
check("filename readable", a == "a.com-blog-post-1.md", a)
check("filename collision gets suffix", b == "a.com-blog-post-1-2.md", b)
check("hebrew url kept", c == "a.com-שלום.md", c)
check("filename has no separators", "/" not in w.url_to_filename("https://a.com/x?y=a/b", set()))

md, title = w.html_to_markdown(HEB)
check("main content only", "כותרת" in md and "תפריט" not in md and "זכויות" not in md, md)
check("title extracted", title == "שלום עולם", title)
check("inline formatting", "**טקסט**" in md, md)

# --- end to end
r = w.import_pages([B + "/he", B + "/en", B + "/he#frag"], out("a"), delay=0)
check("fragment de-duplicated, 2 written", r["written"] == 2 and len(r["pages"]) == 2, r)
files = sorted(os.listdir(out("a")))
check("index.md written", "index.md" in files and len(files) == 3, files)
text = Path(out("a"), r["pages"][0]["file"]).read_text(encoding="utf-8")
check("front matter has source", text.startswith("---\n") and f'source: "{B}/he"' in text and "title: \"שלום עולם\"" in text, text[:200])

r = w.import_pages([B + "/old"], out("b"), delay=0)
text = Path(out("b"), r["pages"][0]["file"]).read_text(encoding="utf-8")
check("windows-1255 page decoded", "שלום" in text, text)

r = w.import_pages([B + "/pdf", B + "/nope", "file:///etc/passwd", "ftp://x/y"], out("c"), delay=0)
st = [p["status"] for p in r["pages"]]
check("non-html skipped, 404/file/ftp failed", st == ["skipped", "failed", "failed", "failed"], r["pages"])
check("file:// never fetched", not any("passwd" in h for h in Handler.hits))

Handler.hits.clear()
r = w.import_pages([B + "/private"], out("d"), delay=0)
check("robots.txt honored", r["pages"][0]["status"] == "skipped" and "/private" not in Handler.hits, r)
r = w.import_pages([B + "/private"], out("e"), delay=0, respect_robots=False)
check("--ignore-robots", r["pages"][0]["status"] == "ok", r)

# --- linked documents, single-file mode, main-area fallback, UTF-8 output
r = w.import_pages([B + "/docs/index", B + "/he"], out("f"), delay=0)
got = [(l["url"], l["from_page"]) for l in r["linked_files"]]
check("linked documents reported once, absolute, no fragment",
      got == [(B + "/files/a.pdf", B + "/docs/index"), (B + "/docs/b.docx", B + "/docs/index"), ("http://cdn.invalid/c.xlsx", B + "/docs/index")], got)
r = w.import_pages([B + "/pdf"], out("g"), delay=0)
check("a directly given PDF url is reported as a linked document", [l["url"] for l in r["linked_files"]] == [B + "/pdf"], r["linked_files"])

r = w.import_pages([B + "/he", B + "/en", B + "/nope"], out("h"), delay=0, single_file="my site.md")
names = sorted(os.listdir(out("h")))
check("single mode writes one file, no index", names == ["my site.md"], names)
doc = Path(out("h"), "my site.md").read_text(encoding="utf-8")
check("single file has contents list and both pages",
      "1. שלום עולם" in doc and "2. English" in doc and "## 2. English" in doc and f"Source: {B}/en" in doc and "כותרת" in doc, doc[:300])
check("single mode records the file", {p["file"] for p in r["pages"] if p["status"] == "ok"} == {"my site.md"}, r["pages"])

r = w.import_pages([B + "/partial"], out("i"), delay=0)
doc = Path(out("i"), r["pages"][0]["file"]).read_text(encoding="utf-8")
check("content outside <main> is not lost", "תוכן חשוב" in doc and "main-content" in r["pages"][0]["note"], r["pages"][0])

page_file = next(n for n in sorted(os.listdir(out("b"))) if n != "index.md")
raw = Path(out("b"), page_file).read_bytes()
raw.decode("utf-8")
check("output is UTF-8 without BOM even from a windows-1255 source", not raw.startswith(b"\xef\xbb\xbf") and "שלום".encode("utf-8") in raw)

# --- rendering with a browser (a fake one: the real Chrome is never started here)
w._BROWSER_CANDIDATES = ()
os.environ.pop("MARKITDOWN_BROWSER", None)
FAKE_LOG = os.path.join(tmp, "fake-browser.log")
fake = os.path.join(tmp, "fake-browser")
Path(fake).write_text(f"""#!{sys.executable}
import os, sys
url = sys.argv[-1]
with open({FAKE_LOG!r}, "a") as log:
    log.write(" ".join(sys.argv[1:]) + "\\n")
if os.environ.get("FAKE_FAIL"):
    sys.exit(1)
pages = {{"/spa": {RENDERED_SPA!r}, "/shell": {RENDERED_SHELL!r}}}
sys.stdout.write(pages.get("/" + url.split("/", 3)[3], "<html><body>other</body></html>"))
""")
os.chmod(fake, 0o755)
def calls():
    return Path(FAKE_LOG).read_text().splitlines() if os.path.exists(FAKE_LOG) else []
def reset():
    if os.path.exists(FAKE_LOG): os.remove(FAKE_LOG)

reset()
r = w.import_pages([B + "/spa"], out("k"), delay=0, browser=fake)
pg = r["pages"][0]
text = Path(out("k"), pg["file"]).read_text(encoding="utf-8")
check("auto: unfinished page is rendered and the built content is kept",
      pg["rendered"] and "תקציר הפרק" in text and "<app-" not in pg["note"] and "built by the page" in pg["note"], (pg, text[:200]))
args = calls()[0] if calls() else ""
check("browser gets headless flags, a throwaway profile, and the url last",
      "--headless" in args and "--dump-dom" in args and "--user-data-dir=" in args and args.endswith("/spa"), args)
profile = next((a.split("=", 1)[1] for a in args.split() if a.startswith("--user-data-dir=")), "")
check("throwaway profile is removed afterwards", profile and not os.path.exists(profile), profile)

reset()
r = w.import_pages([B + "/he"], out("l"), delay=0, browser=fake)
check("auto: a finished page is not rendered", calls() == [] and not r["pages"][0]["rendered"], calls())

reset()
r = w.import_pages([B + "/shell"], out("m"), delay=0, browser=fake)
check("auto: an empty script-built shell is rendered instead of skipped", r["pages"][0]["status"] == "ok" and r["pages"][0]["rendered"], r["pages"][0])

reset()
r = w.import_pages([B + "/spa"], out("n"), delay=0, browser=fake, render="never")
check("never: browser not used, placeholders still reported", calls() == [] and "<app-chapter-info>" in r["pages"][0]["note"], r["pages"][0])

reset()
w.import_pages([B + "/en"], out("o"), delay=0, browser=fake, render="always")
check("always: even a finished page is rendered", len(calls()) == 1, calls())

r = w.import_pages([B + "/spa"], out("p"), delay=0)
check("auto without any browser: static page kept, user told", r["pages"][0]["status"] == "ok" and "no Chrome/Edge found" in r["pages"][0]["note"], r["pages"][0])

os.environ["FAKE_FAIL"] = "1"
r = w.import_pages([B + "/spa"], out("q"), delay=0, browser=fake)
del os.environ["FAKE_FAIL"]
check("browser failure falls back to the static page with a note",
      r["pages"][0]["status"] == "ok" and not r["pages"][0]["rendered"] and "rendering it in a browser failed" in r["pages"][0]["note"], r["pages"][0])

# --- content the browser would fill in (Angular/web components)
r = w.import_pages([B + "/spa", B + "/he"], out("j"), delay=0, render="never")
spa, plain = r["pages"]
check("empty JS placeholders are reported, page still saved",
      spa["status"] == "ok" and "<app-verses>" in spa["note"] and "<app-chapter-info>" in spa["note"] and "<my-icon>" not in spa["note"], spa)
check("normal pages get no placeholder note", plain["note"] == "", plain)

# --- sitemap collection
urls, notes = w.collect_sitemap_urls(B + "/sm.xml", any_host=False)
check("off-host sitemap urls dropped", urls == [B + "/he", B + "/en"] and notes, (urls, notes))
urls, _ = w.collect_sitemap_urls(B + "/idx.xml", any_host=False)
check("sitemap index followed", urls == [B + "/old", B + "/he"], urls)
urls, _ = w.collect_sitemap_urls(B + "/sm.gz", any_host=False)
check("remote gz sitemap", urls == [B + "/en"], urls)
urls, notes = w.collect_sitemap_urls(B + "/evil.xml", any_host=False)
check("DOCTYPE sitemap refused with note", urls == [] and notes, notes)

# local sitemap file: no host restriction (the user's own file)
local = out("local.xml"); Path(local).write_bytes(sitemap(B + "/he", B + "/en"))
urls, _ = w.collect_sitemap_urls(local, any_host=False)
check("local sitemap file", len(urls) == 2, urls)

# --- CLI (needs the real server: it runs in a child process)
if REAL_SERVER:
  pass
  proc = subprocess.run([sys.executable, str(ROOT / "engine/web_import.py"), "--out", out("cli"), "--sitemap", local, "--limit", "1", "--delay", "0"], capture_output=True, text=True)
  data = json.loads(proc.stdout) if proc.stdout else {}
  check("CLI json + limit", proc.returncode == 0 and data.get("written") == 1, proc.stderr[-300:])
  proc = subprocess.run([sys.executable, str(ROOT / "engine/web_import.py"), "--out", out("none")], capture_output=True, text=True)
  check("CLI without input exits 2", proc.returncode == 2)


if server: server.shutdown()
print(f"\n{len(failures)} failure(s)" if failures else "\nall passed")
sys.exit(1 if failures else 0)
