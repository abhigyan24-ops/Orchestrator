"""What protects this server right now, and what is still open. In plain words for its owner, on the Keys page."""
import asyncio
import functools
import importlib.metadata
import ipaddress
import os
import re
import time
from urllib.parse import urlsplit

import aiohttp

from core import isolation, key_check, settings
from core.encryption import get_cipher
from mcp_server import auth

OSV = "https://api.osv.dev/v1/querybatch"     # the public list of weak packages. It is told names and versions, nothing else
DAY = 24 * 3600
SHORT_PASSWORD = 12
KNOCK_SECONDS = 5
_weak: tuple[float, list[str]] = (0.0, [])    # when the packages were checked, and which of them have a known weakness


def _item(state: str, title: str, text: str) -> dict:
    """state: good, look (worth a look) or bad."""
    return {"state": state, "title": title, "text": text}


def _sign_in() -> dict:
    size, wrong = len(os.environ.get("MCP_AUTH_TOKEN", "")), auth.refused["keys"]
    if size < auth.LONG_ENOUGH:
        return _item("bad", "Sign-in", f"Your token has only {size} characters. Set MCP_AUTH_TOKEN on the server to a random text of at least {auth.LONG_ENOUGH}.")
    tried = f"{wrong} wrong key{'s were' if wrong != 1 else ' was'} tried since the server started." if wrong else "Nobody has tried a wrong key since the server started."
    return _item("good", "Sign-in", f"Nobody can guess your token. After {auth.WRONG_KEYS} different wrong keys, an address has to wait. {tried}")


def _status_page() -> dict:
    password = os.environ.get("DASHBOARD_PASSWORD", "")
    if not password:
        return _item("good", "Status page", "It is closed, because it has no password.")
    if len(password) < SHORT_PASSWORD:
        return _item("bad", "Status page", f"Its password is short. Set DASHBOARD_PASSWORD on the server to a random text of at least {SHORT_PASSWORD} characters, or delete it to close the page.")
    return _item("good", "Status page", "It has a password of its own, and nothing can be changed there.")


def _stored_keys() -> dict:
    try:
        get_cipher()
    except RuntimeError:
        return _item("bad", "Stored keys", "Keys cannot be stored encrypted. Set ENCRYPTION_KEY on the server.")
    return _item("good", "Stored keys", "They are encrypted in the database and never shown again. The key for that is only in the server settings, so the database alone is of no use to a thief.")


def _tests() -> dict:
    title = "The team's code"
    if isolation.can_lock():
        return _item("good", title, "Its tests can only touch their own copy of a repository. They can still use the internet.")
    if isolation.closed():
        return _item("look", title, "Its tests cannot read your keys, but they can change files of the server. Run the server on Linux 5.13 or newer.")
    return _item("bad", title, "Its tests can read and change whatever the server can. Run the server in a Linux container.")


def _github(token: str) -> dict:
    title = "GitHub token"
    if not token:
        return _item("good", title, "There is none, so nothing can happen to your repositories.")
    if token.startswith("github_pat_"):
        return _item("good", title, "It opens only the repositories and the rights that you chose.")
    return _item("look", title, "It opens every repository of your account. Create a fine-grained token for only the repositories the team works on, and replace this one.")


async def _stranger_gets(url: str) -> str:
    """What somebody without a password gets who asks Ollama there for its models: "models", "refused" or "nothing"."""
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=KNOCK_SECONDS), headers=key_check.WHO) as session:
            async with session.get(f"{url}/api/tags") as r:
                if r.status in (401, 403, 407):
                    return "refused"
                return "models" if re.match(rb'\s*{\s*"models"', await r.content.read(100)) else "nothing"     # a closed tunnel shows a web page
    except (aiohttp.ClientError, TimeoutError, ValueError):
        return "nothing"


async def _ollama() -> dict | None:
    """A model on your own computer is often reached through a tunnel, and a tunnel is open to everybody. So this knocks there like a stranger."""
    title, address = "Ollama on your computer", urlsplit(re.sub(r"/(v1/?)?$", "", os.environ.get("PRIMARY_PM_URL", "").strip()))
    host = address.hostname or ""
    try:
        at_home = not ipaddress.ip_address(host).is_global
    except ValueError:
        at_home = "." not in host or host.endswith((".local", ".internal"))
    if at_home:
        return None
    found = await _stranger_gets(address._replace(netloc=address.netloc.rpartition("@")[2]).geturl())
    if found == "models":
        return _item("bad", title, "Whoever knows its address on the internet can use your computer's models right now. Close the tunnel when you do not need it, "
                                   "or give it a password and write that into PRIMARY_PM_URL: https://name:password@address")
    if found == "refused":
        return _item("good", title, "Its address on the internet turns strangers away.")
    return _item("good", title, "Its address on the internet does not answer, so nobody can use your computer's models right now. "
                                "If you do not need it any more, delete PRIMARY_PM_URL in the server settings.")


async def _merges() -> dict:
    if await settings.get("auto_merge"):
        return _item("look", "Merging", "Auto-merge is on, so a change can reach your main branch before a person has seen it.")
    return _item("good", "Merging", "Nothing reaches your main branch before you press Merge.")


@functools.cache
def installed() -> list[tuple[str, str]]:
    return sorted({(d.metadata["Name"], d.version) for d in importlib.metadata.distributions() if d.metadata["Name"]})


async def _ask_osv(packages: list[tuple[str, str]]) -> list[str]:
    question = {"queries": [{"package": {"name": name, "ecosystem": "PyPI"}, "version": version} for name, version in packages]}
    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15), headers=key_check.WHO) as session:
        async with session.post(OSV, json=question) as r:
            r.raise_for_status()
            found = (await r.json())["results"]
    return [f"{name} {version}" for (name, version), result in zip(packages, found, strict=True) if result.get("vulns")]


async def _packages() -> dict:
    global _weak
    title, packages = "Packages of other people", await asyncio.to_thread(installed)
    if not _weak[0] or time.monotonic() - _weak[0] > DAY:
        try:
            _weak = time.monotonic(), await _ask_osv(packages)
        except (aiohttp.ClientError, TimeoutError, LookupError, ValueError):
            return _item("look", title, f"The public list of weak packages did not answer, so nobody knows about the {len(packages)} that run here. Open this page again later.")
    if _weak[1]:
        return _item("bad", title, f"{len(_weak[1])} of the {len(packages)} that run here have a known weakness: {', '.join(_weak[1])}. Update them, and run the tests.")
    return _item("good", title, f"None of the {len(packages)} that run here has a known weakness. The public list was asked within the last day.")


async def overview(github_token: str) -> list[dict]:
    """What needs a look first."""
    merges, packages, ollama = await asyncio.gather(_merges(), _packages(), _ollama())
    items = [_sign_in(), _stored_keys(), _tests(), _github(github_token), merges, packages, ollama, _status_page()]
    return sorted(filter(None, items), key=lambda item: ("bad", "look", "good").index(item["state"]))
