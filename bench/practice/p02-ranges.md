title: Join page ranges
level: easy
language: python

`print_ranges(pages)` in `printing/ranges.py` should turn a list of page numbers into a short text, as printers show it: `[1, 2, 3, 5, 7, 8]` gives `"1-3, 5, 7-8"`.

It fails when the numbers are not sorted, when a number appears twice, and for an empty list, which should give an empty text. Two pages in a row are a range as well. The list that is passed in must stay as it is.
=== start: printing/__init__.py
=== start: printing/ranges.py
def print_ranges(pages):
    parts, first, last = [], pages[0], pages[0]
    for page in pages[1:]:
        if page == last + 1:
            last = page
        else:
            parts.append(f"{first}-{last}" if last > first + 1 else str(first))
            first = last = page
    parts.append(f"{first}-{last}" if last > first + 1 else str(first))
    return ", ".join(parts)
=== solution: printing/ranges.py
def print_ranges(pages):
    groups = []
    for page in sorted(set(pages)):
        if groups and page == groups[-1][1] + 1:
            groups[-1][1] = page
        else:
            groups.append([page, page])
    return ", ".join(f"{a}-{b}" if b > a else str(a) for a, b in groups)
=== hidden: test_ranges.py
from printing.ranges import print_ranges


def test_example():
    assert print_ranges([1, 2, 3, 5, 7, 8]) == "1-3, 5, 7-8"


def test_order_and_doubles():
    pages = [8, 3, 1, 2, 3, 7]
    assert print_ranges(pages) == "1-3, 7-8" and pages == [8, 3, 1, 2, 3, 7]


def test_small_lists():
    assert print_ranges([]) == "" and print_ranges([4]) == "4" and print_ranges([4, 4]) == "4" and print_ranges([4, 5]) == "4-5"


def test_large_numbers():
    assert print_ranges([10, 9, 100, 99]) == "9-10, 99-100"
