title: Extend a formula language
level: hard
language: python

`evaluate(text, names)` in `formula/` calculates formulas like `1 + 2 * 3`. `tokens.py` splits the text and `parser.py` calculates. Extend both:

- Parentheses, and `-` as a sign: `-(2 + 3)`, `2 * -3`, `--2`.
- `^` for powers. It binds tighter than everything else and to the right: `2 ^ 3 ^ 2` is `512`. A sign before it is applied afterwards: `-2 ^ 2` is `-4`. A sign may follow it: `2 ^ -1` is `0.5`.
- Decimal numbers such as `1.5` and `.5`.
- Names, which start with a letter or `_` and go on with letters, digits or `_`. Their value comes from the dictionary `names`.
- The functions `min` and `max` with one or more arguments, and `round` with one or two, like those of Python: `max(1, 2 + 3)`. A name is a function only when `(` follows it.
- Comparisons `<`, `<=`, `>`, `>=`, `==` and `!=`, which bind the weakest and give `True` or `False`. Only one comparison is allowed on each level of parentheses: `1 < 2 < 3` is an error, `(1 < 2) == (3 < 4)` is not.

Every mistake in a formula raises `FormulaError` with an attribute `position`, counted from 0: an unexpected character, a token in the wrong place, an unknown name or function, a wrong number of arguments (the position of the function name) and a division by zero (the position of the `/`). When the text ends too early, the position is the length of the text. `/` is the normal division.
=== start: formula/__init__.py
from formula.parser import evaluate
from formula.tokens import FormulaError
=== start: formula/tokens.py
import re


class FormulaError(Exception):
    def __init__(self, message, position):
        super().__init__(f"{message} at position {position}")
        self.position = position


def tokenize(text):
    """A list of (kind, value, position)."""
    tokens, at = [], 0
    while at < len(text):
        if text[at].isspace():
            at += 1
            continue
        match = re.match(r"\d+", text[at:])
        if match:
            tokens.append(("number", int(match.group()), at))
            at += match.end()
        elif text[at] in "+-*/":
            tokens.append(("sign", text[at], at))
            at += 1
        else:
            raise FormulaError(f"Unexpected {text[at]!r}", at)
    tokens.append(("end", None, len(text)))
    return tokens
=== start: formula/parser.py
from formula.tokens import FormulaError, tokenize


def evaluate(text, names=None):
    tokens = tokenize(text)
    value, at = _sum(tokens, 0)
    kind, found, position = tokens[at]
    if kind != "end":
        raise FormulaError(f"Unexpected {found!r}", position)
    return value


def _sum(tokens, at):
    value, at = _product(tokens, at)
    while tokens[at][1] in ("+", "-"):
        sign = tokens[at][1]
        right, at = _product(tokens, at + 1)
        value = value + right if sign == "+" else value - right
    return value, at


def _product(tokens, at):
    value, at = _number(tokens, at)
    while tokens[at][1] in ("*", "/"):
        sign = tokens[at][1]
        right, at = _number(tokens, at + 1)
        value = value * right if sign == "*" else value / right
    return value, at


def _number(tokens, at):
    kind, value, position = tokens[at]
    if kind != "number":
        raise FormulaError("A number is missing", position)
    return value, at + 1
=== start: tests/test_formula.py
import pytest

from formula import FormulaError, evaluate


def test_order():
    assert evaluate("1 + 2 * 3 - 4 / 2") == 5


def test_error():
    with pytest.raises(FormulaError) as error:
        evaluate("1 + * 2")
    assert error.value.position == 4
=== solution: formula/tokens.py
import re


class FormulaError(Exception):
    def __init__(self, message, position):
        super().__init__(f"{message} at position {position}")
        self.position = position


PATTERN = re.compile(r"(?P<number>[0-9]+(?:\.[0-9]+)?|\.[0-9]+)|(?P<name>[^\W\d]\w*)|(?P<sign><=|>=|==|!=|[-+*/^(),<>])")


def tokenize(text):
    """A list of (kind, value, position)."""
    tokens, at = [], 0
    while at < len(text):
        if text[at].isspace():
            at += 1
            continue
        match = PATTERN.match(text, at)
        if not match:
            raise FormulaError(f"Unexpected {text[at]!r}", at)
        kind, value = match.lastgroup, match.group()
        if kind == "number":
            value = float(value) if "." in value else int(value)
        tokens.append((kind, value, at))
        at = match.end()
    tokens.append(("end", None, len(text)))
    return tokens
=== solution: formula/parser.py
import operator

from formula.tokens import FormulaError, tokenize

