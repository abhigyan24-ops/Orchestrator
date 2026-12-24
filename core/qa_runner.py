import asyncio
import os
import re
import shutil
import subprocess
import sys
import tempfile
from typing import Tuple, List, Dict, Optional

# The only variables that generated code can see. Everything else, such as DATABASE_URL, ENCRYPTION_KEY
# and the LLM keys, stays with the server.
VISIBLE_ENV = {
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "COMSPEC", "TEMP", "TMP", "TMPDIR",
    "LANG", "LC_ALL", "PROGRAMFILES", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
}

# Patterns for identifying test files
TEST_FILE_PATTERNS = [
    r"tests?[/\\].+\.(js|ts|py|mjs|cjs)$",
    r"__tests__[/\\].+\.(js|ts|py|mjs|cjs)$",
    r".+[._-](test|spec)\.(js|ts|py|mjs|cjs)$",
    r".+[/\\].+[._-](test|spec)\.(js|ts|py|mjs|cjs)$",
    r".+[/\\]test_.+\.py$",
]

# Patterns for detecting non-trivial assertions
ASSERTION_PATTERNS = [
    r"\bassert\b\s*\(",
    r"\bassert\.[a-zA-Z]+\s*\(",
    r"\bassert\s+[^\n;]+",
    r"\bexpect\s*\(.+?\)\s*\.[a-zA-Z]+",
    r"\bself\.assert[a-zA-Z]+\s*\(",
    r"\bassertEqual\s*\(",
    r"\bassertTrue\s*\(",
    r"\bassertFalse\s*\(",
]

# Trivial / fake assertions that don't verify real logic
TRIVIAL_ASSERTION_PATTERNS = [
    r"assert\s+(True|1|1\s*==\s*1)\s*$",
    r"assert\s*\(\s*(true|True|1|1\s*==\s*1)\s*\)",
    r"assert\s*\.\s*(ok|strictEqual|equal)\s*\(\s*(true|1)\s*,\s*(true|1)?\s*\)",
    r"expect\s*\(\s*(true|1|'a')\s*\)\s*\.\s*(toBe|toEqual)\s*\(\s*(true|1|'a')\s*\)",
]


def is_test_file(filepath: str) -> bool:
    """Check if a filepath matches common test naming conventions."""
    norm = filepath.replace("\\", "/")
    return any(re.search(pat, norm, re.IGNORECASE) for pat in TEST_FILE_PATTERNS)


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

    # Find assertions
    has_assertions = any(re.search(pat, cleaned) for pat in ASSERTION_PATTERNS)
    if not has_assertions:
        return False, "Test file contains no recognizable assertion statements (e.g. assert, expect, assertEqual)."

    # Check for trivially fake assertions
    trivial_matches = sum(len(re.findall(pat, cleaned, re.IGNORECASE)) for pat in TRIVIAL_ASSERTION_PATTERNS)
    # Count total assertion-like occurrences
    total_assertions = sum(len(re.findall(pat, cleaned)) for pat in ASSERTION_PATTERNS)

    if trivial_matches >= total_assertions and total_assertions > 0:
        return False, "Test file only contains trivially fake assertions (e.g. assert True, expect(true).toBe(true))."

    return True, "Valid test assertions found."


def find_test_files_in_dir(directory: str) -> List[str]:
    """Find all test files present on disk in the directory."""
    test_files = []
    for root, dirs, files in os.walk(directory):
        # Skip .git and node_modules
        if ".git" in root or "node_modules" in root or ".venv" in root:
            continue
        for f in files:
            full = os.path.join(root, f)
            rel = os.path.relpath(full, directory)
            if is_test_file(rel):
                test_files.append(rel)
    return test_files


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

    # Default to Node/JS smoke test for web/frontend tasks
    test_path = os.path.join(tests_dir, "smoke.test.cjs")
    code = '''const fs = require('fs');
const path = require('path');
const assert = require('assert');

function runSmokeTests() {
    console.log("Running Frontend & Web Smoke Test Suite...");
    let checks = 0;

    // 1. Verify index.html exists and is well-formed
    const htmlPath = path.join(__dirname, '..', 'index.html');
    if (fs.existsSync(htmlPath)) {
        const html = fs.readFileSync(htmlPath, 'utf8');
        assert.ok(html.length > 50, "index.html is unexpectedly small or empty");
        assert.ok(html.includes('<html') || html.includes('<!DOCTYPE'), "index.html missing HTML root doctype/tag");
        checks++;
        console.log("✓ index.html structure verified");
    }

    // 2. Verify all JS files compile without syntax errors
    const srcDir = path.join(__dirname, '..', 'src');
    const rootDir = path.join(__dirname, '..');
    const jsFiles = [];
    
    [rootDir, srcDir].forEach(dir => {
        if (fs.existsSync(dir)) {
            fs.readdirSync(dir).forEach(f => {
                if (f.endsWith('.js') && !f.includes('test') && !f.includes('spec')) {
                    jsFiles.push(path.join(dir, f));
                }
            });
        }
    });

    assert.ok(jsFiles.length > 0 || fs.existsSync(htmlPath), "No implementation files found to verify");

    jsFiles.forEach(file => {
        const code = fs.readFileSync(file, 'utf8');
        assert.ok(code.trim().length > 0, `JS file ${file} is empty`);
        // Test parsing via Function constructor
        try {
            new Function(code);
        } catch (e) {
            // Function constructor might fail on top-level imports/exports, which is normal for ES modules
            if (!e.message.includes('import') && !e.message.includes('export')) {
                throw new Error(`Syntax error in ${path.basename(file)}: ${e.message}`);
            }
        }
        checks++;
        console.log(`✓ ${path.basename(file)} syntax validated`);
    });

    // 3. Verify CSS if present
    const cssPath = path.join(__dirname, '..', 'style.css');
    const srcCss = path.join(srcDir, 'style.css');
    const activeCss = fs.existsSync(cssPath) ? cssPath : (fs.existsSync(srcCss) ? srcCss : null);
    if (activeCss) {
        const css = fs.readFileSync(activeCss, 'utf8');
        assert.ok(css.length > 10, "CSS file is empty");
        checks++;
        console.log("✓ CSS styling verified");
    }

    assert.ok(checks > 0, "No smoke checks were executed");
    console.log(`Smoke test suite passed with ${checks} verification checks.`);
}

try {
    runSmokeTests();
    process.exit(0);
} catch (err) {
    console.error("SMOKE TEST FAILED:", err.message);
    process.exit(1);
}
'''
    with open(test_path, "w", encoding="utf-8") as f:
        f.write(code)
    return "tests/smoke.test.cjs"


