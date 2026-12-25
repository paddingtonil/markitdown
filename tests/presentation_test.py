#!/usr/bin/env python3
"""
Presentations: text beside equations, and slides that are pictures.

PowerPoint wraps a text box with an equation in mc:AlternateContent, which
python-pptx skips: whole sentences were lost with the fraction in them. A deck
saved as pictures came out as image links with no warning at all.

    PYTHONPATH=engine/vendor/markitdown/src build/python-runtime/bin/python3 -B tests/presentation_test.py
"""
import io
import os
import re
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, os.environ.get("ENGINE_DIR") or str(Path(__file__).resolve().parent.parent / "engine"))

import pptx
from lxml import etree
from PIL import Image
from pptx.util import Inches

import completeness
import convert_driver as driver
from markitdown import MarkItDown

NS = (
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006" '
    'xmlns:a14="http://schemas.microsoft.com/office/drawing/2010/main" '
    'xmlns:p14="http://schemas.microsoft.com/office/powerpoint/2010/main" '
    'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
    'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
    'xmlns:m="http://schemas.openxmlformats.org/officeDocument/2006/math"'
)


def box(body: str, top: int = 0) -> str:
    return (
        '<p:sp><p:nvSpPr><p:cNvPr id="9" name="box"/><p:cNvSpPr txBox="1"/><p:nvPr/></p:nvSpPr>'
        f'<p:spPr><a:xfrm><a:off x="0" y="{top}"/><a:ext cx="900000" cy="900000"/></a:xfrm></p:spPr>'
        f"<p:txBody><a:bodyPr/><a:p>{body}</a:p></p:txBody></p:sp>"
    )


def run(text: str) -> str:
    return f"<a:r><a:t>{text}</a:t></a:r>"


def fraction(top: str, bottom: str) -> str:
    def part(digits: str) -> str:  # PowerPoint can put each digit in a run of its own
        return "".join(f"<m:r><m:t>{d}</m:t></m:r>" for d in digits)

    return (
        f"<a14:m><m:oMath><m:f><m:num>{part(top)}</m:num><m:den>{part(bottom)}</m:den></m:f></m:oMath></a14:m>"
    )


def wrapped(choice: str, fallback: str, needs: str = "a14") -> str:
    return (
        f'<mc:AlternateContent {NS}><mc:Choice Requires="{needs}">{choice}</mc:Choice>'
        f"<mc:Fallback>{fallback}</mc:Fallback></mc:AlternateContent>"
    )


def picture(colour: str = "navy") -> io.BytesIO:
    data = io.BytesIO()
    Image.new("RGB", (80, 60), colour).save(data, "PNG")
    data.seek(0)
    return data


def deck(folder: str, build) -> str:
    presentation = pptx.Presentation()
    build(presentation, lambda: presentation.slides.add_slide(presentation.slide_layouts[6]))
    path = os.path.join(folder, "deck.pptx")
    presentation.save(path)
    return path


def markdown(path: str) -> str:
    return MarkItDown().convert(path).text_content


def test_text_beside_an_equation(folder):
    def build(_p, slide):
        slide().shapes._spTree.append(etree.fromstring(
            wrapped(box(run("נוי חידדה ") + fraction("2", "10") + run(" מהעפרונות")), box(run(" ")))
        ))

    path = deck(folder, build)
    text = markdown(path)
    assert r"נוי חידדה $\frac{2}{10}$ מהעפרונות" in text, text


def test_an_equation_that_cannot_be_converted_keeps_its_parts_apart(folder):
    # A lower limit under anything but a known function is refused by the converter.
    def build(_p, slide):
        slide().shapes._spTree.append(etree.fromstring(wrapped(box(
            "<a14:m><m:oMath><m:limLow><m:e><m:r><m:t>12</m:t></m:r></m:e>"
            "<m:lim><m:r><m:t>34</m:t></m:r></m:lim></m:limLow></m:oMath></a14:m>"
        ), box(run(" ")))))

    text = markdown(deck(folder, build))
    assert "$12 34$" in text, text


