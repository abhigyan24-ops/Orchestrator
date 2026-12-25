title: Find the faults in a cache
level: medium
language: python

`Cache` in `store/cache.py` keeps at most `size` entries for `seconds` each. When it is full, the entry that was not used for the longest time has to go. Reading and writing both count as use. Users report:

1. Entries that are read all the time still disappear when the cache is full.
2. Writing a new value for a key that is already there sometimes throws out another entry.
3. `len(cache)` counts entries that have expired.
4. An entry can throw out a good one although an expired one could have gone. Expired entries have to go first.

An entry expires when exactly `seconds` have passed since it was last written. Reading does not make it live longer. A stored `None` is a value like any other. Fix the causes and keep the methods as they are.
=== start: store/__init__.py
=== start: store/cache.py
import time


class Cache:
    def __init__(self, size, seconds, clock=time.monotonic):
        self.size, self.seconds, self.clock = size, seconds, clock
        self.entries = {}

    def set(self, key, value):
        if len(self.entries) >= self.size:
            oldest = next(iter(self.entries))
            del self.entries[oldest]
        self.entries[key] = (value, self.clock() + self.seconds)

    def get(self, key, default=None):
        entry = self.entries.get(key)
        if entry and entry[1] > self.clock():
            return entry[0]
        return default

    def __len__(self):
        return len(self.entries)
=== solution: store/cache.py
import time


class Cache:
    def __init__(self, size, seconds, clock=time.monotonic):
        self.size, self.seconds, self.clock = size, seconds, clock
        self.entries = {}

    def _clean(self):
        now = self.clock()
        self.entries = {k: e for k, e in self.entries.items() if e[1] > now}

    def set(self, key, value):
        self._clean()
        self.entries.pop(key, None)
        if len(self.entries) >= self.size:
            del self.entries[next(iter(self.entries))]
        self.entries[key] = (value, self.clock() + self.seconds)

    def get(self, key, default=None):
        self._clean()
        if key not in self.entries:
            return default
        entry = self.entries[key] = self.entries.pop(key)
        return entry[0]

    def __len__(self):
        self._clean()
        return len(self.entries)
=== hidden: test_cache.py
import pytest

from store.cache import Cache


class Clock:
    now = 0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


def test_reading_counts_as_use(clock):
    cache = Cache(2, 10, clock)
    cache.set("a", 1), cache.set("b", 2)
    assert cache.get("a") == 1
    cache.set("c", 3)
    assert (cache.get("a"), cache.get("b"), cache.get("c")) == (1, None, 3)


def test_writing_an_old_key(clock):
    cache = Cache(2, 10, clock)
    cache.set("a", 1), cache.set("b", 2), cache.set("a", 5)
    assert (cache.get("a"), cache.get("b")) == (5, 2)
    cache = Cache(2, 10, clock)
    cache.set("a", 1), cache.set("b", 2), cache.set("a", 5), cache.set("c", 3)
    assert (cache.get("a"), cache.get("b")) == (5, None)


def test_length(clock):
    cache = Cache(5, 10, clock)
    cache.set("a", 1)
    clock.now = 5
    cache.set("b", 2)
    clock.now = 10
    assert len(cache) == 1 and cache.get("a", "gone") == "gone"


def test_expired_ones_go_first(clock):
    cache = Cache(2, 10, clock)
    cache.set("a", 1)
    clock.now = 5
    cache.set("b", 2)
    cache.get("a")                 # used last, but it expires first
    clock.now = 11
    cache.set("c", 3)
    assert (cache.get("b"), cache.get("c")) == (2, 3)


def test_reading_does_not_extend(clock):
    cache = Cache(2, 10, clock)
    cache.set("a", 1)
    clock.now = 9
    assert cache.get("a") == 1
    clock.now = 10
    assert cache.get("a") is None


def test_none_is_a_value(clock):
    cache = Cache(2, 10, clock)
    cache.set("a", None)
    assert cache.get("a", "default") is None and len(cache) == 1
