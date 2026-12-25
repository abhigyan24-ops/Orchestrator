title: Transactions for a small database
level: hard
language: python

`kv/store.py` holds a small database and `kv/shell.py` runs its commands, one per line. Add transactions to both.

In `Store`:
- `begin()`, `commit()` and `rollback()`. Transactions can be nested. `rollback` undoes everything since the matching `begin`. `commit` hands the changes to the transaction around it, which can still undo them. Without an open transaction, `commit` and `rollback` raise `NoTransaction`.
- `count(value)` returns how many keys have this value now. It must stay fast with many keys, so it may not look through all of them. It counts by equality, and values can be any hashable object.
- `delete` of an unknown key still raises `KeyError`, and then nothing changes.
- `changes()` returns a dictionary of what the open transactions together have changed compared with the state before the first `begin`: from the key to `(old, new)`, with `None` for "not there". Keys that have their old value again are left out. Outside of a transaction it is empty.

In `run(lines)`:
- The new commands `BEGIN`, `COMMIT`, `ROLLBACK` and `COUNT value`. `COUNT` answers with the number. `COMMIT` and `ROLLBACK` without a transaction answer `NO TRANSACTION`.
- Commands may be written in small letters. Keys and values keep their letters.
- `SET key value` takes everything after the key as the value, including spaces inside of it. Spaces around the line do not count.
- An unknown command, or one with a wrong number of words, answers `ERROR` and changes nothing.
- `DELETE` of an unknown key answers `NULL`, as `GET` does.
- `END` stops. Transactions that are still open are then rolled back. The same happens when the lines run out.
- `run(lines, store=None)` can get a store that already has content.
=== start: kv/__init__.py
=== start: kv/store.py
class Store:
    def __init__(self):
        self._data = {}

    def set(self, key, value):
        self._data[key] = value

    def get(self, key, default=None):
        return self._data.get(key, default)

    def delete(self, key):
        del self._data[key]
=== start: kv/shell.py
from kv.store import Store


def run(lines):
    """Run the commands and return the answers. SET answers nothing."""
    store, answers = Store(), []
    for line in lines:
        command, *words = line.split()
        if command == "SET":
            store.set(words[0], words[1])
        elif command == "GET":
            answers.append(store.get(words[0], "NULL"))
        elif command == "DELETE":
            store.delete(words[0])
        elif command == "END":
            break
    return answers
=== start: tests/test_kv.py
from kv.shell import run


def test_commands():
    assert run(["SET a 1", "GET a", "DELETE a", "GET a", "END", "GET a"]) == ["1", "NULL"]
=== solution: kv/store.py
class NoTransaction(Exception):
    pass


GONE = object()


class Store:
    def __init__(self):
        self._data = {}
        self._counts = {}
        self._undo = []           # per open transaction: key -> the value before it, or GONE

    def _put(self, key, value):
        old = self._data.get(key, GONE)
        if old is not GONE:
            self._counts[old] -= 1
            if not self._counts[old]:
                del self._counts[old]
        if value is GONE:
            self._data.pop(key, None)
        else:
            self._data[key] = value
            self._counts[value] = self._counts.get(value, 0) + 1
        return old

    def _change(self, key, value):
        if value is not GONE:
            hash(value)
        old = self._put(key, value)
        if self._undo:
            self._undo[-1].setdefault(key, old)

    def set(self, key, value):
        self._change(key, value)

    def get(self, key, default=None):
        return self._data.get(key, default)

    def delete(self, key):
        if key not in self._data:
            raise KeyError(key)
        self._change(key, GONE)

    def count(self, value):
        return self._counts.get(value, 0)

    def begin(self):
        self._undo.append({})

    def _close(self):
        if not self._undo:
            raise NoTransaction("No transaction is open.")
        return self._undo.pop()

    def commit(self):
        done = self._close()
        if self._undo:
            for key, old in done.items():
                self._undo[-1].setdefault(key, old)

    def rollback(self):
        for key, old in self._close().items():
            self._put(key, old)

    def changes(self):
        before = {}
        for undo in self._undo:
            for key, old in undo.items():
                before.setdefault(key, old)
        result = {}
        for key, old in before.items():
            new = self._data.get(key, GONE)
            if new is GONE and old is GONE or (new is not GONE and old is not GONE and new == old):
                continue
            result[key] = (None if old is GONE else old, None if new is GONE else new)
        return result
=== solution: kv/shell.py
from kv.store import NoTransaction, Store

WORDS = {"GET": 1, "DELETE": 1, "COUNT": 1, "BEGIN": 0, "COMMIT": 0, "ROLLBACK": 0, "END": 0}


