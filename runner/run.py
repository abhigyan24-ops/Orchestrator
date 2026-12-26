"""Lets the coding tools on this computer work for your orchestrator. Needs Python 3.10 and Docker, and no other packages.

    python runner/run.py setup              connect this computer
    python runner/run.py build              build the containers, needed once and after a change of the settings
    python runner/run.py tools              list the coding tools
    python runner/run.py add codex          add one of them, or take it away with: remove codex
    python runner/run.py login codex        sign in to a tool, if it needs that
    python runner/run.py check              see whether everything is ready
    python runner/run.py try opencode FOLDER "what to do"      one task on a copy of a folder, without the server
    python runner/run.py                    work, until Ctrl + C

Each job runs in a container of its own. It sees a copy of the repository and the sign-in of its tool, and nothing else of
this computer. What comes back is read as plain text files and never executed here.
"""
import getpass
import hashlib
import io
import json
import os
import posixpath
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
import uuid
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from tools import BUILT_IN, Tool, configured, what_went_wrong  # noqa: E402

SETTINGS = Path(os.environ.get("ORCHESTRATOR_RUNNER_SETTINGS") or Path.home() / ".orchestrator-runner.json")
JOB_SECONDS = 10 * 60
BEAT_SECONDS = 15
MAX_FILES, MAX_FILE_CHARS = 60, 400_000
# Left behind by tools and test runs. They never belong to a change, unless the repository already had them.
LEFTOVERS = {".git", "node_modules", "__pycache__", ".pytest_cache", ".venv", "venv", ".opencode", ".cache", "dist", "build", "coverage"}

# The history is not sent, but some tools want a repository to work in.
START = "git init -q . && git add -A && git -c user.name=runner -c user.email=runner@localhost commit -q --allow-empty -m start; "


class Gone(Exception):
    """The server does not want this job any more."""


class Refused(Exception):
    """The server does not accept the key."""


def say(text: str) -> None:
    print(f"{time.strftime('%H:%M:%S')}  {text}", flush=True)


# ---- Settings ----

def load() -> dict:
    if not SETTINGS.exists():
        sys.exit("This computer is not connected yet. Run: python runner/run.py setup")
    return json.loads(SETTINGS.read_text(encoding="utf-8"))


def save(settings: dict) -> None:
    SETTINGS.write_text(json.dumps(settings, indent=2), encoding="utf-8")
    SETTINGS.chmod(0o600)


def setup() -> None:
    old = load() if SETTINGS.exists() else {}
    print("Open the Keys page of your orchestrator and choose 'Connect a computer'. It shows an address and a key.")
    while True:
        server = input(f"1. The address of the web page [{old.get('server', 'https://...')}]: ").strip().strip("'\"")
        server = "https://" + "/".join(server.split("/")[2:3]) if server.startswith("https://") else server.rstrip("/") or old.get("server", "")
        if server.removeprefix("https://").startswith("run_"):
            print("   That is the key. It comes next. First the address, which starts with https://")
        elif re.match(r"^(https://[^/]|http://(localhost|127\.0\.0\.1)(:|$))", server):
            break
        else:
            print("   The address has to start with https://, because the key is sent to it.")
    while True:
        key = getpass.getpass("2. The key. Paste it and press Enter. Nothing appears while you do that: ").strip() or old.get("key", "")
        if key.startswith("run_"):
            break
        print("   That is not a key. It starts with run_")
    save({"tools": {"opencode": {}}} | old | {"server": server, "key": key})
    print(f"Saved in {SETTINGS}. Next: python runner/run.py build")


# ---- The server ----

class Server:
    def __init__(self, address: str, key: str):
        self.address, self.key = address, key

    def ask(self, path: str, body=None, timeout: float = 60):
        request = urllib.request.Request(
            f"{self.address}/api/runner{path}", data=None if body is None else json.dumps(body).encode(),
            headers={"Authorization": f"Bearer {self.key}", "Content-Type": "application/json", "User-Agent": "orchestrator-runner"})
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                data = response.read()
                return json.loads(data) if "json" in response.headers.get("Content-Type", "") else data
        except urllib.error.HTTPError as e:
            if e.code == 410:
                raise Gone()
            if e.code == 401:
                raise Refused("The server does not accept the key. Connect this computer again.")
            raise OSError(f"The server answered with {e.code}: {e.read()[:300].decode(errors='replace')}")


# ---- The copy of the repository ----

