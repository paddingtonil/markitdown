#!/usr/bin/env python3
"""
Checks for engine/pdf_extras.py: links and code blocks restored into Markdown.

    build/python-runtime/bin/python3 tests/pdf_extras_test.py
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "engine"))

import pdf_extras as extras

BLOCK = (
    "# Skill: Pronunciation Coach for Learners\n"
    "## Role\n"
    "You are an encouraging, precise speech coach for adult learners.\n"
    "\n"
    "## Rules\n"
    "1. Drop the r after vowels (`car`), and keep it before vowels."
)
# What an engine makes of it: one paragraph, then a stray list item.
FLAT = (
    "Use this:\n\n"
    "markdown # Skill: Pronunciation Coach for Learners ## Role You are an "
    "encouraging, precise speech coach for adult learners. ## Rules\n\n"
    "- 1. Drop the r after vowels (`car`), and keep it before vowels.\n\n"
    "Use code with caution.\n"
)


def test_flattened_block_becomes_one_fence() -> None:
    out = extras._fence_block(FLAT, BLOCK)
    assert f"```markdown\n{BLOCK}\n```" in out, out
    assert out.startswith("Use this:\n\n```"), out
    assert out.endswith("```\n\nUse code with caution.\n") or out.endswith(
        "```\n\nUse code with caution."
    ), out


def test_block_that_does_not_match_is_left_alone() -> None:
    text = "An unrelated paragraph about something else entirely.\n"
    assert extras._fence_block(text, BLOCK) == text


def test_link_wraps_the_matching_words() -> None:
    out = extras._add_links(
        "Use Fastio today. See also Fastio .\n",
        [("See also ", "Fastio", "https://example.com/a(1)")],
    )
    assert out == "Use Fastio today. See also [Fastio](https://example.com/a%281%29) .\n", out


def test_repeated_links_follow_reading_order() -> None:
    out = extras._add_links(
        "One Fastio\n\nTwo Fastio\n",
        [("", "Fastio", "https://a.example"), ("", "Fastio", "https://b.example")],
    )
    assert out == "One [Fastio](https://a.example)\n\nTwo [Fastio](https://b.example)\n", out


def test_escaped_ampersand_and_trailing_bracket() -> None:
    out = extras._add_links(
        "- UK &amp; US Coach (new)\n", [("", "UK & US Coach (new)", "https://a.example")]
    )
    assert out == "- [UK &amp; US Coach (new)](https://a.example)\n", out


def test_unmatched_link_is_listed_not_lost() -> None:
    out = extras._add_links("Nothing here.\n", [("", "Missing", "https://a.example")])
    assert "- Missing: <https://a.example>" in out, out


def test_links_are_not_written_inside_code() -> None:
    out = extras._add_links("```\nFastio\n```\n", [("", "Fastio", "https://a.example")])
    assert out.startswith("```\nFastio\n```"), out
    assert "- Fastio: <https://a.example>" in out, out


def test_mono_inside_prose_is_not_code() -> None:
    def chars(text: str, font: str) -> list[dict]:
        return [{"text": c, "fontname": font} for c in text]

    assert extras._is_code_line(chars("x = 1", "ABC+DejaVuSansMono"))
    assert not extras._is_code_line(
        chars("call ", "ArialMT") + chars("run()", "Courier")
    )
    assert not extras._is_code_line(chars("Greetings", "MonotypeCorsiva"))


def test_page_footer_does_not_split_a_block() -> None:
    def line(text: str, font: str, top: float, page: int, in_margin=False) -> dict:
        chars = [
            {"text": c, "fontname": font, "x0": 6.0 * i, "x1": 6.0 * i + 6}
            for i, c in enumerate(text)
        ]
        return dict(chars=chars, x0=0.0, top=top, page=page, in_margin=in_margin)

    prose = [line("Ordinary prose line.", "Arial", 100 + 14 * i, 0) for i in range(3)]
    first = [line("one two", "Mono", 700, 0), line("three four", "Mono", 714, 0)]
    footer = [line("1/2", "Arial", 820, 0, in_margin=True)]
    second = [line("five six", "Mono", 46, 1)]
    blocks = extras._find_code_blocks([prose + first + footer, second])
    assert blocks == ["one two\nthree four\nfive six"], blocks


def test_unmatched_hebrew_is_not_written_backwards() -> None:
    out = extras._add_links("Nothing.\n", [("", "םולש", "https://a.example")])
    assert "- <https://a.example>" in out and "םולש" not in out, out


def test_wrapped_line_is_rejoined() -> None:
    previous = "then give a concrete physical tip (tongue height, jaw drop) without"
    assert extras._is_soft_wrap(previous, "jargon. Then stop.", 71)
    assert extras._is_soft_wrap("x" * 66, "/æ/).", 71)


def test_deliberate_breaks_are_kept() -> None:
    full = "y" * 70
    for line in ("## Rules", "- item", "2. item", "   indented text", ""):
        assert not extras._is_soft_wrap(full, line, 71), line
    assert not extras._is_soft_wrap("Short line.", "Next line", 71)
    assert not extras._is_soft_wrap("## " + full, "text under a heading", 73)
    assert not extras._is_soft_wrap("call(" + full + ");", "next", 77)
    assert not extras._is_soft_wrap("a = 1", "total = compute()", 18)


if __name__ == "__main__":
    failed = 0
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            try:
                test()
                print(f"PASS {name}")
            except Exception as exc:
                failed += 1
                print(f"FAIL {name}: {exc!r}"[:600])
    sys.exit(1 if failed else 0)
