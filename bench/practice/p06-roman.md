title: Roman numbers in both directions
level: medium
language: python

Add `to_roman(number)` and `from_roman(text)` to `numerals/roman.py`.

- Numbers from 1 to 3999 are possible. Others raise `ValueError`, and so does everything that is not a whole number, such as `2.0` or `True`.
- `from_roman` accepts small and capital letters, but only the usual way to write a number. `"IIII"`, `"IC"`, `"VV"`, `"IXI"` and an empty text raise `ValueError`.
=== start: numerals/__init__.py
=== start: numerals/roman.py
"""Roman numbers."""
=== solution: numerals/roman.py
"""Roman numbers."""
SIGNS = [(1000, "M"), (900, "CM"), (500, "D"), (400, "CD"), (100, "C"), (90, "XC"), (50, "L"), (40, "XL"), (10, "X"), (9, "IX"), (5, "V"), (4, "IV"), (1, "I")]


def to_roman(number):
    if type(number) is not int or not 1 <= number <= 3999:
        raise ValueError(f"not possible: {number!r}")
    text = ""
    for value, sign in SIGNS:
        text += sign * (number // value)
        number %= value
    return text


def from_roman(text):
    rest, number = text.upper(), 0
    for value, sign in SIGNS:
        while rest.startswith(sign):
            rest, number = rest[len(sign):], number + value
    if rest or not 1 <= number <= 3999 or to_roman(number) != text.upper():
        raise ValueError(f"not a Roman number: {text!r}")
    return number
=== hidden: test_roman.py
import pytest

from numerals.roman import from_roman, to_roman


@pytest.mark.parametrize("number,text", [(1, "I"), (4, "IV"), (9, "IX"), (14, "XIV"), (40, "XL"), (90, "XC"), (400, "CD"), (1994, "MCMXCIV"), (3999, "MMMCMXCIX")])
def test_known(number, text):
    assert to_roman(number) == text and from_roman(text) == number and from_roman(text.lower()) == number


def test_all():
    assert all(from_roman(to_roman(n)) == n for n in range(1, 4000))


@pytest.mark.parametrize("number", [0, -1, 4000, 2.0, True, "5", None])
def test_impossible_numbers(number):
    with pytest.raises(ValueError):
        to_roman(number)


@pytest.mark.parametrize("text", ["", "IIII", "IC", "VV", "IXI", "MMMM", "ABC", "X I", " X", "IVI", "XCX", "CMD"])
def test_wrong_texts(text):
    with pytest.raises(ValueError):
        from_roman(text)
