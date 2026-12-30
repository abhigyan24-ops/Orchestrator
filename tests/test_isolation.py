"""Code that a model wrote must not find the server's keys through /proc. Linux only, like the servers it is for."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from core import isolation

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
    """Starts a server with an invented key, which then runs the attack."""
    done = subprocess.run([sys.executable, "-c", SERVER.format(prepare=prepare, attack=ATTACK)], cwd=ROOT, capture_output=True, text=True,
                          env=os.environ | {"INVENTED_KEY": "x", "PYTHONPATH": str(ROOT)}, timeout=60)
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
