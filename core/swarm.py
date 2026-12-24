import os
import re
import shutil
import stat
import tempfile
from pathlib import PurePosixPath
from core.models import TaskStatus
from core.task_manager import update_task_status
from core.pm_llm import call_llm
from core.git_agent import GitAgent, slugify
from core.qa_runner import verify_and_run_task_tests, check_cascading_dependency_health
from core.sentinel import review_task_code, send_sentinel_alert

def safe_path(filepath: str) -> str:
    """The path inside the repository, or ValueError. The model chooses these names, so they are not trusted."""
    path = PurePosixPath(filepath.replace("\\", "/"))
    parts = [p for p in path.parts if p != "."]
    if path.is_absolute() or not parts or ".." in parts or ":" in filepath or parts[0].lower().rstrip(". ") == ".git":
        raise ValueError(f"The model asked for a file outside the repository: {filepath}")
    return "/".join(parts)


def extract_code_blocks(text: str, default_filename: str = "src/app.js") -> dict[str, str]:
    """
    Extract file paths and code blocks from LLM markdown output.
    Handles varied LLM formatting (spaces in header, language tags, colon syntax, inline comments).
    """
    files = {}
    pattern = r"```([^\n]*)\n(.*?)```"
    matches = list(re.finditer(pattern, text, re.DOTALL))
    
    for match in matches:
        header = match.group(1).strip()
        code = match.group(2)
        header_lower = header.lower()
        
        # If header is purely a shell command tag with shell code, skip it
        if header_lower in ("bash", "sh", "shell", "console", "terminal", "powershell", "cmd"):
            lines = [l.strip() for l in code.strip().split('\n') if l.strip()]
            if all(l.startswith(("npm ", "npx ", "pip ", "yarn ", "git ", "cd ", "mkdir ", "node ", "#", "//", "$ ")) for l in lines):
                continue

        filepath = ""
        # 1. Check if header has a path (e.g. 'javascript tests/task.test.js' or 'src/main.py' or 'js:src/test.js')
        tokens = re.sub(r"^(\w+):", r"\1 ", header).replace("=", " ").replace('"', '').replace("'", "").split()
        for tok in tokens:
            if "/" in tok or "\\" in tok or ("." in tok and not tok.startswith(".")):
                filepath = tok
                break
        
        # 2. Check if first line of code specifies filepath (e.g. '// tests/task.test.js')
        if not filepath and code:
            first_line = code.strip().split('\n')[0].strip()
            if first_line.startswith(("//", "#", "/*", "<!--")):
                for tok in first_line.split():
                    if ("/" in tok or "." in tok) and not tok.startswith(("http", "www")):
                        cleaned = tok.strip("/*#<!- '\"")
                        if "." in cleaned and not cleaned.startswith("."):
                            filepath = cleaned
                            break

        # 3. If still no filepath, synthesize an appropriate filename based on language or default
        if not filepath:
            ext = ".js"
            if "html" in header_lower:
                ext = ".html"
            elif "css" in header_lower:
                ext = ".css"
            elif "python" in header_lower or "py" in header_lower:
                ext = ".py"
            elif "json" in header_lower:
                ext = ".json"
            elif "ts" in header_lower:
                ext = ".ts"
            elif "sql" in header_lower:
                ext = ".sql"
            elif "md" in header_lower:
                ext = ".md"
            elif "yaml" in header_lower or "yml" in header_lower:
                ext = ".yml"

            if len(files) == 0 and default_filename:
                _, def_ext = os.path.splitext(default_filename)
                if def_ext in (".yml", ".yaml") and not any(k in header_lower for k in ("python", "html", "css", "sql", "ts", "json")):
                    filepath = default_filename
                elif def_ext and any(k in header_lower for k in ("html", "css", "python", "py", "sql", "ts", "json")):
                    base, _ = os.path.splitext(default_filename)
                    filepath = f"{base}{ext}"
                else:
                    filepath = default_filename
            else:
                filepath = f"src/file_{len(files) + 1}{ext}"

        files[safe_path(filepath)] = code

    # Fallback: if no code blocks found at all, but raw text looks like code, save to default_filename
    if not files and text.strip():
        code_indicators = ["function ", "const ", "let ", "var ", "import ", "export ", "class ", "describe(", "test(", "assert", "<!DOCTYPE", "<html>", "def "]
        if any(ind in text for ind in code_indicators):
            files[default_filename] = text.strip()

    return files

