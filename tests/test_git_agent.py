import os
import subprocess

import pytest

from core import git_agent
from core.git_agent import GitAgent


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def remote(tmp_path, monkeypatch):
    """A bare repository on disk that git uses in place of https://github.com/someone/demo.git."""
    bare = tmp_path / "remote.git"
    git("init", "--bare", "-b", "trunk", str(bare), cwd=tmp_path)
    config = tmp_path / "gitconfig"
    config.write_text(f'[url "{bare.as_posix()}"]\n\tinsteadOf = https://github.com/someone/demo.git\n[user]\n\tname = t\n\temail = t@example.com\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))

    async def pat(*args):
        return "very-secret"

    monkeypatch.setattr(git_agent, "_get_github_pat", pat)
    return bare


def make_agent(tmp_path, name):
    (tmp_path / name).mkdir()
    return GitAgent("https://github.com/someone/demo", str(tmp_path / name))


@pytest.mark.asyncio
async def test_branch_commit_and_push(tmp_path, remote):
    seed = tmp_path / "seed"
    git("clone", str(remote), str(seed), cwd=tmp_path)
    (seed / "a.txt").write_text("a")
    git("add", "-A", cwd=seed)
    git("commit", "-m", "first", cwd=seed)
    git("push", "origin", "HEAD:trunk", cwd=seed)

    agent = make_agent(tmp_path, "work")
    await agent.clone_repo()
    assert agent.base_branch == "trunk"
    for text in ("one", "two"):  # the second round is a retry
        await agent.create_branch("feature/x")
        with open(os.path.join(agent.working_dir, "b.txt"), "w") as f:
            f.write(text)
        sha = await agent.commit_changes("add b")
        await agent.push_branch("feature/x")
        assert git("rev-parse", "feature/x", cwd=remote) == sha
    assert git("show", "feature/x:b.txt", cwd=remote) == "two"
    assert git("rev-list", "--count", "feature/x", cwd=remote) == "2"
    assert "very-secret" not in open(os.path.join(agent.working_dir, ".git", "config")).read()

    await agent.create_branch("feature/y")
    with pytest.raises(RuntimeError, match="identical"):
        await agent.commit_changes("nothing")


@pytest.mark.asyncio
async def test_empty_repository_gets_a_first_commit(tmp_path, remote):
    agent = make_agent(tmp_path, "work")
    await agent.clone_repo()
    assert agent.base_branch == "main"
    assert git("rev-list", "--count", "main", cwd=remote) == "1"
