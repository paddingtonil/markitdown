import re
import markdownify

from typing import Any, Optional
from urllib.parse import quote, urlparse, urlunparse

_PERCENT_ENCODED_OCTET = re.compile(r"%[0-9A-Fa-f]{2}")


def _quote_path_preserving_percent_encoded_octets(path: str) -> str:
    """Quote a URL path while preserving existing %HH byte encodings."""
    parts: list[str] = []
    last_end = 0

    for match in _PERCENT_ENCODED_OCTET.finditer(path):
        parts.append(quote(path[last_end : match.start()]))
        parts.append(match.group(0))
        last_end = match.end()

    parts.append(quote(path[last_end:]))
    return "".join(parts)


def _in_table_cell(kwargs: dict) -> bool:
    parent_tags = kwargs.get("parent_tags") or ()
    return ("td" in parent_tags or "th" in parent_tags) and "_noformat" not in parent_tags


def _keeping_blank(convert):
    """Wrap an inline converter so that formatted whitespace stays whitespace.
    markdownify drops an element with nothing but spaces in it, and Word often
    gives the space between two words a formatting of its own. A line break at the
    edge of the formatted text was dropped too, and joined the words around it."""

    def implementation(self, el, text, *args, **kwargs):
        if not text.strip():
            return text
        inner = text.strip()
        start, _, end = text.partition(inner)
        start, end = (edge if "\n" in edge else "" for edge in (start, end))
        text = text[len(start) : len(text) - len(end)]
        return start + convert(self, el, text, *args, **kwargs) + end

    return implementation


