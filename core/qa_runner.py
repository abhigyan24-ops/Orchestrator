import asyncio
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import threading
from collections import deque
from typing import Tuple, List, Dict, Optional

from core.isolation import lock, separate, visible_env, work_folder
from core.repo_map import list_files

# What a test can check something with
ASSERTIONS = [
    r"\bassert(?:\.\w+)*\s*\(",                # JavaScript, and Python with brackets
    r"\bassert\s+[^\n;]+",
    r"\bassert[A-Z_]\w*\s*\(",                 # unittest, mocks, numpy, pandas
    r"\bpytest\.(?:raises|warns|fail)\s*\(",
    r"\bexpect(?:\.\w+)*\s*\(",
    r"\bt\.(?:ok|is|equals?|same|true|false|not\w*|deep\w*|strict\w*|throws\w*|rejects|like|regex|match)\s*\(",      # tape, tap, ava
    r"\.should\b",
]
# JavaScript can import the checks under names of their own: import { strictEqual } from 'node:assert'
ASSERT_IMPORT = re.compile(r"""(?:\bimport\s+([^;'"]+?)\s+from\s*|\b(?:const|let|var)\s+([^;=]+?)\s*=\s*require\s*\(\s*)['"](?:node:)?(?:assert(?:/strict)?|chai)['"]""")

# Checks that are true whatever the code does
FAKE_ASSERTIONS = re.compile("|".join([
    r"\bassert\s+(?:True|1|1\s*==\s*1)\s*$",
    r"\bassert\s*\(\s*(?:true|1|1\s*===?\s*1)\s*\)",
    r"\bassertTrue\s*\(\s*True\s*\)",
    r"\b(?:ok|strictEqual|equal)\s*\(\s*(?:true|1)\s*(?:,\s*(?:true|1)\s*)?\)",
    r"\bexpect\s*\(\s*(?:true|1|'a')\s*\)\s*\.\s*(?:toBe|toEqual)\s*\(\s*(?:true|1|'a')\s*\)",
]), re.I | re.M)


def is_test_file(filepath: str) -> bool:
    """Whether a runner should run this file. Helpers such as conftest.py do not count."""
    *folders, name = filepath.replace("\\", "/").lower().split("/")
    if name.endswith(".py"):
        return name.startswith("test_") or name.endswith("_test.py")
    if not name.endswith((".js", ".mjs", ".cjs", ".ts")):
        return False
    if re.search(r"[._-](test|spec)\.\w+$", name):
        return True
    in_folder = any(f in ("test", "tests", "__tests__") for f in folders)
    return in_folder and not re.search(r"helper|setup|fixture|config|util|mock|index\.", name)


def inspect_test_content(content: str) -> Tuple[bool, str]:
    """
    Inspect test code to ensure it is not empty, missing, or trivially fake.
    Returns (is_valid, reason).
    """
    stripped = content.strip()
    if not stripped or len(stripped) < 20:
        return False, "Test file is empty or too short (< 20 characters)."

    # Remove comments before checking assertions
    cleaned = re.sub(r"//.*", "", stripped)
    cleaned = re.sub(r"/\*.*?\*/", "", cleaned, flags=re.DOTALL)
    cleaned = re.sub(r"#.*", "", cleaned)
    cleaned = cleaned.strip()

    names = {n for groups in ASSERT_IMPORT.findall(cleaned) for n in re.findall(r"[\w$]+", "".join(groups))} - {"as"}
    cleaned = ASSERT_IMPORT.sub("", cleaned)
    imported = [rf"(?<![.\w$])(?:{'|'.join(map(re.escape, sorted(names)))})(?:\.\w+)*\s*\("] if names else []
    total = len(re.findall("|".join(imported + ASSERTIONS), cleaned))
    if not total:
        return False, "Test file contains no recognizable assertion statements (e.g. assert, expect, assertEqual)."
    if len(FAKE_ASSERTIONS.findall(cleaned)) >= total:
        return False, "Test file only contains trivially fake assertions (e.g. assert True, expect(true).toBe(true))."

    return True, "Valid test assertions found."


def find_test_files_in_dir(directory: str) -> List[str]:
    """Find all test files present on disk in the directory."""
    return [f for f in list_files(directory) if is_test_file(f)]


