title: Make a slug from a title
level: easy
language: python

Add a function `slugify(text, max_length=40)` to `textkit/slug.py`.

- Small letters. Every run of characters other than a-z and 0-9 becomes one `-`.
- No `-` at the start or the end.
- A result longer than `max_length` is cut at a `-`, so that no word is cut in half. Only when the first word alone is too long is that word cut at exactly `max_length`.
- Text without usable characters gives `"untitled"`.
=== start: textkit/__init__.py
=== start: textkit/slug.py
"""Names for addresses."""
=== solution: textkit/slug.py
"""Names for addresses."""
import re


def slugify(text, max_length=40):
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    if not slug:
        return "untitled"
    if len(slug) > max_length:
        cut = slug[:max_length + 1].rfind("-")
        slug = slug[:cut] if cut > 0 else slug[:max_length]
    return slug
=== hidden: test_slug.py
from textkit.slug import slugify


def test_simple():
    assert slugify("Hello, World!") == "hello-world"


def test_runs_and_edges():
    assert slugify("  --A  &  B__c-- ") == "a-b-c"


def test_nothing_left():
    assert slugify("!!!") == "untitled" and slugify("") == "untitled"


def test_cut_between_words():
    assert slugify("one two three", 9) == "one-two"
    assert slugify("one two three", 7) == "one-two"
    assert slugify("one two three", 6) == "one"


def test_long_first_word():
    assert slugify("abcdefghij klm", 5) == "abcde"


def test_exact_length():
    assert slugify("one two", 7) == "one-two"