class _CustomMarkdownify(markdownify.MarkdownConverter):
    """
    A custom version of markdownify's MarkdownConverter. Changes include:

    - Altering the default heading style to use '#', '##', etc.
    - Removing javascript hyperlinks.
    - Truncating images with large data:uri sources.
    - Ensuring URIs are properly escaped, and do not conflict with Markdown syntax
    """

    def __init__(self, **options: Any):
        options["heading_style"] = options.get("heading_style", markdownify.ATX)
        options["keep_data_uris"] = options.get("keep_data_uris", False)
        # Explicitly cast options to the expected type if necessary
        super().__init__(**options)

    def convert_hn(
        self,
        n: int,
        el: Any,
        text: str,
        convert_as_inline: Optional[bool] = False,
        **kwargs,
    ) -> str:
        """Same as usual, but be sure to start with a new line"""
        if not convert_as_inline:
            if not re.search(r"^\n", text):
                return "\n" + super().convert_hn(n, el, text, convert_as_inline)  # type: ignore

        return super().convert_hn(n, el, text, convert_as_inline)  # type: ignore

    def convert_a(
        self,
        el: Any,
        text: str,
        convert_as_inline: Optional[bool] = False,
        **kwargs,
    ):
        """Same as usual converter, but removes JavaScript links and escapes URIs."""
        if not text.strip():
            return text

        prefix, suffix, text = markdownify.chomp(text)  # type: ignore
        if not text:
            return ""

        if el.find_parent("pre") is not None:
            return text

        href = el.get("href")
        title = el.get("title")

        # Escape URIs and skip non-http or file schemes
        if href:
            try:
                parsed_url = urlparse(href)  # type: ignore
                if parsed_url.scheme and parsed_url.scheme.lower() not in ["http", "https", "file"]:  # type: ignore
                    return "%s%s%s" % (prefix, text, suffix)
                href = urlunparse(
                    parsed_url._replace(
                        path=_quote_path_preserving_percent_encoded_octets(
                            parsed_url.path
                        )
                    )
                )  # type: ignore
            except ValueError:  # It's not clear if this ever gets thrown
                return "%s%s%s" % (prefix, text, suffix)

        # For the replacement see #29: text nodes underscores are escaped
        if (
            self.options["autolinks"]
            and text.replace(r"\_", "_") == href
            and not title
            and not self.options["default_title"]
        ):
            # Shortcut syntax
            return "<%s>" % href
        if self.options["default_title"] and not title:
            title = href
        title_part = ' "%s"' % title.replace('"', r"\"") if title else ""
        return (
            "%s[%s](%s%s)%s" % (prefix, text, href, title_part, suffix)
            if href
            else text
        )

    def convert_img(
        self,
        el: Any,
        text: str,
        convert_as_inline: Optional[bool] = False,
        **kwargs,
    ) -> str:
        """Same as usual converter, but removes data URIs"""

        alt = el.attrs.get("alt", None) or ""
        src = el.attrs.get("src", None) or ""
        data_src = el.attrs.get("data-src", None) or ""
        # Lazy-loading libraries commonly leave a tiny placeholder data URI in
        # src and put the real image in data-src. Prefer data-src when src
        # isn't a usable URL, so the placeholder doesn't win over actual
        # content. When keep_data_uris is set the caller explicitly wants the
        # embedded bytes, so a data URI in src is left alone.
        if data_src and (
            not src
            or (src[:5].lower() == "data:" and not self.options["keep_data_uris"])
        ):
            src = data_src
        title = el.attrs.get("title", None) or ""
        title_part = ' "%s"' % title.replace('"', r"\"") if title else ""
        # Remove all line breaks from alt
        alt = alt.replace("\n", " ")
        if (
            convert_as_inline
            and el.parent.name not in self.options["keep_inline_images_in"]
        ):
            return alt

        # Remove dataURIs
        if src[:5].lower() == "data:" and not self.options["keep_data_uris"]:
            src = src.split(",")[0] + "..."

        return "![%s](%s%s)" % (alt, src, title_part)

    def convert_input(
        self,
        el: Any,
        text: str,
        convert_as_inline: Optional[bool] = False,
        **kwargs,
    ) -> str:
        """Convert checkboxes to Markdown [x]/[ ] syntax."""

        if el.get("type") == "checkbox":
            return "[x] " if el.has_attr("checked") else "[ ] "
        return ""

    def convert_u(
        self,
        el: Any,
        text: str,
        convert_as_inline: Optional[bool] = False,
        **kwargs,
    ) -> str:
        if not text.strip():
            return text

        prefix, suffix, text = markdownify.chomp(text)  # type: ignore
        if not text:
            return ""
        return f"{prefix}<u>{text}</u>{suffix}"

    convert_a = _keeping_blank(convert_a)
    convert_u = _keeping_blank(convert_u)

    def convert_p(self, el: Any, text: str, *args, **kwargs) -> str:
        """Inside a table cell, end the paragraph with a newline that
        convert_td turns into <br>; markdownify would end it with a space."""
        if _in_table_cell(kwargs):
            text = text.strip()
            return "\n%s\n" % text if text else ""
        return super().convert_p(el, text, *args, **kwargs)  # type: ignore

    def convert_br(self, el: Any, text: str, *args, **kwargs) -> str:
        if _in_table_cell(kwargs):
            return "\n" + text
        return super().convert_br(el, text, *args, **kwargs)  # type: ignore

    def convert_td(self, el: Any, text: str, *args, **kwargs) -> str:
        """Same as usual, but paragraphs and line breaks inside the cell are
        kept apart as <br> instead of being run together with spaces."""
        text = re.sub(r"\s*\n\s*", "<br>", text.strip())
        return super().convert_td(el, text, *args, **kwargs)  # type: ignore

    def convert_th(self, el: Any, text: str, *args, **kwargs) -> str:
        text = re.sub(r"\s*\n\s*", "<br>", text.strip())
        return super().convert_th(el, text, *args, **kwargs)  # type: ignore

    def convert_strike(self, el: Any, text: str, *args, **kwargs) -> str:
        """Obsolete <strike> is still in the wild; treat it like <s>/<del>."""
        return self.convert_s(el, text, *args, **kwargs)  # type: ignore

    convert_b = convert_strong = _keeping_blank(markdownify.MarkdownConverter.convert_b)
    convert_em = convert_i = _keeping_blank(markdownify.MarkdownConverter.convert_em)
    convert_s = convert_del = _keeping_blank(markdownify.MarkdownConverter.convert_del)
    convert_sub = _keeping_blank(markdownify.MarkdownConverter.convert_sub)
    convert_sup = _keeping_blank(markdownify.MarkdownConverter.convert_sup)

    def convert_soup(self, soup: Any) -> str:
        return super().convert_soup(soup)  # type: ignore
