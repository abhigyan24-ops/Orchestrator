title: Waiting lists for a library
level: hard
language: python

`Library` in `library/desk.py` lends books. `library/fees.py` has the fee. Days are whole numbers. Extend both:

- `lend(book, reader, day)` lends one copy for 14 days: it is due on `day + 14`. `KeyError` for an unknown book. `Refused` when no copy is free for this reader, when the reader has the book already, has 3 books, or owes more than 500 cents.
- `give_back(book, reader, day)` returns the fee in cents and adds it to what the reader owes. The due day itself is free. After that the first 7 days cost 10 cents each, and each further day 50, but never more than 1000 for one book. `Refused` when the reader does not have the book.
- `wait(book, reader)` puts the reader at the end of the waiting list, and returns the place, from 1. Somebody who is on it already keeps the place. `Refused` when the reader has the book, or when a copy is free for this reader.
- When a book comes back, one copy is held for the first reader of the waiting list, for 3 days: a copy that came back on day 10 is held up to and including day 13. Only that reader can borrow it, and leaves the list by doing so. When the time is over, that reader loses the place, and the copy is held for the next one for 3 days from then on: from day 14 up to and including day 16. Without anybody left, the copy is free.
- `owes(reader)` returns the cents. `pay(reader, cents)` lowers them. `ValueError` for less than 1 cent or more than the reader owes.
- `wait` takes the day as well, as a third argument.

Several copies can be held at the same time, each for another reader of the list.
=== start: library/__init__.py
=== start: library/fees.py
def late_fee(due, day):
    return (day - due) * 10
=== start: library/desk.py
class Refused(Exception):
    pass


class Library:
    def __init__(self, copies):
        self.copies = dict(copies)      # book -> number of copies
        self.loans = {}                 # (book, reader) -> due day

    def lend(self, book, reader, day):
        self.loans[book, reader] = day + 14
=== start: tests/test_desk.py
from library.desk import Library


def test_due_day():
    library = Library({"Emma": 1})
    library.lend("Emma", "ann", 1)
    assert library.loans["Emma", "ann"] == 15
=== solution: library/fees.py
def late_fee(due, day):
    late = max(0, day - due)
    return min(1000, min(late, 7) * 10 + max(0, late - 7) * 50)
=== solution: library/desk.py
from library.fees import late_fee


class Refused(Exception):
    pass


class Library:
    def __init__(self, copies):
        self.copies = dict(copies)      # book -> number of copies
        self.loans = {}                 # (book, reader) -> due day
        self.waiting = {book: [] for book in self.copies}
        self.held = {book: [] for book in self.copies}      # [reader, last day]
        self.debts = {}

    def _free(self, book):
        return self.copies[book] - sum(b == book for b, _ in self.loans) - len(self.held[book])

    def _update(self, book, day):
        while over := sorted((h for h in self.held[book] if h[1] < day), key=lambda h: h[1]):
            reader, last = over[0]
            self.held[book].remove(over[0])
            self.waiting[book].remove(reader)
            self._hold(book, last + 1, last + 3)

    def _hold(self, book, first, last):
        holders = [r for r, _ in self.held[book]]
        if self._free(book) > 0 and (after := [r for r in self.waiting[book] if r not in holders]):
            self.held[book].append([after[0], last])

    def _can_have(self, book, reader):
        return self._free(book) > 0 or any(r == reader for r, _ in self.held[book])

    def lend(self, book, reader, day):
        if book not in self.copies:
            raise KeyError(book)
        self._update(book, day)
        if (book, reader) in self.loans or sum(r == reader for _, r in self.loans) >= 3 or self.owes(reader) > 500 or not self._can_have(book, reader):
            raise Refused(f"{reader} cannot have {book}")
        self.held[book] = [h for h in self.held[book] if h[0] != reader]
        if reader in self.waiting[book]:
            self.waiting[book].remove(reader)
        self.loans[book, reader] = day + 14

    def give_back(self, book, reader, day):
        if (book, reader) not in self.loans:
            raise Refused(f"{reader} does not have {book}")
        self._update(book, day)
        fee = late_fee(self.loans.pop((book, reader)), day)
        self.debts[reader] = self.owes(reader) + fee
        self._hold(book, day, day + 3)
        return fee

    def wait(self, book, reader, day):
        if book not in self.copies:
            raise KeyError(book)
        self._update(book, day)
        if reader in self.waiting[book] and not any(r == reader for r, _ in self.held[book]):
            return self.waiting[book].index(reader) + 1
        if (book, reader) in self.loans or self._can_have(book, reader):
            raise Refused(f"{reader} does not have to wait for {book}")
        self.waiting[book].append(reader)
        return len(self.waiting[book])

    def owes(self, reader):
        return self.debts.get(reader, 0)

    def pay(self, reader, cents):
        if not 1 <= cents <= self.owes(reader):
            raise ValueError(cents)
        self.debts[reader] -= cents
