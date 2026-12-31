import pytest

from core.edits import EditError, apply_changes, make_diff, parse_changes, parse_looks
from core.repo_map import RepoMap, excerpt, outline, share

NO_DATABASE = True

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


def test_the_last_version_counts_when_a_model_corrects_itself(repo):
    first = edit("app.py", "def add(a, b):\n    return a + b", "def add(a, b):\n    return sum(a, b)")
    second = edit("app.py", "    return a + b", "    return sum((a, b))")
    other = edit("app.py", "    return a - b", "    return b - a")
    run(repo, f"{first}\nWait, that is wrong.\n{first}\n{other}\nOnly this line:\n{second}")
    assert (repo / "app.py").read_text() == APP.replace("a + b", "sum((a, b))").replace("a - b", "b - a")
    # The other way round: first one line, then the complete function.
    (repo / "app.py").write_text(APP, newline="\n")
    run(repo, f"{second}\n{first}")
    assert (repo / "app.py").read_text() == APP.replace("a + b", "sum(a, b)")


@pytest.mark.parametrize("first,second", [
    (("def plus(a, b):\n    return a + b", "def plus(a, b):\n    return b + a"), ("    return a + b", "    return sum((a, b))")),       # copied wrongly
    (("def add(a, b):\n    return a + b", "def add(a, b, c=0):\n    return a + b + c"), ("    return a + b", "    return b + a")),       # c would be lost
    (("    return a + b", "    return b + a"), ("def add(a, b):\n    return a + b", "def add(a, b, c=0):\n    return a + b")),            # b + a would be lost
])
def test_no_change_is_dropped_in_silence(repo, first, second):
    with pytest.raises(EditError, match="not in the file"):
        run(repo, f"{edit('app.py', *first)}\n{edit('app.py', *second)}")
    assert (repo / "app.py").read_text() == APP


def test_empty_lines_around_the_search_do_not_matter(repo):
    run(repo, edit("app.py", "\n    return a - b\n\n", "\n    return b - a\n\n"))
    assert (repo / "app.py").read_text() == APP.replace("a - b", "b - a")
    run(repo, edit("app.py", "    return b - a\n", "    return b - a\n\n\ndef mul(a, b):\n    return a * b"))
    assert (repo / "app.py").read_text() == APP.replace("a - b", "b - a") + "\n\ndef mul(a, b):\n    return a * b\n"


def test_windows_line_ends_are_kept(tmp_path):
    (tmp_path / "app.py").write_bytes(APP.replace("\n", "\r\n").encode())
    run(tmp_path, edit("app.py", "    return a - b", "    return b - a"))
    assert (tmp_path / "app.py").read_bytes() == APP.replace("a - b", "b - a").replace("\n", "\r\n").encode()


