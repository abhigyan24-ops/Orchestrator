import asyncio
import base64
import os
import re
import subprocess
from typing import Optional

import aiohttp

DEFAULT_USER_ID = "owner"
GITHUB_REPO = re.compile(r"^https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?$")


class NothingChanged(RuntimeError):
    pass


async def _get_github_pat(user_id: str = DEFAULT_USER_ID) -> str:
    from db.connection import get_connection
    from core.encryption import decrypt_key
    async with get_connection() as conn:
        row = await conn.fetchrow(
            "SELECT api_key FROM api_credentials WHERE tool_name = 'GitHub PAT' AND user_id = $1 LIMIT 1",
            user_id
        )
        if not row:
            raise RuntimeError(f"GitHub PAT not found in API Credentials for user '{user_id}'. Cannot push code.")
        return decrypt_key(row['api_key'])


def extract_owner_repo(repo_url: str) -> tuple[str, str]:
    """Owner and name of a GitHub repository. Other hosts are refused, because the token is sent to this URL."""
    match = GITHUB_REPO.match(repo_url.strip())
    if not match or match.group(2) in (".", ".."):
        raise ValueError("repo_url must look like https://github.com/owner/repo")
    return match.group(1), match.group(2)


def normalize_repo_url(repo_url: str) -> str:
    """One spelling per repository, so that two tasks for the same one are recognised."""
    owner, repo = extract_owner_repo(repo_url)
    return f"https://github.com/{owner}/{repo}"


