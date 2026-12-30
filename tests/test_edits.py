import pytest

from core.edits import EditError, apply_changes, make_diff, parse_changes, parse_looks
from core.repo_map import RepoMap, excerpt, outline, share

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


def test_a_file_that_was_seen_in_parts_is_not_replaced(repo):
    changes = parse_changes("```python app.py\nx = 1\n```")
    with pytest.raises(EditError, match="only parts"):
        apply_changes(str(repo), changes, set(), None, {"app.py"})
    apply_changes(str(repo), parse_changes(edit("app.py", "    return a - b", "    return b - a")), set(), None, {"app.py"})
    assert "return b - a" in (repo / "app.py").read_text()


LONG = "import os\n\n" + "\n".join(f"\ndef part_{i}(x):\n" + "".join(f"    x += {n}\n" for n in range(30)) + "    return x\n" for i in range(40)) \
    + "\n\n# Counts the money.\n@cached\ndef total_price(cart):\n    return sum(cart)\n"


def test_an_excerpt_has_the_parts_that_matter_and_says_what_is_missing():
    text = excerpt("shop/cart.py", LONG, 'The total price is wrong. File "shop/cart.py", line 300, in part_8', 3000)
    assert len(text) <= 3000 and text.startswith("import os")
    assert "# Counts the money.\n@cached\ndef total_price(cart):\n    return sum(cart)" in text and LONG.split("\n")[299] in text
    kept = [line for line in text.split("\n") if not line.startswith("[...")]
    assert all(line in LONG for line in kept)
    # Every line is either there or counted as missing.
    import re
    missing = sum(int(b) - int(a) + 1 for a, b in re.findall(r"^\[\.\.\. lines (\d+)-(\d+) are not shown", text, re.M))
    assert missing + len(kept) == len(LONG.split("\n"))
    assert "def part_20" in excerpt("cart.py", LONG, "", 4000, [(LONG[:LONG.index("def part_20")].count("\n") + 1,) * 2])


@pytest.mark.parametrize("path", ["a.js", "a.md", "a.txt", "broken.py", "a.css"])
def test_an_excerpt_works_for_every_kind_of_file(path):
    text = "\n".join(f"function part{i}() {{\n    call({i});\n}}\n" for i in range(400))
    short = excerpt(path, text, "change part77", 3000)
    assert len(short) <= 3200 and "are not shown" in short and "call(77);" in short
    assert excerpt(path, "x" * 50_000, "x", 3000)


def test_room_is_shared_between_files():
    assert share({"small": 100, "huge": 50_000, "large": 9000, "medium": 3000}, 12_000) == {"small": 100, "huge": 4450, "large": 4450, "medium": 3000}
    assert list(share({f"f{i}": 5000 for i in range(20)}, 12_000)) == [f"f{i}" for i in range(8)]
    assert share({}, 100) == {} and share({"a": 10}, 5) == {"a": 5}


@pytest.mark.parametrize("reply,wanted", [
    ("Let me see.\n```show\ncore/a.py\ncore/b.py 10-20\ncore/c.py: 5 - 9\nsearch apply_schema\n```", [("core/a.py", None), ("core/b.py", (10, 20)), ("core/c.py", (5, 9)), ("search apply_schema", None)]),
    ("```show\n../secret\n/etc/passwd\n.git/config\n```", []),
    ("```show\na.py\n```\n```python a.py\nx = 1\n```", []),
    ("No block.", []),
])
def test_requests_to_see_more(reply, wanted):
    assert parse_looks(reply) == wanted
