#!/usr/bin/env python3
"""
Imports web pages as Markdown files.

Usage:
    python web_import.py --out DIR [--sitemap FILE_OR_URL] [--urls FILE]
                         [--limit N] [--delay SECONDS] [--ignore-robots]
                         [--any-host] [URL ...]

Pages come from three places, combined and de-duplicated in this order:
URLs given on the command line, a text file with one URL per line (`--urls`,
blank lines and `#` comments ignored), and an XML sitemap (`--sitemap`, a
local file or a URL; sitemap indexes and `.gz` sitemaps are followed).

Each page that is HTML becomes one `.md` file in DIR (the page's main content,
not its menus), starting with a small front matter block holding the title and
source URL. `index.md` in DIR lists everything written. A single JSON object
is printed to stdout:
    {"out_dir": ..., "written": N, "failed": N, "skipped": N,
     "pages": [{"url", "file", "title", "status", "note"}, ...]}
where `status` is "ok", "failed" or "skipped". Progress goes to stderr.

Safety and manners:
  * Only http/https URLs are fetched (never file:// or anything else).
  * URLs found *inside a sitemap* are fetched only when they are on the same
    host as the sitemap itself (`--any-host` lifts this): a downloaded sitemap
    must not be able to point this machine at other servers, internal ones
    included. URLs the user types or lists themselves are always fetched.
  * robots.txt is honored (`--ignore-robots` lifts this) and requests are
    spaced by `--delay` seconds (default 0.5).
  * Responses are capped at `_MAX_BYTES`.
  * Pages that are assembled by JavaScript (Angular, React, web components)
    are rendered in a headless Chrome/Edge/Chromium when one is installed and
    the downloaded page looks unfinished (`--render auto`, the default;
    `never` turns it off, `always` renders everything). The browser uses a
    throwaway profile, but, like any browser, it runs the page's scripts and
    those may contact the site's own other servers.

This is the only part of the product that uses the network, and only for
URLs the user supplied.
"""

from __future__ import annotations

import argparse
import datetime
import gzip
import io
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
import xml.etree.ElementTree as ET

# See convert_driver.py: markitdown loads onnxruntime, which reports to Microsoft.
os.environ["ORT_DISABLE_TELEMETRY"] = "1"

_USER_AGENT = "MarkItDownMac-WebImport/1.0"
_MAX_BYTES = 20 * 1024 * 1024
_TIMEOUT = 30
_MAX_SITEMAP_DEPTH = 3
_MAX_FILENAME = 120

# Elements that are page furniture rather than content.
_NOISE_TAGS = (
    "script", "style", "noscript", "template", "svg", "iframe",
    "nav", "header", "footer", "aside", "button", "dialog",
)


# ---------------------------------------------------------------- sitemaps

def parse_sitemap(data: bytes) -> tuple[list[str], list[str]]:
    """
    Returns (page_urls, child_sitemap_urls) from sitemap XML. Handles both
    <urlset> and <sitemapindex>, with or without the sitemaps.org namespace,
    and a gzip-compressed document. Raises ValueError for anything else.
    """
    if data[:2] == b"\x1f\x8b":
        try:
            data = gzip.decompress(data)
        except OSError as exc:
            raise ValueError(f"not a valid gzip sitemap: {exc}") from exc
    # A sitemap never needs a DTD. Refusing one up front closes the XML
    # entity-expansion attacks (XXE, "billion laughs") without a dependency.
    if re.search(rb"<!\s*(DOCTYPE|ENTITY)", data[:65536], re.IGNORECASE):
        raise ValueError("sitemaps with a DOCTYPE or entity declarations are refused")
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"not valid XML: {exc}") from exc

    kind = root.tag.rsplit("}", 1)[-1].lower()
    if kind not in ("urlset", "sitemapindex"):
        raise ValueError(f"not a sitemap (root element <{kind}>)")

    locs = []
    for entry in root:
        for child in entry:
            if child.tag.rsplit("}", 1)[-1].lower() == "loc" and child.text:
                locs.append(child.text.strip())
    return (locs, []) if kind == "urlset" else ([], locs)


def _read_url_list(path: str) -> list[str]:
    urls = []
    with open(path, encoding="utf-8-sig") as handle:
        for line in handle:
            line = line.strip()
            if line and not line.startswith("#"):
                urls.append(line)
    return urls


# ----------------------------------------------------------------- fetching