def unpack(data: bytes, folder: Path) -> None:
    root = folder.resolve()
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for item in z.infolist():
            target = (root / item.filename).resolve()
            if root not in target.parents:
                raise ValueError(f"The copy contains a path outside of it: {item.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(item))


def _hashes(folder: Path, known: frozenset = frozenset()) -> dict[str, str]:
    """Every real file. Links are skipped: the tool could have pointed one at a private file of this computer."""
    found = {}
    for here, dirs, files in os.walk(folder, followlinks=False):
        inside = Path(here).relative_to(folder)
        dirs[:] = [d for d in dirs if not _is_link(Path(here, d)) and d != ".git" and (
            d not in LEFTOVERS or any(k.startswith((inside / d).as_posix() + "/") for k in known))]
        for name in files:
            path = Path(here, name)
            if not _is_link(path) and path.is_file() and not name.endswith((".pyc", ".pyo")):
                found[(inside / name).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return found


def _is_link(path: Path) -> bool:
    """A link, a Windows junction, or anything else that leads to another place."""
    return path.is_symlink() or os.path.realpath(path) != os.path.join(os.path.realpath(path.parent), path.name)


def changed_files(folder: Path, before: dict[str, str]) -> tuple[dict, list[str]]:
    """New text per changed file, None for a deleted one, and the names of files that cannot be sent."""
    after, files, left_out = _hashes(folder, frozenset(before)), {}, []
    for name in sorted(set(before) | set(after)):
        if name not in after:
            files[name] = None
        elif before.get(name) != after[name]:
            data = (folder / name).read_bytes()
            try:
                text = data.decode("utf-8").replace("\r\n", "\n")
            except UnicodeDecodeError:
                text = "\0"
            if "\0" in text or len(text) > MAX_FILE_CHARS:
                left_out.append(name)
            else:
                files[name] = text
    return files, left_out


# ---- Containers ----

def docker(*args, **options) -> subprocess.CompletedProcess:
    return subprocess.run(["docker", *args], text=True, encoding="utf-8", errors="replace", **options)


def image(tool: Tool) -> str:
    recipe = (Path(__file__).parent / "Dockerfile").read_text(encoding="utf-8") + tool.package + tool.install
    return f"orchestrator-{tool.name}:{hashlib.sha256(recipe.encode()).hexdigest()[:12]}"


def is_built(tool: Tool) -> bool:
    return docker("image", "inspect", image(tool), capture_output=True).returncode == 0


def build(tool: Tool) -> None:
    say(f"Building the container for {tool.name}")
    if docker("build", "--build-arg", f"TOOL_PACKAGE={tool.package}", "--build-arg", f"TOOL_INSTALL={tool.install}", "-t", image(tool), str(Path(__file__).parent)).returncode:
        sys.exit(f"The container for {tool.name} could not be built.")


KEEP = "/home/node/keep"          # belongs to the user of the container, see the Dockerfile


def _kept(tool: Tool, rights: str = "") -> list[str]:
    """The volume with the sign-in. Each tool has its own, so tools never see each other's."""
    return ["-v", f"orchestrator-{tool.name}:{KEEP}{rights}"] if tool.keep else []


def _sign_in(tool: Tool) -> str:
    """Shell commands that put the sign-in where the tool looks for it. A job works with a copy of these files only."""
    return "".join(f"mkdir -p {shlex.quote(posixpath.dirname(path))}; if [ -f {KEEP}/{n} ]; then cp {KEEP}/{n} {shlex.quote(path)}; fi; "
                   for n, path in enumerate(tool.keep))


def _save_sign_in(tool: Tool) -> str:
    """The other way round, for these files and no others, so that a repository cannot leave anything else for the next job."""
    return "".join(f"if [ -f {shlex.quote(path)} ]; then cp {shlex.quote(path)} {KEEP}/{n}.new && mv {KEEP}/{n}.new {KEEP}/{n}; fi; "
                   for n, path in enumerate(tool.keep))


def job_script(tool: Tool) -> str:
    return f"{_sign_in(tool)}{START}(\n{tool.line()}\n)\ncode=$?; {_save_sign_in(tool) if tool.renews else ''}exit $code"


def login(tool: Tool) -> None:
    """The tool's own sign-in, in the terminal of this person. The runner never sees a password or a token."""
    if tool.note:
        print(tool.note)
    # A new sign-in starts from nothing. Codex cancels the one it finds, even if the new one is never finished.
    # Nothing is saved after a failed one: Kiro creates its file before anybody has signed in.
    folders = "".join(f"mkdir -p {shlex.quote(posixpath.dirname(path))}; " for path in tool.keep)
    script = f"{folders}(\n{tool.login}\n) || exit 1\n{_save_sign_in(tool)}" + " || ".join(f"[ -f {shlex.quote(path)} ]" for path in tool.keep)
    done = docker("run", "--rm", "-it", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", *_kept(tool), image(tool), "sh", "-c", script)
    if done.returncode:
        sys.exit(f"\n{tool.name} saved no sign-in, so it is not ready yet.")
    print(f"\nThe sign-in of {tool.name} is saved. Try it with: python runner/run.py try {tool.name} FOLDER \"what to do\"")


def container(tool: Tool, name: str, work: Path, task: Path) -> list[str]:
    """No rights, no other folders, limited memory, and it is deleted afterwards. It does have internet, to reach its model."""
    return [
        "docker", "run", "--rm", "--init", "--name", name,
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "512", "--memory", "3g", "--cpus", "2",
        "-v", f"{work}:/work", "-v", f"{task}:/task.md:ro", *_kept(tool, "" if tool.renews else ":ro"),
        "-e", "TASK=/task.md", "-e", "CI=true",
        "-e", "GIT_CONFIG_COUNT=1", "-e", "GIT_CONFIG_KEY_0=safe.directory", "-e", "GIT_CONFIG_VALUE_0=*",
        *[x for variable in tool.env for x in ("-e", variable)],      # only the name, so the value is not visible in the list of processes
        image(tool), "sh", "-c", job_script(tool),
    ]


def _remove(folder: Path) -> None:
    def writable(func, path, _):
        os.chmod(path, stat.S_IWRITE)
        func(path)
    try:
        shutil.rmtree(folder, onerror=writable)
    except OSError as e:
        say(f"Could not remove {folder}: {e}")


def work_on(tool: Tool, prompt: str, copy: bytes, keep_going=lambda: True, seconds: float = JOB_SECONDS) -> dict:
    """Run one job. Returns what the server wants to know. Raises Gone when `keep_going` says that nobody waits any more."""
    folder, name = Path(tempfile.mkdtemp(prefix="orchestrator_job_")), f"orchestrator-job-{uuid.uuid4().hex[:12]}"
    work, task, log = folder / "work", folder / "task.md", folder / "output.txt"
    try:
        work.mkdir()
        unpack(copy, work)
        task.write_text(prompt, encoding="utf-8", newline="\n")
        before, started = _hashes(work), time.monotonic()
        with open(log, "wb") as out:
            process = subprocess.Popen(container(tool, name, work, task), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
            try:
                beat = time.monotonic()
                while process.poll() is None:
                    time.sleep(0.2)
                    if time.monotonic() - started > seconds:
                        return {"problem": "timeout", "summary": _tail(log)}
                    if time.monotonic() - beat > BEAT_SECONDS:
                        beat = time.monotonic()
                        if not keep_going():
                            raise Gone()
            finally:
                if process.poll() is None:
                    docker("kill", name, capture_output=True)
                    try:
                        process.wait(20)
                    except subprocess.TimeoutExpired:
                        process.kill()
        output = _tail(log)
        if process.returncode:
            return {"problem": what_went_wrong(tool, output), "summary": output[-1500:]}
        files, left_out = changed_files(work, before)
        if not files:
            # Some tools report an error in their text and still end normally.
            problem = what_went_wrong(tool, output)
            return {"problem": problem, "summary": f"It changed nothing. {output[-1500:]}"}
        if len(files) > MAX_FILES:
            return {"problem": "failed", "summary": f"It changed {len(files)} files, which is too many to check."}
        note = f"\n\nNot sent, because they are not text or too long: {', '.join(left_out)}" if left_out else ""
        return {"files": files, "summary": output[-6000:] + note[:1500], "model": tool.model}
    finally:
        _remove(folder)


def _tail(log: Path) -> str:
    text = log.read_bytes()[-20_000:].decode("utf-8", errors="replace").replace("\0", "")
    return re.sub(r"\x1b\[[0-9;?]*[A-Za-z]|\x1b\][^\x07]*\x07", "", text).strip()   # colours and window titles


# ---- Commands ----

def ready_tools(settings: dict) -> dict[str, Tool]:
    tools = configured(settings.get("tools") or {"opencode": {}})
    if docker("info", capture_output=True).returncode:
        sys.exit("Docker does not answer. Start Docker Desktop first.")
    ready = {name: tool for name, tool in tools.items() if is_built(tool)}
    for name in tools.keys() - ready.keys():
        say(f"{name} has no container yet. Run: python runner/run.py build")
    return ready


def start() -> None:
    settings = load()
    tools, server = ready_tools(settings), Server(settings["server"], settings["key"])
    if not tools:
        sys.exit("No tool is ready.")
    say(f"Waiting for work with {', '.join(tools)}. Stop with Ctrl + C.")
    pause = 5
    while True:
        try:
            job = server.ask("/next", {"tools": {name: tool.model for name, tool in tools.items()}})["job"]
            pause = 5
            if job:
                do_job(server, tools[job["tool"]], job)
        except Refused as e:
            sys.exit(str(e))
        except Gone:
            say("The server took the job back.")
        except (OSError, ValueError) as e:     # no network, or the server restarts
            say(f"{e}. Trying again in {pause} seconds.")
            time.sleep(pause)
            pause = min(120, pause * 2)


def do_job(server: Server, tool: Tool, job: dict) -> None:
    say(f"Task #{job['task_id']} with {tool.name}: {job['title']}")
    path = f"/jobs/{job['id']}"
    stop, gone = threading.Event(), threading.Event()

    def beat():      # in a thread of its own, because downloads and the start of a container can take long as well
        while not stop.wait(BEAT_SECONDS):
            try:
                server.ask(f"{path}/alive", {}, timeout=10)
            except (Gone, Refused):
                gone.set()
                return
            except (OSError, ValueError):
                pass     # a short break in the connection. The server gives up by itself when it takes long

    threading.Thread(target=beat, daemon=True).start()
    try:
        try:
            result = work_on(tool, job["prompt"], server.ask(f"{path}/files"), lambda: not gone.is_set())
        except (OSError, ValueError, zipfile.BadZipFile) as e:
            result = {"problem": "failed", "summary": f"{type(e).__name__}: {e}"[:1000]}
        server.ask(f"{path}/result", result)
        say(f"Delivered {len(result['files'])} changed files." if "files" in result else f"No result: {result['problem']}. {result['summary'][-300:]}")
    finally:
        stop.set()


def try_once(name: str, folder: str, prompt: str) -> None:
    tool = one_of(chosen_tools(), name)
    if not is_built(tool):
        build(tool)
    buffer, root = io.BytesIO(), Path(folder).resolve()
    with zipfile.ZipFile(buffer, "w") as z:
        for path in _hashes(root):
            z.write(root / path, path)
    started = time.monotonic()
    result = work_on(tool, prompt, buffer.getvalue())
    print(json.dumps(result | {"seconds": round(time.monotonic() - started)}, indent=2, ensure_ascii=False))


def chosen_tools() -> dict[str, Tool]:
    return configured((load() if SETTINGS.exists() else {}).get("tools") or {"opencode": {}})


def one_of(tools: dict[str, Tool], name: str) -> Tool:
    if name not in tools:
        sys.exit(f"{name} is not one of: {', '.join(tools)}. Add it with: python runner/run.py add {name}")
    return tools[name]


def show_tools() -> None:
    mine = chosen_tools()
    for name, tool in (BUILT_IN | mine).items():
        state = "not added" if name not in mine else "ready to start" if is_built(tool) else "needs: python runner/run.py build"
        print(f"{name:10} {state:18} {tool.note}")


def add(name: str) -> None:
    settings = load()
    if name not in BUILT_IN and name not in settings["tools"]:
        sys.exit(f"{name} is not built in. There are: {', '.join(BUILT_IN)}. docs/RUNNER.md shows how to describe another one.")
    settings["tools"].setdefault(name, {})
    tool = configured(settings["tools"])[name]
    print(tool.note)
    build(tool)
    save(settings)
    print(f"{name} is added." + (f" Next, sign in: python runner/run.py login {name}" if tool.login and name != "opencode" else ""))
    print("A runner that is already working has to be started again to use it.")


def remove(name: str) -> None:
    """The settings, the container and the saved sign-in."""
    settings = load()
    tool = one_of(configured(settings["tools"]), name)
    del settings["tools"][name]
    save(settings)
    docker("image", "rm", image(tool), capture_output=True)
    docker("volume", "rm", f"orchestrator-{tool.name}", capture_output=True)
    print(f"{name} is removed, together with its sign-in.")


def main(args: list[str]) -> None:
    command, rest = args[0] if args else "start", args[1:]
    if command == "setup" and not rest:
        setup()
    elif command == "tools" and not rest:
        show_tools()
    elif command in ("add", "remove") and len(rest) == 1:
        (add if command == "add" else remove)(rest[0])
    elif command == "build" and len(rest) <= 1:
        tools = chosen_tools()
        for tool in [one_of(tools, rest[0])] if rest else tools.values():
            build(tool)
    elif command == "login" and len(rest) == 1:
        tool = one_of(chosen_tools(), rest[0])
        if not tool.login:
            sys.exit(f"{tool.name} has no sign-in.")
        if not is_built(tool):
            build(tool)
        login(tool)
    elif command == "check" and not rest:
        settings = load()
        tools = ready_tools(settings)
        Server(settings["server"], settings["key"]).ask("/next", {"tools": {}}, timeout=40)
        say(f"The server knows this computer. Ready: {', '.join(tools) or 'no tool'}.")
    elif command == "try" and len(rest) == 3:
        try_once(*rest)
    elif command == "start" and not rest:
        start()
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    # Tools write arrows and emoji. Not every Windows console can show them, and that must not stop the work.
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    try:
        main(sys.argv[1:])
    except KeyboardInterrupt:
        print("\nStopped.")