def synthesize_smoke_test_if_missing(workspace_dir: str, generated_files: Dict[str, str]) -> Optional[str]:
    """
    If no test file was produced by the worker, synthesize an appropriate smoke test
    file that genuinely verifies the generated assets (HTML structure, JS parsing, exports).
    Returns relative path of created test file, or None.
    """
    has_py = any(f.endswith(".py") for f in generated_files.keys())

    tests_dir = os.path.join(workspace_dir, "tests")
    os.makedirs(tests_dir, exist_ok=True)

    if has_py:
        test_path = os.path.join(tests_dir, "test_smoke.py")
        code = '''import os
import unittest

class SmokeTest(unittest.TestCase):
    def test_python_syntax_and_imports(self):
        """Verify generated Python files exist, are non-empty, and compile without syntax errors."""
        import compileall
        compile_result = compileall.compile_dir('.', maxlevels=3, quiet=True)
        self.assertTrue(compile_result, "One or more Python files have syntax errors.")

if __name__ == '__main__':
    unittest.main()
'''
        with open(test_path, "w", encoding="utf-8") as f:
            f.write(code)
        return "tests/test_smoke.py"

    # Every file of the change is looked at where it is. Node checks its own files, so the kind of module does not matter.
    test_path = os.path.join(tests_dir, "smoke.test.cjs")
    files = sorted(path for path, text in generated_files.items() if text is not None)
    code = "const FILES = " + json.dumps(files) + ";\n" + r'''const fs = require('fs');
const path = require('path');
const test = require('node:test');
const assert = require('node:assert');
const { spawnSync } = require('child_process');

test('there is something to look at, or files were only removed', () => assert.ok(Array.isArray(FILES)));
for (const file of FILES) {
    test(`${file} is complete`, () => {
        const full = path.join(__dirname, '..', file);
        const text = fs.readFileSync(full, 'utf8');
        if (/\.(js|mjs|cjs|css|html?|json)$/i.test(file)) assert.ok(text.trim(), `${file} is empty`);
        if (/\.(js|mjs|cjs)$/i.test(file)) {
            const checked = spawnSync(process.execPath, ['--check', full], { encoding: 'utf8' });
            assert.strictEqual(checked.status, 0, checked.stderr);
        }
        if (/(^|\/)index\.html$/i.test(file)) assert.match(text, /<html|<!doctype/i, `${file} is not a complete page`);
        if (/\.json$/i.test(file) && !/(^|\/)(tsconfig[^/]*|jsconfig|\.[^/]*)\.json$/i.test(file)) JSON.parse(text);
    });
}
'''
    with open(test_path, "w", encoding="utf-8") as f:
        f.write(code)
    return "tests/smoke.test.cjs"


def clean_env(home: str, temp: str) -> Dict[str, str]:
    env = visible_env() | {"HOME": home, "USERPROFILE": home, "CI": "true", "PYTHONDONTWRITEBYTECODE": "1",
                           "TMPDIR": temp, "TEMP": temp, "TMP": temp, "npm_config_cache": os.path.join(temp, "npm")}
    packages = _python_packages(home)
    if packages and os.path.isdir(packages):
        env["PYTHONPATH"] = packages
    return env


# Downloaded packages are kept between tasks, because every attempt needs the same ones.
CACHE = os.path.join(work_folder(), "orchestrator_cache")


def _python_packages(repo: str) -> Optional[str]:
    """The folder for the packages in requirements.txt. Its name changes when the file does."""
    try:
        with open(os.path.join(repo, "requirements.txt"), "rb") as f:
            return os.path.join(CACHE, "py-" + hashlib.sha256(f.read()).hexdigest()[:16])
    except OSError:
        return None


SETTLED = 7                      # days. When thieves take over a known package, that is mostly found within hours


def _install(command: List[str], careful: List[str], repo: str, folder: str) -> Tuple[int, str]:
    """Versions of the last days come into question only when the project asks for nothing else."""
    code, out = execute_test_command([*command, *careful], cwd=repo, timeout=INSTALL_TIMEOUT, write=(folder,))
    if code and re.search(r"No matching distribution|upload-time|ETARGET|ENOVERSIONS", out):
        return execute_test_command(command, cwd=repo, timeout=INSTALL_TIMEOUT, write=(folder,))
    return code, out


