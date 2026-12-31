"""A repository on disk that plays GitHub. Git itself is real, only the pull request API is replaced."""
import os
import subprocess
from pathlib import Path

from core.git_agent import Checks, GitAgent, GitHubError, MergeRefused

URL = "https://github.com/someone/demo"


def git(*args, cwd) -> str:
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


def make_remote(folder: Path, files: dict[str, str], branch: str = "main") -> Path:
    """A bare repository that git uses in place of URL, through the config file `gitconfig` next to it."""
    bare = folder / "remote.git"
    git("init", "--bare", "-b", branch, str(bare), cwd=folder)
    (folder / "gitconfig").write_text(
        f'[url "{bare.as_posix()}"]\n\tinsteadOf = {URL}.git\n[user]\n\tname = t\n\temail = t@example.com\n[core]\n\tautocrlf = false\n')
    if files:
        push_files(folder, bare, files, "first", branch)
    return bare


def push_files(folder: Path, bare: Path, files: dict[str, str], message: str, branch: str = "main") -> None:
    """What a colleague would do: clone, change files, push."""
    env = os.environ.get("GIT_CONFIG_GLOBAL")
    os.environ["GIT_CONFIG_GLOBAL"] = str(folder / "gitconfig")
    try:
        work = folder / f"seed{len(list(folder.glob('seed*')))}"
        git("clone", str(bare), str(work), cwd=folder)
        for path, text in files.items():
            (work / path).parent.mkdir(parents=True, exist_ok=True)
            (work / path).write_text(text, encoding="utf-8", newline="\n")
        git("add", "-A", cwd=work)
        git("commit", "-m", message, cwd=work)
        git("push", "origin", f"HEAD:{branch}", cwd=work)
    finally:
        if env is None:
            os.environ.pop("GIT_CONFIG_GLOBAL")
        else:
            os.environ["GIT_CONFIG_GLOBAL"] = env


class LocalGitHub(GitAgent):
    pulls: dict[int, dict] = {}
    bare: Path | None = None             # with it, a pull request follows its branch, whoever pushes there

    async def _token(self):
        return "very-secret"

    async def create_pull_request(self, branch_name, title, body):
        sha = await self._git("rev-parse", "HEAD")        # before the number is chosen: two tasks can open one at the same time
        number = next((n for n, p in self.pulls.items() if p.get("branch") == branch_name and p["state"] == "open"), len(self.pulls) + 1)
        self.pulls[number] = {"merged": False, "state": "open", "sha": sha, "title": title, "body": body, "branch": branch_name}
        return number, f"{URL}/pull/{number}"

    checks: list[Checks] = []            # what GitHub's checks say, one after the other. The last one stays
    feedback: list[tuple[str, str]] = []

    async def get_checks(self, sha):
        if sha != self.pulls[len(self.pulls)]["sha"]:
            return Checks()              # the default branch
        return self.checks.pop(0) if len(self.checks) > 1 else self.checks[0] if self.checks else Checks()

    async def explain_checks(self, checks, limit=6000):
        return "\n".join(f"{f['name']}: {f['text']}" for f in checks.failed)

    async def get_feedback(self, pr_number):
        return self.feedback

    async def get_pr(self, pr_number):
        pull = self.pulls[pr_number]
        if self.bare and pull["state"] == "open" and "branch" in pull:
            if git("branch", "--list", pull["branch"], cwd=self.bare):
                pull["sha"] = git("rev-parse", pull["branch"], cwd=self.bare)
            else:
                pull["state"] = "closed"             # that is what GitHub does when somebody deletes the branch
        return pull

    async def merge_pr(self, pr_number, title, tested_sha, message=""):
        if self.pulls[pr_number]["sha"] != tested_sha:
            raise MergeRefused("Head branch was modified.")
        try:
            await self._git("push", "origin", f"{tested_sha}:{self.base_branch}")
        except RuntimeError as e:
            raise AssertionError("GitHub would merge this now, together with newer code that it was never tested with.") from e
        self.pulls[pr_number] |= {"merged": True, "state": "closed", "message": message}

    issues: dict[int, tuple[dict, list[dict]]] = {}

    async def get_issue(self, number):
        if number not in self.issues:
            raise GitHubError(404, "Not Found")
        return self.issues[number]

    async def get_open_issues(self):
        return [issue for issue, _ in self.issues.values()]