COMPARE = {"<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge, "==": operator.eq, "!=": operator.ne}
FUNCTIONS = {"min": (lambda *a: min(a), 1, None), "max": (lambda *a: max(a), 1, None), "round": (round, 1, 2)}


def evaluate(text, names=None):
    parser = Parser(tokenize(text), names or {})
    value = parser.comparison()
    if parser.kind != "end":
        parser.unexpected()
    return value


class Parser:
    def __init__(self, tokens, names):
        self.tokens, self.names, self.at = tokens, names, 0

    kind = property(lambda self: self.tokens[self.at][0])
    position = property(lambda self: self.tokens[self.at][2])

    def unexpected(self):
        raise FormulaError(f"Unexpected {self.tokens[self.at][1]!r}" if self.kind != "end" else "Something is missing", self.position)

    def take(self, *signs):
        kind, value, _ = self.tokens[self.at]
        if kind == "sign" and value in signs:
            self.at += 1
            return value
        return None

    def expect(self, sign):
        if not self.take(sign):
            self.unexpected()

    def comparison(self):
        value = self.sum()
        sign = self.take(*COMPARE)
        return COMPARE[sign](value, self.sum()) if sign else value

    def sum(self):
        value = self.product()
        while sign := self.take("+", "-"):
            right = self.product()
            value = value + right if sign == "+" else value - right
        return value

    def product(self):
        value = self.signed()
        while True:
            position = self.position
            sign = self.take("*", "/")
            if not sign:
                return value
            right = self.signed()
            value = value * right if sign == "*" else self.calculate(lambda: value / right, position)

    def signed(self):
        return -self.signed() if self.take("-") else self.power()

    def power(self):
        value, position = self.atom(), self.position
        if self.take("^"):
            right = self.signed()
            return self.calculate(lambda: value ** right, position)
        return value

    def calculate(self, action, position):
        try:
            return action()
        except (ArithmeticError, TypeError, ValueError) as error:
            raise FormulaError(str(error), position) from None

    def atom(self):
        kind, value, position = self.tokens[self.at]
        if kind == "number":
            self.at += 1
            return value
        if self.take("("):
            value = self.comparison()
            self.expect(")")
            return value
        if kind != "name":
            self.unexpected()
        self.at += 1
        if not self.take("("):
            if value not in self.names:
                raise FormulaError(f"Unknown name {value}", position)
            return self.names[value]
        if value not in FUNCTIONS:
            raise FormulaError(f"Unknown function {value}", position)
        arguments = []
        if not self.take(")"):
            arguments.append(self.comparison())
            while self.take(","):
                arguments.append(self.comparison())
            self.expect(")")
        function, least, most = FUNCTIONS[value]
        if len(arguments) < least or (most and len(arguments) > most):
            raise FormulaError(f"{value} got {len(arguments)} arguments", position)
        return self.calculate(lambda: function(*arguments), position)
=== hidden: test_extended.py
import pytest

from formula import FormulaError, evaluate


@pytest.mark.parametrize("text,value", [
    ("(1 + 2) * 3", 9), ("-(2 + 3)", -5), ("2 * -3", -6), ("--2", 2), ("5 - -2", 7), ("10 - 2 - 3", 5), ("8 / 4 / 2", 1),
    ("2 ^ 3 ^ 2", 512), ("-2 ^ 2", -4), ("2 ^ -1", 0.5), ("2 * 3 ^ 2", 18), ("(-2) ^ 2", 4), ("2 ^ -1 ^ 2", 0.5),
    ("1.5 + .5", 2), ("7 / 2", 3.5),
    ("max(1, 2 + 3)", 5), ("min(4)", 4), ("min(3, max(1, 2), 5)", 2), ("round(2.567, 2)", 2.57), ("round(2.4)", 2),
])
def test_values(text, value):
    assert evaluate(text, {}) == pytest.approx(value)


@pytest.mark.parametrize("text,value", [
    ("1 + 1 == 2", True), ("1 != 1", False), ("2 <= 1", False), ("2>=2", True), ("1 < 2", True), ("3 > 4", False), ("(1 < 2) == (3 < 4)", True),
])
def test_comparisons(text, value):
    assert evaluate(text) is value


def test_names():
    assert evaluate("price * n_2 + _x", {"price": 3, "n_2": 4, "_x": 1}) == 13
    assert evaluate("max + max(1, 2)", {"max": 10}) == 12


@pytest.mark.parametrize("text,position", [
    ("1 + $", 4), ("1 < 2 < 3", 6), ("(1 + 2", 6), ("1 + ", 4), ("", 0), ("1 2", 2), (")", 0), ("2 + foo", 4), ("1 + foo(2)", 4),
    ("1 + round(1, 2, 3)", 4), ("min()", 0), ("max(1,)", 6), ("6 / (3 - 3)", 2), ("1 + 4 / 0", 6), ("1 = 1", 2), ("max(1 2)", 6),
])
def test_positions(text, position):
    with pytest.raises(FormulaError) as error:
        evaluate(text, {})
    assert error.value.position == position


def test_old_behaviour():
    assert evaluate("1 + 2 * 3 - 4 / 2") == 5