def install_dependencies(repo: str) -> str:
    """Install what the project declares. Install scripts of packages do not run. Returns the error, or nothing."""
    if os.environ.get("SWARM_INSTALL_DEPS", "1") != "1":
        return ""
    packages = _python_packages(repo)
    if packages and not os.path.isdir(packages):
        part = f"{packages}.{os.getpid()}.part"
        shutil.rmtree(part, ignore_errors=True)
        os.makedirs(part)
        code, out = _install([
            sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", "--only-binary=:all:",
            "--target", part, "-r", "requirements.txt"], ["--uploaded-prior-to", f"P{SETTLED}D"], repo, part)
        if code != 0:
            shutil.rmtree(part, ignore_errors=True)
            return f"The packages in requirements.txt could not be installed:\n{out[-3000:]}"
        try:
            os.rename(part, packages)
        except OSError:   # another worker was faster
            shutil.rmtree(part, ignore_errors=True)
    try:
        with open(os.path.join(repo, "package.json"), encoding="utf-8") as f:
            package = json.load(f)
    except OSError:
        return ""
    except ValueError as e:
        return f"package.json is not valid JSON: {e}"
    if package.get("dependencies") or package.get("devDependencies"):
        command = "ci" if os.path.exists(os.path.join(repo, "package-lock.json")) else "install"
        downloads = os.path.join(CACHE, "npm")
        os.makedirs(downloads, exist_ok=True)
        before = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - SETTLED * 86_400))
        code, out = _install(["npm", command, "--ignore-scripts", "--no-audit", "--no-fund", "--cache", downloads],
                             [f"--before={before}"] if command == "install" else [], repo, downloads)
        if code != 0:
            return f"npm {command} failed:\n{out[-3000:]}"
    return ""


INSTALL_TIMEOUT = 240
TEST_TIMEOUT = int(os.environ.get("SWARM_TEST_TIMEOUT_SECONDS", "120"))


OUTPUT_BYTES = 200_000


class _Output:
    """Keeps the beginning and the end of what a command prints. A test in an endless loop can print gigabytes."""

    def __init__(self, limit: int = OUTPUT_BYTES):
        self.half, self.first, self.last, self.lost = limit // 2, bytearray(), bytearray(), 0

    def read(self, pipe) -> None:
        with pipe:
            while data := pipe.read1(65_536):
                room = self.half - len(self.first)
                self.first += data[:room]
                self.last += data[room:]
                if (extra := len(self.last) - self.half) > 0:
                    self.lost += extra
                    del self.last[:extra]

    def text(self) -> str:
        gap = f"\n[... {self.lost} characters left out ...]\n".encode() if self.lost else b""
        return bytes(self.first + gap + self.last).decode("utf-8", "replace").replace("\r\n", "\n").strip()


def _end(proc: subprocess.Popen) -> None:
    """Stop a command and everything it started. npm, pytest and node start programs of their own, and those would run on forever."""
    if os.name == "nt":
        if proc.poll() is None:
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
    proc.kill()


def _give_up_first(pid: int) -> None:
    """When the memory runs out, Linux should stop the tests and not the server that started them."""
    try:
        with open(f"/proc/{pid}/oom_score_adj", "w") as f:
            f.write("1000")
    except OSError:
        pass   # not Linux, or the command is over already


def execute_test_command(cmd: List[str], cwd: str, timeout: Optional[int] = None, write: Tuple[str, ...] = (), watch=None) -> Tuple[int, str]:
    """Run a command with a time limit. Returns its exit code, and what it printed. Besides its own folder and a temporary one,
    it can only change what is in `write`. `watch` learns which lines ran, see core/reached.py."""
    timeout = timeout or TEST_TIMEOUT
    temp = tempfile.mkdtemp(prefix=f"{os.path.basename(cwd)}.tmp.", dir=os.path.dirname(cwd))
    env = clean_env(cwd, temp)
    read = [env["PYTHONPATH"]] if "PYTHONPATH" in env else []
    if watch:
        watch.begin(cwd, temp, env)
    # On Windows npm is npm.cmd, which only the full path finds.
    command = [shutil.which(cmd[0]) or cmd[0], *cmd[1:]]
    try:
        proc = subprocess.Popen(
            separate(lock(command, [cwd, temp, *write], read)),
            cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=os.name != "nt")
    except OSError as e:
        shutil.rmtree(temp, ignore_errors=True)
        return 1, f"ERROR executing command {' '.join(cmd)}: {e}"
    _give_up_first(proc.pid)
    output = _Output()
    reader = threading.Thread(target=output.read, args=(proc.stdout,), daemon=True)
    reader.start()
    try:
        code = proc.wait(timeout)
        problem = "\n\nERROR: The system stopped the tests, probably because they used too much memory." if code in (-9, 137) else ""
    except subprocess.TimeoutExpired:
        code, problem = 124, f"\n\nERROR: Test execution timed out after {timeout} seconds."
    finally:
        _end(proc)
    proc.wait()
    reader.join(5)   # a program that got away may still hold the pipe, and nobody waits for that one
    if watch:
        watch.end(cwd, temp)
    shutil.rmtree(temp, ignore_errors=True)
    return code, (output.text() + problem).strip()