class _NoFileRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if urllib.parse.urlsplit(newurl).scheme not in ("http", "https"):
            raise urllib.error.URLError(f"redirect to a non-web address: {newurl}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


_opener = urllib.request.build_opener(_NoFileRedirect)


def _is_web_url(url: str) -> bool:
    parts = urllib.parse.urlsplit(url)
    return parts.scheme in ("http", "https") and bool(parts.netloc)


def _fetch(url: str) -> tuple[bytes, str, str | None]:
    """Returns (body, content_type_without_params, charset_from_header)."""
    if not _is_web_url(url):
        raise ValueError("only http and https addresses can be imported")
    request = urllib.request.Request(
        url, headers={"User-Agent": _USER_AGENT, "Accept-Encoding": "identity"}
    )
    with _opener.open(request, timeout=_TIMEOUT) as response:
        body = response.read(_MAX_BYTES + 1)
        if len(body) > _MAX_BYTES:
            raise ValueError(f"response larger than {_MAX_BYTES // (1024 * 1024)} MB")
        content_type = response.headers.get_content_type() or ""
        charset = response.headers.get_content_charset()
    return body, content_type, charset


def _load_sitemap_bytes(location: str) -> bytes:
    if _is_web_url(location):
        return _fetch(location)[0]
    with open(location, "rb") as handle:
        return handle.read(_MAX_BYTES)


def collect_sitemap_urls(location: str, any_host: bool) -> tuple[list[str], list[str]]:
    """
    Walks a sitemap (and any child sitemaps) and returns (urls, notes).
    Notes describe anything that had to be dropped, for the report.
    """
    notes: list[str] = []
    urls: list[str] = []
    seen_maps: set[str] = set()
    home_host = urllib.parse.urlsplit(location).netloc.lower() if _is_web_url(location) else None

    def walk(where: str, depth: int) -> None:
        if where in seen_maps:
            return
        seen_maps.add(where)
        try:
            pages, children = parse_sitemap(_load_sitemap_bytes(where))
        except Exception as exc:
            notes.append(f"sitemap {where}: {exc}")
            return
        urls.extend(pages)
        if children and depth >= _MAX_SITEMAP_DEPTH:
            notes.append(f"sitemap {where}: nested sitemaps deeper than {_MAX_SITEMAP_DEPTH} levels ignored")
            return
        for child in children:
            walk(child, depth + 1)

    walk(location, 0)

    if home_host and not any_host:
        kept = [u for u in urls if urllib.parse.urlsplit(u).netloc.lower() == home_host]
        if len(kept) != len(urls):
            notes.append(
                f"{len(urls) - len(kept)} sitemap address(es) on other hosts were not fetched"
            )
        urls = kept
    return urls, notes


# ---------------------------------------------------------------- conversion

def _decode(body: bytes, header_charset: str | None) -> str:
    """Header charset, then <meta charset>, then UTF-8, then Windows-1255 (legacy Hebrew)."""
    candidates = []
    if header_charset:
        candidates.append(header_charset)
    head = body[:4096].decode("ascii", errors="ignore")
    meta = re.search(r"""charset\s*=\s*["']?\s*([\w-]+)""", head, re.IGNORECASE)
    if meta:
        candidates.append(meta.group(1))
    candidates += ["utf-8", "windows-1255"]
    for name in candidates:
        try:
            return body.decode(name)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", errors="replace")


_DOC_EXTENSIONS = (
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".odt", ".ods",
    ".odp", ".rtf", ".csv", ".epub", ".zip",
)
# Below this share of the page's text, a <main>/<article> container is
# assumed to be only part of the content and the whole body is used instead.
_MIN_MAIN_SHARE = 0.5


def _is_document_url(url: str) -> bool:
    return urllib.parse.urlsplit(url).path.lower().endswith(_DOC_EXTENSIONS)


def convert_html(html: str, url: str | None = None) -> dict:
    """
    Returns {"markdown", "title", "links", "note"} for a page. `links` are the
    absolute addresses of documents (PDF, Office, ...) linked from the content.
    """
    from bs4 import BeautifulSoup
    from markitdown.converters import HtmlConverter

    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(" ", strip=True) if soup.title else None

    for tag in soup(list(_NOISE_TAGS)):
        # <form> is deliberately kept: ASP.NET pages wrap the whole body in one.
        tag.decompose()
    for tag in soup.select('[aria-hidden="true"], [hidden], [role="navigation"], [role="banner"]'):
        tag.decompose()

    body = soup.find("body") or soup
    main = soup.find("main") or soup.find("article") or soup.find(attrs={"role": "main"})
    container, note = main or body, ""
    if main is not None:
        whole = len(body.get_text(" ", strip=True))
        if whole > 200 and len(main.get_text(" ", strip=True)) < _MIN_MAIN_SHARE * whole:
            container = body
            note = "the main-content area held under half of the page text, so the whole page body was used"

    links: list[str] = []
    for anchor in container.find_all("a", href=True):
        target = urllib.parse.urljoin(url or "", anchor["href"].strip()).split("#", 1)[0]
        if _is_web_url(target) and _is_document_url(target) and target not in links:
            links.append(target)

    # Pages built with Angular/React/web components ship empty placeholders
    # such as <app-chapter-info></app-chapter-info> and fill them in the
    # browser from an API. That content is not in the downloaded page, so say
    # so rather than let it vanish without a trace.
    placeholders: list[str] = []
    for element in container.find_all(True):
        if (
            "-" in element.name
            and element.name not in placeholders
            and not element.get_text(strip=True)
            and not element.find(["img", "picture", "video", "audio", "svg"])
        ):
            placeholders.append(element.name)
    if placeholders:
        shown = ", ".join(f"<{name}>" for name in placeholders[:6])
        note = (note + "; " if note else "") + (
            "parts of this page are built in the browser by JavaScript and are "
            f"not in the downloaded page, so they are missing here ({shown})"
        )

    markdown = HtmlConverter().convert_string(
        f"<html><body>{container.decode_contents()}</body></html>", url=url
    ).markdown
    markdown = re.sub(r"\n{3,}", "\n\n", markdown).strip()
    return {
        "markdown": markdown,
        "title": title,
        "links": links,
        "note": note,
        "placeholders": placeholders,
        "has_scripts": "<script" in html.lower(),
    }


def html_to_markdown(html: str, url: str | None = None) -> tuple[str, str | None]:
    """Returns (markdown, title) for the page's main content."""
    page = convert_html(html, url)
    return page["markdown"], page["title"]


# ---------------------------------------------------------------- rendering

_BROWSER_CANDIDATES = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Vivaldi.app/Contents/MacOS/Vivaldi",
)
_RENDER_TIMEOUT = 90
# Sites that fill a page in after loading usually do so within a few seconds;
# the browser's virtual clock lets timers run out without waiting that long.
_RENDER_VIRTUAL_MS = 15000
# A page whose converted text is shorter than this, and which carries scripts,
# is assumed to be built by them.
_SPARSE_TEXT = 200


