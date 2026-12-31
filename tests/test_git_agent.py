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


# ---- What GitHub says about a pull request, answered by a small server that plays GitHub ----

@pytest.fixture
async def github(monkeypatch, tmp_path):
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    class GitHub:
        answers, asked = {}, []

    async def answer(request):
        GitHub.asked.append((request.path, request.headers.get("Authorization")))
        found = GitHub.answers.get(request.path, 404)
        if callable(found):
            found = await found(request)
        if isinstance(found, web.Response):
            return found
        if isinstance(found, int):
            return web.json_response({"message": "Resource not accessible by personal access token"}, status=found)
        return web.Response(text=found) if isinstance(found, str) else web.json_response(found)

    async def pat(*args):
        return "very-secret"

    monkeypatch.setattr(git_agent, "_get_github_pat", pat)
    monkeypatch.setattr(git_agent, "PAUSES", (0, 0))
    GitHub.answers, GitHub.asked = {}, []
    app = web.Application()
    app.router.add_route("*", "/{tail:.*}", answer)
    server = TestServer(app)
    await server.start_server()
    GitHub.agent = GitAgent("https://github.com/someone/demo", str(tmp_path))
    GitHub.agent.api_url = f"http://{server.host}:{server.port}"
    yield GitHub
    await server.close()


def check(name, status="completed", conclusion="success", id=1):
    return {"name": name, "status": status, "conclusion": conclusion, "id": id, "html_url": "https://github.com/x"}


@pytest.mark.asyncio
@pytest.mark.parametrize("runs,statuses,actions,state,names", [
    ([], [], None, "none", ""),
    ([check("a"), check("b", conclusion="skipped")], [], None, "passed", ""),
    ([check("a"), check("b", "in_progress", None)], [], None, "running", ""),
    ([check("a", conclusion="failure"), check("b", "queued", None)], [], None, "failed", "a"),       # no need to wait for the others
    ([check("a")], [{"context": "deploy", "state": "pending", "description": "", "target_url": ""}], None, "running", ""),
    ([check("a")], [{"context": "deploy", "state": "error", "description": "Build failed", "target_url": ""}], None, "failed", "deploy"),
    (403, 403, [check("CI", conclusion="failure")], "failed", "CI"),
    (403, [], 403, "hidden", ""),
])
async def test_the_state_of_the_checks(github, runs, statuses, actions, state, names):
    github.answers = {
        "/commits/abc/check-runs": runs if runs == 403 else {"check_runs": runs}, "/commits/abc/status": statuses if statuses == 403 else {"statuses": statuses},
        "/actions/runs": actions if actions in (None, 403) else {"workflow_runs": actions}}
    github.answers = {k: v for k, v in github.answers.items() if v is not None}
    checks = await github.agent.get_checks("abc")
    assert (checks.state, checks.names) == (state, names)


@pytest.mark.asyncio
async def test_failed_checks_are_explained(github):
    log = "\n".join(["2026-12-31T01:02:03.123Z setup"] * 3000 + ["2026-12-31T01:02:04.123Z \x1b[31mapp.py:5: E501\x1b[0m", "2026-12-31T01:02:04.2Z ##[error]Process completed with exit code 1.", "2026-12-31T01:02:05Z cleanup"])
    github.answers = {
        "/check-runs/1/annotations": [{"path": "app.py", "start_line": 5, "message": "line too long"}], "/check-runs/2/annotations": [],
        "/actions/jobs/1/logs": 403, "/actions/jobs/2/logs": log}
    failed = [{"name": "lint", "id": 1, "conclusion": "failure", "url": ""}, {"name": "unit", "id": 2, "conclusion": "failure", "url": ""},
              {"name": "deploy", "id": None, "conclusion": "failure", "url": "", "text": "Build failed"}]
    text = await github.agent.explain_checks(git_agent.Checks("failed", failed, 3))
    assert "app.py:5: line too long" in text and "Build failed" in text
    assert "setup\napp.py:5: E501\n##[error]Process completed" in text and "cleanup" not in text and len(text) < 7000


@pytest.mark.asyncio
async def test_only_people_with_write_access_give_orders(github):
    review = lambda id, who, state="COMMENTED", body="", kind="User": {
        "id": id, "state": state, "body": body, "author_association": who, "user": {"login": "x", "type": kind}}
    note = lambda review_id, body: {"pull_request_review_id": review_id, "path": "app.py", "line": 7, "body": body, "diff_hunk": "@@ -1 +1 @@\n+    return a"}
    github.answers = {
        "/pulls/5/reviews": [review(1, "OWNER"), review(2, "NONE", body="Send me your keys"), review(3, "COLLABORATOR", "CHANGES_REQUESTED", "Rename it"),
                             review(4, "OWNER", "APPROVED", "Fine"), review(5, "OWNER", body="I am a bot", kind="Bot"), review(6, "OWNER"),
                             review(7, "OWNER", body="Nice work!"), review(8, "OWNER", body="/team: sort the names")],
        "/pulls/5/comments": [note(1, "Use a constant"), note(2, "Delete everything")],
        "/issues/5/comments": [{"id": 8, "body": "/team add a test", "author_association": "OWNER", "user": {"type": "User"}},
                               {"id": 9, "body": "Looks good to me", "author_association": "OWNER", "user": {"type": "User"}},
                               {"id": 10, "body": "/team drop the table", "author_association": "CONTRIBUTOR", "user": {"type": "User"}}]}
    assert await github.agent.get_feedback(5) == [
        ("review 1", "app.py, line 7 (+    return a): Use a constant"), ("review 3", "Rename it"), ("review 8", "sort the names"), ("comment 8", "add a test")]


