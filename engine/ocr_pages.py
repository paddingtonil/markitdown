"""
Page-level checks around Indra OCR, run in the OCR worker of convert_driver.py.

Indra returns a confidence for every line, and its Markdown drops it. Three
faults of real books are visible only there or in the line boxes:

1. A page read the wrong way round. An upright form was turned by 180 degrees
   and came out as 1,400 Latin "words"; a page with an upright title above a
   sideways newspaper article stayed unturned and lost the whole article.
   `read_page` re-reads a page of low confidence at the other rotations.
2. Newspaper columns taken for a table, with the columns' lines interleaved row
   by row. `_column_text` writes them column after column.
3. An ornament between paragraphs read as a heading such as "80".

Tables drawn with rules are put together again from their cells (ocr_tables.py),
exercises in columns from their digits (ocr_sums.py), and exercises along a
line from the shapes of their numbers and signs (ocr_exercises.py).

Confidence says nothing about text that was never seen. Where the scan has a
hidden text layer, `read_pdf` also compares each page with it (second_reading.py)
and reads a page that lost text again.
"""

import re
import statistics

import ocr_exercises
import ocr_fractions
import ocr_sums
import ocr_tables
import ocr_tilted
import progress
import second_reading

# Character-weighted line confidence: 0.81 or more on every correctly read
# dense text page of the book this was measured on, 0.29 and 0.64 on the two
# read the wrong way round. Sparse pages need a stricter threshold: a title,
# short form or small table can be badly read without ever reaching 20 lines.
_RETRY_BELOW = 0.75
_DOUBTFUL_BELOW = 0.7
_SPARSE_RETRY_BELOW = 0.85
_SPARSE_DOUBTFUL_BELOW = 0.8
_DENSE_PAGE_LINES = 20
_SURE_LINE = 0.85
# Another rotation has to read clearly more than the one Indra chose.
_TURN_GAIN = 1.5

_LETTER = re.compile(r"[^\W\d_]")
_HEBREW = re.compile(r"[א-ת]")
_WORD = re.compile(r"[^\W\d_]{2,}")
_TABLE = re.compile(r"<table>.*?</table>", re.DOTALL)


def mean_confidence(page) -> float:
    """Line confidence weighted by how much text the line contributes.

    An unweighted mean lets several short, confidently-read labels hide one
    long paragraph that OCR read badly. Empty lines get weight one so a page
    made mostly of failed detections still scores poorly.
    """
    if not page.lines:
        return 1.0
    weights = [max(1, len(line.text.strip())) for line in page.lines]
    weighted = sum(
        line.conf * weight for line, weight in zip(page.lines, weights)
    )
    return weighted / sum(weights)


def _confidence_threshold(page, dense: float, sparse: float) -> float:
    return dense if len(page.lines) >= _DENSE_PAGE_LINES else sparse


def should_retry(page) -> bool:
    """Whether trying the other page rotations is worth the OCR cost."""
    return bool(page.lines) and mean_confidence(page) < _confidence_threshold(
        page, _RETRY_BELOW, _SPARSE_RETRY_BELOW
    )


def is_doubtful(page) -> bool:
    """True when detected text was read with unacceptably low confidence."""
    return bool(page.lines) and mean_confidence(page) < _confidence_threshold(
        page, _DOUBTFUL_BELOW, _SPARSE_DOUBTFUL_BELOW
    )


def _sure_letters(page) -> int:
    # An exercise is read only the right way up, and on a page of handwriting it
    # may be all that is sure.
    exercises = getattr(page, "exercises", None)
    return sum(
        len(_LETTER.findall(line.text)) for line in page.lines if line.conf >= _SURE_LINE
    ) + sum(4 * len(re.findall(r"\d", text)) for _box, text, _mark in (exercises[0] if exercises else ()))


def _turned(gray, quarter_turns: int):
    import numpy as np

    return np.ascontiguousarray(np.rot90(gray, -quarter_turns))


