title: Read a file size
level: easy
language: python

Add `parse_size(text)` to `disk/size.py`. It turns a size that a person typed into a whole number of bytes.

- `"512"` and `"512 B"` are bytes. `KB`, `MB` and `GB` count 1000 per step, `KiB`, `MiB` and `GiB` 1024.
- Small and capital letters are the same. Spaces around the text and between the number and the unit are allowed.
- The number may have decimals, as in `"1.5 KB"`. The result is rounded down.
- Everything else raises `ValueError`, also negative numbers and an empty text.
=== start: disk/__init__.py
=== start: disk/size.py
"""Sizes of files."""
=== solution: disk/size.py
"""Sizes of files."""
import re
from decimal import Decimal

UNITS = {"": 1, "b": 1, "kb": 1000, "mb": 1000 ** 2, "gb": 1000 ** 3, "kib": 1024, "mib": 1024 ** 2, "gib": 1024 ** 3}


def parse_size(text):
    match = re.fullmatch(r"\s*([0-9]+(?:\.[0-9]+)?)\s*([a-zA-Z]*)\s*", text)
    if not match or match[2].lower() not in UNITS:
        raise ValueError(f"not a size: {text!r}")
    return int(Decimal(match[1]) * UNITS[match[2].lower()])
=== hidden: test_size.py
import pytest

from disk.size import parse_size


@pytest.mark.parametrize("text,size", [("512", 512), ("512 B", 512), ("1KB", 1000), ("1 kib", 1024), (" 2 MiB ", 2097152), ("3gb", 3 * 10 ** 9), ("1 GiB", 2 ** 30), ("0", 0)])
def test_units(text, size):
    assert parse_size(text) == size


def test_decimals_round_down():
    assert parse_size("1.5 KB") == 1500 and parse_size("1.9999 KB") == 1999 and parse_size("0.5") == 0
    assert parse_size("4.35 KB") == 4350 and parse_size("1.1 GB") == 1100000000
    assert isinstance(parse_size("1.5 KB"), int)


@pytest.mark.parametrize("text", ["", "  ", "-1", "-1 KB", "KB", "1 XB", "1 K B", "1..5 KB", "1 KB 2", "ten"])
def test_everything_else(text):
    with pytest.raises(ValueError):
        parse_size(text)
