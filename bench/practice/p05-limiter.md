title: Find the faults in a rate limiter
level: medium
language: python

`Limiter` in `api/limiter.py` allows each user `limit` calls within any `seconds` seconds. `clock` returns the time in seconds. Users report:

1. Somebody who was refused stays locked out as long as they keep trying. Refused calls must not count.
2. One busy user blocks all the others.
3. A call counts for exactly `seconds`: with a limit for 10 seconds, a call at 0 no longer counts at 10. Now it still does.

Also add `wait(user)`: the seconds until the next call of this user would be allowed, and 0 when it is allowed right now. Asking does not count as a call.
=== start: api/__init__.py
=== start: api/limiter.py
import time


class Limiter:
    def __init__(self, limit, seconds, clock=time.monotonic):
        self.limit, self.seconds, self.clock = limit, seconds, clock
        self.calls = []

    def allow(self, user):
        now = self.clock()
        self.calls = [t for t in self.calls if now - t <= self.seconds]
        self.calls.append(now)
        return len(self.calls) <= self.limit
=== solution: api/limiter.py
import time


class Limiter:
    def __init__(self, limit, seconds, clock=time.monotonic):
        self.limit, self.seconds, self.clock = limit, seconds, clock
        self.calls = {}

    def _recent(self, user, now):
        self.calls[user] = [t for t in self.calls.get(user, []) if now - t < self.seconds]
        return self.calls[user]

    def allow(self, user):
        now = self.clock()
        calls = self._recent(user, now)
        if len(calls) >= self.limit:
            return False
        calls.append(now)
        return True

    def wait(self, user):
        now = self.clock()
        calls = self._recent(user, now)
        return 0 if len(calls) < self.limit else calls[-self.limit] + self.seconds - now
=== hidden: test_limiter.py
import pytest

from api.limiter import Limiter


class Clock:
    now = 0

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


def test_limit(clock):
    limiter = Limiter(2, 10, clock)
    assert [limiter.allow("a") for _ in range(3)] == [True, True, False]


def test_refused_calls_do_not_count(clock):
    limiter = Limiter(1, 10, clock)
    assert limiter.allow("a")
    for clock.now in range(1, 10):
        assert not limiter.allow("a")
    clock.now = 10
    assert limiter.allow("a")


def test_users_are_separate(clock):
    limiter = Limiter(1, 10, clock)
    assert limiter.allow("a") and limiter.allow("b") and not limiter.allow("a")


def test_any_window(clock):
    limiter = Limiter(2, 10, clock)
    limiter.allow("a")
    clock.now = 8
    limiter.allow("a")
    clock.now = 11
    assert limiter.allow("a") and not limiter.allow("a")


def test_wait(clock):
    limiter = Limiter(2, 10, clock)
    assert limiter.wait("a") == 0
    limiter.allow("a")
    assert limiter.wait("a") == 0
    clock.now = 4
    limiter.allow("a")
    assert limiter.wait("a") == 6 and limiter.wait("a") == 6 and limiter.wait("b") == 0
    clock.now = 10
    assert limiter.wait("a") == 0 and limiter.allow("a") and limiter.wait("a") == 4