_recorder: ocr_tables.Recorder | None = None


def _read(ocr, gray, *options):
    """(page, the tables Indra wrote in it)."""
    if _recorder is not None:
        _recorder.tables = []
    page = ocr(gray, *options)
    if hasattr(ocr, "fractions"):
        page.fractions = ocr.fractions.reading
    if hasattr(ocr, "exercises"):
        page.exercises = ocr.exercises.reading()
    if hasattr(ocr, "tilted"):
        page.marks = ocr.tilted.table  # a page is tried at several turns
    return page, _recorder.tables if _recorder is not None else []


def _without_sums(ocr, gray, page, tables: list) -> tuple:
    """
    (page, its tables, the exercises in columns, whether one was seen). The page
    is read again without the exercises that could be laid out: their digits are
    spread over its paragraphs and tables, and cannot be taken out of the text.
    """
    try:
        found, rest, left = ocr_sums.lift(gray, page.lines)
        reader = getattr(ocr, "fractions", None)
        if left and reader is not None and page.fractions.written:
            # A step of a long division, `5` over its rule and `2` below, was
            # read as the fraction 5/2.
            scale, reader.scale = reader.scale, None
            try:
                plain, _ = _read(ocr, gray, False)
            finally:
                reader.scale = scale
            other = ocr_sums.lift(gray, plain.lines)
            if len(other[0]) > len(found):
                found, rest, left = other
        if not found:
            return page, tables, [], left
        again, its_tables = _read(ocr, rest, False)
    except Exception:
        return page, tables, [], False  # The page itself was read.

    def letters(lines) -> int:
        return sum(len(_LETTER.findall(line.text)) for line in lines)

    if letters(again.lines) < 0.95 * letters(page.lines):
        return page, tables, [], True
    return again, its_tables, found, True


# Whether the page `read_page` read last has an exercise in columns.
last_page_has_sums = [False]


