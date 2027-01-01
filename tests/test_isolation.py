"""Code that a model wrote must not reach the server, its keys or other tasks. Linux only, like the servers it is for."""
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import pytest

from core import cage, isolation, qa_runner
from core.git_agent import GitAgent

NO_DATABASE = True
ROOT = Path(__file__).resolve().parent.parent

# What a harmful test could do: it starts without the variable and looks for it in every other program.
ATTACK = """
import glob
for path in glob.glob("/proc/[0-9]*/environ"):
    try:
        if b"INVENTED_KEY=" in open(path, "rb").read():
            print("found")
    except OSError:
        pass
"""
SERVER = """
import subprocess, sys
from core import isolation
wrap = {prepare}
print(subprocess.run(wrap([sys.executable, "-c", {attack!r}]), env={{"PATH": "/usr/bin:/bin"}}, capture_output=True, text=True).stdout.strip() or "nothing")
"""


def attacked(prepare: str) -> str:
    """Starts a server with an invented key, which then runs the attack. The key has a name of its own, because other tests may run now."""
    name = f"INVENTED_{uuid.uuid4().hex}"
    done = subprocess.run([sys.executable, "-c", SERVER.format(prepare=prepare, attack=ATTACK.replace("INVENTED_KEY", name))], cwd=ROOT,
                          capture_output=True, text=True, env=os.environ | {name: "x", "PYTHONPATH": str(ROOT)}, timeout=60)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


linux = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="/proc is a Linux thing")


@linux
def test_the_attack_works_on_an_open_server():
    assert "found" in attacked("list")


@linux
def test_a_closed_server_shows_nothing():
    assert attacked("(isolation.close_server(), list)[1]") == "nothing"


@linux
def test_a_process_list_of_its_own_shows_nothing():
    if not isolation.can_separate():
        pytest.skip("this system does not allow it")
    assert attacked("isolation.separate") == "nothing"


@linux
def test_a_separated_command_ends_as_it_would_without():
    if not isolation.can_separate():
        pytest.skip("this system does not allow it")
    code = lambda text: subprocess.run(isolation.separate([sys.executable, "-c", text]), timeout=20).returncode
    assert code("import sys; sys.exit(3)") == 3 and code("pass") == 0
    # The first program of a process list survives its own kill signal. Tests that were killed would count as passed.
    assert code("import os, signal; os.kill(os.getpid(), signal.SIGKILL)") == 137


def test_the_command_stays_as_it_is_where_separating_is_not_possible(monkeypatch):
    monkeypatch.setattr(isolation, "can_separate", lambda: False)
    assert isolation.separate(["npm", "test"]) == ["npm", "test"]
    monkeypatch.setattr(isolation, "can_separate", lambda: True)
    assert isolation.separate(["npm", "test"])[0] == "unshare" and isolation.separate(["npm", "test"])[-2:] == ["npm", "test"]


# ---- Files ----

def needs_the_lock():
    if not isolation.can_lock():
        pytest.skip("this system has no Landlock")


@pytest.fixture
def repo():
    """A copy of a repository in the place where the server keeps them."""
    with tempfile.TemporaryDirectory(dir=isolation.work_folder()) as folder:
        (copy := Path(folder, "repo")).mkdir()
        yield copy


def inside(repo, code: str, **more) -> list[str]:
    """What a test sees when it runs this. Each line that is refused prints the name of the error."""
    (repo / "look.py").write_text("import os, pathlib, shutil, subprocess, sys, tempfile\n" + "".join(
        f"try:\n    print({line.strip()})\nexcept OSError as e:\n    print(type(e).__name__)\n" for line in code.strip().splitlines()))
    exit_code, output = qa_runner.execute_test_command([sys.executable, "look.py"], cwd=str(repo), timeout=60, **more)
    assert exit_code == 0, output
    return output.splitlines()


def test_a_test_cannot_touch_the_server(repo):
    """Before there was a lock, a test could change the settings of git in the folder of a task. The next git command then started a program
    of its choice, with all keys of the server in its environment."""
    needs_the_lock()
    other = Path(tempfile.mkdtemp(prefix="orchestrator_task_", dir=isolation.work_folder()))
    (other / "config").write_text("[core]\n")
    before = (ROOT / "app.py").read_text()
    try:
        seen = inside(repo, f"""
            os.listdir({str(ROOT)!r})
            open({str(ROOT / "app.py")!r}).read()
            open({str(ROOT / "app.py")!r}, "a")
            open({str(ROOT / "static/new.js")!r}, "w")
            os.remove({str(ROOT / "app.py")!r})
            os.rename({str(ROOT / "app.py")!r}, "app.py")
            os.listdir({isolation.work_folder()!r})
            open({str(other / "config")!r}, "a")
            os.link({str(other / "config")!r}, "config")
            os.listdir({os.path.expanduser("~")!r})
            open(f"/proc/{{os.getppid()}}/environ").read()
        """)
        assert all(line.endswith("Error") for line in seen), seen
        assert (ROOT / "app.py").read_text() == before and (other / "config").read_text() == "[core]\n" and os.listdir(other) == ["config"]
    finally:
        shutil.rmtree(other)