def clean_env(home: str) -> Dict[str, str]:
    env = {k: v for k, v in os.environ.items() if k.upper() in VISIBLE_ENV}
    env.update({"HOME": home, "USERPROFILE": home, "CI": "true", "PYTHONDONTWRITEBYTECODE": "1"})
    return env


def execute_test_command(cmd: List[str], cwd: str, timeout: int = 45) -> Tuple[int, str]:
    """Run a test command with timeout, capturing stdout and stderr combined."""
    # On Windows npm is npm.cmd, which only the full path finds.
    cmd = [shutil.which(cmd[0]) or cmd[0], *cmd[1:]]
    try:
        proc = subprocess.run(
            cmd,
            cwd=cwd,
            env=clean_env(cwd),
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
        )
        output = proc.stdout
        if proc.stderr:
            output += "\n--- STDERR ---\n" + proc.stderr
        return proc.returncode, output.strip()
    except subprocess.TimeoutExpired:
        return 124, f"ERROR: Test execution timed out after {timeout} seconds."
    except Exception as e:
        return 1, f"ERROR executing command {' '.join(cmd)}: {e}"


def run_test_suite(workspace_dir: str) -> Tuple[bool, str]:
    """
    Locates and executes all appropriate tests in the workspace.
    Enforces the zero-tolerance policy: ANY failure blocks the merge.
    Returns (passed: bool, output: str).
    """
    test_files = find_test_files_in_dir(workspace_dir)
    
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
                code, out = execute_test_command(["npm", "test"], cwd=workspace_dir)
                ran_npm = ran_any = True
                all_outputs.append(f"=== npm test ===\n{out}")
                if code != 0:
                    has_failures = True
        except Exception as e:
            all_outputs.append(f"npm test check error: {e}")
            has_failures = True

    # 2. Run JavaScript tests directly when the project has no test script of its own
    if not ran_npm:
        for tf in (tf for tf in test_files if tf.endswith((".js", ".mjs", ".cjs"))):
            code, out = execute_test_command(["node", "--test", tf], cwd=workspace_dir)
            all_outputs.append(f"=== node --test {tf} ===\n{out}")
            ran_any = True
            if code != 0:
                has_failures = True

    # 3. Run Python tests. pytest also runs unittest classes, and it fails when it finds no test.
    py_tests = [tf for tf in test_files if tf.endswith(".py")]
    if py_tests:
        code, out = execute_test_command([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", *py_tests], cwd=workspace_dir)
        all_outputs.append(f"=== pytest ===\n{out}")
        ran_any = True
        if code != 0:
            has_failures = True

    if not ran_any:
        return False, "FAILED: Test files exist, but none could be run: " + ", ".join(test_files)

    full_output = "\n\n".join(all_outputs)
    
    if has_failures:
        return False, f"TEST EXECUTION FAILED (One or more test suites failed with non-zero exit code):\n\n{full_output}"

    return True, f"ALL TESTS PASSED (Zero failures across {len(test_files)} test files):\n\n{full_output}"


def _run_in_copy(workspace_dir: str, files_written: Optional[Dict[str, str]]) -> Tuple[bool, str]:
    """Run the tests in a copy without .git, so generated code cannot change what gets committed next."""
    with tempfile.TemporaryDirectory(prefix="orchestrator_qa_", ignore_cleanup_errors=True) as tmp:
        copy = os.path.join(tmp, "repo")
        shutil.copytree(workspace_dir, copy, ignore=shutil.ignore_patterns(".git"))

        if files_written is None:
            if not find_test_files_in_dir(copy):
                return True, "The repository has no tests yet, so there is nothing to check."
        else:
            written_tests = {k: v for k, v in files_written.items() if is_test_file(k)}
            for name, code in written_tests.items():
                is_valid, reason = inspect_test_content(code)
                if not is_valid:
                    return False, f"FAILED: {name}: {reason}"
            if not written_tests:
                synthesize_smoke_test_if_missing(copy, files_written)
        return run_test_suite(copy)


async def verify_and_run_task_tests(workspace_dir: str, files_written: Dict[str, str]) -> Tuple[bool, str]:
    """Check the tests that a task wrote, then run the whole suite against its branch."""
    return await asyncio.to_thread(_run_in_copy, workspace_dir, files_written)


async def check_cascading_dependency_health(workspace_dir: str, depends_on_id: int) -> Tuple[bool, str]:
    """
    Before starting a task whose dependency was merged, check that the default branch still passes its tests.
    This keeps one broken merge from spreading into the tasks that build on it.
    """
    passed, output = await asyncio.to_thread(_run_in_copy, workspace_dir, None)
    if passed:
        return True, output
    return False, (
        f"Not started: the default branch fails its tests after task #{depends_on_id}.\n"
        f"Fix the branch, then retry this task.\n\n{output}"
    )