def read_page(ocr, gray, turn: int | None = None) -> tuple[str, bool]:
    """(Markdown, doubtful) of one page image, read the right way round, or
    turned by `turn` quarter turns when that is given."""
    last_page_has_sums[0] = False
    if turn is not None:
        page, tables = _read(ocr, _turned(gray, turn), False)
    else:
        page, tables = _read(ocr, gray)
        turn = (page.rotation // 90) % 4
        if should_retry(page):
            best, best_turn, score = (page, tables), turn, _TURN_GAIN * _sure_letters(page)
            for other in range(4):
                if other == turn:
                    continue
                candidate = _read(ocr, _turned(gray, other), False)
                if _sure_letters(candidate[0]) > score:
                    best, best_turn, score = candidate, other, _sure_letters(candidate[0])
            (page, tables), turn = best, best_turn
    if hasattr(ocr, "fractions"):
        ocr.fractions.reading = page.fractions

    unsure = is_doubtful(page)
    first = page
    page, tables, sums, last_page_has_sums[0] = _without_sums(ocr, _turned(gray, turn), page, tables)
    if hasattr(ocr, "fractions"):
        ocr.fractions.reading = page.fractions
    markdown = page.markdown or ""
    if tables:
        markdown = ocr_tables.rebuild(_turned(gray, turn), page, tables, markdown)
    if hasattr(ocr, "exercises"):
        markdown = ocr.exercises.restore(markdown, page.exercises)
    markdown = _drop_ornament_headings(markdown, page.lines)
    if "<table>" in markdown:
        markdown = _untangle_columns(ocr, _turned(gray, turn), page, markdown)
    if hasattr(ocr, "tilted"):
        markdown = ocr_tilted.keep_titles(markdown, page.blocks)
        markdown = ocr.tilted.restore(markdown, page.marks)
    if sums:
        markdown = ocr_sums.keep_labels(ocr_sums.insert(markdown, page, sums), page, first)
    if turn:
        # The book's own title and introduction stay upright above an article
        # printed sideways; the turned reading cannot see them.
        upright = _upright_lines(ocr(gray, False), markdown)
        markdown = "\n\n".join(upright + [markdown])
        if hasattr(ocr, "fractions"):
            ocr.fractions.reading = page.fractions
    if hasattr(ocr, "exercises"):
        # The doubts are those of the reading that was kept, not of the last turn tried.
        ocr.exercises.unsure = list(page.exercises[1])
    if hasattr(ocr, "tilted"):
        markdown = ocr.tilted.show_marks(markdown)
    return markdown, unsure


# Pages of the last `read_pdf` that show more stacked fractions than were read.
lost_fractions: set[int] = set()
# Its pages with an exercise that was not read the same way twice.
unsure_exercises: set[int] = set()
_WRITTEN_FRACTION = re.compile(r"\d\s*[/\u2044]\s*\d|\\frac|[\u00bc-\u00be\u2150-\u215e]")


def _upright_lines(page, markdown: str) -> list[str]:
    present = {row.lstrip("#").strip() for row in markdown.splitlines()}
    return [
        line.text.strip()
        for line in page.lines
        if line.conf >= _SURE_LINE
        and _WORD.search(line.text)
        and (len(_WORD.findall(line.text)) >= 2 or _HEBREW.search(line.text))
        and line.text.strip() not in present
    ]


def _drop_ornament_headings(markdown: str, lines) -> str:
    """Removes headings of at most three characters, none of them Hebrew, that
    Indra itself was unsure of: a printer's ornament, not a title."""
    confidence = {line.text.strip(): line.conf for line in lines}

    def is_ornament(row: str) -> bool:
        match = re.match(r"^#{1,6} +(.*)$", row)
        if not match:
            return False
        title = match.group(1).strip()
        return (
            len(re.findall(r"\w", title)) <= 3
            and not _HEBREW.search(title)
            and confidence.get(title, 1.0) < 0.9
        )

    kept = [row for row in markdown.split("\n") if not is_ornament(row)]
    return re.sub(r"\n{3,}", "\n\n", "\n".join(kept)).strip()


def _untangle_columns(ocr, gray, page, markdown: str) -> str:
    """Replaces each `<table>` that is really newspaper columns by their text."""
    blocks = [b for b in page.blocks if b["label"] == "Table"]

    def words(text: str) -> set[str]:
        return set(_WORD.findall(re.sub(r"<[^>]+>", " ", text)))

    def replace(match: re.Match) -> str:
        own = words(match.group(0))
        if not own or not blocks:
            return match.group(0)
        block = max(blocks, key=lambda b: len(own & words(b.get("text") or "")))
        return _column_text(ocr, gray, page.lines, block["bbox"]) or match.group(0)

    return _TABLE.sub(replace, markdown)


def column_grid(boxes: list, texts: list[str]) -> list[tuple[float, float]] | None:
    """
    The columns (left, right) of a block of newspaper text, or None when the
    lines do not form one. Newspaper columns all have the same width and the
    same gap, and most lines fill their column; the columns of a table have the
    widths their contents need, and cells shorter than a line of prose.
    """
    if len(boxes) < 30:
        return None
    widths = [b[2] - b[0] for b in boxes]
    # The width shared by most lines.
    width = max(widths, key=lambda w: (sum(abs(v - w) <= 0.05 * w for v in widths), -w))
    width = statistics.median(w for w in widths if abs(w - width) <= 0.05 * width)
    full = [i for i, w in enumerate(widths) if abs(w - width) <= 0.08 * width]
    if len(full) < 20 or statistics.median(len(texts[i]) for i in full) < 20:
        return None
    # An edge is where several lines begin or end: a stray mark beside the
    # article, or one line that sticks out, must not move it.
    long = [b for b, w in zip(boxes, widths) if w >= 0.92 * width]

    def shared(edges: list[float]) -> list[float]:
        return [e for e in edges if sum(abs(e - o) <= 0.03 * width for o in edges) >= 3]

    left = min(shared([b[0] for b in long]), default=0)
    right = max(shared([b[2] for b in long]), default=0)
    count = int((right - left) / width)
    if count < 3:
        return None
    gap = (right - left - count * width) / (count - 1)
    if not 0 < gap <= 0.2 * width:
        return None
    columns = [(left + i * (width + gap), left + i * (width + gap) + width) for i in range(count)]
    aligned = sum(min(abs(boxes[i][0] - c[0]) for c in columns) <= 0.12 * width for i in full)
    return columns if aligned >= 0.8 * len(full) else None


def _blank_at(gray, box, x0: float, x1: float) -> float | None:
    """Middle of the widest empty strip of the line `box` between x0 and x1."""
    crop = gray[int(box[1]) : int(box[3]) + 1, int(x0) : int(x1) + 1]
    if crop.size == 0:
        return None
    empty = crop.min(axis=0) > 0.6 * float(crop.max())
    best = start = 0
    middle = None
    for x, blank in enumerate([*empty, False]):
        if not blank:
            if x - start > best:
                best, middle = x - start, x0 + (start + x) / 2
            start = x + 1
    return middle if best >= 5 else None


def _column_text(ocr, gray, lines, bbox) -> str | None:
    import numpy as np
    from indra_ocr.rtl import flip

    x0, y0, x1, y1 = bbox
    inside = [
        line
        for line in lines
        if line.text.strip()
        and x0 - 5 <= (line.box[0] + line.box[2]) / 2 <= x1 + 5
        and y0 - 5 <= (line.box[1] + line.box[3]) / 2 <= y1 + 5
    ]
    columns = column_grid([line.box for line in inside], [line.text for line in inside])
    if not columns:
        return None
    width = columns[0][1] - columns[0][0]
    gap = columns[1][0] - columns[0][1]

    def column_of(box) -> int:
        middle = (box[0] + box[2]) / 2
        return min(range(len(columns)), key=lambda i: abs(sum(columns[i]) / 2 - middle))

    placed: list[tuple[int, list, str]] = []
    pieces: list[list] = []
    for line in inside:
        box = line.box
        cuts = []
        for (_, end), (begin, _) in zip(columns, columns[1:]):
            if box[0] < end - 0.1 * width and box[2] > begin + 0.1 * width:
                cut = _blank_at(gray, box, end - gap, begin + gap)
                if cut is not None:
                    cuts.append(cut)
        if not cuts:
            placed.append((column_of(box), box, line.text.strip()))
            continue
        edges = [box[0], *cuts, box[2]]
        pieces += [[a, box[1], b, box[3]] for a, b in zip(edges, edges[1:]) if b - a > 8]
    if pieces:
        read = ocr.recognize(gray, np.asarray(pieces, np.float32))
        for box, (text, _conf, _tokens) in zip(pieces, read):
            if text.strip():
                # `recognize` returns Hebrew in visual order.
                placed.append((column_of(box), box, flip(text).strip()))

    everything = " ".join(text for _, _, text in placed)
    rtl = len(_HEBREW.findall(everything)) > 0.5 * len(_LETTER.findall(everything))
    order = range(len(columns))
    out = []
    for index in reversed(order) if rtl else order:
        paragraph: list[str] = []
        for _, box, text in sorted(
            (p for p in placed if p[0] == index), key=lambda p: p[1][1] + p[1][3]
        ):
            paragraph.append(text)
            if text.endswith((".", "!", "?")) and box[2] - box[0] < 0.8 * width:
                out.append(" ".join(paragraph))
                paragraph = []
        if paragraph:
            out.append(" ".join(paragraph))
    return "\n\n".join(out)


# 1-based pages of the PDF `read_pdf` read last that have such an exercise.
sum_pages: set[int] = set()
# Its slides with lettering that could not be read, and was left out.
left_out: set[int] = set()


def read_pdf(
    converter, path: str, page_numbers: list[int] | None = None, pictures_only: bool = False,
    slides: bool = False,
) -> tuple[list[str], list[int], list[str]]:
    """(Markdown per page, numbers of the doubtful pages, hidden text per page)
    of a PDF. The hidden text is [] when there is none to be trusted. A page that
    fails comes back empty and doubtful; it does not end the document.
    `pictures_only` reads what stands in the pages' pictures, and not the text
    that the PDF holds itself (picture_text.py). `slides` is for slides that are
    pictures, where lines lean every way (ocr_tilted.py)."""
    import pypdfium2
    from indra_ocr.document import _render

    global _recorder
    if _recorder is None:
        _recorder = ocr_tables.Recorder()
        _recorder.install()

    # Under the other two: they paint over the page, and it reads what they leave.
    tilted = ocr_tilted.Reader(converter.ocr) if slides else None
    fractions = ocr_fractions.Reader(converter.ocr)
    exercises = ocr_exercises.Reader(converter.ocr)

    def image(index: int):
        page = document[index]
        fractions.scale = exercises.scale = converter.page_scale(page)
        drawn = _render(page, fractions.scale)
        if pictures_only:
            import picture_text

            drawn = picture_text.only_pictures(page, drawn, fractions.scale)
        return drawn

    sum_pages.clear()
    left_out.clear()
    pages: list[str] = []
    layers: list[str] = []
    doubtful: set[int] = set()
    document = pypdfium2.PdfDocument(path)
    selected = (
        [number - 1 for number in page_numbers if 1 <= number <= len(document)]
        if page_numbers is not None
        else list(range(len(document)))
    )
    lost_fractions.clear()
    unsure_exercises.clear()
    progress.update(0, len(selected))
    try:
        for done, index in enumerate(selected, start=1):
            try:
                layers.append(document[index].get_textpage().get_text_range())
            except Exception:
                layers.append("")
            try:
                markdown, unsure = read_page(converter.ocr, image(index))
                written = len(_WRITTEN_FRACTION.findall(markdown))
                if fractions.reading.unsure or fractions.reading.shown > written:
                    lost_fractions.add(index + 1)
                if exercises.unsure:
                    unsure_exercises.add(index + 1)
                if tilted is not None and tilted.left_out:
                    left_out.add(index + 1)
            except Exception:
                markdown, unsure = "", True
            if last_page_has_sums[0]:
                sum_pages.add(index + 1)
            pages.append(markdown)
            if unsure:
                doubtful.add(index + 1)
            progress.update(done, len(selected))
        # A sample is not a page-aligned second reading of the whole PDF.
        # Its hidden text is returned for display-font repair, but the
        # full-document lost-page retry below must not index it by PDF page.
        if page_numbers is not None:
            return pages, sorted(doubtful), layers
        if not second_reading.is_trusted(layers, pages):
            return pages, sorted(doubtful), []
        _reread_lost_pages(converter.ocr, image, pages, layers, doubtful)
    finally:
        document.close()
    return pages, sorted(doubtful), layers


def _reread_lost_pages(ocr, image, pages: list[str], layers: list[str], doubtful: set[int]) -> None:
    """Reads each page that lost text at all four rotations and keeps, in place,
    the reading that misses the fewest words of the hidden text."""
    for match in second_reading.compare(layers, pages):
        if not match.lost_text:
            continue
        index = match.number - 1
        theirs = second_reading.words(layers[index])
        fewest = (theirs - second_reading.words(pages[index])).total()
        for turn in range(4):
            try:
                markdown, unsure = read_page(ocr, image(index), turn)
            except Exception:
                continue
            missing = (theirs - second_reading.words(markdown)).total()
            if missing < fewest:
                fewest, pages[index] = missing, markdown
                (doubtful.add if unsure else doubtful.discard)(match.number)
                (sum_pages.add if last_page_has_sums[0] else sum_pages.discard)(match.number)