def _remove_workspace(path: str):
    def make_writable_and_retry(func, p, _):
        # Git marks its object files read-only, and Windows refuses to delete those.
        os.chmod(p, stat.S_IWRITE)
        func(p)

    try:
        shutil.rmtree(path, onerror=make_writable_and_retry)
    except OSError as e:
        print(f"Swarm: Could not remove {path}: {e}")


def _write_files(workspace_dir: str, files: dict[str, str]):
    root = os.path.realpath(workspace_dir)
    for filepath, code in files.items():
        full_path = os.path.realpath(os.path.join(root, filepath))
        # The repository itself may contain links that lead somewhere else.
        if os.path.commonpath([root, full_path]) != root:
            raise ValueError(f"{filepath} leads outside the repository.")
        os.makedirs(os.path.dirname(full_path), exist_ok=True)
        with open(full_path, "w", encoding="utf-8") as f:
            f.write(code)


async def execute_task_with_swarm(task_id: int):
    """Write, review, test and merge one task. Any error marks the task as failed."""
    print(f"Swarm: Starting task #{task_id}...")
    workspace_dir = tempfile.mkdtemp(prefix=f"orchestrator_task_{task_id}_")
    keep_workspace = False
    try:
        keep_workspace = not await _run_task(task_id, workspace_dir)
    except Exception as e:
        keep_workspace = True
        print(f"Swarm Error on Task #{task_id}: {e}")
        await update_task_status(task_id, TaskStatus.FAILED, result_summary=f"Swarm Error: {e}")
    finally:
        if keep_workspace and os.environ.get("SWARM_KEEP_FAILED_WORKSPACES") == "1":
            print(f"Swarm: Kept {workspace_dir} for inspection.")
        else:
            _remove_workspace(workspace_dir)