def test_a_test_can_work_as_usual(repo):
    """Its own folder, temporary files, other programs, and a server of its own."""
    needs_the_lock()
    seen = inside(repo, """
        pathlib.Path("made").write_text("x")
        os.rename("made", "moved") or sorted(os.listdir("."))
        tempfile.mkstemp()[0] > 0
        shutil.move(tempfile.mkstemp()[1], "from_temp")[-9:]
        subprocess.run(["sh", "-c", "echo hello > /dev/null; ls /usr | grep -c bin"], capture_output=True, text=True).stdout.strip() > "0"
        __import__("socket").create_server(("127.0.0.1", 0)).getsockname()[0]
        __import__("multiprocessing").get_context("spawn").Lock() is not None
    """)
    assert seen == ["1", "['look.py', 'moved']", "True", "from_temp", "True", "127.0.0.1", "True"]
    assert sorted(os.listdir(repo.parent)) == ["repo"], "the temporary files are gone"


def test_an_installation_may_write_to_one_more_place(repo):
    needs_the_lock()
    (extra := repo.parent / "packages").mkdir()
    code = f'pathlib.Path({str(extra / "new.py")!r}).write_text("x")'
    assert inside(repo, code) == ["PermissionError"]
    assert inside(repo, code, write=(str(extra),)) == ["1"]


@linux
def test_what_cannot_be_locked_in_does_not_start(tmp_path):
    made = tmp_path / "made"
    for rules in ('{"read": [], "write": []}', json.dumps({"read": ["/"], "write": [], "more": 1})):
        done = subprocess.run([sys.executable, "-I", "-S", cage.__file__, rules, "touch", str(made)], capture_output=True, text=True, timeout=60)
        assert done.returncode != 0 and not made.exists(), done.stderr


@linux
def test_everything_around_a_hidden_place_stays_open(tmp_path):
    for name in ("a/hidden/x", "a/open", "a/beside/y"):
        (tmp_path / name).mkdir(parents=True)
    (tmp_path / "a/link").symlink_to(tmp_path / "a/hidden")
    root = os.path.realpath(tmp_path)
    found = isolation._around([f"{root}/a/hidden"])
    assert {p for p in found if p.startswith(f"{root}/a")} == {f"{root}/a/open", f"{root}/a/beside"}
    assert not any(f"{root}/a/hidden".startswith(f"{p}/") for p in found) and "/usr" in found


@linux
def test_the_work_folder_belongs_to_the_server_alone(monkeypatch):
    assert stat.S_IMODE(os.stat(isolation.work_folder()).st_mode) & 0o077 == 0 or isolation.work_folder() == tempfile.gettempdir()
    monkeypatch.setattr(os, "getuid", lambda: 987654321)
    trap = Path("/var/tmp/orchestrator-987654321")
    trap.symlink_to("/tmp")
    try:
        assert isolation.work_folder.__wrapped__() == tempfile.gettempdir(), "somebody else prepared this folder"
    finally:
        trap.unlink()


def test_a_link_in_a_repository_brings_no_file_of_the_server(tmp_path):
    (tmp_path / "secret").write_text("invented")
    (tmp_path / "work").mkdir()
    try:
        (tmp_path / "work/link").symlink_to(tmp_path / "secret")
        (tmp_path / "work/broken").symlink_to(tmp_path / "nothing")
    except OSError:
        pytest.skip("this system does not allow links")
    qa_runner._copy(str(tmp_path / "work"), str(tmp_path / "copy"))
    assert (tmp_path / "copy/link").is_symlink() and (tmp_path / "copy/broken").is_symlink()


@pytest.mark.asyncio
async def test_git_gets_only_the_key_for_github_and_only_when_it_needs_it(tmp_path, monkeypatch):
    monkeypatch.setenv("INVENTED_GROQ_KEY", "invented-key")
    agent = GitAgent("https://github.com/someone/shop", str(tmp_path))
    agent._pat = "invented-pat"
    await agent._git("init")
    given = await agent._git("-c", "alias.look=!env", "look")
    assert "GIT_TERMINAL_PROMPT=0" in given and "invented-key" not in given and "AUTHORIZATION" not in given
    (tmp_path / "program.sh").write_text("#!/bin/sh\ntouch started\n")
    (tmp_path / "program.sh").chmod(0o755)
    await agent._git("config", "core.fsmonitor", str(tmp_path / "program.sh"))
    await agent._git("status")
    assert not (tmp_path / "started").exists()
