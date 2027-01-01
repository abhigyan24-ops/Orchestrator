"""Packages that a change adds are looked at before anything is installed. The registries are played by a small server of our own."""
import json
from datetime import datetime, timedelta, timezone

import pytest
from aiohttp import web
from aiohttp.test_utils import TestServer

from core import packages, qa_runner
from core.evidence import report
from core.models import TaskStatus
from core.packages import Package, added, asked_for, look
from tests.local_github import LocalGitHub
from tests.test_run import GOOD, bench  # noqa: F401

LONG_AGO, NOW = "2015-01-01T00:00:00Z", datetime.now(timezone.utc)
RECENT = (NOW - timedelta(days=3)).strftime("%Y-%m-%dT%H:%M:%SZ")


@pytest.fixture
async def registry(monkeypatch):
    """name -> {version: date}, and the versions that something bad is known about."""
    world = {"packages": {"solid": {"1.0.0": LONG_AGO, "2.1.0": RECENT, "3.0.0-rc.1": RECENT}, "@team/solid": {"1.0.0": LONG_AGO}, "fresh": {"0.1.0": RECENT},
                          "leaky": {"1.0.0": LONG_AGO, "1.2.0": LONG_AGO, "2.0.0": LONG_AGO}, "hopeless": {"1.0.0": LONG_AGO}, "taken": {"1.0.0": LONG_AGO, "1.0.2": RECENT}},
             "weak": {("leaky", "1.0.0"): ["GHSA-1"], ("leaky", "1.2.0"): ["GHSA-1", "GHSA-2"], ("hopeless", "1.0.0"): ["GHSA-3"], ("taken", "1.0.1"): ["GHSA-9", "MAL-2026-1"]},
             "down": set(), "asked": []}

    async def handle(request):
        kind, _, name = request.path[1:].partition("/")
        world["asked"].append((request.method, kind, name))
        if kind in world["down"]:
            return web.Response(status=503)
        if kind == "weak":
            return web.json_response({"results": [{"vulns": [{"id": i} for i in found]} if (found := world["weak"].get((q["package"]["name"], q["version"]))) else {}
                                                  for q in (await request.json())["queries"]]})
        if name not in world["packages"]:
            return web.Response(status=404)
        return web.json_response({"versions": [{"versionKey": {"version": v}, "publishedAt": date} for v, date in world["packages"][name].items()]})
    app = web.Application()
    app.router.add_route("*", "/{path:.*}", handle)
    async with TestServer(app) as server:
        url = str(server.make_url("/"))
        monkeypatch.setattr(packages, "REGISTRY", {"PyPI": url + "there/{}", "npm": url + "there/{}"})
        monkeypatch.setattr(packages, "HISTORY", url + "history/{1}")
        monkeypatch.setattr(packages, "WEAK", url + "weak")
        yield world


def names(path, text):
    return {(p.registry, p.name, p.wants) for p in asked_for(path, text)}


def test_every_kind_of_list_is_read():
    requirements = ("# tools\nRequests[socks] == 2.31.0 ; python_version > '3.8'\nmy_Package>=1,<2  # why\nplain\n-r more.txt\n--index-url https://x\n./local\n"
                    "numpy==2.0 \\\n    --hash=sha256:aa\ngit+https://github.com/someone/Thing.git@main\nnamed @ https://example.com/named.whl\n\n")
    assert names("requirements.txt", requirements) == {
        ("PyPI", "requests", "== 2.31.0"), ("PyPI", "my-package", ">=1,<2"), ("PyPI", "plain", ""), ("PyPI", "numpy", "==2.0"),
        ("PyPI", "thing", "git+https://github.com/someone/Thing.git@main"), ("PyPI", "named", "@ https://example.com/named.whl")}
    assert names("backend/requirements/dev.txt", "pytest\n") == names("requirements-dev.txt", "pytest") == {("PyPI", "pytest", "")}
    toml = ('[build-system]\nrequires = ["hatchling"]\n[project]\ndependencies = ["httpx>=0.27"]\n[project.optional-dependencies]\nx = ["rich"]\n'
            '[dependency-groups]\ndev = ["ruff", {include-group = "x"}]\n[tool.poetry.dependencies]\npython = "^3.12"\nflask = "^3.0"\nold = "1.2"\nany = "*"\n'
            'far = {git = "https://github.com/a/far"}\nnear = {path = "../near"}\n')
    assert names("pyproject.toml", toml) == {("PyPI", "hatchling", ""), ("PyPI", "httpx", ">=0.27"), ("PyPI", "rich", ""), ("PyPI", "ruff", ""),
                                             ("PyPI", "flask", "^3.0"), ("PyPI", "old", "==1.2"), ("PyPI", "any", ""), ("PyPI", "far", "@ https://github.com/a/far")}
    package = {"dependencies": {"express": "^5.0.0", "other": "npm:@real/name@1.2.3", "here": "file:../here"}, "devDependencies": {"@types/node": "*"}, "optionalDependencies": None}
    assert names("web/package.json", json.dumps(package)) == {("npm", "express", "^5.0.0"), ("npm", "@real/name", "1.2.3"), ("npm", "@types/node", "*")}


