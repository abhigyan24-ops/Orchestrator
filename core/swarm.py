import os
import re
import sys
import shutil
import stat
import tempfile
import subprocess
from core.models import Task, TaskStatus
from core.task_manager import update_task_status
from core.pm_llm import _call_pm_llm
from core.git_agent import GitAgent
from core.qa_runner import verify_and_run_task_tests, check_cascading_dependency_health
from core.sentinel import review_task_code, send_sentinel_alert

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
        tokens = header.replace(":", " ").replace("=", " ").replace('"', '').replace("'", "").split()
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

        files[filepath] = code

    # Fallback: if no code blocks found at all, but raw text looks like code, save to default_filename
    if not files and text.strip():
        code_indicators = ["function ", "const ", "let ", "var ", "import ", "export ", "class ", "describe(", "test(", "assert", "<!DOCTYPE", "<html>", "def "]
        if any(ind in text for ind in code_indicators):
            files[default_filename] = text.strip()

    return files

async def execute_task_with_swarm(task_id: int):
    """
    Spins up the Worker Agent for the task, executes code generation,
    runs the test suite via QA Agent, and auto-merges ONLY if tests pass.
    """
    print(f"Swarm: Assigning Task #{task_id} to a Worker Agent...")
    
    # 1. Fetch Task Info
    from db.connection import get_connection
    async with get_connection() as conn:
        row = await conn.fetchrow("SELECT * FROM tasks WHERE id = $1", task_id)
        if not row:
            raise ValueError(f"Task {task_id} not found.")
        task = dict(row)

    project_id = task['project_id']
    title = task['title']
    brief = task['brief']
    ac = task['acceptance_criteria']
    repo_url = task.get('repo_url')
    depends_on = task.get('depends_on')
    
    if not repo_url:
        print(f"Swarm: Task #{task_id} has no repo_url. Cannot run DevOps agent.")
        await update_task_status(task_id, TaskStatus.FAILED, assigned_agent="Swarm Error", result_summary="Error: Task has no repo_url")
        return

    workspace_dir = os.path.join(tempfile.gettempdir(), f"orchestrator_workspace_{project_id}")
    devops = GitAgent(repo_url=repo_url, working_dir=workspace_dir)

    # Clone repo or sync to latest main
    await devops.clone_repo()
    subprocess.run(["git", "fetch", "origin", "main"], cwd=workspace_dir, check=False)
    subprocess.run(["git", "clean", "-fd"], cwd=workspace_dir, check=False)
    subprocess.run(["git", "checkout", "-f", "-B", "main", "origin/main"], cwd=workspace_dir, check=False)
    subprocess.run(["git", "pull", "origin", "main"], cwd=workspace_dir, check=False)

    # 2. Cascading Failure Containment Check
    # Before dispatching, verify that if this task depends on a merged task, current main is still green.
    if depends_on:
        is_healthy, dep_msg = await check_cascading_dependency_health(workspace_dir, depends_on)
        if not is_healthy:
            print(f"Swarm: Cascading Failure Containment triggered! {dep_msg}")
            await update_task_status(
                task_id,
                TaskStatus.BLOCKED,
                assigned_agent="QA Cascading Containment",
                result_summary=dep_msg
            )
            return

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

    # 3. Worker Agent LLM Call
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
    
    await update_task_status(task_id, TaskStatus.IN_PROGRESS, assigned_agent="Worker Agent")
    print(f"Swarm: Worker Agent is coding...")
    
    push_successful = False
    try:
        attempt = 0
        max_attempts = 2  # 1 original + 1 retry
        
        while attempt < max_attempts:
            attempt += 1
            
            # --- 1. Worker Generates Code ---
            raw_code_response, worker_provider, _ = _call_pm_llm(messages, return_metadata=True)
            files_to_write = extract_code_blocks(raw_code_response, default_filename=default_name)
            
            if not files_to_write:
                raise ValueError("LLM returned no code blocks.")
                
            print(f"Swarm: Worker Agent generated {len(files_to_write)} files (Provider: {worker_provider}).")
            
            # Record provider and retry_count in DB
            await update_task_status(task_id, TaskStatus.IN_PROGRESS, retry_count=attempt-1, worker_provider=worker_provider)

            # --- 2. Sentinel Review ---
            approved, review_feedback, reviewer_provider = await review_task_code(task_id, files_to_write, worker_provider)
            if not approved:
                if attempt >= max_attempts:
                    print(f"Swarm: Sentinel rejected, max attempts reached. Halting.")
                    summary = f"TEST-GATED MERGE BLOCKED (Sentinel Rejected code after max retries).\n\nReview Feedback:\n{review_feedback}"
                    await update_task_status(task_id, TaskStatus.TESTS_FAILED, assigned_agent="QA Agent (Test-Gated)", result_summary=summary)
                    await send_sentinel_alert("critical", f"Task #{task_id} Rejected by Sentinel", f"Max retries reached.\n\nFeedback:\n{review_feedback}")
                    return
                    
                print(f"Swarm: Sentinel rejected code. Retrying (Attempt {attempt + 1})...")
                messages.append({"role": "assistant", "content": raw_code_response})
                messages.append({"role": "user", "content": f"Sentinel Review Failed:\n{review_feedback}\n\nPlease fix the issues and provide the complete corrected code."})
                continue
            
            # --- 3. QA Testing & Deployment ---
            # DevOps Agent Branching
            branch_name = f"feature/task-{task_id}-{title.lower().replace(' ', '-')}"
            devops.create_branch(branch_name, "main")
            
            # Write files
            for filepath, code in files_to_write.items():
                full_path = os.path.join(workspace_dir, filepath)
                os.makedirs(os.path.dirname(full_path), exist_ok=True)
                with open(full_path, "w", encoding="utf-8") as f:
                    f.write(code)
                    
            # Commit and Push
            commit_msg = f"Task #{task_id}: {title}\n\n{brief}"
            devops.commit_changes(commit_msg)
            devops.push_branch(branch_name)
            push_successful = True
            
            # Open PR
            pr_url = await devops.create_pull_request(
                branch_name=branch_name,
                title=f"Feature: {title} (Task #{task_id})",
                body=f"This PR was automatically generated by the Autonomous Swarm.\n\n**Brief:**\n{brief}\n\n**Acceptance Criteria:**\n{ac}"
            )
            print(f"Swarm: PR Created! {pr_url}")
            
            # QA Agent - Automated Test-Gated Merging
            print(f"Swarm: QA Agent running automated test-gated verification on branch {branch_name}...")
            tests_passed, test_output = await verify_and_run_task_tests(workspace_dir, files_to_write)
            
            pr_number = int(pr_url.split('/')[-1])
            
            if tests_passed:
                print(f"Swarm: QA Agent Verified! All tests passed with ZERO failures. Auto-merging PR #{pr_number}...")
                await devops.auto_merge_pr(pr_number, commit_msg)
                print(f"Swarm: PR #{pr_number} successfully merged!")
                
                summary = f"TEST-GATED MERGE PASSED (Zero failures across all test suites).\nPR #{pr_number} merged successfully.\n\n--- Test Execution Log ---\n{test_output}"
                await update_task_status(
                    task_id, 
                    TaskStatus.DONE, 
                    assigned_agent="QA Agent (Test-Gated)",
                    result_summary=summary,
                    pr_url=pr_url
                )
                break  # Success! Exit retry loop.
            else:
                if attempt >= max_attempts:
                    print(f"Swarm: QA Agent Blocked Merge! Tests failed and max attempts reached.")
                    summary = f"TEST-GATED MERGE BLOCKED (Tests failed or trivially fake).\nPR #{pr_number} left OPEN.\n\n--- Test Execution Log ---\n{test_output}"
                    await update_task_status(
                        task_id, 
                        TaskStatus.TESTS_FAILED, 
                        assigned_agent="QA Agent (Test-Gated)",
                        result_summary=summary,
                        pr_url=pr_url
                    )
                    await send_sentinel_alert("critical", f"Task #{task_id} Failed Tests", f"Max retries reached.\n\nTest Output:\n{test_output}")
                    return
                    
                print(f"Swarm: QA tests failed. Retrying (Attempt {attempt + 1})...")
                messages.append({"role": "assistant", "content": raw_code_response})
                messages.append({"role": "user", "content": f"Automated Tests Failed:\n{test_output}\n\nPlease fix the code so it passes the tests."})
                continue

            
    except Exception as e:
        print(f"Swarm Error on Task #{task_id}: {e}")
        await update_task_status(task_id, TaskStatus.FAILED, result_summary=f"Swarm Error: {str(e)}")
    finally:
        if push_successful and os.path.exists(workspace_dir):
            try:
                def _on_rm_error(func, p, exc_info):
                    try:
                        os.chmod(p, stat.S_IWRITE)
                        func(p)
                    except Exception:
                        pass
                shutil.rmtree(workspace_dir, onerror=_on_rm_error)
                print(f"Swarm: Cleaned up workspace directory {workspace_dir} after successful push.")
            except Exception as cleanup_err:
                print(f"Swarm: Warning: Could not remove workspace directory {workspace_dir}: {cleanup_err}")
        elif not push_successful:
            print(f"Swarm: Preserving workspace directory {workspace_dir} for debugging (git push was not successful).")
