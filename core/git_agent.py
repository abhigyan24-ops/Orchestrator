import asyncio
import base64
import json
import os
import re
import subprocess
from dataclasses import dataclass, field
from typing import Any, Optional

import aiohttp

from core.isolation import GIT_ENV, visible_env

DEFAULT_USER_ID = "owner"
GITHUB_REPO = re.compile(r"^https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?$")
# Trouble on the way to GitHub that usually passes. A task has hours of quota in it by then, so it is worth another try.
NETWORK = re.compile(r"could not resolve|couldn't connect|failed to connect|connection (?:was )?(?:reset|refused|closed|timed out|timeout)|timed out|"
                     r"early eof|unexpected (?:eof|disconnect)|rpc failed|hung up|gnutls|ssl_(?:error|connect|read|write)|schannel: failed|"
                     r"returned error: (?:429|5\d\d)|internal server error", re.I)
PAUSES = (3, 12)                 # seconds before the second and the third try
MERGE_PAUSE = 2                  # seconds that GitHub gets to work out whether a new pull request can be merged
MERGE_METHODS = ("squash", "merge", "rebase")      # a repository can switch each of them off


class NothingChanged(RuntimeError):
    pass


class Conflict(RuntimeError):
    """Both sides changed the same lines."""


class Moved(RuntimeError):
    """The default branch got a new commit in the moment of the merge."""


class PushedMeanwhile(RuntimeError):
    """Somebody else pushed to the branch of a pull request."""


class Unreachable(RuntimeError):
    """GitHub does not answer, or has trouble of its own. The same thing can work later."""


class MergeRefused(RuntimeError):
    """GitHub does not allow the merge, for example because the branch is protected. Only a person can do something about it."""


def _said(answer: str) -> str:
    """GitHub's own words, from the JSON of an error."""
    try:
        return str(json.loads(answer)["message"])
    except (ValueError, KeyError, TypeError):
        return answer[:300]


class GitHubError(RuntimeError):
    def __init__(self, status: int, answer: str):
        super().__init__(f"GitHub answered with {status}: {_said(answer)}")
        self.status = status


@dataclass
class Checks:
    """What GitHub's own checks say about a commit: Actions, and every other service that reports there."""
    state: str = "none"                                  # none, running, passed, failed, or hidden when the token may not see them
    failed: list[dict] = field(default_factory=list)     # name, id of the job, address, conclusion
    count: int = 0

    @property
    def names(self) -> str:
        return ", ".join(dict.fromkeys(f["name"] for f in self.failed))