@pytest.mark.parametrize("reply,message", [
    (edit("app.py", "not there", "x"), "not in the file"),
    (edit("app.py", "(a, b):", "x"), "appears 2 times"),
    (edit("new.py", "x", "y"), "does not exist"),
    ("```python\nprint(1)\n```", "names its file"),
    ("I added the function and its tests.", "no code block"),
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
    assert names("```\nsrc/a.js\n```\n```js\nlet x\n```\n```js\nlet y = a/b\n```") == ["src/a.js"]
    assert names("```bash\nnpm install\n```\n```css title=\"a/b.css\"\np {}\n```") == ["a/b.css"]
    assert names("````markdown README.md\n```\ncode\n```\n````") == ["README.md"]
    assert names("```dockerfile Dockerfile\nFROM x\n```") == ["Dockerfile"]
    assert names("<think>```python wrong.py\nx\n```</think>```python right.py\nx\n```") == ["right.py"]


APP_BLOCK = "\n```python app.py\nx = 1\n```"


@pytest.mark.parametrize("reply,wanted", [
    ("```py\nshop/cart.py\nclass Cart: pass\n```\n\n```py\ntests/test_cart.py\n\nfrom shop.cart import Cart\n```",
     {"shop/cart.py": "class Cart: pass\n", "tests/test_cart.py": "from shop.cart import Cart\n"}),
    ("```javascript\nlib/time.js\n<<<<<<< SEARCH\na\n=======\nb\n>>>>>>> REPLACE\n```", {"lib/time.js": [("a\n", "b\n")]}),
    # It only looks like a name: a list of files, a tree of files, a command, a remark, another language
    ("```py\nshop/cart.py\ntests/test_cart.py\n```" + APP_BLOCK, {"app.py": "x = 1\n"}),
    ("```text\nrequirements.txt\n├── app.py\n```" + APP_BLOCK, {"app.py": "x = 1\n"}),
    ("```\nshop/cart.py\nis new\n```" + APP_BLOCK, {"app.py": "x = 1\n"}),
    ("```sh\nscripts/run.sh\nls\n```" + APP_BLOCK, {"app.py": "x = 1\n"}),
    ("```python\nlib/time.js\nlet x\n```" + APP_BLOCK, {"app.py": "x = 1\n"}),
])
def test_a_name_on_the_first_line_of_a_block(reply, wanted):
    assert {c.path: c.content if c.content is not None else c.pairs for c in parse_changes(reply)} == wanted


README = """# Shop

Install it:

```
pip install shop
```

Then use it:

```python
from shop import Cart
```

```yaml title="shop.yml"
debug: true
```

That is all.
"""


def files(reply):
    return {c.path: c.content if c.content is not None else c.pairs for c in parse_changes(reply)}


@pytest.mark.parametrize("reply,wanted", [
    (f"Done.\n\n```markdown README.md\n{README}```\n\n```python app.py\nx = 1\n```\nThat should do.", {"README.md": README, "app.py": "x = 1\n"}),
    (f"```markdown README.md\n{README}```\n", {"README.md": README}),
    (f"````markdown README.md\n{README}````\nRun it:\n```bash\nmake\n```", {"README.md": README}),
    (f"```python app.py\nx = 1\n```\n\nREADME.md\n```markdown\n{README}```\n", {"README.md": README, "app.py": "x = 1\n"}),
    ("```md README.md\n# Shop\n```\nRun it:\n```bash\nmake\n```", {"README.md": "# Shop\n"}),
    ("```md README.md\n# Shop\n```\n```\n", {"README.md": "# Shop\n"}),                                          # closed twice
    ("```md README.md\n# Shop\n```bash\nmake\n```\n", {"README.md": "# Shop\n```bash\nmake\n```\n"}),          # closed once for both
    ("```md README.md\n# Shop\n\n```python app.py\nx = 1\n```", {"README.md": "# Shop\n\n", "app.py": "x = 1\n"}),   # not closed at all
    ("```md README.md\n<<<<<<< SEARCH\n```\nmake\n```\n=======\n```bash\nmake all\n```\n>>>>>>> REPLACE\n```\n```python app.py\nx = 1\n```",
     {"README.md": [("```\nmake\n```\n", "```bash\nmake all\n```\n")], "app.py": "x = 1\n"}),
    ('```python app.py\ndef f():\n    """Like this:\n    ```\n    f()\n    ```\n    """\n```\nRun it:\n```\npytest\n```',
     {"app.py": 'def f():\n    """Like this:\n    ```\n    f()\n    ```\n    """\n'}),
    ("```python app.py\nx = 1\n```bash\npytest\n```", {"app.py": "x = 1\n"}),
    ("```python path/to/app.py\r\nx = 1\r\n```", {"app.py": "x = 1\n"}),
])
def test_files_that_contain_code_blocks_stay_whole(reply, wanted):
    assert files(reply) == wanted


SUM = "def add(a, b):\n    return sum((a, b))\n"


@pytest.mark.parametrize("reply", [
    # A diff with and without line numbers, a head and signs for the lines around it
    "```python app.py\n@@\n def add(a, b):\n-    return a + b\n+    return sum((a, b))\n\\ No newline at end of file\n\n```",
    "```diff app.py\n--- a/app.py\n+++ b/app.py\n@@ -7,2 +7,2 @@ something\n def add(a, b):\n-    return a + b\n+    return sum((a, b))\n```",
    "```diff\n--- a/app.py\n+++ b/app.py\n@@\n-    return a + b\n+    return sum((a, b))\n```",
    "```python app.py\n def add(a, b):\n-    return a + b\n+    return sum((a, b))\n \n```",
    # The last marker is missing
    "```python app.py\n<<<<<<< SEARCH\n    return a + b\n=======\n    return sum((a, b))\n```",
    # Nothing to search for, but the lines in front of the new ones
    "```python app.py\n<<<<<<< SEARCH\ndef add(a, b):\n    return a + b\n=======\ndef add(a, b):\n>>>>>>> REPLACE\ndef add(a, b):\n<<<<<<< SEARCH\n=======\n    return sum((a, b))\n>>>>>>> REPLACE\n```",
])
def test_other_ways_to_write_a_small_change(repo, reply):
    run(repo, reply)
    assert (repo / "app.py").read_text() == APP.replace("def add(a, b):\n    return a + b\n", SUM)


@pytest.mark.parametrize("reply", [
    "```python new.py\n<<<<<<< SEARCH\n=======\nx = 1\n>>>>>>> REPLACE\n```",
    "```python new.py\n@@\n+x = 1\n```",
    "```python new.py\n+x = 1\n```",
])
def test_other_ways_to_write_a_new_file(repo, reply):
    assert run(repo, reply) == {"new.py": "x = 1\n"}
    with pytest.raises(EditError, match="SEARCH is empty"):
        run(repo, reply.replace("new.py", "app.py"))
    assert (repo / "app.py").read_text() == APP


@pytest.mark.parametrize("text", ["Then run it:\n", "\nThen run it:\n\n", "\nThe tests run like this.\n\n", "Then run it:\n\n"])
@pytest.mark.parametrize("end", ["Text.\n", "Text.\n\n", "```sh\nnpm install\n```\n"])
def test_what_follows_a_document_stays_outside(text, end):
    assert files(f"```markdown README.md\n# Title\n\n{end}```\n{text}```\nnpm start\n```") == {"README.md": f"# Title\n\n{end}"}


@pytest.mark.parametrize("path,text", [
    ("list.md", "- a\n- b\n  - c\n"),
    ("plus.md", "+ a\n+ b\n  + c\n"),
    ("list.yml", "- a: 1\n  b: 2\n"),
    ("guide.md", "# Diffs\n\nThey look like this:\n\n```diff\n@@ -1 +1 @@\n-old\n+new\n```\n"),
    ("fix.patch", "@@ -1 +1 @@\n-old\n+new\n"),
    ("a.rb", "@@count = 0\nputs @@count\n"),
    ("phones.txt", "+49 30 1234\n+91 80 1234\n"),
])
def test_a_file_that_only_looks_like_a_diff_stays_as_it_is(path, text):
    assert files(f"```x {path}\n{text}```") == {path: text}


@pytest.mark.parametrize("end", ["", "```python\nfrom shop import Cart", "```python\nfrom shop import Cart\n```\n\nAnd then"])
def test_a_document_that_was_cut_off_is_noticed(end):
    reply = f"```markdown README.md\n# Shop\n\n{end}"
    with pytest.raises(EditError, match="cut off"):
        parse_changes(reply)
    # When the model ended by itself, it only forgot the last line.
    [change] = parse_changes(reply, finished=True)
    assert change.content == f"# Shop\n\n{end}".rstrip("\n") + "\n" + ("```\n" if end.count("```") == 1 else "")


def test_a_closing_line_in_front_of_the_last_marker(repo):
    (repo / "README.md").write_text("# Shop\n\nOld.\n")
    text = "New.\n\n```python\nx = 1\n```\n"
    for extra in ("", "```\n", "\n```\n"):
        reply = f"```md README.md\n<<<<<<< SEARCH\nOld.\n=======\n{text}{extra}>>>>>>> REPLACE\n```"
        assert run(repo, reply, {"README.md"})["README.md"].rstrip() == f"# Shop\n\n{text}".rstrip()
        (repo / "README.md").write_text("# Shop\n\nOld.\n")
    # Lines that end inside a code block of the file keep their closing line.
    (repo / "README.md").write_text(f"# Shop\n\n{text}")
    reply = "```md README.md\n<<<<<<< SEARCH\nx = 1\n```\n=======\nx = 2\n```\n>>>>>>> REPLACE\n```"
    assert run(repo, reply, {"README.md"}) == {"README.md": f"# Shop\n\n{text}".replace("x = 1", "x = 2")}


def test_an_empty_block_does_not_empty_a_file(repo):
    assert run(repo, "```python app.py\n```\n```python pkg/__init__.py\n```\n```python b.py\nx = 1\n```") == {"pkg/__init__.py": "", "b.py": "x = 1\n"}
    assert (repo / "app.py").read_text() == APP and (repo / "pkg/__init__.py").read_text() == ""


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
    ("```show core/a.py 1-9\ncore/b.py\n```", [("core/a.py", (1, 9)), ("core/b.py", None)]),
    ("show\ncore/a.py 1-9\nsearch total", [("core/a.py", (1, 9)), ("search total", None)]),
    ("I show\nyou.py", []),
    ("```show\n../secret\n/etc/passwd\n.git/config\n```", []),
    ("```show\na.py\n```\n```python a.py\nx = 1\n```", []),
    ("No block.", []),
])
def test_requests_to_see_more(reply, wanted):
    assert parse_looks(reply) == wanted


def test_commands_are_not_files(repo):
    """An answer that was thrown away because of the commands in front of its code."""
    reply = ("First a look around.\n\n```bash find . -not -path '*/node_modules/*' -type f\n```\n\n```bash cat package.json\n```\n\n```bash\nnpm test\n```\n\n"
             "```python app.py\nx = 1\n```\n\n```sh scripts/run.sh\nnode app.js\n```")
    assert [(c.path, c.content) for c in parse_changes(reply)] == [("app.py", "x = 1\n"), ("scripts/run.sh", "node app.js\n")]


@pytest.mark.parametrize("reply, expected", [
    ("```python kv/shell.py\nkv/shell.py\nfrom kv import x\n```", "from kv import x\n"),
    ("```python ./kv/shell.py\n\nkv/shell.py\n\nfrom kv import x\n```", "\nfrom kv import x\n"),
    ("```text files.txt\nfiles.txt\nother.txt\n```", "files.txt\nother.txt\n"),            # a list may name itself
    ("```python kv/shell.py\n# kv/shell.py\nfrom kv import x\n```", "# kv/shell.py\nfrom kv import x\n"),
])
def test_the_name_of_the_file_is_not_its_first_line(reply, expected):
    assert parse_changes(reply)[0].content == expected
