"""Keeps the server away from code that language models wrote, when the tests of that code run on the server.

Such a test is a program of the same user as the server, so a few things have to stand between them:

- It starts without the server's environment variables.
- Linux lets it touch nothing but its own copy of the repository (core/cage.py). The server's files, the folders of other tasks
  and the environment of other programs are closed to it.
- The server also closes its own environment and memory, for systems that do not know that lock.
- Where the system allows it, the tests get a process list of their own in which the server does not exist.

The network stays shared, so this is no complete sandbox.
"""
import ctypes
import functools
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
from typing import Iterable

from core import cage

# The only variables of the server that another program can see. Everything else, such as DATABASE_URL, ENCRYPTION_KEY
# and the keys of the models, stays with the server.
VISIBLE_ENV = {
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
    "LANG", "LC_ALL", "PROGRAMFILES", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
}
# What git needs on top of that: its settings, certificates, and the way through a proxy
GIT_ENV = {
    "HOME", "HOMEDRIVE", "HOMEPATH", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "PROGRAMDATA", "GIT_CONFIG_GLOBAL", "GIT_SSL_CAINFO",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY",
}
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


def visible_env(more: Iterable[str] = ()) -> dict[str, str]:
    names = VISIBLE_ENV.union(more)
    return {k: v for k, v in os.environ.items() if k.upper() in names}


@functools.cache
def work_folder() -> str:
    """Where the copies of the repositories live. On Linux that is not /tmp, because the tests may write there."""
    if sys.platform.startswith("linux"):
        path = f"/var/tmp/orchestrator-{os.getuid()}"
        try:
            os.makedirs(path, 0o700, exist_ok=True)
            about = os.lstat(path)
            if stat.S_ISDIR(about.st_mode) and about.st_uid == os.getuid():       # nobody else may have put it there
                os.chmod(path, 0o700)
                return path
        except OSError:
            pass
    return tempfile.gettempdir()


def _is_in(path: str, folder: str) -> bool:
    return path == folder or path.startswith(f"{folder}/")


def _around(hidden: list[str]) -> list[str]:
    """Everything on this computer except the hidden places. Landlock can only open folders and never close a part of one,
    so next to a hidden place each neighbour is opened by itself. Links are left out: what they lead to has its own entry."""
    found, folders = [], ["/"]
    while folders:
        try:
            with os.scandir(folders.pop()) as entries:
                for e in entries:
                    if e.is_symlink() or e.path in hidden:
                        continue
                    (folders if any(_is_in(h, e.path) for h in hidden) else found).append(e.path)
        except OSError:
            pass
    return found


def _home_of_node() -> str:
    """Version managers keep Node in the home folder, which is hidden."""
    try:
        done = subprocess.run(["node", "-p", "process.execPath"], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return os.path.dirname(os.path.dirname(done.stdout.strip()))


@functools.cache
def _places() -> tuple[list[str], list[str]]:
    """What every test may read, and what it may also change. The server with its .env, the work of other tasks, the home folder
    and the places where hosts keep secrets are in neither of them."""
    hidden = [os.path.realpath(p) for p in (os.path.dirname(os.path.dirname(os.path.abspath(__file__))), work_folder(), os.path.expanduser("~"),
                                            "/root", "/etc/secrets", "/run/secrets", "/var/run/secrets")]
    hidden = [p for p in hidden if p != "/"]
    temp = os.path.realpath(tempfile.gettempdir())
    shared = [] if any(_is_in(temp, h) or _is_in(h, temp) for h in hidden) else [temp]
    programs = {sys.prefix, sys.base_prefix, _home_of_node()} - {""}
    parts = [os.path.join(p, part) for p in sorted(programs) for part in ("bin", "lib", "lib64", "include", "share", "pyvenv.cfg")]
    return _around(hidden if shared else [*hidden, temp]) + parts, ["/dev", *shared]


def _locked(command: list[str], read: Iterable[str], write: Iterable[str]) -> list[str]:
    return [sys.executable, "-I", "-S", cage.__file__, json.dumps({"read": [*read], "write": [*write]}), *command]


@functools.cache
def can_lock() -> bool:
    """A system can know Landlock and still not allow it, so it is tried once."""
    if not cage.version():
        return False
    try:
        return subprocess.run(_locked(["true"], ["/"], []), capture_output=True, stdin=subprocess.DEVNULL, timeout=30).returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def lock(command: list[str], write: Iterable[str], read: Iterable[str] = ()) -> list[str]:
    """The same command, which can change nothing but what is in `write`, and sees neither the server nor other tasks."""
    if not can_lock():
        return command
    readable, writable = _places()
    return _locked(command, [*readable, *read], [*writable, *write])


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


@functools.cache
def closed() -> bool:
    """Whether the keys in the environment of the server are out of reach for a test."""
    return can_lock() or can_separate() or (close_server() and not still_open())


def protect() -> None:
    """Called once when the server starts. Says in the log how well the server is protected here."""
    if not sys.platform.startswith("linux"):
        print("Isolation: only on Linux. Tests of generated code can read and change whatever you can. Run the server in a container.")
        return
    close_server()
    if can_lock():
        print("Isolation: tests of generated code can only touch their own copy of a repository.")
    elif closed():
        print("Isolation: tests of generated code cannot read the keys of the server, but they can read and change its files. Use Linux 5.13 or newer.")
    else:
        print("Isolation: tests of generated code could read the server's keys and change its files. Run the server in a container for itself.")
