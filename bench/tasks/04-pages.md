title: Fix the page numbers of a list
level: easy
language: python

People report two problems with `paginate` in `listing/pages.py`: the last page is sometimes missing, and the first item of a page also appears at the end of the page before. Pages are counted from 1.

Find and fix the causes. A page after the last one stays an empty list, an empty list has 0 pages, and a page number or size below 1 must raise `ValueError`.
=== start: listing/__init__.py
=== start: listing/pages.py
def paginate(items, page, size):
    """The items of one page, and how many pages there are."""
    start = (page - 1) * size
    pages = len(items) // size
    return items[start:start + size + 1], pages
=== solution: listing/pages.py
def paginate(items, page, size):
    """The items of one page, and how many pages there are."""
    if page < 1 or size < 1:
        raise ValueError("Pages and their size are counted from 1.")
    start = (page - 1) * size
    pages = (len(items) + size - 1) // size
    return items[start:start + size], pages
=== hidden: test_pages.py
import pytest

from listing.pages import paginate

ITEMS = list(range(7))


def test_every_item_once():
    assert [paginate(ITEMS, page, 3)[0] for page in (1, 2, 3)] == [[0, 1, 2], [3, 4, 5], [6]]


def test_count():
    assert paginate(ITEMS, 1, 3)[1] == 3
    assert paginate(ITEMS, 1, 7)[1] == 1
    assert paginate(ITEMS[:6], 1, 3)[1] == 2


def test_after_the_end():
    assert paginate(ITEMS, 9, 3) == ([], 3)


def test_empty():
    assert paginate([], 1, 3) == ([], 0)


@pytest.mark.parametrize("page,size", [(0, 3), (-1, 3), (1, 0), (1, -2)])
def test_wrong_numbers(page, size):
    with pytest.raises(ValueError):
        paginate(ITEMS, page, size)
