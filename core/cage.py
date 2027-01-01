"""Starts a command that can only touch the files it was given. Whatever the command starts is bound as well, and no way leads back.

Linux itself does this, and a program needs no special rights to ask for it. The function is called Landlock:
https://docs.kernel.org/userspace-api/landlock.html

    python -I -S core/cage.py '{"read": ["/usr"], "write": ["/work"]}' pytest -q

This file runs as a program of its own and must not import anything of the project.
"""
import ctypes
import json
import os
import stat
import struct
import sys

# The numbers of the system calls are the same on Intel and on ARM.
NEW_RULES, ADD_RULE, ENTER = 444, 445, 446
NO_NEW_RIGHTS = 38
RUN, WRITE, READ, LIST, CUT = 1, 2, 4, 8, 1 << 14
OF_A_FILE = RUN | WRITE | READ | CUT        # the other rights only make sense for a folder


def version() -> int:
    """Which version of Landlock this system has. 0 when there is none."""
    if not sys.platform.startswith("linux"):
        return 0
    try:
        return max(0, ctypes.CDLL(None).syscall(ctypes.c_long(NEW_RULES), None, ctypes.c_size_t(0), ctypes.c_uint32(1)))
    except (OSError, AttributeError):
        return 0


def enter(read: list[str], write: list[str]) -> None:
    """From now on this process can read and run only what is in `read`, and change only what is in `write`."""
    known = version()
    if not known:
        raise OSError("this system has no Landlock")
    libc = ctypes.CDLL(None, use_errno=True)

    def call(number: int, *args) -> int:
        result = libc.syscall(ctypes.c_long(number), *args)
        if result < 0:
            raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
        return result

    everything = (1 << {1: 13, 2: 14}.get(known, 15)) - 1
    # Since version 6 it also keeps signals away from other programs, such as the server.
    about = struct.pack("QQQ", everything, 0, 3) if known >= 6 else struct.pack("Q", everything)
    rules = call(NEW_RULES, about, ctypes.c_size_t(len(about)), ctypes.c_uint32(0))
    for paths, rights in ((read, RUN | READ | LIST), (write, everything)):
        for path in paths:
            try:
                place = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except OSError:
                continue            # it does not exist, or it is closed to this user anyway
            try:
                given = rights if stat.S_ISDIR(os.fstat(place).st_mode) else rights & OF_A_FILE & everything
                call(ADD_RULE, rules, ctypes.c_int(1), struct.pack("=Qi", given, place), ctypes.c_uint32(0))
            finally:
                os.close(place)
    if libc.prctl(NO_NEW_RIGHTS, 1, 0, 0, 0):
        raise OSError(ctypes.get_errno(), "new rights could not be ruled out")
    call(ENTER, rules, ctypes.c_uint32(0))
    os.close(rules)


if __name__ == "__main__":
    try:
        enter(**json.loads(sys.argv[1]))
        os.execvp(sys.argv[2], sys.argv[2:])
    except OSError as e:
        sys.exit(f"The command was not started, because it could not be locked in: {e}")