async def _run_task(task_id: int, workspace_dir: str) -> bool:
    """Returns True when the task ended with a merge or with a pull request for a person to review."""
    from core.task_manager import get_task
    row = await get_task(task_id)
    if not row:
        raise ValueError(f"Task {task_id} not found.")
    if not row.repo_url:
        raise ValueError("The task has no repo_url.")
    task = row.model_dump()

    project_id = task['project_id']
    title = task['title']
    brief = task['brief'] or task['description'] or title
    ac = task['acceptance_criteria'] or "Not given."

    devops = GitAgent(repo_url=row.repo_url, working_dir=workspace_dir)
    await devops.clone_repo()

    if row.depends_on:
        is_healthy, message = await check_cascading_dependency_health(workspace_dir, row.depends_on)
        if not is_healthy:
            await update_task_status(
                task_id, TaskStatus.BLOCKED, assigned_agent="QA Cascading Containment", result_summary=message
            )
            return False

    category = task.get('category', '').lower()
    default_name = "src/app.js"
    if category == "testing":
        default_name = "tests/task.test.js"
    elif category == "boilerplate":
        default_name = "index.html"
    elif category in ("frontend", "ui"):
        default_name = "src/app.js"
    elif category == "css":
        default_name = "src/style.css"
    elif category in ("infra", "devops"):
        default_name = ".github/workflows/deploy.yml"

    system_prompt = f"""You are an elite Autonomous AI Developer specializing in {task['category']} tasks.
Your job is to read the task description and write ALL the necessary implementation code to fulfill the acceptance criteria.

CRITICAL INSTRUCTIONS:
- You MUST output the actual runnable code inside standard markdown code blocks.
- Place the relative file path on the first line after the backticks (e.g. ```{default_name}).
- MANDATORY TEST GENERATION: Every task that produces code MUST include an appropriate test file (e.g. ```tests/task.test.js or ```tests/test_feature.py).
  Tests MUST contain real, meaningful assertions (assert, expect, assertEqual) that verify behavior. Empty or fake tests (e.g. assert True) will be strictly rejected by the QA Agent.
- For JavaScript projects with ES modules ("type": "module"), use ES module `import ... from ...` (e.g. `import assert from 'node:assert'; import fs from 'node:fs';`) rather than CommonJS `require()`.
- Do NOT output bash command snippets or setup advice like 'npm install'. Write the actual source file code.
- Write all files needed to complete this task."""

    user_prompt = f"""Project ID: {project_id}
Task: {title}
Description: {brief}

Acceptance Criteria:
{ac}

Please write the implementation and test code for this task:"""

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt}
    ]
    
    branch_name = f"feature/task-{task_id}-{slugify(title)}"
    max_attempts = 2  # 1 original + 1 retry

    for attempt in range(1, max_attempts + 1):
        # 1. The Worker writes the code
        reply, worker_provider, _ = await call_llm(messages, return_metadata=True)
        files = extract_code_blocks(reply, default_filename=default_name)
        if not files:
            raise ValueError("The model returned no code.")
        print(f"Swarm: {worker_provider} wrote {len(files)} files (attempt {attempt}).")
        await update_task_status(
            task_id, TaskStatus.IN_PROGRESS, retry_count=attempt - 1, worker_provider=worker_provider
        )

        # 2. A different provider reviews it
        approved, feedback, _ = await review_task_code(task_id, files, worker_provider)
        if approved is False:
            if attempt < max_attempts:
                messages += [
                    {"role": "assistant", "content": reply},
                    {"role": "user", "content": f"The review rejected this code:\n{feedback}\n\nReturn the complete corrected code."},
                ]
                continue
            await update_task_status(
                task_id, TaskStatus.TESTS_FAILED, assigned_agent="Sentinel",
                result_summary=f"Not merged: the review rejected the code twice.\n\n{feedback}"
            )
            await send_sentinel_alert("critical", f"Task #{task_id} rejected by the review", feedback)
            return False

        # 3. Branch, commit, push and open the pull request
        await devops.create_branch(branch_name)
        _write_files(workspace_dir, files)
        commit_title = f"Task #{task_id}: {title}"
        tested_sha = await devops.commit_changes(f"{commit_title}\n\n{brief}")
        await devops.push_branch(branch_name)
        pr_number, pr_url = await devops.create_pull_request(
            branch_name=branch_name,
            title=f"{title} (task #{task_id})",
            body=(
                "Written by the Orchestrator swarm.\n\n"
                f"**Task**\n{brief}\n\n**Acceptance criteria**\n{ac}"
            )
        )

        # 4. Run the tests on exactly that commit
        passed, output = await verify_and_run_task_tests(workspace_dir, files)
        if passed and approved:
            await devops.merge_pr(pr_number, commit_title, tested_sha)
            await update_task_status(
                task_id, TaskStatus.DONE, assigned_agent="QA Agent", pr_url=pr_url,
                result_summary=f"PR #{pr_number} merged: reviewed, and all tests passed.\n\n{output}"
            )
            return True
        if passed:
            await update_task_status(
                task_id, TaskStatus.PENDING, assigned_agent="Waiting for your review", pr_url=pr_url,
                result_summary=(
                    f"The tests passed, but no second model reviewed the code. Review PR #{pr_number} yourself.\n"
                    f"{feedback}\n\n{output}"
                )
            )
            await send_sentinel_alert("review", f"Task #{task_id} needs your review", f"{pr_url}\n\n{feedback}")
            return True
        if attempt < max_attempts:
            messages += [
                {"role": "assistant", "content": reply},
                {"role": "user", "content": f"The tests failed:\n{output}\n\nReturn the complete corrected code."},
            ]
            continue

        await update_task_status(
            task_id, TaskStatus.TESTS_FAILED, assigned_agent="QA Agent", pr_url=pr_url,
            result_summary=f"Not merged: the tests failed. PR #{pr_number} is still open.\n\n{output}"
        )
        await send_sentinel_alert("critical", f"Task #{task_id} failed its tests", output)
    return False