# Only their wishes count. In a public repository anybody can comment, and could give orders to the team otherwise.
TRUSTED = {"OWNER", "MEMBER", "COLLABORATOR"}
FINE = {"success", "neutral", "skipped"}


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

    The token is passed to git through environment variables, and only to the commands that talk to GitHub. It is never part of the
    remote URL, so it does not end up in .git/config, in error messages or in the database. The other keys of the server stay away
    from git, because settings of a repository can make git start other programs.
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

    async def _git(self, *args: str, cwd: Optional[str] = None, exact: bool = False) -> str:
        """Run git without blocking the server. Raises RuntimeError with git's own message.
        `exact` keeps the empty lines around the output, for the content of files."""
        online = args[0] in ("clone", "fetch", "push", "ls-remote")
        # Hooks from a cloned repository or from generated code must not run here.
        given = {"core.hooksPath": os.devnull, "core.fsmonitor": "false"}
        if online:
            login = base64.b64encode(f"x-access-token:{await self._token()}".encode()).decode()
            given["http.https://github.com/.extraheader"] = f"AUTHORIZATION: basic {login}"
        env = visible_env(GIT_ENV) | {"GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_COUNT": str(len(given))}
        for i, (key, value) in enumerate(given.items()):
            env |= {f"GIT_CONFIG_KEY_{i}": key, f"GIT_CONFIG_VALUE_{i}": value}
        for pause in (*PAUSES, None):
            try:
                result = await asyncio.to_thread(
                    subprocess.run, ["git", *args], cwd=cwd or self.working_dir, env=env,
                    capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300,
                )
            except subprocess.TimeoutExpired:
                raise (Unreachable if online else RuntimeError)(f"git {args[0]} was stopped after 5 minutes.") from None
            if result.returncode == 0:
                return result.stdout if exact else result.stdout.strip()
            message = f"git {args[0]} failed: {(result.stderr or result.stdout).strip()}"
            if not online or not NETWORK.search(message):
                raise RuntimeError(message)
            if pause is None:
                raise Unreachable(message)
            await asyncio.sleep(pause)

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
                "and set Contents and Pull requests to 'Read and write', Actions and Issues to 'Read-only'. Then let the team try again.") from None

    async def _fetch(self, branch_name: str) -> None:
        """Get the newest state of a branch. When that fails, it says nothing about the work in the folder, so it is always Unreachable."""
        try:
            await self._git("fetch", "origin", branch_name)
        except RuntimeError as e:
            raise e if isinstance(e, Unreachable) else Unreachable(str(e)) from e

    async def create_branch(self, branch_name: str):
        """Create a branch from the latest default branch, dropping anything left in the working copy."""
        await self._fetch(self.base_branch)
        await self._git("checkout", "-f", "-B", branch_name, f"origin/{self.base_branch}")
        await self._git("clean", "-fdx")

    async def head(self) -> str:
        return await self._git("rev-parse", "HEAD")

    async def fetch_branch(self, branch_name: str) -> Optional[str]:
        """The newest commit of a branch on GitHub, or None when the branch is gone."""
        try:
            await self._fetch(branch_name)
        except Unreachable as e:
            if "couldn't find remote ref" in str(e):
                return None
            raise
        return await self._git("rev-parse", "FETCH_HEAD")

    async def start_branch(self, branch_name: str, commit: str) -> None:
        """Start the branch at any commit, to go on with earlier work."""
        await self._git("checkout", "-f", "-B", branch_name, commit)
        await self._git("clean", "-fdx")

    async def changed_files(self) -> tuple[str, list[str]]:
        """The commit this branch started from, and the files that differ from it."""
        base = await self._git("merge-base", "HEAD", f"origin/{self.base_branch}")
        names = await self._git("diff", "--name-only", "--no-renames", "-z", base, "HEAD")
        return base, [n for n in names.split("\0") if n]

    async def text_at(self, commit: str, path: str) -> Optional[str]:
        """A file as it was in a commit. None when it was not there, or is not text."""
        try:
            text = await self._git("show", f"{commit}:{path}", exact=True)
        except RuntimeError:
            return None
        return None if "\0" in text[:8000] else text

    async def is_behind(self) -> bool:
        """Has the default branch got commits that this branch does not contain?"""
        await self._fetch(self.base_branch)
        return await self._git("rev-list", "--count", f"HEAD..origin/{self.base_branch}") != "0"

    async def rebase_on_base(self) -> Optional[str]:
        """Move the branch onto the newest default branch. Returns the new commit id, or None when it was up to date.

        Raises Conflict when both sides changed the same lines.
        """
        if not await self.is_behind():
            return None
        try:
            await self._git("rebase", f"origin/{self.base_branch}")
        except RuntimeError as e:
            await self._git("rebase", "--abort")
            raise Conflict(f"The change conflicts with newer work on {self.base_branch}.") from e
        return await self.head()

    async def commit_changes(self, message: str) -> str:
        """Commit everything and return the commit id."""
        await self._git("add", "-A")
        if not await self._git("status", "--porcelain"):
            raise NothingChanged("The generated files are identical to what is already in the repository.")
        await self._git("commit", "-m", message)
        return await self.head()

    async def push_branch(self, branch_name: str, known: str = ""):
        """Push the task's own branch. A new version replaces the earlier one.

        `known` is the commit that this run has seen there. When somebody pushed another one since then, it is not overwritten,
        and PushedMeanwhile is raised."""
        try:
            await self._git("push", "-u", "origin", branch_name, f"--force-with-lease={branch_name}:{known}" if known else "--force")
        except RuntimeError as e:
            if known and "stale info" in str(e):
                raise PushedMeanwhile("Somebody pushed to the pull request while the team was working on it.") from e
            if "workflow" in str(e) and "scope" in str(e):
                raise RuntimeError(
                    "GitHub refused the push: the task changes .github/workflows, and the GitHub PAT "
                    "does not have the 'workflow' scope."
                ) from e
            raise

    async def _headers(self) -> dict:
        return {"Authorization": f"token {await self._token()}", "Accept": "application/vnd.github+json"}

    async def _call(self, method: str, path: str, **options) -> tuple[int, str]:
        """One request to GitHub: the status and the text of the answer. Trouble that usually passes is tried again."""
        for pause in (*PAUSES, None):
            try:
                async with aiohttp.ClientSession(headers=await self._headers(), timeout=aiohttp.ClientTimeout(total=30)) as session:
                    async with session.request(method, f"{self.api_url}{path}", **options) as resp:
                        if resp.status < 500:
                            answer = await resp.text()
                            if resp.status == 429 or (resp.status == 403 and "rate limit" in answer.lower()):
                                raise Unreachable(f"GitHub takes no more requests at the moment: {_said(answer)}")
                            return resp.status, answer
                        trouble = f"error {resp.status}"
            except (aiohttp.ClientError, TimeoutError) as e:
                trouble = str(e) or "no answer in time"
            if pause is None:
                raise Unreachable(f"GitHub cannot be reached at the moment: {trouble}")
            await asyncio.sleep(pause)

    async def _get(self, path: str, form: str = "", **params) -> Any:
        status, answer = await self._call("GET", path, params=params, headers={"Accept": f"application/vnd.github.{form}+json"} if form else None)
        if status != 200:
            raise GitHubError(status, answer)
        return json.loads(answer)

    async def _all(self, path: str, key: str = "", **params) -> list[dict]:
        """A list that GitHub gives out in pages of 100. Nobody needs more than five of them."""
        found: list[dict] = []
        for page in range(1, 6):
            answer = await self._get(path, per_page=100, page=page, **params)
            part = answer[key] if key else answer
            found += part
            if len(part) < 100:
                break
        return found

    # ---- Pull requests ----

    async def create_pull_request(self, branch_name: str, title: str, body: str) -> tuple[int, str]:
        """Open a pull request, or update the open one for this branch. Returns its number and URL."""
        status, answer = await self._call("POST", "/pulls", json={"title": title, "body": body, "head": branch_name, "base": self.base_branch})
        if status == 201:
            data = json.loads(answer)
            return data["number"], data["html_url"]
        if status == 422 and "already exists" in answer:
            if there := await self._get("/pulls", head=f"{self.owner}:{branch_name}", state="open"):
                await self._call("PATCH", f"/pulls/{there[0]['number']}", json={"title": title, "body": body})
                return there[0]["number"], there[0]["html_url"]
        raise GitHubError(status, answer)

    async def get_pr(self, pr_number: int) -> dict:
        data = await self._get(f"/pulls/{pr_number}")
        return {"merged": bool(data.get("merged")), "state": data["state"], "sha": data["head"]["sha"], "title": data["title"]}

    async def merge_pr(self, pr_number: int, title: str, tested_sha: str, message: str = ""):
        """Merge, but only if the pull request still points at the commit that was tested.

        Raises Conflict when it does not fit any more, and MergeRefused with GitHub's reason when only a person can go on."""
        payload = {"commit_title": title, "merge_method": MERGE_METHODS[0], "sha": tested_sha} | ({"commit_message": message} if message else {})
        others, tries = list(MERGE_METHODS[1:]), 2
        while True:
            status, answer = await self._call("PUT", f"/pulls/{pr_number}/merge", json=payload)
            if status == 200:
                return
            if status == 405 and others and re.search(r"(merges|commits) are not allowed", answer):
                payload["merge_method"] = others.pop(0)
                continue
            now = await self._get(f"/pulls/{pr_number}")
            if now.get("merged"):
                return              # a person was faster, or the first answer got lost on the way
            if now.get("mergeable_state") == "dirty":
                raise Conflict(f"Pull request #{pr_number} conflicts with newer work on the default branch.")
            if "base branch was modified" in answer.lower():
                raise Moved("The default branch got a new commit in the moment of the merge. Please try it again.")
            if status != 405 or not tries:
                raise MergeRefused(f"GitHub does not allow the merge: {_said(answer)}")
            tries -= 1
            await asyncio.sleep(MERGE_PAUSE)

    # ---- What GitHub knows about a pull request ----

    async def get_checks(self, sha: str) -> Checks:
        """The checks of a commit. A token without the right to read them may still see the runs of GitHub Actions."""
        runs, hidden = [], False
        try:
            for r in await self._all(f"/commits/{sha}/check-runs", "check_runs"):
                runs.append({"name": r["name"], "done": r["status"] == "completed", "conclusion": r["conclusion"], "id": r["id"], "url": r["html_url"]})
        except GitHubError as e:
            if e.status not in (403, 404):
                raise
            try:
                for r in await self._all("/actions/runs", "workflow_runs", head_sha=sha):
                    runs.append({"name": r["name"], "done": r["status"] == "completed", "conclusion": r["conclusion"], "id": None, "url": r["html_url"]})
            except GitHubError as e:
                if e.status not in (403, 404):
                    raise
                hidden = True
        try:
            for s in (await self._get(f"/commits/{sha}/status", per_page=100))["statuses"]:      # the older way, which some services still use
                runs.append({"name": s["context"], "done": s["state"] != "pending", "conclusion": "success" if s["state"] == "success" else "failure",
                             "id": None, "url": s["target_url"], "text": s["description"] or ""})
        except GitHubError as e:
            if e.status not in (403, 404):
                raise
        failed = [r for r in runs if r["done"] and r["conclusion"] not in FINE]
        state = "failed" if failed else "running" if not all(r["done"] for r in runs) else "passed" if runs else "hidden" if hidden else "none"
        return Checks(state, failed, len(runs))

    async def explain_checks(self, checks: Checks, limit: int = 6000) -> str:
        """Why checks failed: what they wrote next to the code, and the end of the log if the token may read it."""
        parts = []
        for check in checks.failed[:3]:
            text = check.get("text", "")
            if check["id"]:
                try:
                    notes = await self._get(f"/check-runs/{check['id']}/annotations", per_page=20)
                    text = "\n".join(f"{n['path']}:{n['start_line']}: {n['message']}" for n in notes)
                except (GitHubError, Unreachable):
                    pass
                text = shorten_log(await self._log_of(check["id"]), limit // min(3, len(checks.failed))) or text
            parts.append(f"GitHub's check \"{check['name']}\" ended with {check['conclusion']}.\n{text}".strip())
        return "\n\n".join(parts)

    async def _log_of(self, job: int, keep: int = 1_000_000) -> str:
        """The end of a job's log. Empty when the token may not read it."""
        end = b""
        try:
            async with aiohttp.ClientSession(headers=await self._headers(), timeout=aiohttp.ClientTimeout(total=60)) as session:
                async with session.get(f"{self.api_url}/actions/jobs/{job}/logs") as resp:
                    if resp.status == 200:
                        async for part in resp.content.iter_chunked(65_536):
                            end = (end + part)[-keep:]
        except (aiohttp.ClientError, TimeoutError):
            pass
        return end.decode("utf-8", "replace")

    async def get_issue(self, number: int) -> tuple[dict, list[dict]]:
        """An issue and its comments. `body_text` in them is what a person sees on the page. The source can hide things from people."""
        issue = await self._get(f"/issues/{number}", form="full")
        return issue, await self._all(f"/issues/{number}/comments", form="full") if issue["comments"] else []

    async def get_open_issues(self) -> list[dict]:
        """The open issues with the newest activity. GitHub counts pull requests as issues too."""
        return await self._get("/issues", state="open", sort="updated", per_page=100)

    async def get_feedback(self, pr_number: int) -> list[tuple[str, str]]:
        """What people with write access want to be different: notes on lines of the code, reviews that request changes, and whatever
        begins with /team. A friendly word is not a wish. Returns (where it was written, text)."""
        order = re.compile(r"\s*/team\b[:,]?\s*(.+)", re.S)
        trusted = lambda x: x["author_association"] in TRUSTED and (x["user"] or {}).get("type") != "Bot"
        reviews = [r for r in await self._all(f"/pulls/{pr_number}/reviews") if trusted(r) and r["state"] in ("CHANGES_REQUESTED", "COMMENTED")]
        notes = await self._all(f"/pulls/{pr_number}/comments") if reviews else []
        found = []
        for r in reviews:
            body, lines = (r["body"] or "").strip(), []
            for n in notes:
                if n["pull_request_review_id"] == r["id"]:
                    code = (n.get("diff_hunk") or "").splitlines()[-1:]
                    lines.append(f"{n['path']}, line {n.get('line') or n.get('original_line') or '?'}" + (f" ({code[0].strip()[:120]})" if code else "") + f": {n['body']}")
            if asked := order.match(body):
                body = asked.group(1).strip()
            if lines or asked or (body and r["state"] == "CHANGES_REQUESTED"):
                found.append((f"review {r['id']}", "\n".join(x for x in (body, *lines) if x)))
        try:
            talk = await self._all(f"/issues/{pr_number}/comments")
        except GitHubError:
            talk = []      # the token may read pull requests, but not issues
        for t in talk:
            if trusted(t) and (asked := order.match(t["body"] or "")):
                found.append((f"comment {t['id']}", asked.group(1).strip()))
        return found


def shorten_log(text: str, limit: int) -> str:
    """The part of a long log before its last error, without colours and times."""
    lines = [re.sub(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z ?", "", re.sub(r"\x1b\[[\d;]*[A-Za-z]", "", line)) for line in text.splitlines()]
    errors = [i for i, line in enumerate(lines) if line.startswith("##[error]")]
    end = errors[-1] + 1 if errors else len(lines)
    return "\n".join(line for line in lines[:end] if not line.startswith(("##[group]", "##[endgroup]", "##[debug]")))[-limit:]