=== hidden: test_library.py
import pytest

from library.desk import Library, Refused
from library.fees import late_fee


@pytest.fixture
def desk():
    return Library({"Emma": 1, "Dune": 2, "Ulysses": 5, "It": 5})


def refused(call, *args):
    with pytest.raises(Refused):
        call(*args)


@pytest.mark.parametrize("day,fee", [(10, 0), (14, 0), (15, 10), (21, 70), (22, 120), (39, 970), (40, 1000), (90, 1000)])
def test_fees(day, fee):
    assert late_fee(14, day) == fee


def test_lend(desk):
    desk.lend("Emma", "ann", 1)
    refused(desk.lend, "Emma", "bo", 1)
    refused(desk.lend, "Emma", "ann", 1)
    with pytest.raises(KeyError):
        desk.lend("Nope", "ann", 1)


def test_not_twice_and_not_more_than_three(desk):
    desk.lend("Dune", "ann", 1)
    refused(desk.lend, "Dune", "ann", 1)
    desk.lend("Emma", "ann", 1), desk.lend("It", "ann", 1)
    refused(desk.lend, "Ulysses", "ann", 1)


def test_give_back(desk):
    refused(desk.give_back, "Emma", "ann", 1)
    desk.lend("Emma", "ann", 0)
    assert desk.give_back("Emma", "ann", 22) == 120 and desk.owes("ann") == 120
    refused(desk.give_back, "Emma", "ann", 22)
    desk.lend("Emma", "bo", 22)


def test_debts(desk):
    desk.lend("Emma", "ann", 0)
    desk.give_back("Emma", "ann", 60)
    assert desk.owes("ann") == 1000 and desk.owes("bo") == 0
    refused(desk.lend, "It", "ann", 60)
    for cents in (0, -5, 1001):
        with pytest.raises(ValueError):
            desk.pay("ann", cents)
    desk.pay("ann", 500)
    desk.lend("It", "ann", 60)


def test_waiting_list(desk):
    refused(desk.wait, "Emma", "bo", 1)
    desk.lend("Emma", "ann", 1)
    refused(desk.wait, "Emma", "ann", 1)
    assert [desk.wait("Emma", r, 1) for r in ("bo", "cy", "bo")] == [1, 2, 1]
    desk.give_back("Emma", "ann", 10)
    refused(desk.lend, "Emma", "cy", 13)
    refused(desk.lend, "Emma", "dan", 13)
    desk.lend("Emma", "bo", 13)
    assert desk.wait("Emma", "cy", 13) == 1


def test_time_is_over(desk):
    desk.lend("Emma", "ann", 1)
    desk.wait("Emma", "bo", 1), desk.wait("Emma", "cy", 1)
    desk.give_back("Emma", "ann", 10)
    refused(desk.lend, "Emma", "bo", 14)
    desk.lend("Emma", "cy", 16)


def test_nobody_is_left(desk):
    desk.lend("Emma", "ann", 1)
    desk.wait("Emma", "bo", 1), desk.wait("Emma", "cy", 1)
    desk.give_back("Emma", "ann", 10)
    desk.lend("Emma", "dan", 17)


def test_two_copies(desk):
    desk.lend("Dune", "ann", 1), desk.lend("Dune", "bo", 1)
    for reader in ("cy", "dan", "eve"):
        desk.wait("Dune", reader, 1)
    desk.give_back("Dune", "ann", 5), desk.give_back("Dune", "bo", 6)
    refused(desk.lend, "Dune", "eve", 6)
    desk.lend("Dune", "dan", 6), desk.lend("Dune", "cy", 6)
