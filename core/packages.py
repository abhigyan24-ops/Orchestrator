"""New packages in a change, looked at before anything is installed.

Models sometimes invent the name of a package, and thieves register exactly such names. Models also know the versions of last year,
with their known weaknesses. So a program asks the public registries: does it exist, since when, and is anything bad known about it?
They are told the name and the version, nothing else.
"""
import asyncio
import json
import re
import sys
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Iterable, Optional
from urllib.parse import quote

import aiohttp

from core.key_check import WHO

REGISTRY = {"PyPI": "https://pypi.org/pypi/{}/json", "npm": "https://registry.npmjs.org/{}"}
HISTORY = "https://api.deps.dev/v3/systems/{}/packages/{}"     # every version of a package with its date
WEAK = "https://api.osv.dev/v1/querybatch"                     # known weaknesses, and malware under names that begin with MAL-
YOUNG = 30                                                     # days since the first release. Most traps are found sooner than that
AT_ONCE = 6

ASKS = re.compile(r"(?:^|/)(?:requirements[\w.-]*\.(?:txt|in)|requirements/[\w.-]+\.(?:txt|in)|pyproject\.toml|package\.json)$", re.I)
LINE = re.compile(r"([A-Za-z0-9](?:[\w.-]*[A-Za-z0-9])?)\s*(?:\[[^\]]*\])?\s*([^;#]*)")
FINISHED = re.compile(r"v?\d+(\.\d+)*")                   # no alpha, beta or release candidate
CONDITION = re.compile(r"(\^|~=|~|!=|>=|<=|>|<|={0,3})\s*v?(\d+(?:\.\d+)*)")
NODE = {"child_process", "cluster", "crypto", "dns", "fs", "http", "http2", "https", "net", "os", "path", "readline", "tls", "worker_threads"}


@dataclass(frozen=True)
class Package:
    registry: str                # "PyPI" or "npm"
    name: str
    wants: str = field(default="", compare=False)        # the version, as the file says it
    path: str = field(default="", compare=False)

    @property
    def address(self) -> bool:
        """It comes from somewhere else than the registry, and then its installation can run any program."""
        return bool(re.search(r"://|^@|^git|^(?:github|gitlab|bitbucket|gist):|^[\w.-]+/[\w.-]+", self.wants))

    def chosen(self, versions: list[str]) -> str:
        """The version that gets installed: the newest finished one that the file allows."""
        fitting = [v for v in versions if FINISHED.fullmatch(v) and any(all(_fits(v, *c) for c in CONDITION.findall(part)) for part in self.wants.split("||"))]
        exact = re.fullmatch(r"={0,3}\s*v?(\d+\.\d[\w.+!-]*)", self.wants)
        return exact[1] if exact and "*" not in self.wants and "x" not in exact[1] else max(fitting, key=_numbers, default="")


def _numbers(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version)[:4])


def _fits(version: str, sign: str, wanted: str) -> bool:
    """Is a version within one condition, such as `>=2.1`, `~=1.4` or npm's `^5.0.0`?"""
    have, want = _numbers(version), _numbers(wanted)
    same = lambda count: have[:count] == want[:count]        # noqa: E731
    if sign in ("^", "~", "~="):
        first = next((i for i, n in enumerate(want) if n), len(want) - 1)
        return have >= want and same({"^": first + 1, "~": min(2, len(want)), "~=": max(1, len(want) - 1)}[sign])
    if sign == "!=":
        return not same(len(want))
    return {">=": have >= want, ">": have > want and not same(len(want)), "<": have < want, "<=": have <= want or same(len(want))}.get(sign, same(len(want)))


@dataclass
class Known:
    """What the registries say about a package."""
    package: Package
    exists: Optional[bool] = None                        # None when nobody answered
    first: Optional[datetime] = None                     # its first release
    version: str = ""                                    # what would be installed now
    newest: str = ""
    weak: dict[str, list[str]] = field(default_factory=dict)          # version -> what is known against it

    def mistake(self) -> str:
        """Why it must not be installed, in words for the one who wrote the change."""
        p, bad = self.package, self.weak.get(self.version, [])
        newer = not self.weak.get(self.newest) and self.newest != self.version
        if p.name in (sys.stdlib_module_names if p.registry == "PyPI" else NODE):
            return f"`{p.name}` in {p.path} is a part of {'Python' if p.registry == 'PyPI' else 'Node'} itself. Remove it from there."
        if p.address:
            return f"`{p.name}` in {p.path} comes from an address of its own ({p.wants[:200]}). Use only packages from {p.registry}."
        if self.exists is False:
            return f"`{p.name}` in {p.path} does not exist on {p.registry}. Use a package that exists, or write the few lines yourself."
        if malware := [w for w in bad if w.startswith("MAL-")]:
            return f"`{p.name}` {self.version} is known as malware ({', '.join(malware)}). {f'Use {self.newest}' if newer else 'Remove it'}."
        if self.first and (days := (datetime.now(timezone.utc) - self.first).days) < YOUNG:
            return f"`{p.name}` has existed for only {days} days, and nobody knows yet whether it is safe. Use an established package, or write the few lines yourself."
        if bad and newer:
            return f"`{p.name}` {self.version} has known weaknesses ({', '.join(bad[:3])}). Use {self.newest}, which has none."
        return ""

    def doubt(self) -> str:
        """What a person should know about it."""
        p = self.package
        if bad := self.weak.get(self.version):
            return f"the new package `{p.name}` {self.version} has known weaknesses ({', '.join(bad[:3])})"
        if self.exists is None or not self.first:
            return f"nobody could check the new package `{p.name}`"
        return ""


