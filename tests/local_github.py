"""A repository on disk that plays GitHub. Git itself is real, only the pull request API is replaced."""
import os
import subprocess
from pathlib import Path

from core.git_agent import GitAgent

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

    async def _token(self):
        return "very-secret"

    async def create_pull_request(self, branch_name, title, body):
        number = len(self.pulls) + 1
        self.pulls[number] = {"merged": False, "state": "open", "sha": await self._git("rev-parse", "HEAD"), "title": title, "body": body}
        return number, f"{URL}/pull/{number}"

    async def get_pr(self, pr_number):
        return self.pulls[pr_number]

    async def merge_pr(self, pr_number, title, tested_sha):
        # Like GitHub: refuse when the branch moved on after the test. A plain push refuses when main did.
        if self.pulls[pr_number]["sha"] != tested_sha:
            raise RuntimeError("Head branch was modified.")
        await self._git("push", "origin", f"{tested_sha}:{self.base_branch}")
        self.pulls[pr_number] |= {"merged": True, "state": "closed"}
