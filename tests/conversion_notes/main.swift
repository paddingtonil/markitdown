// The pages a file's margin shows are read out of the engine's note texts, so
// these follow the wording of `_format_pages` and `_validate` in convert_driver.py.
import Foundation

var failures = 0
func check(_ name: String, _ got: MarginPages?, _ first: String?, _ others: Int = 0, _ unit: String = "pages") {
    let ok = got?.first == first && (got == nil || (got?.others == others && got?.unit == unit))
    print("\(ok ? "PASS" : "FAIL")  \(name)\(ok ? "" : ": \(String(describing: got))")")
    if !ok { failures += 1 }
}
func pages(_ texts: String...) -> MarginPages? { MarginPages(ConversionNote.sorted(texts)) }

let empty = "4 table rows are almost empty -- the columns of a table may have been split. Found on pages 22–23."
check("one page", pages("Some digits may be wrong. Found on page 31."), "31", 0, "page")
check("one range", pages("Some words may be missing. Found on pages 17–19."), "17–19")
check("several ranges", pages("Found on pages 3, 5–7, 9."), "3", 2)
check("ranges the engine left out", pages("Found on pages 1, 3, 5, 7, 9, 11, 13, 15 and 4 more ranges."), "1", 11)
check("one range left out", pages("Found on pages 1, 3 and 1 more range."), "1", 2)
check("pages in the middle of a note",
      pages("Exercises written in columns on page 2 were read from a picture. A digit may be wrong."), "2", 0, "page")
check("the same pages in two notes", pages("Found on pages 4, 6.", "Worst on page 4."), "4", 1)
check("a layout note has no pages in the margin", pages(empty), nil)
check("a content warning wins over a layout note before it", pages(empty, "Found on page 8."), "8", 0, "page")
check("an example quoted from the document",
      pages("3 lines are damaged (for example: \"see page 5 of 9\"). Found on pages 12–14."), "12–14")
check("a page count is not a page", pages("7 image(s) across 3 page(s) are visual content."), nil)
check("no notes", pages(), nil)

let sorted = ConversionNote.sorted([empty, "Some words may be missing."])
if sorted.map(\.isLayout) != [false, true] { failures += 1; print("FAIL  content warnings come first") }
exit(failures == 0 ? 0 : 1)