def test_wrapped_once_in_order_and_in_groups(folder):
    def build(_p, slide):
        tree = slide().shapes._spTree
        tree.append(etree.fromstring(wrapped(box(run("שני"), top=5000000), box(run("גיבוי")))))
        tree.append(etree.fromstring(wrapped(box(run("ראשון"), top=10), box(run("גיבוי")))))
        tree.append(etree.fromstring(
            f'<p:grpSp {NS}><p:nvGrpSpPr><p:cNvPr id="20" name="g"/><p:cNvGrpSpPr/><p:nvPr/></p:nvGrpSpPr>'
            '<p:grpSpPr><a:xfrm><a:off x="0" y="6000000"/><a:ext cx="9" cy="9"/>'
            '<a:chOff x="0" y="0"/><a:chExt cx="9" cy="9"/></a:xfrm></p:grpSpPr>'
            + wrapped(box(run("בקבוצה")), box(run("גיבוי"))) + "</p:grpSp>"
        ))

    words = re.findall("[א-ת]+", markdown(deck(folder, build)))
    assert words == ["ראשון", "שני", "בקבוצה"], words


def test_unknown_feature_uses_the_fallback(folder):
    def build(_p, slide):
        slide().shapes._spTree.append(etree.fromstring(
            wrapped('<p:contentPart xmlns:r="x"/>', box(run("תחליף לדיו")), needs="p14")
        ))

    assert "תחליף לדיו" in markdown(deck(folder, build))


def test_completeness_reads_equations_and_breaks_as_words(folder):
    # 2 over 10 was looked for as 210, and two words around a line break as one.
    source = (
        f'<x {NS}><a:p>' + run("מספר") + "<a:br/>" + run("הפריט") + run("ים") + fraction("2", "10")
        + run("שלם") + "</a:p></x>"
    )
    found = completeness.words(completeness._xml_paragraphs(source.encode()))
    assert found == ["מספר", "הפריטים", "10", "שלם"], found