@pytest.mark.parametrize("path, text", [("package.json", "{broken"), ("package.json", "[]"), ("package.json", '{"dependencies": ["a"]}'), ("pyproject.toml", "= 1"),
                                        ("pyproject.toml", "project = 5"), ("notes.txt", "requests"), ("lib/package.json.js", "{}"), ("requirements.txt", None)])
def test_what_is_no_list_has_no_packages(path, text):
    assert asked_for(path, text) == set()


def test_only_what_is_new_counts():
    before, after = {"requirements.txt": "a-b\nc==1\n"}, {"requirements.txt": "A_b>=2\nc==2\nd\n", "requirements-dev.txt": "a.b\ne\n"}
    assert [p.name for p in added(before, after)] == ["d", "e"]
    assert [p.name for p in added(before, after, {"pyproject.toml": '[project]\ndependencies = ["e"]', "requirements.txt": "d"})] == ["d"], "the old text of a changed file does not count"
    assert not added(after, before) and not added({"package.json": "{}"}, {"package.json": None})


@pytest.mark.parametrize("registry_name, wants, version", [
    ("npm", "^1.2.3", "1.9.9"), ("npm", "~1.2.3", "1.2.9"), ("npm", "^0.27.0", "0.27.2"), ("npm", "1.x", "1.9.9"), ("npm", "1.2.x", "1.2.9"), ("npm", "*", "2.1"), ("npm", "latest", "2.1"),
    ("npm", ">=1.0.0 <1.3.0", "1.2.9"), ("npm", "^0.27.0 || ^1.2.0", "1.9.9"), ("npm", "1.2.3", "1.2.3"), ("npm", "v7.7.7", "7.7.7"), ("npm", "2.0.0-rc.1", "2.0.0-rc.1"), ("npm", "^9.0.0", ""),
    ("PyPI", "==1.2.3", "1.2.3"), ("PyPI", "==1.2.*", "1.2.9"), ("PyPI", "~=1.2", "1.9.9"), ("PyPI", "~=1.2.3", "1.2.9"), ("PyPI", ">=1,<2", "1.9.9"), ("PyPI", "!=2.1,!=2.0.0", "1.9.9"),
    ("PyPI", "<=1.3", "1.3.0"), ("PyPI", ">1.9", "2.1"), ("PyPI", "", "2.1")])
def test_the_version_that_would_be_installed(registry_name, wants, version):
    there = ["0.27.0", "0.27.2", "0.28.0", "1.0.0", "1.2.3", "1.2.9", "1.3.0", "1.9.9", "2.0.0", "2.0.0-rc.1", "2.1", "3.0.0b1"]
    assert Package(registry_name, "x", wants).chosen(there) == version


@pytest.mark.parametrize("registry_name, name, wants, mistake, doubt", [
    ("PyPI", "solid", ">=1", "", ""), ("npm", "@team/solid", "^1.0.0", "", ""),
    ("PyPI", "invented-by-a-model", "", "does not exist on PyPI", ""), ("npm", "invented-by-a-model", "", "does not exist on npm", ""),
    ("npm", "fresh", "^0.1.0", "has existed for only 3 days", ""),
    ("PyPI", "leaky", "==1.0.0", "`leaky` 1.0.0 has known weaknesses (GHSA-1). Use 2.0.0", "1.0.0 has known weaknesses"), ("npm", "leaky", "^1.0.0", "`leaky` 1.2.0 has known weaknesses", "1.2.0 has"),
    ("PyPI", "leaky", "", "", ""), ("PyPI", "hopeless", "", "", "`hopeless` 1.0.0 has known weaknesses (GHSA-3)"),
    ("npm", "taken", "1.0.1", "`taken` 1.0.1 is known as malware (MAL-2026-1). Use 1.0.2", "weaknesses"),
    ("PyPI", "json", "", "is a part of Python itself", ""), ("npm", "fs", "*", "is a part of Node itself", ""), ("npm", "leaky", "github:someone/leaky", "comes from an address of its own", ""),
    ("npm", "leaky", "someone/leaky", "comes from an address of its own", ""), ("PyPI", "solid", "@ https://example.com/x.whl", "comes from an address of its own", "")])
