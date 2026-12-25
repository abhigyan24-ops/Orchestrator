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
python runner/run.py build     # builds the container, about 660 MB for OpenCode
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

The runner knows a tool only by its description, so a new one needs no change in the program. Add it to
`.orchestrator-runner.json` in your home folder, then run `build` again:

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
      "keep": ["/home/node/.mytool"],
      "env": ["MYTOOL_API_KEY"]
    }
  }
}
```

| Setting | Meaning |
| --- | --- |
| `package` | what `npm install -g` installs, with a fixed version. `none` when the container needs nothing more |
| `command` | runs in the folder with the code, and must not ask anything. The task is in the file `$TASK` |
| `model` | the model it uses, so that another family can review the work |
| `login`, `keep` | how you sign in with `python runner/run.py login mytool`, and the folders where the tool stores that |
| `env` | names of variables on your computer that the tool may see, such as an API key |
| `quota_words` | words in its output that mean "used up", if the usual ones do not fit |

A tool has to have a command line that works without a person. Editors without one, such as Cursor's window, can use the
board through MCP instead (see the README). Some subscriptions do not allow automated use or count it separately, so check the
terms of a tool before you add it. Only OpenCode is built in and tested so far.