NOTE_SECONDS = 30                # a longer run is not repeated for the sake of notes


def _tested(command: List[str], cwd: str, watch) -> Tuple[int, str]:
    """Run a command of the tests, and let `watch` see which lines they reach. Python is as fast as ever while it takes notes. Node is not: a loop
    can take three times as long, and a test that measures time would fail. So Node takes them in a second run, of which nothing else counts."""
    if not watch or command[0] == sys.executable:
        return execute_test_command(command, cwd=cwd, watch=watch)
    start = time.monotonic()
    code, out = execute_test_command(command, cwd=cwd)
    if code == 0 and (time.monotonic() - start > NOTE_SECONDS or execute_test_command(command, cwd=cwd, watch=watch)[0] != 0):
        watch.unsure = True
    return code, out


def node_problem(output: str, all_files: bool = True) -> str:
    """Why a run of Node's test runner that ended well did not go well. A group that breaks before its first test, for example because
    of a name that does not exist, is reported as failed, and Node still ends with 0. Nothing was tested then."""
    if re.search(r"^[ \t]*not ok \d+(?!.*# (?:TODO|SKIP)\b)", output, re.M | re.I) or re.search(r"^✖ failing tests:", output, re.M):
        return "Node reports a failure, although it ended without an error code."
    return "No test ran." if all_files and re.search(r"^(?:#|ℹ) tests 0$", output, re.M) else ""


def run_test_suite(workspace_dir: str, only: Optional[List[str]] = None, watch=None) -> Tuple[bool, str]:
    """
    Locates and executes all appropriate tests in the workspace.
    Enforces the zero-tolerance policy: ANY failure blocks the merge.
    Returns (passed: bool, output: str).
    """
    test_files = find_test_files_in_dir(workspace_dir) if only is None else only
    
    if not test_files:
        return False, "FAILED: No test files found in workspace."

    # Validate that at least one test file has non-trivial assertions
    valid_tests_count = 0
    validation_failures = []
    for tf in test_files:
        full_path = os.path.join(workspace_dir, tf)
        try:
            with open(full_path, "r", encoding="utf-8", errors="ignore") as f:
                content = f.read()
            is_valid, reason = inspect_test_content(content)
            if is_valid:
                valid_tests_count += 1
            else:
                validation_failures.append(f"{tf}: {reason}")
        except Exception as e:
            validation_failures.append(f"{tf}: Error reading file - {e}")

    if valid_tests_count == 0:
        return False, "FAILED: All test files were rejected as empty, missing, or trivially fake:\n" + "\n".join(validation_failures)

    all_outputs = []
    has_failures = False
    ran_npm = False
    ran_any = False

    # 1. If package.json has test script, try npm test
    pkg_json = os.path.join(workspace_dir, "package.json")
    if os.path.exists(pkg_json):
        try:
            with open(pkg_json, "r", encoding="utf-8") as f:
                content = f.read()
            if '"test"' in content and 'no test specified' not in content:
                code, out = _tested(["npm", "test"], workspace_dir, watch)
                ran_npm = ran_any = True
                all_outputs.append(f"=== npm test ===\n{out}")
                problem = node_problem(out, all_files=False) if code == 0 else ""      # a script may run tests of several kinds
                if problem:
                    all_outputs.append(problem)
                if code != 0 or problem:
                    has_failures = True
        except Exception as e:
            all_outputs.append(f"npm test check error: {e}")
            has_failures = True

    # 2. Run JavaScript tests directly when the project has no test script of its own
    if not ran_npm:
        for tf in (tf for tf in test_files if tf.endswith((".js", ".mjs", ".cjs"))):
            code, out = _tested(["node", "--test", "--test-reporter=tap", tf], workspace_dir, watch)
            problem = node_problem(out) if code == 0 else ""
            all_outputs.append(f"=== node --test {tf} ===\n{out}" + (f"\n{problem}" if problem else ""))
            ran_any = True
            if code != 0 or problem:
                has_failures = True

    # 3. Run Python tests. pytest also runs unittest classes, and it fails when it finds no test.
    py_tests = [tf for tf in test_files if tf.endswith(".py")]
    if py_tests:
        code, out = _tested([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *py_tests], workspace_dir, watch)
        all_outputs.append(f"=== pytest ===\n{out}")
        ran_any = True
        if code != 0:
            has_failures = True

    if not ran_any:
        return False, "FAILED: Test files exist, but none could be run: " + ", ".join(test_files)

    full_output = "\n\n".join(all_outputs)
    
    if has_failures:
        return False, f"TEST EXECUTION FAILED (One or more test suites failed):\n\n{full_output}"

    return True, f"ALL TESTS PASSED (Zero failures across {len(test_files)} test files):\n\n{full_output}"