def find_browser(explicit: str | None = None) -> str | None:
    """A Chromium-based browser that can print a page's DOM, or None."""
    for candidate in (explicit, os.environ.get("MARKITDOWN_BROWSER"), *_BROWSER_CANDIDATES):
        if candidate and os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def render_with_browser(url: str, browser: str) -> str | None:
    """
    Loads `url` in a headless browser, lets its scripts run, and returns the
    resulting page (the DOM, not the original download). None on any failure.
    The browser gets a throwaway profile, so nothing of the user's own
    browsing (cookies, logins, extensions) is visible to the page.
    """
    import shutil
    import subprocess
    import tempfile

    if not _is_web_url(url):
        return None
    profile = tempfile.mkdtemp(prefix="web-import-profile-")
    try:
        proc = subprocess.run(
            [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-extensions",
                "--disable-breakpad",
                "--disable-crash-reporter",
                f"--user-data-dir={profile}",
                f"--virtual-time-budget={_RENDER_VIRTUAL_MS}",
                "--dump-dom",
                url,
            ],
            capture_output=True,
            timeout=_RENDER_TIMEOUT,
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            return None
        return proc.stdout.decode("utf-8", errors="replace")
    except Exception:
        return None
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def _front_matter(title: str | None, url: str) -> str:
    def quote(value: str) -> str:
        return json.dumps(value, ensure_ascii=False)

    lines = ["---"]
    if title:
        lines.append(f"title: {quote(title)}")
    lines.append(f"source: {quote(url)}")
    lines.append(f"imported: {datetime.date.today().isoformat()}")
    lines.append("---")
    return "\n".join(lines) + "\n\n"


def url_to_filename(url: str, taken: set[str]) -> str:
    """
    A readable, filesystem-safe `.md` name from host and path
    (https://a.com/blog/post-1/ -> a.com-blog-post-1.md), unique within `taken`.
    Hebrew in URLs is kept (percent-decoded); path separators and anything the
    filesystem dislikes become '-'.
    """
    parts = urllib.parse.urlsplit(url)
    path = urllib.parse.unquote(parts.path).strip("/")
    path = re.sub(r"\.(html?|php|aspx?)$", "", path, flags=re.IGNORECASE)
    stem = f"{parts.netloc}-{path}" if path else parts.netloc
    if parts.query:
        stem += "-" + urllib.parse.unquote(parts.query)
    stem = re.sub(r"[\x00-\x1f/\\:*?\"<>|\s]+", "-", stem)
    stem = re.sub(r"-{2,}", "-", stem).strip("-.") or "page"
    stem = stem[:_MAX_FILENAME].rstrip("-.") or "page"
    name, n = f"{stem}.md", 2
    while name.lower() in taken:
        name = f"{stem}-{n}.md"
        n += 1
    taken.add(name.lower())
    return name


# --------------------------------------------------------------------- main

def import_pages(
    urls: list[str],
    out_dir: str,
    *,
    delay: float = 0.5,
    respect_robots: bool = True,
    limit: int | None = None,
    single_file: str | None = None,
    render: str = "auto",
    browser: str | None = None,
    preface_notes: list[str] | None = None,
) -> dict:
    """
    render: "auto" renders a page in a headless browser only when the downloaded
    page looks unfinished (empty placeholders, or almost no text plus scripts);
    "always" renders every page; "never" uses the download as is.
    """
    os.makedirs(out_dir, exist_ok=True)
    browser_path = None if render == "never" else find_browser(browser)
    ordered: list[str] = []
    seen: set[str] = set()
    for url in urls:
        key = url.split("#", 1)[0]
        if key and key not in seen:
            seen.add(key)
            ordered.append(key)
    if limit is not None:
        ordered = ordered[:limit]

    robots: dict[str, urllib.robotparser.RobotFileParser | None] = {}

    def allowed(url: str) -> bool:
        if not respect_robots:
            return True
        parts = urllib.parse.urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in robots:
            parser = urllib.robotparser.RobotFileParser()
            try:
                body = _fetch(origin + "/robots.txt")[0]
                parser.parse(body.decode("utf-8", errors="ignore").splitlines())
                robots[origin] = parser
            except urllib.error.HTTPError as exc:
                # No robots.txt (404 etc.) means everything is allowed; a
                # 401/403 means the site asked not to be crawled.
                robots[origin] = _DenyAll() if exc.code in (401, 403) else None
            except Exception:
                robots[origin] = None
        parser = robots[origin]
        return True if parser is None else parser.can_fetch(_USER_AGENT, url)

    pages: list[dict] = []
    contents: list[tuple[dict, str]] = []  # (record, markdown) of imported pages
    linked: list[dict] = []
    linked_seen: set[str] = set()

    def add_linked(target: str, source: str | None) -> None:
        if target not in linked_seen:
            linked_seen.add(target)
            linked.append({"url": target, "from_page": source})

    taken = {"index.md"}
    last_request = 0.0

    for position, url in enumerate(ordered, 1):
        record = {"url": url, "file": None, "title": None, "status": "failed", "note": "", "rendered": False}
        pages.append(record)
        print(f"[{position}/{len(ordered)}] {url}", file=sys.stderr, flush=True)
        try:
            if not _is_web_url(url):
                raise ValueError("only http and https addresses can be imported")
            if not allowed(url):
                record["status"], record["note"] = "skipped", "disallowed by the site's robots.txt"
                continue
            wait = delay - (time.monotonic() - last_request)
            if wait > 0 and last_request:
                time.sleep(wait)
            last_request = time.monotonic()
            body, content_type, charset = _fetch(url)
            if content_type not in ("text/html", "application/xhtml+xml", ""):
                record["status"], record["note"] = "skipped", f"not a web page ({content_type})"
                add_linked(url, None)  # a file, not a page: offer it as a document
                continue
            page = convert_html(_decode(body, charset), url)
            unfinished = bool(page["placeholders"]) or (
                len(page["markdown"]) < _SPARSE_TEXT and page["has_scripts"]
            )
            if render == "always" or (render == "auto" and unfinished):
                if browser_path is None:
                    if unfinished:
                        page["note"] = (
                            (page["note"] + "; " if page["note"] else "")
                            + "no Chrome/Edge found to render it"
                        )
                else:
                    rendered_html = render_with_browser(url, browser_path)
                    if rendered_html is None:
                        page["note"] = (
                            (page["note"] + "; " if page["note"] else "")
                            + "rendering it in a browser failed, so only the downloaded page is used"
                        )
                    else:
                        better = convert_html(rendered_html, url)
                        if len(better["markdown"]) >= len(page["markdown"]):
                            page = better
                            record["rendered"] = True
                            page["note"] = (
                                (page["note"] + "; " if page["note"] else "")
                                + "built by the page's scripts in a browser"
                            )
            for target in page["links"]:
                add_linked(target, url)
            if not page["markdown"]:
                record["status"], record["note"] = "skipped", "the page has no text content"
                continue
            record.update(title=page["title"], status="ok", note=page["note"])
            contents.append((record, page["markdown"]))
            if not single_file:
                name = url_to_filename(url, taken)
                with open(os.path.join(out_dir, name), "w", encoding="utf-8") as handle:
                    handle.write(_front_matter(page["title"], url) + page["markdown"] + "\n")
                record["file"] = name
        except Exception as exc:
            record["note"] = str(exc) or exc.__class__.__name__

    if single_file:
        stem = re.sub(r"[\x00-\x1f/\\:*?\"<>|]+", "-", single_file).strip("-. ") or "site"
        stem = stem[:-3] if stem.lower().endswith(".md") else stem
        _write_single(os.path.join(out_dir, stem + ".md"), contents)
        for record, _ in contents:
            record["file"] = stem + ".md"
    else:
        _write_index(out_dir, pages)
    counts = {s: sum(1 for p in pages if p["status"] == s) for s in ("ok", "failed", "skipped")}
    return {
        "out_dir": out_dir,
        "written": counts["ok"],
        "failed": counts["failed"],
        "skipped": counts["skipped"],
        "notes": preface_notes or [],
        "linked_files": linked,
        "pages": pages,
    }


class _DenyAll:
    def can_fetch(self, *_args) -> bool:
        return False


def _write_single(path: str, contents: list[tuple[dict, str]]) -> None:
    """All imported pages in one document: a contents list, then each page."""
    lines = ["# Imported pages", ""]
    for number, (record, _) in enumerate(contents, 1):
        lines.append(f"{number}. {_label(record)}")
    for number, (record, markdown) in enumerate(contents, 1):
        lines += ["", "---", "", f"## {number}. {_label(record)}", "", f"Source: {record['url']}", "", markdown]
    with open(path, "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _label(record: dict) -> str:
    return (record["title"] or record["url"]).replace("\n", " ").strip()


def _write_index(out_dir: str, pages: list[dict]) -> None:
    lines = ["# Imported pages", ""]
    for page in pages:
        if page["status"] == "ok":
            label = (page["title"] or page["url"]).replace("[", "(").replace("]", ")")
            lines.append(f"- [{label}]({urllib.parse.quote(page['file'])}) — {page['url']}")
    problems = [p for p in pages if p["status"] != "ok"]
    if problems:
        lines += ["", "## Not imported", ""]
        lines += [f"- {p['url']} — {p['status']}: {p['note']}" for p in problems]
    with open(os.path.join(out_dir, "index.md"), "w", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Import web pages as Markdown files.")
    parser.add_argument("urls", nargs="*", help="page addresses")
    parser.add_argument("--out", required=True, help="folder for the .md files")
    parser.add_argument("--sitemap", help="sitemap XML: a local file or a URL")
    parser.add_argument("--urls", dest="url_file", help="text file with one address per line")
    parser.add_argument(
        "--single", nargs="?", const="site", metavar="NAME",
        help="write all pages into one NAME.md (default name: site) instead of one file per page",
    )
    parser.add_argument("--limit", type=int, help="import at most this many pages")
    parser.add_argument("--delay", type=float, default=0.5, help="seconds between requests")
    parser.add_argument("--ignore-robots", action="store_true")
    parser.add_argument(
        "--render", choices=["auto", "always", "never"], default="auto",
        help="run a page's scripts in a headless Chrome/Edge: only when the download looks unfinished (auto), always, or never",
    )
    parser.add_argument("--browser", help="path of the Chromium-based browser to render with")
    parser.add_argument("--any-host", action="store_true", help="fetch sitemap addresses on other hosts too")
    args = parser.parse_args(argv)

    urls = list(args.urls)
    notes: list[str] = []
    try:
        if args.url_file:
            urls += _read_url_list(args.url_file)
        if args.sitemap:
            found, sitemap_notes = collect_sitemap_urls(args.sitemap, args.any_host)
            urls += found
            notes += sitemap_notes
    except OSError as exc:
        print(f"Could not read input: {exc}", file=sys.stderr)
        return 1

    if not urls:
        print("No addresses to import. Give URLs, --urls FILE or --sitemap.", file=sys.stderr)
        return 2

    result = import_pages(
        urls,
        args.out,
        delay=args.delay,
        respect_robots=not args.ignore_robots,
        limit=args.limit,
        single_file=args.single,
        render=args.render,
        browser=args.browser,
        preface_notes=notes,
    )
    json.dump(result, sys.stdout, ensure_ascii=False)
    return 0 if result["written"] else 1


if __name__ == "__main__":
    sys.exit(main())
