"""How each coding tool is started. The runner knows nothing about a tool beyond what is written here.

A tool needs a way to be installed, a command that works on the current folder without asking anything, and the model it
uses, so that a model of another family can review the work. The task is in the file $TASK. More tools can be added in the
settings file, without code. See docs/RUNNER.md.

No tool gets an API key from this computer unless the settings name the variable. A key that lies around for something else
would otherwise be charged without anyone noticing.
"""
from dataclasses import dataclass, replace
import re


@dataclass(frozen=True)
class Tool:
    name: str
    command: str                              # run by sh inside the container, in the folder with the code
    model: str                                # {model} in the command. For a tool that chooses itself, just its family
    package: str = "none"                     # for npm install -g, with a fixed version
    install: str = "true"                     # or a command that installs it, run as the user of the container
    model_option: str = ""                    # such as --model. {model_option} is left out until the settings name a model
    login: str = ""                           # how a person signs in, when the tool needs that
    keep: tuple[str, ...] = ()                # files in the container that hold the sign-in
    renews: bool = False                      # the tool renews its sign-in while it works, so the new one has to be saved
    env: tuple[str, ...] = ()                 # names of variables that are passed on from this computer, such as an API key
    quota_words: tuple[str, ...] = ()         # further words that mean "used up"
    note: str = ""                            # what a person should know before using it
    chosen: bool = False                      # the settings name a model

    def line(self) -> str:
        option = f"{self.model_option} {self.model}" if self.chosen and self.model_option else ""
        return self.command.replace("{model_option}", option).replace("{model}", self.model)


# Every one of them may do anything without asking, because the container is the fence.
BUILT_IN = {t.name: t for t in (
    Tool(
        name="opencode", package="@opencode/cli@2.6.7",
        # --standalone: a private server that ends with the job. --auto: nobody is there to answer questions.
        command='opencode run --standalone --auto --archived --model "{model}" "$(cat "$TASK")"',
        model="opencode/deepseek-v4.1-flash-free",
        login="opencode auth login", keep=("/home/node/.local/share/opencode/auth.json",),
        note="Free models without an account.",
    ),
    Tool(
        name="codex", package="@openai/codex@0.180.0",
        command='codex exec --skip-git-repo-check --ephemeral --color never --sandbox danger-full-access --config approval_policy=never {model_option} "$(cat "$TASK")"',
        model="openai/gpt", model_option="--model",
        login="codex login --device-auth", keep=("/home/node/.codex/auth.json",), renews=True,
        note="Uses the limits of your ChatGPT plan. OpenAI recommends an API key for automation, and advises against a ChatGPT "
             "sign-in for public repositories. Device sign-in has to be allowed in the security settings of ChatGPT.",
    ),
    Tool(
        name="claude", package="@anthropic-ai/claude-code@2.1.358",
        # Settings of the repository are left out: they could start programs of their own.
        command='DISABLE_AUTOUPDATER=1 claude -p --dangerously-skip-permissions --setting-sources user --no-session-persistence {model_option} "$(cat "$TASK")"',
        model="anthropic/claude", model_option="--model",
        login="claude auth login", keep=("/home/node/.claude/.credentials.json",), renews=True,
        note="Uses the limits of your Claude plan. Only for your own account and your own tasks.",
    ),
    Tool(
        name="copilot", package="@github/copilot@1.0.129",
        command='copilot --allow-all --no-ask-user --no-auto-update --no-color {model_option} -p "$(cat "$TASK")"',
        model="github/copilot", model_option="--model",
        login="copilot login --device-code", keep=("/home/node/.copilot/config.json",),
        note="Uses the requests of your GitHub Copilot plan.",
    ),
    Tool(
        name="kiro", install="curl -fsSL https://cli.kiro.dev/install | bash",
        command='kiro-cli chat --no-interactive --trust-all-tools --wrap never {model_option} "$(cat "$TASK")"',
        model="kiro/auto", model_option="--model",
        login="kiro-cli login --license free --use-device-flow && kiro-cli whoami", keep=("/home/node/.local/share/kiro-cli/data.sqlite3",), renews=True,
        note="Uses the credits of your Kiro plan.",
    ),
    Tool(
        name="cursor", install="curl -fsSL https://cursor.com/install | bash",
        command='cursor-agent -p --force --trust {model_option} "$(cat "$TASK")"',
        model="cursor/auto", model_option="--model",
        login="NO_OPEN_BROWSER=1 cursor-agent login", keep=("/home/node/.config/cursor/auth.json",), renews=True,
        note="Uses the limits of your Cursor plan.",
    ),
)}

QUOTA = re.compile(r"rate.?limit|quota|usage limit|too many requests|\b429\b|insufficient (credit|balance|funds)|out of credits", re.I)
LOGIN = re.compile(r"not (logged|signed) in|unauthori[sz]ed|\b401\b|invalid api key|please (log|sign) in|no authentication|authentication (failed|required)|missing api key", re.I)


def configured(settings: dict) -> dict[str, Tool]:
    """The tools a person switched on. A built-in one can be changed, and any other can be described completely."""
    result = {}
    for name, wanted in settings.items():
        if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{0,39}", name):
            raise ValueError(f"'{name}' is not a usable name for a tool. Use small letters, digits, dots and dashes.")
        wanted = {k: tuple(v) if isinstance(v, list) else v for k, v in wanted.items()}
        unknown = set(wanted) - (set(Tool.__dataclass_fields__) - {"name", "chosen"})
        if unknown:
            raise ValueError(f"{name}: unknown setting {', '.join(sorted(unknown))}.")
        if name in BUILT_IN:
            tool = replace(BUILT_IN[name], **wanted, chosen="model" in wanted)
        else:
            missing = {"command", "model"} - set(wanted)
            if missing:
                raise ValueError(f"{name}: {', '.join(sorted(missing))} is missing.")
            tool = Tool(name=name, **wanted, chosen=True)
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
