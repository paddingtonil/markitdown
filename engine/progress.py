#!/usr/bin/env python3
"""
How far a PDF conversion has come, for the app's progress bar.

Off unless MARKITDOWN_PROGRESS=1. Then the driver writes lines like this one to
stderr (stdout carries only the result):

    @progress {"stage": "ocr", "page": 12, "pages": 128, "fraction": 0.41, "seconds_left": 95}

`seconds_left` is null until enough pages were read to judge by. No file name or
text is ever in these lines.

The route is decided along the way: page images are read only if the text turns
out to be damaged. So there is a plan of the steps still expected, each with a
usual cost, and it changes when a step is added. The bar never goes back: the
share of it still empty shrinks as the expected work left shrinks, and when work
is added, the empty share simply stands for more work.

A worker process (docling, Indra) knows only its own pages. It writes
"<done> <total>" to the pipe in MARKITDOWN_PROGRESS_FD and the driver, which
knows the plan, turns that into an event.
"""

from __future__ import annotations

import json
import os
import time

PREFIX = "@progress "

# Usual seconds for (starting the step, one page), measured on a MacBook Air.
# Only the proportions matter much: the pace of this conversion corrects them.
_COSTS = {
    "text": (0.5, 0.35),
    "sample": (3.0, 2.0),
    "layout": (12.0, 4.0),
    "ocr": (3.0, 2.0),
    "links": (0.0, 0.15),
    "pictures": (0.0, 0.1),
}
_SAMPLE_PAGES = 10
# No time is given before this many pages and seconds.
_MIN_PAGES = 3
_MIN_SECONDS = 4.0
# The usual cost counts as much as this many pages of the running step.
_PRIOR_PAGES = 2
_MIN_INTERVAL = 0.2


class Plan:
    """The steps of one conversion and how much of them is behind us."""

    def __init__(self, steps: list[tuple[str, int]], clock=time.monotonic):
        self._clock = clock
        self._started = clock()
        self._waiting = list(steps)
        self._stage: str | None = None
        self._done = self._total = 0
        self._stage_started = self._pages_started = self._started
        self._spent = 0.0  # usual cost of the finished steps
        self._real = 0.0  # what they really took
        self._pages_read = 0
        self.fraction = 0.0
        self._left = self._work_left()

    def start(self, stage: str, total: int) -> None:
        """Begins `stage`. One that is not in the plan is work nobody expected."""
        self.finish()
        for position, (name, _pages) in enumerate(self._waiting):
            if name == stage:
                del self._waiting[position]
                break
        self._stage, self._done, self._total = stage, 0, max(1, total)
        self._stage_started = self._pages_started = self._clock()
        self._advance()

    def update(self, done: int, total: int | None = None) -> None:
        if self._stage is None:
            return
        if total:
            self._total = total
        done = min(max(done, 0), self._total)
        if done == 0:
            self._pages_started = self._clock()  # the models are loaded
        self._pages_read += max(0, done - self._done)
        self._done = done
        self._advance()

    def finish(self) -> None:
        """Ends the running step, whether or not it reached its last page."""
        if self._stage is None:
            return
        setup, page = _COSTS[self._stage]
        self._spent += setup + page * self._done
        self._real += self._clock() - self._stage_started
        self._stage = None
        self._advance()

    def expect(self, steps: list[tuple[str, int]]) -> None:
        """More steps are now likely. Said early, the bar leaves room for them."""
        self._waiting = steps + self._waiting
        self._advance()

    def drop(self, stage: str) -> None:
        """`stage` will not be needed after all."""
        self._waiting = [step for step in self._waiting if step[0] != stage]
        self._advance()

    def _work_left(self) -> float:
        left = sum(_COSTS[n][0] + _COSTS[n][1] * pages for n, pages in self._waiting)
        if self._stage is not None:
            setup, page = _COSTS[self._stage]
            left += page * (self._total - self._done) + (0 if self._done else setup)
        return left

    def _advance(self) -> None:
        left = self._work_left()
        if 0 <= left < self._left:
            self.fraction = 1 - (1 - self.fraction) * left / self._left
        self._left = left

    def seconds_left(self) -> float | None:
        now = self._clock()
        if self._pages_read < _MIN_PAGES or now - self._started < _MIN_SECONDS:
            return None
        spent, real = self._spent, self._real
        seconds = 0.0
        if self._stage is not None:
            _setup, usual = _COSTS[self._stage]
            if self._done:
                took = now - self._pages_started
                spent += usual * self._done
                real += took
            speed = real / spent if spent else 1.0
            pace = (
                (now - self._pages_started if self._done else 0.0)
                + _PRIOR_PAGES * usual * speed
            ) / (self._done + _PRIOR_PAGES)
            seconds += pace * (self._total - self._done)
        speed = real / spent if spent else 1.0
        waiting = sum(_COSTS[n][0] + _COSTS[n][1] * pages for n, pages in self._waiting)
        return seconds + waiting * speed

    def event(self) -> dict:
        left = self.seconds_left()
        return {
            "stage": self._stage,
            "page": min(self._done + 1, self._total),
            "pages": self._total,
            # Whole only when the result is there, which the app sees by itself.
            "fraction": round(min(self.fraction, 0.99), 4),
            "seconds_left": None if left is None else round(left),
        }