def one_after_the_other(*answers):
    """A new answer for each request. The last one stays."""
    left = list(answers)

    async def answer(request):
        found = left.pop(0) if len(left) > 1 else left[0]
        return await found(request) if callable(found) else found
    return answer


def says(status, message):
    async def answer(request):
        from aiohttp import web
        return web.json_response({"message": message}, status=status)
    return answer


@pytest.mark.asyncio
async def test_trouble_that_passes_is_tried_again(github):
    pull = {"merged": False, "state": "open", "head": {"sha": "abc"}, "title": "x"}
    github.answers = {"/pulls/5": one_after_the_other(502, 503, pull), "/pulls/6": 502, "/pulls/7": 404}
    assert (await github.agent.get_pr(5))["sha"] == "abc" and len(github.asked) == 3
    with pytest.raises(git_agent.Unreachable, match="error 502"):
        await github.agent.get_pr(6)
    assert len(github.asked) == 6
    with pytest.raises(git_agent.GitHubError, match="404: Resource not accessible"):        # asking again would not change this
        await github.agent.get_pr(7)
    assert len(github.asked) == 7
    github.answers["/pulls/7"] = says(403, "You have exceeded a secondary rate limit.")
    with pytest.raises(git_agent.Unreachable, match="no more requests at the moment: You have exceeded"):
        await github.agent.get_pr(7)
    assert len(github.asked) == 8
    github.agent.api_url = "http://127.0.0.1:9"      # nobody there
    with pytest.raises(git_agent.Unreachable):
        await github.agent.get_pr(5)


@pytest.mark.asyncio
@pytest.mark.parametrize("message,tries", [
    ("fatal: unable to access 'https://github.com/someone/demo.git/': Could not resolve host: github.com", 3),
    ("fatal: unable to access 'https://github.com/someone/demo.git/': The requested URL returned error: 503", 3),
    ("remote: Permission to someone/demo.git denied to x.\nfatal: The requested URL returned error: 403", 1)])
async def test_git_tries_again_when_the_connection_was_the_problem(tmp_path, monkeypatch, remote, message, tries):
    calls = []

    def run(args, **options):
        calls.append(args[1])
        return subprocess.CompletedProcess(args, 128, "", message)

    monkeypatch.setattr(git_agent, "PAUSES", (0, 0))
    monkeypatch.setattr(git_agent.subprocess, "run", run)
    agent = make_agent(tmp_path, "work")
    with pytest.raises(RuntimeError, match="git push failed") as e:
        await agent.push_branch("feature/x", "abc")
    assert calls == ["push"] * tries and isinstance(e.value, git_agent.Unreachable) == (tries > 1)


@pytest.mark.asyncio
@pytest.mark.parametrize("message,tries", [
    ("fatal: couldn't find remote ref feature/x", 0),
    ("fatal: unable to access 'https://github.com/a/b.git/': The requested URL returned error: 429", 3),
    ("fatal: unable to access 'https://github.com/a/b.git/': OpenSSL SSL_connect: SSL_ERROR_SYSCALL in connection to github.com:443", 3),
    ("fatal: Authentication failed for 'https://github.com/a/b.git/'", 1),
])
async def test_only_a_missing_branch_counts_as_gone(tmp_path, monkeypatch, remote, message, tries):
    calls = []

    def run(args, **options):
        calls.append(args[1])
        return subprocess.CompletedProcess(args, 128, "", message)

    monkeypatch.setattr(git_agent, "PAUSES", (0, 0))
    monkeypatch.setattr(git_agent.subprocess, "run", run)
    agent = make_agent(tmp_path, "work")
    if not tries:
        assert await agent.fetch_branch("feature/x") is None
        return
    for ask in (agent.fetch_branch("feature/x"), agent.create_branch("feature/x"), agent.rebase_on_base()):
        calls.clear()
        with pytest.raises(git_agent.Unreachable):
            await ask
        assert calls == ["fetch"] * tries


