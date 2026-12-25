import pytest

from core.edits import EditError, apply_changes, make_diff, parse_changes
from core.repo_map import RepoMap, outline

APP = "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n"


def edit(path, search, replace):
    return f"```python {path}\n<<<<<<< SEARCH\n{search}\n=======\n{replace}\n>>>>>>> REPLACE\n```"


@pytest.fixture
def repo(tmp_path):
    (tmp_path / "app.py").write_text(APP, newline="\n")
    return tmp_path


def run(repo, reply, shown=("app.py",)):
    return apply_changes(str(repo), parse_changes(reply), set(shown))


def test_a_small_edit_leaves_the_rest_alone(repo):
    run(repo, edit("app.py", "    return a - b", "    return a - b - 0"))
    assert (repo / "app.py").read_text() == APP.replace("a - b", "a - b - 0")


def test_an_edit_with_lost_indentation_still_fits(repo):
    run(repo, edit("app.py", "return a - b", "if b:\n    return a - b\nreturn a"))
    assert (repo / "app.py").read_text().endswith("def sub(a, b):\n    if b:\n        return a - b\n    return a\n")


def test_windows_line_ends_are_kept(tmp_path):
    (tmp_path / "app.py").write_bytes(APP.replace("\n", "\r\n").encode())
    run(tmp_path, edit("app.py", "    return a - b", "    return b - a"))
    assert (tmp_path / "app.py").read_bytes() == APP.replace("a - b", "b - a").replace("\n", "\r\n").encode()


@pytest.mark.parametrize("reply,message", [
    (edit("app.py", "not there", "x"), "not in the file"),
    (edit("app.py", "(a, b):", "x"), "appears 2 times"),
    (edit("new.py", "x", "y"), "does not exist"),
    ("```python\nprint(1)\n```", "names its file"),
    ("```python app.py\nprint(1)\n", "cut off"),
    ("```python new.py\nx = 1\n>>>>>>> ADD_CODES\n```", "leftover"),
    ("```python ../evil.py\nx = 1\n```", "outside"),
    ("```python .git/hooks/post-commit\nx\n```", "outside"),
    ("```python sub/.git/config\nx\n```", "outside"),
])
def test_unusable_answers_explain_themselves(repo, reply, message):
    with pytest.raises(EditError, match=message):
        run(repo, reply)
    assert (repo / "app.py").read_text() == APP


def test_one_bad_change_stops_all_of_them(repo):
    with pytest.raises(EditError):
        run(repo, "```python good.py\nx = 1\n```\n" + edit("app.py", "nope", "x"))
    assert not (repo / "good.py").exists()


def test_a_file_that_was_not_shown_cannot_be_overwritten(repo):
    with pytest.raises(EditError, match="have not seen"):
        run(repo, "```python app.py\nx = 1\n```", shown=())


def test_file_names_from_other_places(repo):
    names = lambda reply: [c.path for c in parse_changes(reply)]
    assert names("**src/a.py**\n```python\nx = 1\n```") == ["src/a.py"]
    assert names("```js\n// src/a.js\nlet x\n```") == ["src/a.js"]
    assert names("```bash\nnpm install\n```\n```css title=\"a/b.css\"\np {}\n```") == ["a/b.css"]
    assert names("````markdown README.md\n```\ncode\n```\n````") == ["README.md"]
    assert names("```dockerfile Dockerfile\nFROM x\n```") == ["Dockerfile"]
    assert names("<think>```python wrong.py\nx\n```</think>```python right.py\nx\n```") == ["right.py"]


def test_existing_tests_cannot_disappear(tmp_path):
    old = "def test_a():\n    pass\n\n\nasync def test_b():\n    pass\n"
    (tmp_path / "test_x.py").write_text(old)
    change = lambda text: apply_changes(str(tmp_path), parse_changes(f"```python test_x.py\n{text}\n```"), {"test_x.py"}, {"test_x.py": old})
    with pytest.raises(EditError, match="had 2 tests and would have 1.*Missing: test_b"):
        change("def test_a():\n    pass")
    assert (tmp_path / "test_x.py").read_text() == old
    change("def test_a():\n    pass\n\n\ndef test_renamed():\n    pass")
    js = "it('adds', () => {})\ntest(\"b\", () => {})\n"
    (tmp_path / "a.test.js").write_text(js)
    with pytest.raises(EditError, match="had 2 tests"):
        apply_changes(str(tmp_path), parse_changes("```js a.test.js\nit('adds', () => {})\n```"), {"a.test.js"}, {"a.test.js": js})


def test_delete_and_diff(repo):
    before = {"app.py": APP, "b.py": None}
    after = run(repo, "```delete app.py\n```\n```python b.py\nx = 1\n```")
    assert not (repo / "app.py").exists()
    diff = make_diff(before, after)
    assert "--- a/app.py\n+++ /dev/null" in diff and "--- /dev/null\n+++ b/b.py" in diff and "+x = 1" in diff


def test_outlines():
    assert outline("a.py", "class A:\n    def go(self): pass\nasync def run(x, y): pass\n") == ["class A: go", "run(x, y)"]
    js = "export function load(a) {}\nconst save = async (x) => {}\nconst N = 3\nexport default class Box {}\n"
    assert outline("a.js", js) == ["load", "save", "class Box"]


def test_the_map_finds_the_files_that_matter(tmp_path):
    for name in ("invoice", "login", "mail", "menu"):
        (tmp_path / f"{name}.py").write_text(f"def make_{name}():\n    return '{name}'\n")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules/x.js").write_text("invoice")
    (tmp_path / "logo.png").write_bytes(b"\0\1\2")
    repo = RepoMap(str(tmp_path))
    assert repo.rank("Round the invoice total")[0] == "invoice.py"
    assert repo.rank("Fix a bug in menu.py about invoice")[0] == "menu.py"
    assert "logo.png" in repo.overview(1000) and "node_modules" not in repo.overview(1000)
    assert repo.choose(["mail.py", "made_up.py"], "invoice", 1000) == ["mail.py", "invoice.py"]
    assert len(repo.overview(40)) < 90 and "not listed" in repo.overview(30)
