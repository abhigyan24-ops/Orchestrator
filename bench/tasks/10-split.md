title: Split a bill to the cent
level: medium
language: python

Write `split(amount, shares)` in `bills/split.py`. `amount` is a whole number of cents. `shares` is a dictionary from a name to a weight, a whole number from 0 up. It returns a dictionary from each name to its cents, with the names in the same order.

- The parts always add up to exactly `amount`.
- Everybody first gets their exact part, rounded down. The cents that are left go one by one to the people with the largest cut-off fraction. With equal fractions, the one who comes first in `shares` gets it first.
- A negative amount, which is a refund, is split like the positive one, with every sign turned around.
- Somebody with the weight 0 gets 0.
- Numbers can be very large, so the result must not depend on the rounding of floats.
- `ValueError` when `shares` is empty, when a weight is negative or when all weights are 0.
=== start: bills/__init__.py
=== start: bills/split.py
"""Shares of a bill, in cents."""
=== solution: bills/split.py
"""Shares of a bill, in cents."""


def split(amount, shares):
    total = sum(shares.values())
    if total <= 0 or any(weight < 0 for weight in shares.values()):
        raise ValueError("The weights have to be 0 or more, and one of them more than 0.")
    sign, amount = (-1 if amount < 0 else 1), abs(amount)
    parts = {name: amount * weight // total for name, weight in shares.items()}
    left = amount - sum(parts.values())
    for name in sorted(shares, key=lambda n: -(amount * shares[n] % total))[:left]:
        parts[name] += 1
    return {name: sign * part for name, part in parts.items()}
=== hidden: test_split.py
import pytest

from bills.split import split


def test_even():
    assert split(900, {"a": 1, "b": 1, "c": 1}) == {"a": 300, "b": 300, "c": 300}


def test_first_ones_get_the_rest():
    assert split(1001, {"a": 1, "b": 1, "c": 1}) == {"a": 334, "b": 334, "c": 333}


def test_largest_fraction():
    # 100 * 1/7 = 14.28, 2/7 = 28.57, 4/7 = 57.14
    assert split(100, {"a": 1, "b": 2, "c": 4}) == {"a": 14, "b": 29, "c": 57}


def test_refund():
    assert split(-1001, {"a": 1, "b": 1, "c": 1}) == {"a": -334, "b": -334, "c": -333}


def test_weight_zero():
    assert split(5, {"z": 0, "a": 1, "b": 1}) == {"z": 0, "a": 3, "b": 2}


def test_order_of_names():
    assert list(split(10, {"b": 1, "a": 5})) == ["b", "a"]


def test_nothing_to_split():
    assert split(0, {"a": 1, "b": 2}) == {"a": 0, "b": 0}


def test_very_large():
    amount = 10 ** 30 + 1
    parts = split(amount, {"a": 1, "b": 1, "c": 1})
    assert sum(parts.values()) == amount and max(parts.values()) - min(parts.values()) <= 1
    assert parts["a"] >= parts["b"] >= parts["c"]


@pytest.mark.parametrize("shares", [{}, {"a": 0}, {"a": 2, "b": -1}])
def test_wrong_shares(shares):
    with pytest.raises(ValueError):
        split(100, shares)
