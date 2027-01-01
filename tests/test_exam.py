"""The exam for the examiner's checks (bench/exam.py): planting mistakes, reading results, and how much is luck."""
import pytest

from bench.exam import counts, failing, luck, variants, with_mistake

CODE = '''"""Adds a < b."""
import os

def small(a):
    # a < 3
    return a < 3 and not os.sep
'''


def test_mistakes_are_planted_only_where_code_runs():
    found = list(variants(CODE, "python"))
    assert {line for line, _ in found} == {5}            # not in the text at the top, the import, the comment or the line that opens the function
    said = {says.strip() for _, says in found}
    assert {"return a <= 3 and not os.sep", "return a < 4 and not os.sep", "return a < 3 or not os.sep", "pass"} <= said
    assert with_mistake(CODE, {"line": 5, "says": "    pass"}).endswith("# a < 3\n    pass\n")
    assert [says for _, says in variants("const n = 1;", "javascript")] == ["const n = 2;", ";"]


@pytest.mark.parametrize("output, passed_failed, names", [
    ("FAILED tests/test_a.py::test_one - assert 1 == 2\n1 failed, 3 passed in 0.02s", (3, 1), {"test_one"}),
    ("ok 1 - adds\nnot ok 2 - takes away\n# pass 1\n# fail 1", (1, 1), {"takes away"}),
    ("SyntaxError", (0, 0), set()),
])
def test_results_of_python_and_node(output, passed_failed, names):
    assert counts(output) == passed_failed and failing(output) == names


def test_luck():
    assert luck([.1, .2, .3]) == 1 / 8                   # only one of the eight ways is as good
    assert luck([.1, -.1]) == 3 / 4 and luck([0, 0]) == 1
