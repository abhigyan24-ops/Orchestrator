# Coding tools on your own computer

Tools such as OpenCode are good at larger tasks: they read a whole project, write code, run the tests and correct
themselves. The runner lets them work for the team. It is a small program on your computer that asks the orchestrator for
jobs. The orchestrator still chooses the tasks, tests every change, has it reviewed and opens the pull request.

## Set it up

You need Python 3.10 or newer, Docker, and a copy of this project.

1. In the web app, open **Keys** and choose **Connect a computer**. You get a key that is shown once.
2. In the project folder on that computer:

```
python runner/run.py setup     # asks for the address of the web app and for the key
python runner/run.py build     # builds the container, about 2 GB for OpenCode
python runner/run.py check     # is everything ready?
python runner/run.py           # work, until Ctrl + C
```

OpenCode offers free models that need no account. Which ones exist, and how much they allow, can change at any time.
The code of your repository is sent to the model, so read the provider's terms before you use it for private code.

To see what a tool does without the server: `python runner/run.py try opencode path/to/folder "what to do"`. It works on a
copy and prints the changed files.

## What happens to a task

1. The team takes a task. For medium and hard ones (difficulty 3 and up), or when the first attempt failed, it offers the
   writing to a connected computer. A switch on the Keys page includes easy tasks as well.
2. The runner gets the text of the task and a copy of the files. The GitHub token and the history stay on the server.
3. The tool works in a fresh container, for at most 10 minutes.
4. Only changed text files go back. The server treats them like the answer of any model: it checks the paths, refuses
   removed tests, runs the tests, and asks a model of another family for a review.
5. When something is wrong, a tool gets the reason and one more turn. After that the free models continue.

When no computer is there, the tool has no quota left, or the connection breaks, the free models do the work at once. A
tool that had a problem rests for a while, and the Keys page says why.

## What a tool can reach

| It can | It cannot |
| --- | --- |
| change its copy of the repository | see any other folder of the computer |
| use the internet, to reach its model | use Docker, or gain more rights in the container |
| read a copy of its own sign-in | change that sign-in, or see the one of another tool |

The key of a computer can only fetch and return jobs. The server stores its hash, and "Disconnect" ends it immediately.
What the tool wrote is never executed on your computer outside the container.

One risk remains: with internet access, a tool that is tricked by text in a repository could send that repository, or its
own sign-in, somewhere. Use it for repositories you trust.

## Other tools

```
python runner/run.py tools           # what there is
python runner/run.py add codex       # builds its container, 1 to 2 GB
python runner/run.py login codex     # its own sign-in, in your terminal
python runner/run.py                 # start the runner again, so that it uses the new tool
```

| Tool | Name | What it uses |
| --- | --- | --- |
| OpenCode | `opencode` | free models without an account |
| Codex | `codex` | the limits of your ChatGPT plan |
| Claude Code | `claude` | the limits of your Claude plan |
| GitHub Copilot | `copilot` | the requests of your Copilot plan |
| Kiro | `kiro` | the credits of your Kiro plan |
| Cursor | `cursor` | the limits of your Cursor plan |

The first usable tool in the settings file gets the job. If its change fails, the next one gets the second turn.

**State of testing.** OpenCode has done real tasks. Codex, GitHub Copilot and Kiro have done a practice task and all 16 tasks of the
[scoreboard](SCOREBOARD.md) with an account. Cursor has done 11 of them, then the weekly limit of its free plan was used up. Claude Code installs, starts in the container and reports
correctly that nobody is signed in. Its work with an account has not been tested yet, so begin with `try` on a practice folder.

**Accounts and money.** Sign in only with your own account, and use it only for your own tasks. OpenAI recommends API keys for
automation, and advises against using a ChatGPT sign-in for public repositories. Plans have limits, and if you have allowed
extra paid usage in an account, a tool can use it. API keys on your computer are never handed to a tool unless you name the
variable in `env`, because each use of a key can cost money. Terms change, so read those of a tool before you add it.

**Your sign-in** stays in a Docker volume on your computer, one per tool. The orchestrator never gets it. A job sees the sign-in
of its own tool, because the tool needs it. `python runner/run.py remove codex` deletes it.

Antigravity has a command line as well (`agy -p`), but it is not built in, because its work could not be tested. Version 1.6.4
installs and starts in the container, and without a password store it looks for its sign-in in
`~/.gemini/antigravity-cli/antigravity-oauth-token`. Google then asked for a verification of the account and refused the sign-in.
With an account that Google accepts, it can be described like any other tool.

### A tool of your own

The runner knows a tool only by its description, so a new one needs no change in the program. Add it to
`.orchestrator-runner.json` in your home folder, then run `build`:

```json
{
  "server": "https://…", "key": "…",
  "tools": {
    "opencode": { "model": "opencode/mimo-v2.6-flash-free" },
    "mytool": {
      "package": "some-npm-package@1.2.3",
      "command": "mytool --yes --model {model} \"$(cat \"$TASK\")\"",
      "model": "vendor/model-name",
      "login": "mytool login",
      "keep": ["/home/node/.mytool/auth.json"],
      "env": ["MYTOOL_API_KEY"]
    }
  }
}
```

| Setting | Meaning |
| --- | --- |
| `package` | what `npm install -g` installs, with a fixed version |
| `install` | or a command that installs the tool, such as the installer of its maker |
| `command` | runs in the folder with the code, and must not ask anything. The task is in the file `$TASK` |
| `model` | the model it uses, so that another family can review the work |
| `login`, `keep` | how you sign in with `python runner/run.py login mytool`, and the files where the tool stores that |
| `renews` | `true` when the tool renews its sign-in while it works |
| `env` | names of variables on your computer that the tool may see, such as an API key |
| `quota_words` | words in its output that mean "used up", if the usual ones do not fit |

A tool has to have a command line that works without a person. Editors without one can use the
board through MCP instead (see the README).
