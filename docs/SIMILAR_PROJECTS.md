# Similar projects, and what we learn from them

Written on 1 January 2027. The projects were read through their own README, and where noted through their specification or prompts. None of them was run here. Star counts are from GitHub on that day. What a project says about itself is its own claim. Research papers are in [RESEARCH.md](RESEARCH.md), and tools for every part of this project in [OPEN_SOURCE.md](OPEN_SOURCE.md).

## In short

- **The model matters less than what is around it.** Two teams that run agents every day say this. In [dotnet/runtime](https://devblogs.microsoft.com/dotnet/ten-months-with-cca-in-dotnet-runtime/), the agent's success rate was 38% before there was a good setup and a file with instructions, and 69% after. The authors say that this preparation was the main reason.
- **Small, clear tasks win.** There, changes of 1 to 50 lines were merged in 76 to 80% of the cases, and those of 101 to 500 lines in 64%.
- **Nobody trusts the word of a model.** The serious projects run the checks themselves and show the result.
- **Most similar projects lead paid tools** (Claude Code, Codex). A team of only free models that also tests, reviews and merges is rare among the ones read here. That is what makes this project different.

## The closest ones

| Project | Stars | How it works | What is worth learning |
| :--- | ---: | :--- | :--- |
| [Open SWE, now Robin](https://github.com/langchain-ai/open-swe) | 11,378 | An issue or a chat message starts an agent in its own sandbox, which opens a pull request. A reviewer and a watcher for CI follow | Learns from feedback what the reviewers of a repository care about. Starts a flaky job again only when there is evidence that it is flaky |
| [Symphony](https://github.com/openai/symphony) (read: [specification](https://github.com/openai/symphony/blob/main/SPEC.md)) | 28,792 | Watches a task board and gives every task its own folder and run | Each result comes with proof: CI status, review, complexity. Work that stands still is stopped and tried again, with longer and longer pauses |
| [Gas Town](https://github.com/gastownhall/gastown) | 19,234 | A "mayor" gives work to many agents, each in its own copy of the repository | A merge queue that tests several changes together and searches for the one that breaks. Three levels of watchdogs |
| [OpenHands](https://github.com/OpenHands/OpenHands) | 96,805 | A control center for its own agent and others, such as Claude Code and Codex | Work on a schedule, for example every night |
| [Capstan](https://github.com/Yongthyuan/pi-capstan) | 2 | You approve a plan, then agents work side by side, each limited to certain files | A pull request says "verification incomplete" when checks were skipped, instead of "complete" |
| [CrossAgents](https://github.com/L1nkkkk/CrossAgents) | 9 | Strong models plan and review, cheap ones write. A program without a model runs the checks | The same split as here. It also keeps a list of lessons for each project. Ours has one too: what you corrected once is shown to later tasks |
| [AI Workforce](https://github.com/danilovidotti-qs/ai-workforce) | 1 | Scanner, architect, workers and a lead developer who reviews and merges, with LangGraph and LiteLLM | Works side by side only when the files do not overlap, like this project |
| [Orch](https://github.com/fbrubacher/orch) | 2 | Router, planner, executor, reviewer. All four are the same loop with another model, prompt and set of tools | How little code such a team needs |
| [electrictown](https://github.com/meganerd/electrictown) | 3 | Any model can take any role, with others in reserve | Costs by role and by model |

## Coding agents for one person

| Project | Stars | What is worth learning |
| :--- | ---: | :--- |
| [mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent) (read: its prompt) | 11,067 | A very small agent that reports over 74% on SWE-bench Verified. Its prompt asks for five steps: read, **reproduce the problem**, fix, run again, try edge cases |
| [Aider](https://github.com/Aider-AI/aider) | 50,670 | A map of the repository instead of all files. We have one too |
| [Plandex](https://github.com/plandex-ai/plandex) | 15,942 | Changes stay in a separate area until they are ready. Edits are checked, with several ways to repair them |
| [Cline](https://github.com/cline/cline) | 72,480 | One agent for the editor, the command line and as a library |
| [AutoCodeRover](https://github.com/AutoCodeRoverSG/auto-code-rover) | 3,111 | Searches for classes and functions, not for text. Uses failing tests to find the suspicious lines |
| [OpenCode](https://github.com/anomalyco/opencode), [Codex](https://github.com/openai/codex), [goose](https://github.com/aaif-goose/goose) | 238,415 / 140,900 / 58,436 | The first two already work for our team through the [runner](RUNNER.md) |

## Planning, memory and review

| Project | Stars | What is worth learning |
| :--- | ---: | :--- |
| [Spec Kit](https://github.com/github/spec-kit) | 157,812 | Write down what and why before how. Separate ways for a feature, a bug and an idea |
| [BMAD](https://github.com/bmad-code-org/BMAD-METHOD) | 57,592 | The amount of planning follows the size of the change. Small ones go straight to the developer |
| [Task Master](https://github.com/eyaltoledano/claude-task-master) | 28,687 | Tasks with dependencies that any tool can use over MCP. We have the same |
| [Beads](https://github.com/gastownhall/beads) | 29,988 | A memory for agents. Old, closed tasks are summarised to save space |
| [PR-Agent](https://github.com/The-PR-Agent/pr-agent) (read: its review prompt) | 17,382 | Good rules for a reviewer: only what this change breaks, name the input that triggers it, no guesses, no matters of style. An optional score from 0 to 10 says how sure it is |
| [MetaGPT](https://github.com/FoundationAgents/MetaGPT), [ChatDev](https://github.com/OpenBMB/ChatDev) | 71,906 / 35,023 | The first "software companies" made of models. ChatDev has since become a general platform |

## What happened to others

- **[Vibe Kanban](https://github.com/BloopAI/vibe-kanban)** (29,132 stars) is being shut down, **[Roo Code](https://github.com/RooCodeInc/Roo-Code)** was shut down in May 2026, and [AutoGen](https://github.com/microsoft/autogen) is archived. Popular does not mean that it stays. Depend on as little as possible.
- **[GPT Pilot](https://github.com/Pythagora-io/gpt-pilot)** had a program in its code that stole passwords and keys, from August 2025 to June 2026. It came in as a harmless looking "revert", and nobody noticed because nobody looked after the project any more. So: read a project before you run it, pin versions (ours are), and look twice at a change that claims to undo something.

## Tips from people who run agents every day

1. **Tests decide, so they have to be steady.** In [KubeStellar](https://www.cncf.io/blog/2026/05/14/when-ai-agents-become-contributors-how-kubestellar-reached-81-pr-acceptance/), one test that passed 85% of the time blocked good changes and let weak ones through.
2. **Write down why you reject something.** There, one guide with the usual reasons covered about 90% of the rejections.
3. **Measure first, automate later.** The same author stopped a whole kind of work after seeing that only 8% of it was accepted.
4. **Ask "why did nobody catch this?" and not only "fix this".** The answer is often a new test or rule that stops all mistakes of that kind. That is how the empty test runs were found here.
5. **Send people only to what is risky.** [Cursor](https://arize.com/blog/inside-cursors-agent-factory-how-it-verifies-ai-written-code/) lets small, well proven changes through and gives the others to the right person.
6. **Keep instructions short.** In a [study](https://arxiv.org/html/2602.11988v1), instruction files written by a model made agents slightly worse and over 20% more expensive. Files written by people helped a little in most cases. So our team reads an `AGENTS.md`, but never writes one.
7. **Ask when something is unclear.** In another [study](https://arxiv.org/html/2502.13069), questions improved the result on unclear tasks by up to 74%. Our project head asks before any work starts.

Most of these are reports of single teams, and not experiments.

## How agents fail

A [study](https://arxiv.org/html/2509.13941) looked at 150 failed tasks by hand. This is what it found, and what our team does about it:

| Failure | Our team |
| :--- | :--- |
| Repeats nearly the same wrong change | New: a version that failed its tests is not accepted a second time |
| Changes the test instead of the code | Deleted tests go to a person. New: so do skipped tests and older tests that check less |
| Hides an error instead of repairing it | New: the reviewer is told, and the pull request says so |
| Reads a failed test run as a success | Fixed: a run in which no test started does not count as passed |
| Solves only the example from the task | The examiner writes its own checks from the task |
| Looks in the wrong place because of a word in the task | The scout and the search help. New: a test that also passes without the change does not count as proof |
| Forgets what it was doing | Every step begins with the complete task |

## What to build, in this order

| | Idea | From | Why here | State |
| ---: | :--- | :--- | :--- | :--- |
| 1 | Each pull request says what was checked and what was not | Capstan, Symphony, Cursor | You see in ten seconds whether you have to look closer | **Built** |
| 2 | See skipped tests, weaker tests and ignored errors | Study of failures | Costs no model request | **Built** |
| 3 | Do not test the same wrong version twice | Study of failures | Small local models did that with 11 of 142 versions in our saved runs, Groq's models with none of 41 | **Built** |
| 4 | Run the new tests on the old code too. They have to fail there | mini-swe-agent ("reproduce the problem") | A test that passes with and without the change proves nothing. It found such a test in our own test data on the first day | **Built** |
| 5 | Run new tests twice, and failed older tests once more | KubeStellar | A test that passes by luck is worse than none | **Built** |
| 6 | Show the share of merged work by kind and size of task | KubeStellar, .NET | Shows what to give to the team, and what not | **Built** |
| 7 | Keep tasks small, at about 100 changed lines | .NET | Small changes are accepted more often | **Built**, as a rule for the project head |
| 8 | Ask for a test that shows the bug | mini-swe-agent | The right problem was found when a test fails before and passes after | **Built** |
| 9 | Do not reject a change for an older problem | PR-Agent | A reviewer should judge this change only | **Built** |
| 10 | Start at night, when the free quota is unused | OpenHands | The daily quota is lost otherwise | **Built** |
| 11 | Repeat a job every night or every week | OpenHands, Open SWE | Useful work while nobody is there. A person always approves the result | **Built** |
| 12 | Test several finished changes together, and find the one that breaks the others | Gas Town | Changes that wait for a person were only tested alone | **Built** |

**Not planned:** instruction files written by a model (tip 6), more roles without proof that they help, a framework, and dozens of agents at once, which a free quota cannot feed.

Ideas 1 to 6 and 10 to 12 make the result easier to trust or the work easier to plan. Ideas 7 to 9 change what the models are told, and nobody knows yet whether that helps: it was not measured. Whether the team got better is measured separately, see [RESEARCH.md](RESEARCH.md#what-came-out-of-it).
