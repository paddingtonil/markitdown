# Page types and how each is converted

A catalogue of the kinds of PDF pages the app meets, the sign by which it recognises each one without being asked, the way it converts it, and how it checks the result. When a file comes out wrong, find its page type here first: the fault is usually in the row's last column, or the page was taken for another type.

The shares come from a survey of 1,337 PDF files (895 of mathematics, 442 of Hebrew language teaching), two or three pages of each, 3,129 pages in all.

| Page type | Maths pages | Hebrew pages | Sign the app looks for | Conversion |
| --- | --- | --- | --- | --- |
| Typeset Hebrew | 1,687 (78%) | 519 (54%) | A text layer with at least 15% Hebrew letters | The PDF converter |
| Typeset, formula or damaged fonts | 231 (11%) | 21 (2%) | Private-use characters, font names (Symbol, MathMagic), glyph names that disagree with the ToUnicode map | The PDF converter, with sign tables and font repair |
| Pointed Hebrew | 9 | 171 (18%) | Vowel points in the text layer | The PDF converter; points are checked |
| Text inside pictures under a typeset header | 58 (3%) | 189 (20%) | Rows of letter-sized shapes inside a picture, after the page's own text is painted over | The page's own text, then OCR of the pictures alone |
| Scan without text | 88 (4%) | – | No text layer | OCR |
| Scan with hidden Hebrew text | 24 (1%) | 46 (5%) | A picture fills the page, text layer present | The text layer if it is sound, otherwise OCR, compared with the layer |
| Low-resolution scan | 21 (1%) | 16 (2%) | Few pixels to an inch of the page | OCR; exercises that are not certain are named |
| Little or no Hebrew | 42 (2%) | – | Under 15% Hebrew letters | Docling; but pages that are pictures of Hebrew go to OCR |

The Hebrew column adds up to slightly less than 100% because seven pages fitted no type.

## Faults by page type

### Typeset pages

| Fault | What it looked like | Mechanism | Test |
| --- | --- | --- | --- |
| Stacked fractions | `1 1 1` / `= + +` / `3 3 3` | `_fold_stacked_fractions` | `stacked_fractions_test.py` |
| Exercises in columns, long division | `7152 : 6` became 71526 | `_lift_column_sums`, `_lift_long_divisions` | `column_sums_test.py` |
| Powers | `5²` became `52` | `_write_powers`: a small raised number beside a number, letter or bracket | `exercise_lines_test.py` |
| Signs of formula fonts | `×` became `#`, or vanished | `_symbol_font_sign`: tables per font | `exercise_lines_test.py` |
| Boxes and lines to fill in | `8 = ☐ × 3` became `8 = × 3` | `_write_blank_boxes`, `_write_blank_rules`, `_write_blank_powers`, `_write_blank_fraction_terms` | `blank_boxes_test.py`, `exercise_lines_test.py` |
| Exercise inside a Hebrew line | Its terms in the opposite order | `_shield_fraction_runs`: one stand-in character for each exercise | `exercise_lines_test.py` |
| Mirrored brackets | `3)4x – 5(` | `_turn_sum_brackets` | `exercise_lines_test.py` |
| Exercise split into table columns | `5³` and `= ☐` in two cells | `_close_exercise_gaps`, `_level_item_letters` | `exercise_lines_test.py` |
| Equations under each other in one cell | One long line with several `=` | `_join_cell_lines` (`<br>`) | `exercise_lines_test.py` |
| Watermark across the page | Single letters inside words | `_lift_slanted_text` | `exercise_lines_test.py` |
| Page swapped for its image without need | A page of algebra with no exercise right | `_pages_ocr_completes`, `completeness.py` | `driver_flow_test.py`, `completeness_test.py` |
| Wrong letters or digits | Readable text with other letters | See "Hebrew fonts whose ToUnicode map is wrong" in the README | – |

### Scanned pages

| Fault | What it looked like | Mechanism | Test |
| --- | --- | --- | --- |
| Exercises | `6 + 8 : 2 × 3` became `2 x 3: +` | `ocr_exercises.py`: signs from their shapes, each number read alone | `ocr_exercises_test.py` |
| Lists of data | `10, 5, 12` became `, 5 ,` | `_mend_lists`: each number read alone | `ocr_exercises_test.py` |
| Stacked fractions | `4½` became `42` | `ocr_fractions.py` | `stacked_fraction_ocr_test.py` |
| Exercises in columns | Digits out of their columns | `ocr_sums.py` | `ocr_sums_test.py` |
| Ruled tables | A row for every line of text | `ocr_tables.py` | `ruled_tables_test.py` |
| Turned pages | Latin gibberish | Low certainty, then all four rotations | README, "Page checks" |
| Latin OCR under pictures of Hebrew | `CCLL L ULK` | `_is_hebrew_scan` | `driver_flow_test.py` |

### Text inside pictures

A worksheet is often one picture, or several strips, under a typeset header. Nothing was said about the lost text. `picture_text.py` finds such pages, and only what stands in the pictures is read, so the page's own text stays exact. Tests: `picture_text_test.py`, `driver_flow_test.py`.

## When the result is not certain

| Doubt | Warning | Goes to "Needs review" |
| --- | --- | --- |
| An exercise read differently at two levels of ink, only in part, or whose two sides are not equal | "Some exercises could not be read with certainty" | When more than 5% of the pages have one |
| A fraction seen and not read | Pages named | When more than 5% of the pages have one |
| Letters of a formula that came out as signs | "Letters in the formulas on …" | No |
| Text in a picture was read | "Text inside pictures on … was read …" | No |
| Text in a picture could not be read | "There is text inside pictures on …" | Yes |

## Known gaps

- Powers in blurred, low-resolution scans are not read. The page is named.
- A fraction inside a fraction, on scans.
- An exercise whose signs touch its digits on a scan.
- A font whose letters are stored as other letters, with no trace of it in the file, is noticed only in angle names.
- A solved example with an answer inside its box can break over several lines.
- A pointed table can come out garbled without a warning.
- A bracket read as its mirror image on a scan (`2a+3(2-b)`) is not noticed: with letters in it, the exercise cannot be worked out.
- An exercise on a scan can stand before the letter of its item.
- Handwriting.

## Adding a page type

1. Transcribe the exercises of two or three pages by eye into `tests/page_fixtures/exercises.json`, in a set whose name begins with `blind`, and run `tests/exercise_benchmark.py` **before** changing the code. That number is the honest one.
2. Find the mechanism, not the page: check how often its sign appears in other files.
3. Add the fix, a sign of failure that raises a warning, and a test that was seen failing.
4. Run every set again, and add the row here.