def test_slides_that_are_pictures_are_drawn(folder):
    import pypdfium2
    import slide_pictures

    def build(_p, slide):
        slide().shapes.add_textbox(0, 0, Inches(3), Inches(1)).text_frame.text = "שקף עם שלוש מילים ויותר"
        slide().shapes.add_picture(picture(), 0, 0, Inches(10), Inches(7.5))
        slide().shapes.add_picture(picture(), 0, 0, Inches(1), Inches(1))  # a logo
        both = slide().shapes
        both.add_textbox(0, 0, Inches(3), Inches(1)).text_frame.text = "כותרת של שקף עם תמונה"
        both.add_picture(picture(), 0, 0, Inches(10), Inches(7.5))
        # The left half of the slide, on the group's own grid.
        group = slide().shapes.add_group_shape()
        group.shapes.add_picture(picture("red"), 0, 0, Inches(1), Inches(1))
        frame = group._element.grpSpPr.find("{*}xfrm")
        frame.find("{*}ext").set("cx", str(Inches(5)))
        frame.find("{*}ext").set("cy", str(Inches(7.5)))

    target = os.path.join(folder, "slides.pdf")
    assert slide_pictures.draw(deck(folder, build), target) == {2: True, 5: True}
    document = pypdfium2.PdfDocument(target)
    assert len(document) == 2
    page = document[1].render(scale=1).to_pil().convert("RGB")
    left, right = (page.getpixel((page.width * n // 4, page.height // 2)) for n in (1, 3))
    document.close()
    assert left[0] > 200 > 60 > left[1] and min(right) > 240, (left, right)


def test_handwriting_and_undrawable_pictures_are_not_skipped(folder):
    import slide_pictures

    def build(_p, slide):
        strokes = slide().shapes  # every stroke of a pen is a picture of its own
        for n in range(6):
            strokes.add_picture(picture(), Inches(1 + n), Inches(1 + n % 2), Inches(0.3), Inches(0.3))
        slide().shapes.add_picture(picture(), 0, 0, Inches(10), Inches(7.5))

    path = deck(folder, build)
    kept, count = slide_pictures._image, [0]

    def image(shape):  # the picture of the second slide is in a format Pillow lacks
        count[0] += 1
        return kept(shape) if count[0] <= 6 else None

    slide_pictures._image = image
    try:
        assert slide_pictures.draw(path, os.path.join(folder, "slides.pdf")) == {1: True, 2: True}
    finally:
        slide_pictures._image = kept


def read_deck(folder, slides: int, reading):
    """The driver's step for a deck of `slides` pictures and one slide of text."""
    def build(_p, slide):
        slide().shapes.add_textbox(0, 0, Inches(3), Inches(1)).text_frame.text = "שקף פתיחה עם טקסט רגיל"
        for _ in range(slides):
            slide().shapes.add_picture(picture(), 0, 0, Inches(10), Inches(7.5))

    path = deck(folder, build)
    kept = driver._run_worker_subprocess, driver._locate_indra_model_dir

    def worker(*_args):
        if reading is None:
            raise RuntimeError("no OCR")
        return reading

    driver._run_worker_subprocess, driver._locate_indra_model_dir = worker, lambda: "models"
    try:
        return driver._read_slide_pictures(path, markdown(path))
    finally:
        driver._run_worker_subprocess, driver._locate_indra_model_dir = kept


def test_text_of_pictures_lands_on_its_slide(folder):
    text, warnings, review = read_deck(
        folder, 2, {"pages": ["מה למדנו היום בשיעור", ""], "doubtful": []}
    )
    second, third = text.split("<!-- Slide number: ")[2:]
    assert "מה למדנו היום בשיעור" in second and "מה למדנו" not in third
    assert len(warnings) == 2 and "slide 2 " in warnings[0] and "slide 3." in warnings[1], warnings
    assert review  # two slides of three


def test_a_deck_that_cannot_be_read_is_never_silent(folder):
    text, warnings, review = read_deck(folder, 3, None)
    assert review and len(warnings) == 1 and "slides 2–4" in warnings[0], warnings
    import diagnostics
    assert diagnostics.classify(warnings)[0] == ["slide_pictures"]


def test_an_exercise_in_digits_is_not_an_empty_slide(folder):
    def build(_p, slide):
        shapes = slide().shapes
        shapes.add_textbox(0, 0, Inches(3), Inches(1)).text_frame.text = "38 + 25 ="
        shapes.add_picture(picture(), 0, 0, Inches(5), Inches(5))

    path = deck(folder, build)
    kept = driver._run_worker_subprocess, driver._locate_indra_model_dir
    driver._locate_indra_model_dir = lambda: "models"
    try:
        driver._run_worker_subprocess = lambda *_: {"pages": [""], "doubtful": []}
        assert driver._read_slide_pictures(path, markdown(path))[1:] == ([], False)
        driver._run_worker_subprocess = lambda *_: {"pages": ["כמה בולים יש ליואב"], "doubtful": []}
        assert "כמה בולים יש ליואב" in driver._read_slide_pictures(path, markdown(path))[0]
        # An exercise the OCR is not sure of is named by its slide.
        driver._run_worker_subprocess = lambda *_: {
            "pages": ["כמה בולים יש ליואב 3 + 4 ="], "doubtful": [], "unsure_exercises": [1]
        }
        told = driver._read_slide_pictures(path, markdown(path))[1]
        assert any("Some exercises" in w and "on slide " in w for w in told), told
    finally:
        driver._run_worker_subprocess, driver._locate_indra_model_dir = kept


def test_lettering_left_out_is_named_by_its_slide(folder):
    import diagnostics

    page = {"pages": ["מה למדנו היום בשיעור"] * 2, "doubtful": [], "left_out": [2]}
    told = [w for w in read_deck(folder, 2, page)[1] if "was left out" in w]
    assert len(told) == 1 and "on slide 3 " in told[0], told
    assert diagnostics.classify(told)[0] == ["slide_pictures"]


def test_notes_stay_last(folder):
    import slide_pictures

    text = "<!-- Slide number: 1 -->\n\n![a](a.jpg)\n\n### Notes:\nהערה\n\n<!-- Slide number: 2 -->\nסוף"
    result = slide_pictures.insert(text, {1: "מתוך התמונה"})
    order = [result.index(w) for w in ("a.jpg", "מתוך התמונה", "### Notes:", "הערה", "number: 2", "סוף")]
    assert order == sorted(order), result


if __name__ == "__main__":
    failed = 0
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            with tempfile.TemporaryDirectory() as folder:
                try:
                    test(folder)
                    print("PASS", name)
                except Exception as error:
                    failed += 1
                    print("FAIL", name, "--", type(error).__name__, str(error)[:200])
    sys.exit(1 if failed else 0)
