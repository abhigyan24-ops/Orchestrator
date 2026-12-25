"""How each coding tool is started. The runner knows nothing about a tool beyond what is written here.

A tool needs a package that npm can install, a command that works on the current folder without asking anything, and the
model it uses, so that a model of another family can review the work. In the command, {model} is replaced, and the task is
in the file $TASK. More tools can be added in the settings file, without code. See docs/RUNNER.md.
"""
from dataclasses import dataclass, replace
import re


@dataclass(frozen=True)
class Tool:
    name: str
    package: str                              # for npm install -g, with a fixed version
    command: str                              # run by sh inside the container, in the folder with the code
    model: str
    login: str = ""                           # how a person signs in, when the tool needs that
    keep: tuple[str, ...] = ()                # folders in the container that hold the sign-in. They survive between jobs
    env: tuple[str, ...] = ()                 # names of variables that are passed on from this computer, such as an API key
    quota_words: tuple[str, ...] = ()         # further words that mean "used up"


BUILT_IN = {t.name: t for t in (
    Tool(
        name="opencode", package="@opencode/cli@2.6.7",
        # --standalone: a private server that ends with the job. --auto: nobody is there to answer questions.
        command='opencode run --standalone --auto --archived --model "{model}" "$(cat "$TASK")"',
        model="opencode/deepseek-v4.1-flash-free",
        login="opencode auth login", keep=("/home/node/.local/share/opencode",),
    ),
)}

QUOTA = re.compile(r"rate.?limit|quota|usage limit|too many requests|\b429\b|insufficient (credit|balance|funds)|out of credits", re.I)
LOGIN = re.compile(r"not (logged|signed) in|unauthori[sz]ed|\b401\b|invalid api key|please (log|sign) in|authentication (failed|required)|missing api key", re.I)


def configured(settings: dict) -> dict[str, Tool]:
    """The tools a person switched on. A built-in one can be changed, and any other can be described completely."""
    result = {}
    for name, wanted in settings.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,39}", name):
            raise ValueError(f"'{name}' is not a usable name for a tool. Use small letters, digits, dots and dashes.")
        wanted = {k: tuple(v) if isinstance(v, list) else v for k, v in wanted.items()}
        unknown = set(wanted) - set(Tool.__dataclass_fields__) - {"name"}
        if unknown:
            raise ValueError(f"{name}: unknown setting {', '.join(sorted(unknown))}.")
        if name in BUILT_IN:
            tool = replace(BUILT_IN[name], **wanted)
        else:
            missing = {"package", "command", "model"} - set(wanted)
            if missing:
                raise ValueError(f"{name}: {', '.join(sorted(missing))} is missing.")
            tool = Tool(name=name, **wanted)
        if not re.fullmatch(r"[A-Za-z0-9._:/@-]{1,120}", tool.model):
            raise ValueError(f"{name}: '{tool.model}' is not a usable model name.")
        result[name] = tool
    return result


def what_went_wrong(tool: Tool, output: str) -> str:
    """quota, login or failed. Only the end counts: the work itself may well be about rate limits."""
    end = output[-1500:]
    if QUOTA.search(end) or any(w.lower() in end.lower() for w in tool.quota_words):
        return "quota"
    return "login" if LOGIN.search(end) else "failed"