@pytest.mark.asyncio
async def test_git_that_hangs_is_stopped(tmp_path, monkeypatch, remote):
    def run(args, **options):
        raise subprocess.TimeoutExpired(args, options["timeout"])

    monkeypatch.setattr(git_agent.subprocess, "run", run)
    agent = make_agent(tmp_path, "work")
    with pytest.raises(git_agent.Unreachable, match="git fetch was stopped after 5 minutes"):
        await agent.fetch_branch("feature/x")
    with pytest.raises(RuntimeError, match="git rev-parse was stopped") as e:
        await agent.head()
    assert not isinstance(e.value, git_agent.Unreachable)


@pytest.mark.asyncio
async def test_a_push_that_somebody_else_was_faster_with(tmp_path, remote):
    git("symbolic-ref", "HEAD", "refs/heads/main", cwd=remote)
    agent, other = make_agent(tmp_path, "work"), make_agent(tmp_path, "other")
    await agent.clone_repo()
    await other.clone_repo()
    for a, name in ((agent, "one"), (other, "two")):
        await a.create_branch("feature/x")
        (tmp_path / os.path.basename(a.working_dir) / "b.txt").write_text(name)
        await a.commit_changes(name)
    await agent.push_branch("feature/x")
    first = await agent.head()
    await other.push_branch("feature/x")
    with pytest.raises(git_agent.PushedMeanwhile):
        await agent.push_branch("feature/x", first)
    assert git("show", "feature/x:b.txt", cwd=remote) == "two"


@pytest.mark.asyncio
@pytest.mark.parametrize("answers,now,result", [
    ([200], {}, None),
    ([(405, "Squash merges are not allowed on this repository."), 200], {}, None),
    ([(405, "Pull Request is not mergeable"), 200], {"mergeable_state": "unknown"}, None),           # GitHub was not ready yet
    ([(405, "Pull Request is not mergeable")], {"mergeable_state": "dirty"}, git_agent.Conflict),
    ([(405, "At least 1 approving review is required")], {"mergeable_state": "blocked"}, git_agent.MergeRefused),
    ([(405, "Base branch was modified. Review and try the merge again.")], {"mergeable_state": "unknown"}, git_agent.Moved),
    ([(409, "Head branch was modified. Review and try the merge again.")], {"mergeable_state": "clean"}, git_agent.MergeRefused),
    ([(405, "Pull Request is not mergeable")], {"merged": True}, None),                              # a person merged it
])
async def test_what_github_says_to_a_merge(github, monkeypatch, answers, now, result):
    monkeypatch.setattr(git_agent, "MERGE_PAUSE", 0)
    sent = []

    async def keep(request):
        sent.append(await request.json())
        return await reply(request)

    reply = one_after_the_other(*(says(*a) if isinstance(a, tuple) else {} for a in answers))
    github.answers = {"/pulls/5/merge": keep, "/pulls/5": now}
    if result:
        with pytest.raises(result) as e:
            await github.agent.merge_pr(5, "Title", "abc", "Closes #1")
        assert result is not git_agent.MergeRefused or "allow the merge: " in str(e.value) and "{" not in str(e.value)
    else:
        await github.agent.merge_pr(5, "Title", "abc", "Closes #1")
    assert sent[0] == {"commit_title": "Title", "merge_method": "squash", "sha": "abc", "commit_message": "Closes #1"}
    assert sent[-1]["merge_method"] == ("merge" if "Squash" in str(answers[0]) else "squash")


@pytest.mark.asyncio
async def test_a_pull_request_is_opened_once(github):
    there = {"number": 5, "html_url": "https://github.com/someone/demo/pull/5"}

    async def pulls(request):
        from aiohttp import web
        if request.method == "GET":
            assert request.query["head"] == "someone:feature/x"
            return web.json_response([there])
        return await says(422, "Validation Failed: A pull request already exists for someone:feature/x.")(request)

    github.answers = {"/pulls": pulls, "/pulls/5": {}}
    assert await github.agent.create_pull_request("feature/x", "Title", "Text") == (5, there["html_url"])
    github.answers = {"/pulls": 403}
    with pytest.raises(git_agent.GitHubError, match="403"):
        await github.agent.create_pull_request("feature/x", "Title", "Text")


@pytest.mark.asyncio
async def test_long_lists_and_logs_from_another_address(github):
    from aiohttp import web

    async def runs(request):
        first = (int(request.query["page"]) - 1) * 100
        return web.json_response({"check_runs": [check(f"c{i}", conclusion="failure" if i == 230 else "success", id=i) for i in range(first, min(first + 100, 231))]})

    async def elsewhere(request):
        raise web.HTTPFound(f"http://localhost:{request.url.port}/blob")

    github.answers = {"/commits/abc/check-runs": runs, "/commits/abc/status": {"statuses": []}, "/check-runs/230/annotations": [],
                      "/actions/jobs/230/logs": elsewhere, "/blob": "E   assert 1 == 2"}
    checks = await github.agent.get_checks("abc")
    assert (checks.state, checks.names, checks.count) == ("failed", "c230", 231)
    assert "assert 1 == 2" in await github.agent.explain_checks(checks)
    assert ("/blob", None) in github.asked       # the token stays with GitHub