PROVES_NOTHING = "The new tests also pass without the change, so they do not show that it works."


STEADY_RUNS = 1                  # how often the new tests run again after they passed. Each run takes time on a small server
STEADY_SECONDS = 60              # unless the first run took longer than this
UNSTEADY = ("These new tests are not steady: they passed, and then failed on exactly the same code. Something in them or in the change depends on "
            "the time, on chance, on an order, or on what an earlier run left behind. Find it and remove it.")
UNSTEADY_OLD = "These older tests failed and then passed on exactly the same code:"


def _copy(workspace_dir: str, copy: str) -> None:
    """Without .git. A link stays a link: following it could bring files of the server into the copy."""
    shutil.copytree(workspace_dir, copy, symlinks=True, ignore=shutil.ignore_patterns(".git"))


def _fresh(workspace_dir: str, used: str, name: str) -> str:
    """Another copy that no test has touched. The installed packages move along, because installing them again takes minutes."""
    copy, modules = os.path.join(os.path.dirname(used), name), os.path.join(used, "node_modules")
    _copy(workspace_dir, copy)
    if os.path.isdir(modules) and not os.path.exists(os.path.join(copy, "node_modules")):
        os.rename(modules, os.path.join(copy, "node_modules"))
    return copy


def _only_older_failed(output: str, tests: Dict[str, str]) -> List[str]:
    """The failed tests, if all of them are known and none is in a test file that the change touched."""
    failed = failed_tests(output)
    names = [f.partition("[")[0].rpartition("::")[2] for f in failed]
    return [] if any(name in text for name in names for text in tests.values()) else failed


def _run_steadily(workspace_dir: str, used: str, before: Dict[str, Optional[str]], after: Dict[str, Optional[str]], first: Tuple[bool, str], seconds: float) -> Tuple[bool, str]:
    """Look at the result of the first run again. A test that passes only sometimes lets mistakes through and stops good changes."""
    passed, output = first
    tests = {p: text for p, text in after.items() if text is not None and is_test_file(p) and text != before.get(p)}
    if not passed:
        failed = _only_older_failed(output, tests)
        if failed and seconds <= STEADY_SECONDS:
            used = _fresh(workspace_dir, used, "again")
            passed, second = run_test_suite(used)
            if not passed:
                return False, output
            return True, f"{second}\n\n{UNSTEADY_OLD} {', '.join(failed[:10])}"
        return False, output
    for turn in range(STEADY_RUNS if tests and seconds <= STEADY_SECONDS else 0):
        used = _fresh(workspace_dir, used, f"again{turn}")
        again, second = run_test_suite(used, list(tests))
        if not again:
            return False, f"FAILED: {UNSTEADY}\n\n{second}"
    if _passes_without(_fresh(workspace_dir, used, "without"), before, after):
        output += f"\n\n{PROVES_NOTHING}"
    return True, output


def _passes_without(copy: str, before: Dict[str, Optional[str]], after: Dict[str, Optional[str]]) -> bool:
    """Do the tests of a change also pass on the code from before it? The copy is not needed any more after this."""
    tests = [p for p, text in after.items() if text is not None and is_test_file(p) and text != before.get(p)]
    code = [p for p in after if not is_test_file(p)]
    if not tests or not any(p.lower().endswith((".py", ".js", ".mjs", ".cjs")) for p in code):
        return False
    for path in code:
        full = os.path.join(copy, *path.split("/"))
        if before.get(path) is None:
            if os.path.exists(full):
                os.remove(full)
        else:
            os.makedirs(os.path.dirname(full), exist_ok=True)
            with open(full, "w", encoding="utf-8", newline="") as f:
                f.write(before[path])
    return run_test_suite(copy, tests)[0]


