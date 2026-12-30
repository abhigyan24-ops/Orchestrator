"""Keeps the server's keys away from code that language models wrote, when their tests run on the server.

Those tests start without the server's environment variables. On Linux that is not enough: every program may read the
environment and the memory of other programs of the same user through /proc. So the server closes itself to that, and
where the system allows it, the tests also get a process list of their own in which the server does not exist.
Files and the network stay shared, so this is no complete sandbox.
"""
import ctypes
import functools
import os
import shutil
import subprocess
import sys

PR_SET_DUMPABLE = 4
OWN_PROCESSES = ["--user", "--map-current-user", "--pid", "--fork", "--mount-proc", "--kill-child"]
# The first program of a process list ignores signals that would end it, and has to clean up after all others. A shell takes that place,
# so that the tests behave as everywhere else. When a signal ends them, the code is 128 and its number, such as 137 for SIGKILL.
FIRST = ["sh", "-c", '"$@"; exit $?', "sh"]


def close_server() -> bool:
    """From now on only root can read the environment and the memory of this process. New programs do not inherit it."""
    if not sys.platform.startswith("linux"):
        return False
    try:
        return ctypes.CDLL(None).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) == 0
    except (OSError, AttributeError):
        return False


@functools.cache
def can_separate() -> bool:
    """Many containers do not allow it, so it is tried once."""
    if not sys.platform.startswith("linux") or not shutil.which("unshare"):
        return False
    try:
        return subprocess.run(["unshare", *OWN_PROCESSES, "true"], capture_output=True, stdin=subprocess.DEVNULL, timeout=10).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def separate(command: list[str]) -> list[str]:
    """The same command with its own process list. Everything it started ends together with it, also after a time limit."""
    return ["unshare", *OWN_PROCESSES, *FIRST, *command] if can_separate() else command


def still_open(name: str = "ENCRYPTION_KEY") -> bool:
    """Whether another program of this user, such as the shell that started the server, shows the same key."""
    for pid in filter(str.isdigit, os.listdir("/proc") if os.path.isdir("/proc") else []):
        try:
            with open(f"/proc/{pid}/environ", "rb") as f:
                if any(line.startswith(f"{name}=".encode()) for line in f.read().split(b"\0")):
                    return True
        except OSError:
            pass
    return False


def protect() -> None:
    """Called once when the server starts. Says in the log how well the keys are protected here."""
    if not sys.platform.startswith("linux"):
        print("Isolation: only on Linux. Tests of generated code run as the same user as the server.")
        return
    closed = close_server()
    if can_separate():
        print("Isolation: tests of generated code cannot see the server.")
    elif closed and not still_open():
        print("Isolation: tests of generated code cannot read the keys of the server, but they see its process.")
    else:
        print("Isolation: tests of generated code could read the server's keys through /proc. Run the server in a container for itself.")