def slugify(text: str, limit: int = 50) -> str:
    """Only characters that are safe in a branch name and a folder name."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:limit].strip("-") or "task"


class GitAgent:
    """Clones, branches, commits, pushes and opens pull requests.

    The token is passed to git through environment variables for each command. It is never part of the
    remote URL, so it does not end up in .git/config, in error messages or in the database.
    """

    def __init__(self, repo_url: str, working_dir: str):
        self.owner, self.repo = extract_owner_repo(repo_url)
        self.repo_url = f"https://github.com/{self.owner}/{self.repo}.git"
        self.api_url = f"https://api.github.com/repos/{self.owner}/{self.repo}"
        self.working_dir = working_dir
        self.base_branch = "main"
        self._pat: Optional[str] = None

    async def _token(self) -> str:
        if self._pat is None:
            self._pat = await _get_github_pat()
        return self._pat

    async def _git(self, *args: str, cwd: Optional[str] = None) -> str:
        """Run git without blocking the server. Raises RuntimeError with git's own message."""
        login = base64.b64encode(f"x-access-token:{await self._token()}".encode()).decode()
        env = {
            **os.environ,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_CONFIG_COUNT": "2",
            "GIT_CONFIG_KEY_0": "http.https://github.com/.extraheader",
            "GIT_CONFIG_VALUE_0": f"AUTHORIZATION: basic {login}",
            # Hooks from a cloned repository or from generated code must not run here.
            "GIT_CONFIG_KEY_1": "core.hooksPath",
            "GIT_CONFIG_VALUE_1": os.devnull,
        }
        result = await asyncio.to_thread(
            subprocess.run, ["git", *args], cwd=cwd or self.working_dir, env=env,
            capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
        )
        if result.returncode != 0:
            raise RuntimeError(f"git {args[0]} failed: {(result.stderr or result.stdout).strip()}")
        return result.stdout.strip()

    async def clone_repo(self):
        """Clone into an empty working directory and find the repository's default branch."""
        print(f"GitAgent: Cloning {self.owner}/{self.repo}...")
        await self._git("clone", self.repo_url, self.working_dir, cwd=os.path.dirname(self.working_dir))
        await self._git("config", "user.name", "AI DevOps Agent")
        await self._git("config", "user.email", "bot@orchestrator.ai")

        if not await self._git("branch", "-r"):
            print("GitAgent: The repository is empty. Creating 'main'...")
            await self._git("checkout", "-B", "main")
            with open(os.path.join(self.working_dir, "README.md"), "w", encoding="utf-8") as f:
                f.write(f"# {self.repo}\n")
            await self._git("add", "README.md")
            await self._git("commit", "-m", "Initial commit")
            await self._git("push", "-u", "origin", "main")
            return
        self.base_branch = await self._git("rev-parse", "--abbrev-ref", "HEAD")

    async def check_write_access(self):
        """Ask GitHub whether the token may push, before any model quota is spent. Nothing is uploaded."""
        try:
            await self._git("push", "--dry-run", "origin", "HEAD:refs/heads/swarm/access-check")
        except RuntimeError as e:
            if "403" not in str(e) and "denied" not in str(e).lower():
                raise
            raise RuntimeError(
                f"The GitHub token may not write to {self.owner}/{self.repo}. Edit the token on GitHub: select this repository, "
                "and set Contents and Pull requests to 'Read and write'. Then let the team try again.") from None

    async def create_branch(self, branch_name: str):
        """Create a branch from the latest default branch, dropping anything left in the working copy."""
        await self._git("fetch", "origin", self.base_branch)
        await self._git("checkout", "-f", "-B", branch_name, f"origin/{self.base_branch}")
        await self._git("clean", "-fdx")

    async def rebase_on_base(self) -> Optional[str]:
        """Move the branch onto the newest default branch. Returns the new commit id, or None when it was up to date.

        Raises RuntimeError when both sides changed the same lines.
        """
        await self._git("fetch", "origin", self.base_branch)
        behind = await self._git("rev-list", "--count", f"HEAD..origin/{self.base_branch}")
        if behind == "0":
            return None
        try:
            await self._git("rebase", f"origin/{self.base_branch}")
        except RuntimeError as e:
            await self._git("rebase", "--abort")
            raise RuntimeError(f"The change conflicts with newer work on {self.base_branch}.") from e
        return await self._git("rev-parse", "HEAD")

    async def commit_changes(self, message: str) -> str:
        """Commit everything and return the commit id."""
        await self._git("add", "-A")
        if not await self._git("status", "--porcelain"):
            raise NothingChanged("The generated files are identical to what is already in the repository.")
        await self._git("commit", "-m", message)
        return await self._git("rev-parse", "HEAD")

    async def push_branch(self, branch_name: str):
        """Push the task's own branch. A retry replaces the earlier attempt."""
        try:
            await self._git("push", "-u", "origin", branch_name, "--force")
        except RuntimeError as e:
            if "workflow" in str(e) and "scope" in str(e):
                raise RuntimeError(
                    "GitHub refused the push: the task changes .github/workflows, and the GitHub PAT "
                    "does not have the 'workflow' scope."
                ) from e
            raise

    async def _headers(self) -> dict:
        return {"Authorization": f"token {await self._token()}", "Accept": "application/vnd.github+json"}

    async def create_pull_request(self, branch_name: str, title: str, body: str) -> tuple[int, str]:
        """Open a pull request, or update the open one for this branch. Returns its number and URL."""
        headers = await self._headers()
        payload = {"title": title, "body": body, "head": branch_name, "base": self.base_branch}
        async with aiohttp.ClientSession(headers=headers) as session:
            async with session.post(f"{self.api_url}/pulls", json=payload) as resp:
                if resp.status == 201:
                    data = await resp.json()
                    return data["number"], data["html_url"]
                error_text = await resp.text()

            if resp.status == 422 and "already exists" in error_text:
                params = {"head": f"{self.owner}:{branch_name}", "state": "open"}
                async with session.get(f"{self.api_url}/pulls", params=params) as found:
                    open_prs = await found.json() if found.status == 200 else []
                if open_prs:
                    number = open_prs[0]["number"]
                    async with session.patch(f"{self.api_url}/pulls/{number}", json={"title": title, "body": body}):
                        pass
                    return number, open_prs[0]["html_url"]
            raise RuntimeError(f"Failed to create PR: {resp.status} - {error_text}")

    async def get_pr(self, pr_number: int) -> dict:
        async with aiohttp.ClientSession(headers=await self._headers()) as session:
            async with session.get(f"{self.api_url}/pulls/{pr_number}") as resp:
                if resp.status != 200:
                    raise RuntimeError(f"GitHub could not show PR #{pr_number}: error {resp.status}")
                data = await resp.json()
        return {"merged": bool(data.get("merged")), "state": data["state"], "sha": data["head"]["sha"], "title": data["title"]}

    async def merge_pr(self, pr_number: int, title: str, tested_sha: str):
        """Merge, but only if the pull request still points at the commit that was tested."""
        payload = {"commit_title": title, "merge_method": "squash", "sha": tested_sha}
        async with aiohttp.ClientSession(headers=await self._headers()) as session:
            for attempt in range(3):
                async with session.put(f"{self.api_url}/pulls/{pr_number}/merge", json=payload) as resp:
                    if resp.status == 200:
                        return
                    error_text = await resp.text()
                if resp.status == 405 and attempt < 2:
                    # GitHub needs a moment to work out whether a new pull request can be merged.
                    await asyncio.sleep(2)
                    continue
                raise RuntimeError(f"Failed to merge PR: {resp.status} - {error_text}")