def _run_in_copy(workspace_dir: str, files_written: Optional[Dict[str, Optional[str]]], before: Optional[Dict[str, Optional[str]]] = None, watch=None) -> Tuple[bool, str]:
    """Run the tests in a copy without .git, so generated code cannot change what gets committed next."""
    with tempfile.TemporaryDirectory(prefix="orchestrator_qa_", dir=work_folder(), ignore_cleanup_errors=True) as tmp:
        copy = os.path.join(tmp, "repo")
        _copy(workspace_dir, copy)

        if files_written is None and not find_test_files_in_dir(copy):
            return True, "The repository has no tests yet, so there is nothing to check."
        problem = install_dependencies(copy)
        if problem:
            return False, f"FAILED: {problem}"

        if files_written is None:
            pass
        else:
            written_tests = {k: v for k, v in files_written.items() if v is not None and is_test_file(k)}
            for name, code in written_tests.items():
                is_valid, reason = inspect_test_content(code)
                if not is_valid:
                    return False, f"FAILED: {name}: {reason}"
            if not written_tests and not find_test_files_in_dir(copy):
                synthesize_smoke_test_if_missing(copy, files_written)
        start = time.monotonic()
        first = run_test_suite(copy, watch=watch)
        if before is None or not files_written:
            return first
        return _run_steadily(workspace_dir, copy, before, files_written, first, time.monotonic() - start)


# Waiting for models takes the most time, and several tasks can do that at once. Installing and testing takes turns: a free server
# has 512 MB of memory and a tenth of a processor, and two tasks would install the same packages into the same folder.
_turn = threading.Lock()
_healthy: deque[str] = deque(maxlen=50)      # commits whose tests passed


def _in_turn(workspace_dir: str, files_written: Optional[Dict[str, Optional[str]]], commit: str = "",
             before: Optional[Dict[str, Optional[str]]] = None, watch=None) -> Tuple[bool, str]:
    with _turn:                              # the time limits begin after this
        if commit in _healthy:
            return True, "The tests of this commit passed before."
        passed, output = _run_in_copy(workspace_dir, files_written, before, watch)
        if passed and commit:
            _healthy.append(commit)
        return passed, output


async def verify_and_run_task_tests(workspace_dir: str, files_written: Dict[str, str], before: Optional[Dict[str, Optional[str]]] = None, watch=None) -> Tuple[bool, str]:
    """Check the tests that a task wrote, then run the whole suite against its branch. With the texts from `before`, it also looks
    whether the new tests notice when the change is missing."""
    return await asyncio.to_thread(_in_turn, workspace_dir, files_written, "", before, watch)


def failed_tests(output: str) -> List[str]:
    """The names of the failed tests in the output of pytest or of Node's test runner."""
    names = re.findall(r"^FAILED \S+?::(\S+)|^\s*not ok \d+ - (.+)$", output, re.M)
    return list(dict.fromkeys(a or b.strip() for a, b in names if not b.strip().endswith((".js", ".cjs", ".mjs"))))


def _run_one(workspace_dir: str, path: str, code: str, watch=None) -> Tuple[bool, str, List[str]]:
    with _turn, tempfile.TemporaryDirectory(prefix="orchestrator_qa_", dir=work_folder(), ignore_cleanup_errors=True) as tmp:
        copy = os.path.join(tmp, "repo")
        _copy(workspace_dir, copy)
        full = os.path.join(copy, *path.split("/"))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(code)
        if problem := install_dependencies(copy):
            return False, problem, []
        command = [sys.executable, "-m", "pytest", "-q", "--tb=short", "-p", "no:cacheprovider", path] if path.endswith(".py") else \
            ["node", "--test", "--test-reporter=tap", path]
        exit_code, output = _tested(command, copy, watch)
    passed = exit_code == 0 and not (path.endswith((".js", ".mjs", ".cjs")) and node_problem(output))
    return passed, output, failed_tests(output)


async def run_checks(workspace_dir: str, path: str, code: str, watch=None) -> Tuple[bool, str, List[str]]:
    """Run one file of checks that does not belong to the change. Returns whether all passed, the output, and the names of the failed ones.
    There are no names when the file could not run at all."""
    return await asyncio.to_thread(_run_one, workspace_dir, path, code, watch)


async def check_default_branch(workspace_dir: str, commit: str = "") -> Tuple[bool, str]:
    """Run the tests that are already in the repository, before anything is changed. Every task begins with this, so a commit that passed counts."""
    return await asyncio.to_thread(_in_turn, workspace_dir, None, commit)
