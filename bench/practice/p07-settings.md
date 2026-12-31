title: Show what changed in the settings
level: medium
language: python

Add `changes(old, new)` to `config/compare.py`. Both are dictionaries that can contain further dictionaries. It returns a sorted list of texts, one for each difference:

- `+ server.port = 80` for a value that is new, `- server.port = 80` for one that is gone, and `~ server.port: 80 -> 8080` for one that changed.
- The path joins the keys with dots. Values are written as `repr` does.
- Only the innermost values are listed: a new dictionary with two values gives two lines. An empty dictionary counts as a value, `{}`.
- When a dictionary becomes a plain value, its values are gone and the plain value is new, and the other way round.
- `1` and `True` are different, and so are `1` and `1.0`.
- Lines are sorted by their path, and for the same path `-` comes before `+`.
=== start: config/__init__.py
=== start: config/compare.py
"""Compare two versions of the settings."""
=== solution: config/compare.py
"""Compare two versions of the settings."""


def _flat(value, path=""):
    if isinstance(value, dict) and value:
        result = {}
        for key, inner in value.items():
            result |= _flat(inner, f"{path}.{key}" if path else str(key))
        return result
    return {path: value} if path else {}


def changes(old, new):
    a, b = _flat(old), _flat(new)
    lines = []
    for path in sorted(a.keys() | b.keys()):
        if path in a and path in b:
            x, y = a[path], b[path]
            if type(x) is not type(y) or x != y:
                if isinstance(x, dict) or isinstance(y, dict):
                    lines += [f"- {path} = {x!r}", f"+ {path} = {y!r}"]
                else:
                    lines.append(f"~ {path}: {x!r} -> {y!r}")
        elif path in a:
            lines.append(f"- {path} = {a[path]!r}")
        else:
            lines.append(f"+ {path} = {b[path]!r}")
    return lines
=== hidden: test_compare.py
from config.compare import changes


def test_the_three_kinds():
    old = {"server": {"port": 80, "host": "a"}, "debug": True}
    new = {"server": {"port": 8080, "host": "a"}, "name": "x"}
    assert changes(old, new) == ["- debug = True", "+ name = 'x'", "~ server.port: 80 -> 8080"]


def test_nothing():
    assert changes({}, {}) == [] and changes({"a": {"b": 1}}, {"a": {"b": 1}}) == []


def test_innermost_values():
    assert changes({}, {"a": {"c": 1, "b": {"d": 2}}}) == ["+ a.b.d = 2", "+ a.c = 1"]
    assert changes({"a": {}}, {}) == ["- a = {}"]


def test_dictionary_and_value():
    assert changes({"a": {"b": 1}}, {"a": 5}) == ["+ a = 5", "- a.b = 1"]
    assert changes({"a": 5}, {"a": {"b": 1}}) == ["- a = 5", "+ a.b = 1"]


def test_types():
    assert changes({"a": 1}, {"a": True}) == ["~ a: 1 -> True"] and changes({"a": 1}, {"a": 1.0}) == ["~ a: 1 -> 1.0"]
    assert changes({"a": None}, {"a": 0}) == ["~ a: None -> 0"] and changes({"a": None}, {}) == ["- a = None"]


def test_inputs_stay():
    old, new = {"a": {"b": 1}}, {"a": {"b": 2}}
    changes(old, new)
    assert old == {"a": {"b": 1}} and new == {"a": {"b": 2}}
