"""Lets the coding tools on this computer work for your orchestrator. Needs Python 3.10 and Docker, and no other packages.

    python runner/run.py setup              connect this computer
    python runner/run.py build              build the containers, needed once and after a change of the settings
    python runner/run.py login opencode     sign in to a tool, if it needs that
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
from tools import Tool, configured, what_went_wrong  # noqa: E402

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


def setup() -> None:
    old = json.loads(SETTINGS.read_text(encoding="utf-8")) if SETTINGS.exists() else {}
    print("Open the Keys page of your orchestrator and choose 'Connect a computer'. It shows a key.")
    server = input(f"Address of the orchestrator [{old.get('server', 'https://...')}]: ").strip().rstrip("/") or old.get("server", "")
    if not re.match(r"^(https://|http://(localhost|127\.0\.0\.1)(:|$))", server):
        sys.exit("The address has to start with https://, because the key is sent to it.")
    key = getpass.getpass("Key (it stays invisible while you paste it): ").strip() or old.get("key", "")
    SETTINGS.write_text(json.dumps({"server": server, "key": key, "tools": old.get("tools", {"opencode": {}})}, indent=2), encoding="utf-8")
    SETTINGS.chmod(0o600)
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
    recipe = (Path(__file__).parent / "Dockerfile").read_text(encoding="utf-8") + tool.package
    return f"orchestrator-{tool.name}:{hashlib.sha256(recipe.encode()).hexdigest()[:12]}"


def is_built(tool: Tool) -> bool:
    return docker("image", "inspect", image(tool), capture_output=True).returncode == 0


def build(tool: Tool) -> None:
    say(f"Building the container for {tool.name}")
    if docker("build", "--build-arg", f"TOOL_PACKAGE={tool.package}", "-t", image(tool), str(Path(__file__).parent)).returncode:
        sys.exit(f"The container for {tool.name} could not be built.")


KEEP = "/home/node/keep"          # belongs to the user of the container, see the Dockerfile


def _kept(tool: Tool, rights: str = "") -> list[str]:
    """The volume with the sign-in. Each tool has its own, so tools never see each other's."""
    return ["-v", f"orchestrator-{tool.name}:{KEEP}{rights}"] if tool.keep else []


def _sign_in(tool: Tool, own: bool) -> str:
    """Shell commands that put the sign-in where the tool looks for it.

    A job works with a copy. What it does there is gone afterwards, so no repository can leave something for the next job.
    """
    steps = ""
    for n, path in enumerate(tool.keep):
        saved, target = f"{KEEP}/{n}", shlex.quote(path)
        steps += f"mkdir -p {shlex.quote(posixpath.dirname(path))}; "
        steps += f"mkdir -p {saved}; ln -s {saved} {target}; " if own else f"if [ -d {saved} ]; then cp -R {saved} {target}; fi; "
    return steps


def container(tool: Tool, name: str, work: Path, task: Path) -> list[str]:
    """No rights, no other folders, limited memory, and it is deleted afterwards. It does have internet, to reach its model."""
    return [
        "docker", "run", "--rm", "--init", "--name", name,
        "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--pids-limit", "512", "--memory", "3g", "--cpus", "2",
        "-v", f"{work}:/work", "-v", f"{task}:/task.md:ro", *_kept(tool, ":ro"),
        "-e", "TASK=/task.md", "-e", "CI=true",
        "-e", "GIT_CONFIG_COUNT=1", "-e", "GIT_CONFIG_KEY_0=safe.directory", "-e", "GIT_CONFIG_VALUE_0=*",
        *[x for variable in tool.env for x in ("-e", variable)],      # only the name, so the value is not visible in the list of processes
        image(tool), "sh", "-c", _sign_in(tool, own=False) + START + tool.command.replace("{model}", tool.model),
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
    tool = ready_tools({"tools": {name: {}} if not SETTINGS.exists() else load().get("tools", {}) | {name: load().get("tools", {}).get(name, {})}}).get(name)
    if not tool:
        sys.exit(1)
    buffer, root = io.BytesIO(), Path(folder).resolve()
    with zipfile.ZipFile(buffer, "w") as z:
        for path in _hashes(root):
            z.write(root / path, path)
    started = time.monotonic()
    result = work_on(tool, prompt, buffer.getvalue())
    print(json.dumps(result | {"seconds": round(time.monotonic() - started)}, indent=2, ensure_ascii=False))


def main(args: list[str]) -> None:
    command = args[0] if args else "start"
    if command == "setup":
        setup()
    elif command in ("build", "login"):
        tools = configured((load() if SETTINGS.exists() else {}).get("tools") or {"opencode": {}})
        if args[1:] and args[1] not in tools:
            sys.exit(f"{args[1]} is not in your settings. There are: {', '.join(tools)}")
        if command == "build":
            for tool in [tools[args[1]]] if args[1:] else tools.values():
                build(tool)
        elif not args[1:] or not tools[args[1]].login:
            sys.exit("Name a tool that has a sign-in, for example: python runner/run.py login opencode")
        else:
            tool = tools[args[1]]
            sys.exit(docker("run", "--rm", "-it", "--cap-drop", "ALL", "--security-opt", "no-new-privileges", *_kept(tool), image(tool), "sh", "-c", _sign_in(tool, own=True) + tool.login).returncode)
    elif command == "check":
        settings = load()
        tools = ready_tools(settings)
        Server(settings["server"], settings["key"]).ask("/next", {"tools": {}}, timeout=40)
        say(f"The server knows this computer. Ready: {', '.join(tools) or 'no tool'}.")
    elif command == "try" and len(args) == 4:
        try_once(*args[1:])
    elif command == "start":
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
