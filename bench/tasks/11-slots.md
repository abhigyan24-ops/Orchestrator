title: Find free times in a calendar
level: medium
language: python

Write `free_slots(busy, start, end, minutes, gap=0)` in `planner/slots.py`. All times are `datetime` objects.

- `busy` is a list of `(from, to)` pairs in any order. They may overlap, touch, contain each other or lie partly or completely outside of `start` to `end`.
- It returns the free times between `start` and `end` as a list of `(from, to)` pairs, in order, each as long as possible.
- Free times shorter than `minutes` are left out. Exactly `minutes` is long enough.
- `gap` is a number of minutes that has to stay free before and after every appointment, but not at `start` and `end` themselves. The gap of an appointment outside of the range can reach into it.
- An appointment that ends when it starts takes no time and is ignored, together with its gap. `ValueError` when an appointment ends before it starts, or when `end` is before `start`.
- `busy` is not changed.
=== start: planner/__init__.py
=== start: planner/slots.py
from datetime import datetime, timedelta
=== solution: planner/slots.py
from datetime import datetime, timedelta


def free_slots(busy, start, end, minutes, gap=0):
    if end < start or any(b < a for a, b in busy):
        raise ValueError("Something ends before it starts.")
    pause, result, free_from = timedelta(minutes=gap), [], start
    for a, b in sorted((a - pause, b + pause) for a, b in busy if a != b):
        if b <= start or a >= end:
            continue
        if a > free_from:
            result.append((free_from, a))
        free_from = max(free_from, b)
    if free_from < end:
        result.append((free_from, end))
    return [(a, b) for a, b in result if b - a >= timedelta(minutes=minutes)]
=== hidden: test_slots.py
from datetime import datetime

import pytest

from planner.slots import free_slots


def t(text):
    hour, minute = text.split(":")
    return datetime(2026, 5, 4, int(hour), int(minute))


def slots(busy, minutes=30, gap=0, start="9:00", end="17:00"):
    busy = [(t(a), t(b)) for a, b in busy]
    copy = list(busy)
    result = free_slots(busy, t(start), t(end), minutes, gap)
    assert busy == copy
    return [(f"{a.hour}:{a.minute:02}", f"{b.hour}:{b.minute:02}") for a, b in result]


def test_nothing_planned():
    assert slots([]) == [("9:00", "17:00")]


def test_order_overlap_and_touching():
    assert slots([("13:00", "14:00"), ("10:00", "11:00"), ("10:30", "11:30"), ("11:30", "12:00")]) == [("9:00", "10:00"), ("12:00", "13:00"), ("14:00", "17:00")]


def test_one_inside_another():
    assert slots([("10:00", "15:00"), ("11:00", "12:00")]) == [("9:00", "10:00"), ("15:00", "17:00")]


def test_outside():
    assert slots([("7:00", "8:00"), ("8:30", "9:30"), ("16:00", "18:00"), ("19:00", "20:00")]) == [("9:30", "16:00")]


def test_length():
    assert slots([("9:30", "10:00"), ("10:29", "17:00")]) == [("9:00", "9:30")]


def test_gap():
    assert slots([("10:00", "11:00"), ("12:00", "13:00")], gap=15) == [("9:00", "9:45"), ("11:15", "11:45"), ("13:15", "17:00")]


def test_gap_from_outside():
    assert slots([("8:00", "8:50"), ("17:05", "18:00")], gap=15) == [("9:05", "16:50")]


def test_no_time_no_gap():
    assert slots([("12:00", "12:00")], gap=30) == [("9:00", "17:00")]


def test_full():
    assert slots([("8:00", "18:00")]) == []


def test_wrong():
    with pytest.raises(ValueError):
        slots([("12:00", "11:00")])
    with pytest.raises(ValueError):
        slots([], start="17:00", end="9:00")