def _python(line: str, path: str) -> Optional[Package]:
    line = line.strip().rstrip("\\").strip()
    if found := re.match(r"(?:-e\s+|--editable[\s=]+)?((?:git|hg|svn|bzr)\+\S+|https?://\S+)", line):       # without a name of its own
        name = re.search(r"#egg=([\w.-]+)|/([\w.-]+?)(?:\.git)?(?:[@#].*)?$", found[1])
        return Package("PyPI", ((name[1] or name[2]) if name else found[1]).lower(), found[1], path)
    if line.startswith(("-", "#", ".", "/")) or not (found := LINE.match(line)):
        return None
    return Package("PyPI", re.sub(r"[-_.]+", "-", found[1]).lower(), found[2].strip().strip("()"), path)


def asked_for(path: str, text: Optional[str]) -> set[Package]:
    """The packages that a file asks for."""
    if not text or not ASKS.search(path):
        return set()
    try:
        if path.lower().endswith("package.json"):
            data, found = json.loads(text), set()
            for group in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies"):
                for name, wants in (data.get(group) or {}).items():
                    wants = str(wants).strip()
                    if alias := re.match(r"npm:(@?[^@]+)(?:@(.*))?$", wants):            # another package under this name
                        name, wants = alias[1], alias[2] or ""
                    if not wants.startswith(("file:", "link:", "workspace:", "portal:", ".", "/")):
                        found.add(Package("npm", name, wants, path))
            return found
        if path.lower().endswith(".toml"):
            data = tomllib.loads(text)
            project, poetry = data.get("project") or {}, (data.get("tool") or {}).get("poetry") or {}
            lines = [*(project.get("dependencies") or []), *((data.get("build-system") or {}).get("requires") or [])]
            for group in [*(project.get("optional-dependencies") or {}).values(), *(data.get("dependency-groups") or {}).values()]:
                lines += [line for line in group if isinstance(line, str)]
            for group in [poetry.get("dependencies"), poetry.get("dev-dependencies"), *(g.get("dependencies") for g in (poetry.get("group") or {}).values())]:
                for name, wants in (group or {}).items():
                    wants = wants if isinstance(wants, dict) else {"version": str(wants)}
                    version = str(wants.get("version", "")).strip()
                    if name != "python" and "path" not in wants:
                        lines.append(f"{name} @ {wants.get('git') or wants['url']}" if wants.get("git") or wants.get("url") else
                                     f"{name}{'==' * version[:1].isdigit()}{version}" if version != "*" else name)
        else:
            lines = text.splitlines()
        return {p for line in lines if (p := _python(line, path))}
    except (ValueError, AttributeError, TypeError):
        return set()                                     # the installation will say what is wrong with the file


def added(before: dict[str, Optional[str]], after: dict[str, Optional[str]], rest: Optional[dict[str, str]] = None) -> list[Package]:
    """The packages that a change adds. `rest` has the other files of the repository."""
    def all_in(files: Iterable[tuple[str, Optional[str]]]) -> set[Package]:
        return {p for path, text in files for p in asked_for(path, text)}
    old = all_in([*before.items(), *((p, t) for p, t in (rest or {}).items() if p not in after)])
    return sorted(all_in(after.items()) - old, key=lambda p: (p.registry, p.name))


async def _look(session: aiohttp.ClientSession, turn: asyncio.Semaphore, package: Package) -> Known:
    known, name = Known(package), quote(package.name, safe="@" if package.registry == "npm" else "")
    if package.address:
        return known
    async with turn:
        try:
            async with session.head(REGISTRY[package.registry].format(name), allow_redirects=True) as r:
                known.exists = True if r.status == 200 else False if r.status == 404 else None
            if known.exists:
                async with session.get(HISTORY.format(package.registry.lower(), quote(package.name, safe=""))) as r:
                    versions = (await r.json())["versions"] if r.status == 200 else []
                dates = [v["publishedAt"] for v in versions if v.get("publishedAt")]
                known.first = datetime.fromisoformat(min(dates)) if dates else None
                numbers = [v["versionKey"]["version"] for v in versions]
                known.newest = Package(package.registry, package.name).chosen(numbers)
                known.version = package.chosen(numbers) or known.newest
        except (aiohttp.ClientError, TimeoutError, LookupError, ValueError):
            pass                                         # then a person is told that nobody could check it
    return known


async def look(packages: list[Package]) -> list[Known]:
    """Ask the registries about these packages."""
    if not packages:
        return []
    turn = asyncio.Semaphore(AT_ONCE)
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=20), headers=WHO) as session:
        found = await asyncio.gather(*(_look(session, turn, p) for p in packages))
        asked = [(k, version) for k in found if k.exists for version in dict.fromkeys((k.version, k.newest)) if version]
        try:
            async with session.post(WEAK, json={"queries": [
                    {"package": {"name": k.package.name, "ecosystem": k.package.registry}, "version": version} for k, version in asked]}) as r:
                r.raise_for_status()
                for (k, version), answer in zip(asked, (await r.json())["results"], strict=True):
                    k.weak[version] = sorted((v["id"] for v in answer.get("vulns") or []), key=lambda i: not i.startswith("MAL-"))
        except (aiohttp.ClientError, TimeoutError, LookupError, ValueError):
            for k in found:
                k.first = None                           # an unknown weakness is a doubt as well
    return found
