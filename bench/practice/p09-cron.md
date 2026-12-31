title: When does a job run next?
level: hard
language: python

Add `next_run(rule, after)` to `jobs/schedule.py`. `rule` has five parts, separated by spaces: minute (0-59), hour (0-23), day (1-31), month (1-12) and weekday (0-6, 0 is Sunday). `after` is a `datetime`. The result is the first matching minute that is later than `after`, as a `datetime` without seconds.

- A part is `*`, a number, a range `1-5`, or one of the last two with a step: `*/15`, `10-40/10`. Several of them can be joined with commas.
- `*/15` starts at the smallest possible value.
- When both day and weekday are restricted, which means they do not start with `*`, it is enough that one of them matches. Otherwise both have to match.
- A wrong rule raises `ValueError`: another number of parts, a number outside of its limits, a range whose end is before its start, a step of 0, or other signs.
- A rule that never matches, such as `0 0 31 2 *`, returns `None`. This must not take longer than a second.
=== start: jobs/__init__.py
=== start: jobs/schedule.py
"""Times for repeated jobs."""
=== solution: jobs/schedule.py
"""Times for repeated jobs."""
import re
from datetime import datetime, timedelta

LIMITS = [(0, 59), (0, 23), (1, 31), (1, 12), (0, 6)]


def _part(text, low, high):
    values = set()
    for piece in text.split(","):
        match = re.fullmatch(r"(?:(\*)|([0-9]+)(?:-([0-9]+))?)(?:/([0-9]+))?", piece)
        if not match:
            raise ValueError(f"not understood: {piece!r}")
        star, first, last, step = match.groups()
        if step is not None and (int(step) == 0 or not star and last is None):
            raise ValueError(f"wrong step: {piece!r}")
        start = low if star else int(first)
        end = high if star else int(last if last is not None else first)
        if not low <= start <= end <= high:
            raise ValueError(f"outside of the limits: {piece!r}")
        values |= set(range(start, end + 1, int(step or 1)))
    return values


def next_run(rule, after):
    parts = rule.split()
    if len(parts) != 5:
        raise ValueError("a rule has five parts")
    minutes, hours, days, months, weekdays = [_part(p, *limit) for p, limit in zip(parts, LIMITS)]
    either = not parts[2].startswith("*") and not parts[4].startswith("*")
    start = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    day = start.replace(hour=0, minute=0)
    for _ in range(366 * 29):
        a, b = day.day in days, day.isoweekday() % 7 in weekdays
        if day.month in months and (a or b if either else a and b):
            for hour in sorted(hours):
                for minute in sorted(minutes):
                    if (moment := day.replace(hour=hour, minute=minute)) >= start:
                        return moment
        day += timedelta(days=1)
    return None
=== hidden: test_schedule.py
import time
from datetime import datetime as D

import pytest

from jobs.schedule import next_run


@pytest.mark.parametrize("rule,after,expected", [
    ("* * * * *", D(2026, 1, 1, 10, 0, 30), D(2026, 1, 1, 10, 1)),
    ("0 9 * * *", D(2026, 1, 1, 9, 0), D(2026, 1, 2, 9, 0)),
    ("0 9 * * *", D(2026, 1, 1, 8, 59, 59), D(2026, 1, 1, 9, 0)),
    ("*/15 * * * *", D(2026, 1, 1, 10, 46), D(2026, 1, 1, 11, 0)),
    ("10-40/10,5 3 * * *", D(2026, 1, 1, 3, 5), D(2026, 1, 1, 3, 10)),
    ("10-40/10,5 3 * * *", D(2026, 1, 1, 3, 40), D(2026, 1, 2, 3, 5)),
    ("0 0 * * 1-5", D(2026, 1, 2, 12, 0), D(2026, 1, 5, 0, 0)),
    ("0 0 * * 0", D(2026, 1, 1), D(2026, 1, 4)),
    ("0 0 31 * *", D(2026, 1, 31), D(2026, 3, 31)),
    ("59 23 31 12 *", D(2026, 12, 31, 23, 59), D(2027, 12, 31, 23, 59)),
    ("0 0 29 2 *", D(2026, 1, 1), D(2028, 2, 29)),
    ("0 0 */10 * *", D(2026, 1, 1), D(2026, 1, 11)),
])
def test_next(rule, after, expected):
    assert next_run(rule, after) == expected


def test_day_or_weekday():
    assert next_run("0 0 13 * 5", D(2026, 1, 1)) == D(2026, 1, 2) and next_run("0 0 13 * 5", D(2026, 1, 9)) == D(2026, 1, 13)
    assert next_run("0 0 */2 * 1", D(2026, 1, 1)) == D(2026, 1, 5)


def test_never():
    start = time.time()
    assert next_run("0 0 31 2 *", D(2026, 1, 1)) is None and time.time() - start < 2


@pytest.mark.parametrize("rule", ["", "* * * *", "* * * * * *", "60 * * * *", "* 24 * * *", "* * 0 * *", "* * * 13 *", "* * * * 7", "5-1 * * * *", "*/0 * * * *", "a * * * *", "1, * * * *", "-1 * * * *", "1.5 * * * *"])
def test_wrong_rules(rule):
    with pytest.raises(ValueError):
        next_run(rule, D(2026, 1, 1))