async def test_what_is_said_about_a_package(registry, registry_name, name, wants, mistake, doubt):
    [known] = await look([Package(registry_name, name, wants, "the-list")])
    assert (mistake in known.mistake()) and bool(known.mistake()) == bool(mistake)
    assert doubt in known.doubt() and (bool(known.doubt()) == bool(doubt) or mistake)


@pytest.mark.parametrize("down", ["there", "history", "weak"])
async def test_when_a_list_does_not_answer_a_person_is_told(registry, down):
    registry["down"].add(down)
    [known] = await look([Package("PyPI", "solid")])
    assert not known.mistake() and known.doubt() == "nobody could check the new package `solid`"


async def test_nothing_is_asked_without_a_new_package(registry):
    assert await look([]) == [] and not registry["asked"]


def test_the_pull_request_names_new_packages():
    text = report({"tests": (True, ""), "packages": {"good": ["solid"], "doubt": ["nobody could check the new package `x`"]}}, {}, 1, {}, {})
    assert "- New packages: `solid`." in text and "- nobody could check the new package `x`" in text.partition("Look at this yourself")[2]


async def test_an_invented_package_goes_back_and_a_good_one_to_a_person(bench, registry, monkeypatch):
    installed = []
    monkeypatch.setattr(qa_runner, "install_dependencies", lambda repo: installed.append(open(f"{repo}/requirements.txt").read() if qa_runner.os.path.exists(f"{repo}/requirements.txt") else "") or "")
    add = "\n```python requirements.txt\n{}\n```"
    bench.play([GOOD + add.format("mul-helper-pro"), add.format("solid")])
    task = await bench.run()
    assert task.status == TaskStatus.PENDING and "it adds packages of other people: solid" in task.result_summary
    assert "`mul-helper-pro` in requirements.txt does not exist on PyPI" in bench.models.prompts["developer"][1]
    assert not any("mul-helper-pro" in text for text in installed) and any("solid" in text for text in installed)
    assert "- New packages: `solid`." in LocalGitHub.pulls[1]["body"]


def test_versions_of_the_last_days_come_last(tmp_path, monkeypatch):
    ran = []

    def run(command, cwd, timeout, write):
        ran.append(command)
        return (1, "ERROR: No matching distribution found for solid==2.1.0") if "--uploaded-prior-to" in command else (0, "")
    monkeypatch.setattr(qa_runner, "execute_test_command", run)
    monkeypatch.setattr(qa_runner, "CACHE", str(tmp_path / "cache"))
    monkeypatch.setenv("SWARM_INSTALL_DEPS", "1")
    (tmp_path / "requirements.txt").write_text("solid==2.1.0\n")
    (tmp_path / "package.json").write_text('{"dependencies": {"solid": "^1.0.0"}}')
    assert qa_runner.install_dependencies(str(tmp_path)) == ""
    careful, again, npm = ran
    assert careful[-2:] == ["--uploaded-prior-to", "P7D"] and again == careful[:-2], "a project that needs a new version still gets it"
    assert npm[1] == "install" and npm[-1].startswith("--before=20")
    (tmp_path / "package-lock.json").write_text("{}")
    qa_runner.install_dependencies(str(tmp_path))
    assert ran[-1][1] == "ci" and not any(a.startswith("--before") for a in ran[-1]), "a lock file says exactly what belongs there"


@pytest.mark.parametrize("first", ["ERROR: Could not install: broken archive", "ERROR: Test execution timed out after 240 seconds."])
def test_another_failure_is_not_tried_twice(tmp_path, monkeypatch, first):
    ran = []
    monkeypatch.setattr(qa_runner, "execute_test_command", lambda command, **how: ran.append(command) or (1, first))
    monkeypatch.setattr(qa_runner, "CACHE", str(tmp_path / "cache"))
    (tmp_path / "requirements.txt").write_text("solid\n")
    assert first in qa_runner.install_dependencies(str(tmp_path)) and len(ran) == 1
