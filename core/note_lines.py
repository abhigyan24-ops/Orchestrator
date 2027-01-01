"""Notes which lines of the project run. Python loads this file by itself when it starts, because core/reached.py puts it on the path of
the tests under the name `sitecustomize`. So it also sees programs that a test starts.

A line is noted the first time it runs. After that Python does not ask about it again, so the tests keep their speed.
This file must not import anything of the project, and a mistake in it must not disturb the tests.
"""
import os
import sys


def start(root: str, notes: str) -> None:
    ask, names, paths = sys.monitoring, sys.monitoring.events, {}
    out = os.open(notes, os.O_WRONLY | os.O_CREAT | os.O_APPEND)

    def line(code, number):
        name = code.co_filename
        if name not in paths:
            full = os.path.realpath(name)
            paths[name] = os.path.relpath(full, root).replace(os.sep, "/") if full.startswith(root + os.sep) else ""
        if paths[name]:
            os.write(out, f"{paths[name]}:{number}\n".encode())
        return ask.DISABLE

    ask.use_tool_id(4, "orchestrator")          # 0 to 2 and 5 belong to debuggers, coverage and profilers
    ask.register_callback(4, names.LINE, line)
    ask.set_events(4, names.LINE)


if os.environ.get("REACHED_NOTES"):
    try:
        start(os.environ["REACHED_ROOT"], os.environ["REACHED_NOTES"])
    except Exception:
        pass
