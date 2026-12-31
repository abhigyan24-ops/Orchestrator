import shutil

import pytest

from core.qa_runner import run_test_suite, synthesize_smoke_test_if_missing

NO_DATABASE = True


def smoke(root, files):
    for path, text in files.items():
        if text is not None:
            (root / path).parent.mkdir(parents=True, exist_ok=True)
            (root / path).write_text(text, encoding="utf-8")
    synthesize_smoke_test_if_missing(str(root), files)
    return run_test_suite(str(root))


@pytest.mark.skipif(not shutil.which("node"), reason="needs Node")
@pytest.mark.parametrize("files, good", [
    ({"lib/a.js": "module.exports = 1;\n", "lib/deep/b.mjs": "export const b = 1;\nawait 0;\n"}, True),      # neither at the top nor in src
    ({"lib/a.js": "module.exports = {;\n"}, False),
    ({"lib/a.js": ""}, False),
    ({"index.html": "<!doctype html><p>Hi", "style.css": "p {}"}, True),
    ({"index.html": "Hi"}, False),
    ({"config.json": "{,}"}, False),
    ({"lib/old.js": None}, True),
])
def test_without_tests_every_changed_file_is_checked_where_it_is(tmp_path, files, good):
    passed, output = smoke(tmp_path, files)
    assert passed is good, output