def run(lines, store=None):
    """Run the commands and return the answers. SET answers nothing."""
    store, answers, depth = Store() if store is None else store, [], 0
    for line in lines:
        command, _, rest = line.strip().partition(" ")
        command, rest = command.upper(), rest.strip()
        if command == "SET":
            words = rest.split(None, 1)
            if len(words) == 2:
                store.set(*words)
            else:
                answers.append("ERROR")
            continue
        words = rest.split()
        if WORDS.get(command) != len(words):
            answers.append("ERROR")
        elif command == "GET":
            answers.append(store.get(words[0], "NULL"))
        elif command == "DELETE":
            try:
                store.delete(words[0])
            except KeyError:
                answers.append("NULL")
        elif command == "COUNT":
            answers.append(store.count(words[0]))
        elif command == "BEGIN":
            store.begin()
            depth += 1
        elif command == "END":
            break
        elif not depth:
            answers.append("NO TRANSACTION")
        else:
            store.commit() if command == "COMMIT" else store.rollback()
            depth -= 1
    for _ in range(depth):
        store.rollback()
    return answers
=== hidden: test_transactions.py
import time

import pytest

from kv.shell import run
from kv.store import NoTransaction, Store


def test_rollback():
    s = Store()
    s.set("a", 1), s.set("b", 2)
    s.begin()
    s.set("a", 5), s.delete("b"), s.set("c", 3), s.set("a", 6)
    s.rollback()
    assert (s.get("a"), s.get("b"), s.get("c", "no")) == (1, 2, "no")
    assert (s.count(1), s.count(2), s.count(3), s.count(5)) == (1, 1, 0, 0)


def test_nested():
    s = Store()
    s.set("a", 1)
    s.begin(), s.set("a", 2)
    s.begin(), s.set("a", 3), s.set("b", 3)
    s.commit()
    assert (s.get("a"), s.count(3)) == (3, 2)
    s.rollback()
    assert (s.get("a"), s.get("b"), s.count(3), s.count(1)) == (1, None, 0, 1)


def test_inner_rollback():
    s = Store()
    s.begin(), s.set("a", 1), s.begin(), s.delete("a"), s.rollback(), s.commit()
    assert s.get("a") == 1
    with pytest.raises(NoTransaction):
        s.rollback()
    with pytest.raises(NoTransaction):
        s.commit()


def test_delete_unknown():
    s = Store()
    s.begin()
    with pytest.raises(KeyError):
        s.delete("a")
    assert s.changes() == {}
    s.rollback()
    assert s.get("a", "no") == "no"


def test_none_is_a_value():
    s = Store()
    s.set("a", None)
    s.begin(), s.set("a", 1), s.rollback()
    assert s.get("a", "no") is None and s.count(None) == 1


def test_changes():
    s = Store()
    s.set("a", 1), s.set("b", 2), s.set("c", 3)
    assert s.changes() == {}
    s.begin(), s.set("a", 5), s.set("b", 9)
    s.begin(), s.delete("c"), s.set("d", 4), s.set("a", 6), s.set("b", 2), s.set("e", 1), s.delete("e")
    assert s.changes() == {"a": (1, 6), "c": (3, None), "d": (None, 4)}
    s.commit()
    assert s.changes() == {"a": (1, 6), "c": (3, None), "d": (None, 4)}
    s.commit()
    assert s.changes() == {}


def test_count_is_fast():
    s = Store()
    for n in range(50_000):
        s.set(n, n % 7)
    started = time.perf_counter()
    for _ in range(5_000):
        s.count(3)
    assert time.perf_counter() - started < 1
    assert s.count(3) == 7143


def test_shell_transactions():
    answers = run(["SET a 1", "BEGIN", "SET a 2", "COUNT 2", "ROLLBACK", "GET a", "COUNT 2", "COMMIT", "ROLLBACK"])
    # "The number" can be 1 or "1", so both count.
    assert [str(answer) for answer in answers] == ["1", "1", "0", "NO TRANSACTION", "NO TRANSACTION"]


def test_shell_words():
    assert run(["  set Name Ada  Lovelace ", "get Name", "GET name"]) == ["Ada  Lovelace", "NULL"]
    assert run(["SET a", "GET", "GET a b", "JUMP", "", "BEGIN now", "DELETE a", "COUNT"]) == ["ERROR"] * 6 + ["NULL", "ERROR"]


def test_shell_end():
    for lines in (["BEGIN", "SET a 2", "BEGIN", "SET b 1", "END", "SET a 9"], ["BEGIN", "SET a 2", "BEGIN", "DELETE a"]):
        store = Store()
        store.set("a", "1")
        assert run(lines, store) == []
        assert store.get("a") == "1" and store.get("b") is None
        with pytest.raises(NoTransaction):
            store.commit()


def test_shell_uses_an_empty_store_too():
    store = Store()
    run(["SET a 1"], store)
    assert store.get("a") == "1"