_plan: Plan | None = None
_last_written = 0.0


def enabled() -> bool:
    return os.environ.get("MARKITDOWN_PROGRESS") == "1"


def begin(pages: int, layout: bool) -> None:
    """Sets the plan for a PDF of `pages` pages; `layout`: docling reads it."""
    global _plan
    if not enabled() or pages < 1:
        return
    reading = (
        [("layout", pages)]
        if layout
        else [("text", pages), ("sample", min(pages, _SAMPLE_PAGES))]
    )
    _plan = Plan(reading + [("links", pages), ("pictures", pages)])


def start(stage: str, total: int | None = None) -> None:
    if _plan is not None:
        if total is None:
            total = next((n for name, n in _plan._waiting if name == stage), 1)
        _plan.start(stage, total)
        _write(force=True)


def finish() -> None:
    if _plan is not None:
        _plan.finish()


def expect_repair(attempts: int) -> None:
    """The text looks damaged: up to `attempts` more readings of it, and then
    probably the page images. `drop` what turns out not to be needed."""
    if _plan is not None:
        pages = next((n for name, n in _plan._waiting if name == "links"), 1)
        _plan.expect([("text", pages)] * attempts + [("ocr", pages)])


def drop(stage: str) -> None:
    if _plan is not None:
        _plan.drop(stage)


def update(done: int, total: int | None = None) -> None:
    """`done` pages of the running step are finished."""
    pipe = os.environ.get("MARKITDOWN_PROGRESS_FD")
    if pipe:
        try:
            os.write(int(pipe), f"{done} {total or 0}\n".encode())
        except (OSError, ValueError):
            pass
    elif _plan is not None:
        _plan.update(done, total)
        _write()


def track(stage: str, pages):
    """Goes over `pages` (a sequence), reporting each as a page of `stage`."""
    start(stage, len(pages))
    for number, page in enumerate(pages):
        yield page
        update(number + 1)
    finish()


def follow(pipe: int) -> None:
    """Driver side of a worker's pipe: reports its pages until it closes."""
    with os.fdopen(pipe, "r") as lines:
        for line in lines:
            try:
                done, total = map(int, line.split())
            except ValueError:
                continue
            update(done, total)


def _write(force: bool = False) -> None:
    global _last_written
    now = time.monotonic()
    if not force and now - _last_written < _MIN_INTERVAL:
        return
    _last_written = now
    try:
        # One write, straight to the file descriptor: never half a line.
        os.write(2, (PREFIX + json.dumps(_plan.event()) + "\n").encode())
    except OSError:
        pass
