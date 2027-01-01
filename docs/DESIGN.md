# How the team works

The orchestrator runs a software team made of free language models. This page explains the decisions behind it.

## The idea

No single free plan is enough to build software. Each one allows a limited number of requests a day, and the limits are different everywhere. Several together go a long way, if two things are true:

1. **The work is split by difficulty and by role.** Finding a file does not need the strongest model. Writing a hard change does.
2. **Nobody is trusted.** Free models make mistakes. Code counts only when the tests pass and a model from another family has read the change.

## The team

| Role | What it does | Model |
|---|---|---|
| Project head | Talks a feature over with you and splits it into tasks, with order, difficulty and specialist | strong |
| Scout | Picks the files a task needs | small |
| Frontend, backend, database, cloud, general developer | Writes the change and its tests | small for difficulty 1 and 2 (junior), strong for 3 to 5 (senior) |
| Technical writer | README files and guides | small |
| Test engineer | Writes tests when the developer delivered none | strong, other family than the developer |
| Examiner | Writes checks from the task alone, without seeing the change | strong, other family than the developer if there is one |
| Arbiter | Decides whether a failed check is right, also without seeing the change | strong, other family than the examiner if there is one |
| Code reviewer | Compares the change with the task | strong, other family than the developer |
| Security reviewer | Second look when a change touches logins, keys, payments or queries | strong, other family than the developer |
| Bug analyst | Finds the cause when tests fail. After a rejected review the reviewer has already named it | strong, other family than the developer |
| Bug fixer | Repairs the change, with the analysis at hand | strong, another model than the one that failed |
| Watchdog | Looks for a common cause when several tasks of a project fail | small |

A role is a set of instructions plus a list of preferred model families ([core/team.py](../core/team.py)). It is not a process of its own. A role costs something only while it is being asked.

## Why the project head does not eat the quota

In many multi-agent systems a "manager" model reads every message and decides every step. That makes the manager the most expensive part. Here the head is asked **once per message you send it**, and never again after you approve the plan. It sees the names of the files and functions, at most about 6,000 characters, and never the code itself.

Everything a manager would normally do between the steps is ordinary code and costs no tokens: choosing the next task, waiting for dependencies, counting attempts, picking a model, running tests, deciding whether to merge.

Each step also gets only what it needs. A developer sees the chosen files, not the conversation of the others. A reviewer sees the task and the diff.

The original request and your answers travel with every task, because a head that forgets a condition would otherwise go unnoticed.

## Talking to the project head

A plan starts as a conversation ([core/plans.py](../core/plans.py)). If a request does not say what should change, the head asks a question instead of inventing work. After three questions it has to plan and name its assumptions. The result is a **draft**. Tasks exist only after you approve it, so no developer uses any quota before that.

```
your message ─► head thinks ─► question ─► your answer ─┐
                    ▲     └──► draft ─► you edit it     │
                    │            │   └► you ask for a change
                    └────────────┼──────────────────────┘
                                 ▼
                              approve ─► tasks on the board
```

**Editing by hand costs nothing.** You can edit, add, remove and reorder tasks without a model call. If you remove a task in the middle, whatever waited for it waits for its predecessors instead. A task never moves in front of one it builds on, and circles are refused.

**The head answers with differences.** Asked for a change, it names only the tasks that are new, changed or removed, and ordinary code merges them into the draft. This is shorter than a whole new plan, and the head cannot lose tasks that you edited. The line "Added, Changed, Removed" is worked out by comparing the two drafts, not taken from what the model claims.

**Each turn is small.** The head gets the outline, the current draft, the first request and as much of the newest exchange as fits into 4,000 characters. The outline is kept with the plan for an hour, so the repository is not cloned for every message.

**Late answers do no harm.** While the head thinks, the plan holds a random token, and only an answer with this token is saved. If the server restarts in the middle of a turn, the new server repeats the turn under a new token. An answer from the old one then counts for nothing. The same happens when you press Stop.

**You approve what you see.** Every change of the draft raises its version number. Editing and approving name the version on the screen, so an old browser tab cannot overwrite or approve something you have not seen. All tasks are created in one transaction, once, even after a double click.

Coding tools use the MCP tool `plan_feature`, which still plans and creates the tasks in one step. If the request is unclear, it returns the question.

## From a task to a merge

```
claim the task ─ clone ─ check that the branch is healthy
      │
   scout picks files
      │
   developer writes the change ◄─────────────── bug fixer ◄── bug analyst
      │                                              ▲
   (test engineer, if there are no tests)            │
      │                                              │
   run the tests ───────────── failed ───────────────┤
      │                                              │
   checks by an examiner ─── demanded, failed ───────┤
      │                                              │
   code review by another family ─── rejected ───────┤
      │                                              │
   (security review, if sensitive) ── rejected ──────┤
      │                                              │
   test again if the main branch moved ── failed ────┤
      │                                              │
   pull request, GitHub's own checks ── failed ──────┘
      │
   merge, or ask a person
```

There are up to 4 attempts (`SWARM_MAX_ATTEMPTS`), and each new attempt goes to a different model first. After that the task stops and shows what went wrong.

**The examiner.** The writer's own tests share the writer's mistakes, and a reviewer who reads wrong code tends to believe it. So a model that sees only the task and the project as it was before lists all rules of the task and writes up to 15 small checks ([core/examiner.py](../core/examiner.py)). How it is asked was [measured with planted mistakes](RESEARCH.md#the-words-for-the-examiner-measured-on-their-own). Such checks can be wrong as well, mostly in their expected value. A failed one counts only when an arbiter, which does not see the change either, names the sentence of the task that demands it, and that sentence has to be in the task word for word. Only an error like `AttributeError` counts without the arbiter, because no task demands one. The checks are written once, run again after every repair, and do not become part of the change. `SWARM_EXAMINER=0` turns this off.

**The writer's own tests are no judge.** When only new tests of the change fail, the arbiter compares them with the task first. If the task has no sentence that demands what they expect, the bug fixer is told to correct the tests. Otherwise correct code would be bent until it fits a wrong test.

**A rejection needs a proof.** Studies found that models reject correct code too often, and more so the longer they explain. So a reviewer who rejects a change also writes a small test that shows the mistake, and the program runs it. If it fails, and the arbiter finds the sentence of the task that demands it, the bug fixer gets the test and its output. If it passes, or asks for something the task does not say, that reason is refuted and the reviewer decides once more. A reviewer who cannot show the mistake with a test may still reject.

**Starting again.** A model that repairs its own idea goes in circles after a few tries. When the version after the third attempt still fails, the fourth begins with the original files and knows only what was wrong. If that brings nothing, the version before it stays as the starting point for a person.

**What needs no model.** Some mistakes repeat, and a program sees them at once ([core/conventions.py](../core/conventions.py)). A JavaScript test that uses `describe` without loading it gets the missing line. A repair that would turn a file with `module.exports` into an ES module is refused, unless the task is about that, because everything that uses the file would break while its own test passes. And up to 2 answers that nobody can read do not count as attempts.

**Shortcuts.** A change can pass its tests because a test was switched off. A program looks for that as well ([core/evidence.py](../core/evidence.py)). Newly skipped tests go back to the bug fixer, and when they stay, a person decides. The reviewer is told when the change catches every error and ignores it. And a version that is the same as one that failed its tests before is refused, so that it does not use up another test run.

**Tests that prove nothing.** When everything passes, the new tests also run on the code from before the change. If they pass there too, they do not show that the change works. Then they do not count as tests of it, and when no independent check passed either, the test engineer is asked once for a test that fails without the change.

**Lines that nobody ran.** Tests can be green because nobody tried the new part. So while they run, Python and Node write down which lines they came through ([core/reached.py](../core/reached.py)). The pull request names the new lines that no test reached. The reviewer gets them as well, with the request to follow them step by step. When most of the new lines never ran, the test engineer is asked once for tests that reach them. Nothing has to be installed in the project for that. Python tests got about 13% slower in a trial. Node gets a second run for it, because taking notes can more than double the time of a loop, and a test that measures time would fail. When the notes cannot be read, the pull request claims nothing.

**New packages.** Models sometimes invent the name of a package, and thieves register such names. So before anything is installed, a program asks the public lists about each package that a change adds ([core/packages.py](../core/packages.py)): PyPI or npm, [deps.dev](https://deps.dev) and [OSV](https://osv.dev). One that does not exist, is known as malware, is younger than 30 days or comes from an address of its own is refused, and so is a version with a known weakness when a newer one has none. Versions of the last 7 days are left out as long as an older one fits. Only the name and the version of a package leave the server.

**Unsteady tests.** New tests run twice, each time with fresh files. If the second run fails, the bug fixer hears that they depend on time, chance or order. When only older tests fail, everything runs a second time. If it passes then, nobody can say whether the change is the reason, so a person decides. Neither happens when the first run took longer than a minute.

**What the pull request says.** It lists the tests, the independent checks, the reviews and how many versions were written. Below that, under "Look at this yourself", stands what nobody checked.

A person decides in these cases, even if everything passed:

- automatic merging is switched off
- nothing tests what the change does: it has no test, or only tests that also pass without it, and no independent check passed
- an older test failed and then passed on the same code
- most of the independent checks fail, although the arbiter thinks that the checks are wrong
- no second model family was available for the review, also after waiting for one
- the change adds packages of other people
- the change deletes a test file, skips tests, makes an older test file check less, or touches `.github`
- the change is too long for the reviewer to see all of it
- somebody asked for a change, and should see the result
- the task comes from a job that repeats
- the plan began with an issue by somebody who cannot write to the repository
- GitHub's checks are not finished after 20 minutes, the token may not see them, or one of them fails without this change as well
- GitHub refuses the merge, for example because the branch is protected

## People and the team in one repository

Tests, reviews and checks take minutes, and in that time anything can happen on GitHub. Two rules cover it: **only what was tested is merged**, and **what a person does counts more**. The team looks at the pull request again right before it pushes and right before it merges.

| What happens in the meantime | What the team does |
|---|---|
| The main branch moves | It puts the change on top, runs the tests and waits for the checks again. If that never ends, a person decides |
| Somebody changes the same lines | It makes the change again on the newest code, with the old version as a model. The result is tested and reviewed like any other |
| You merge the pull request | The task is done |
| You close it | The task is cancelled |
| You push to it | It stops and leaves your commit alone. The task waits for you, and goes on from your version if you ask for something |
| You request changes in a review | The pull request gets a new version. This works from the task page as well |

Asking for something never leaves you with less than you had: if the team cannot do it, the version from before stays.

Only people who can write to the repository give orders. In a public repository anybody can comment, so strangers and bots are ignored. A friendly word is not an order either. These are: requested changes, notes on lines of the code, and text that begins with `/team`.

**Starting later.** You can approve a plan now and let the team begin at night, when nobody else uses the free limits of the models. Until then the tasks hold up no others, and "Start now" on the task page ends the waiting. It can be at most two days, because the server stays awake for waiting tasks.

**Jobs that repeat.** A single task can come back every night or every week, for example "write a test for the code that has the fewest" ([core/repeats.py](../core/repeats.py)). Nobody reads the task again before it starts, so its result is never merged without you. And it does not come back while an earlier result is still open, so nothing piles up. One limit: a free server sleeps without visitors. It stays awake when the next job is at most 12 hours away. Otherwise the job starts when the server wakes up again.

**Finished changes together.** Each pull request is tested alone. When two or more wait for you in one repository, the board offers to test them together ([core/together.py](../core/together.py)). All of them are merged in a temporary folder and tested once. If that fails, the program halves the list until it has the one that breaks the others, which needs far fewer runs than trying each pair. "Merge" then takes exactly those commits that passed, and refuses when a pull request or the default branch changed since. No model is asked. What the team merges by itself does not need this, because there each change is tested again on the newest code.

**What works out.** The Scores page shows how many finished tasks were merged, by kind and by size of the change ([core/results.py](../core/results.py)). The size is known for tasks since January 2027.

What you corrected once is shown to the developers of later tasks in the same project, so you do not have to say it twice.

## Starting with an issue

A plan can begin with an issue on GitHub. You choose it on the page or paste its address. The project head then reads the text as it appears on GitHub's page, so words that are hidden in its source do not reach the models. The comments of its author and of people who can write to the repository are added. The last pull request of the plan closes the issue.

Anybody can open an issue in a public repository, and it could contain orders for the models. So what a stranger wrote is marked as theirs, and what the team builds from it is never merged without you.

## Choosing a model

[core/router.py](../core/router.py) answers one question: who gets this call?

**Discover.** Every provider lists its models. The router reads those lists instead of keeping names in the code, because free models disappear within months. Paid models are never used on OpenRouter: only names ending in `:free` count. Z.ai is the exception: its list leaves out its two free models, so these are known by name.

**Filter.** Models that cannot take the prompt drop out, and so do models that rest after an error, and for reviews the family that wrote the code.

**Keep the smallest away from decisions.** Models under about 10 billion parameters can find files. They never review, because a merge depends on what the reviewer says, and they agree with almost everything. They write a difficult change only when no better model has quota left.

**Rank.** The score of a model is the sum of:

- a rough guess about its family (0 to 10)
- up to 4 points up or down for measured results: how often its code passed the tests and the review. This counts fully after 8 tries
- 1.2 points if the role prefers this family
- minus up to 6 points as today's free quota is used up, and a little for every call in the last minute

The preferences differ per role on purpose, so the quotas of all providers are used side by side. They are not a benchmark. Results outweigh them soon.

**Fall back.** When a call fails, a model of another provider gets it, because models of one provider often fail together. A limit puts the model to rest for as long as the provider says. A provider that lets a request hang is asked last for 15 minutes. A refused key puts the whole provider to rest.

**Short answers.** Some free plans also limit the answer, such as Groq with 1,000 answer tokens a minute for its Qwen model. Nobody says so before the first refusal. The call is then repeated at once with less room when that is enough, as it is for a review or an analysis. Code goes to another model. The router remembers the limit until the next start.

**Too much thinking.** Some models think before they answer, and both share one limit. On a hard task nothing may be left for the answer. Resting does not help then, so the model is asked again at once with less thinking.

**Wait.** Many free plans have limits per minute. When every model rests for less than 90 seconds, the call simply waits, because starting the task again would cost more. Otherwise the task goes back to the queue, and returns when there is a model with quota for a request of that size.

**Ask a second one.** Free models are sometimes so busy that they say nothing for a long time. If there is no answer after 20 seconds, a model of another provider gets the same call, and the first good answer wins. There are never more than two at once. Both count towards the quota. The slower call runs to its end in the background, so its tokens or its time-out are recorded, and the router learns which provider hangs. The price is that a slow but healthy model sometimes costs two requests instead of one.

The quotas in the code are estimates that only spread the work. The real limit is whatever the provider answers.

## Coding tools on your computer

A task can also be written by a coding tool such as OpenCode, on a computer that somebody connected. [RUNNER.md](RUNNER.md)
describes how to use it. The decisions behind it:

- **The computer asks, the server never calls.** A home computer has no public address, and needs none this way. The runner
  waits in a request of up to 20 seconds, so a job starts at once.
- **A tool replaces one step, the writing.** Everything that makes a change trustworthy stays on the server: the rules for
  edits, the tests, the review by another family of models, and the GitHub token.
- **Any failure ends in the old way.** No computer, no quota, a broken connection or a timeout: the free models write
  instead, and the task loses no attempt. So the runner can be switched off at any time.
- **Jobs live in memory.** They belong to a run that lives in memory, too. After a restart the task goes back to the queue.
- **Every job is logged like a model call**, with the tool as the provider, so tools and models can be compared later.

The queue is in `core/agents.py`, its addresses in `api/runner.py`, and the program for the computer in `runner/`.

## Editing code safely

Models answer with small search-and-replace blocks, or with whole new files ([core/edits.py](../core/edits.py)). All blocks are checked before the first file changes. An answer is refused, with the reason, when

- the text to replace is missing or appears more than once
- it would overwrite a file the model has not seen, or of which it saw only parts
- a path leaves the repository or points into `.git`
- the answer was cut off
- a test file would end up with fewer tests than before the task
- a search-and-replace marker would be left in the file
- a documentation task would change code

Small models often solve the task and miss the form: they answer with a diff, forget the last line of a block, put the file name in the line above, or write a README whose own code blocks end the answer too early. Such answers are understood as long as there is only one way to read them, because asking again costs quota. When a model corrects itself in the same answer, its last version counts, unless a change that only the earlier version makes would be lost.

Every task of a plan names the tasks of the colleagues and their files. When a small model only read that other tasks exist, it did the whole request half of the time.

**Long files** do not fit into the prompt of a free model, so they are cut to the parts that matter ([core/repo_map.py](../core/repo_map.py)): the beginning, the functions that match the words of the task, and the lines that an error message names. A marked line stands for each gap and says what is in it. Before a developer writes, it can ask twice for other lines, other files, or the places where a word appears.

A repository can explain itself in an `AGENTS.md`, `CLAUDE.md` or `CONTRIBUTING.md`. The developers read it with every task.

## Nothing gets lost

The state lives in PostgreSQL, not in memory.

- Free quotas run out in the middle of a task, and a free server restarts when it likes. What the models wrote until then is paid for. So a run saves its work after every step ([core/progress.py](../core/progress.py)): the changed files, who wrote them, what is wrong with them and who has tried. The next run goes on from there, also when the main branch has moved.
- A finished change waits for a reviewer when all of them are out of quota. After five times a person decides.
- When GitHub does not answer, the request is repeated. If that does not help, the task waits. It does not fail, and it does not start over: only a clear "there is no such branch" counts as an answer about the work.
- The GitHub token is checked for write access before any model is asked.
- A worker claims a task with a random token and renews the claim while it works. If the server dies, the claim runs out and the task goes back to the queue. After three lost runs it is marked as failed.
- Every later write checks that token. A worker that lost its task, for example because you cancelled it, cannot merge any more.
- Two tasks of one repository are worked on at the same time only when they change different files. The project head names the files in the plan, and what a run really changes is added as soon as it is known. Without that knowledge a task works alone, and no task overtakes an older one that changes the same files. Merges happen one after the other, and the second change is tested again on top of the first.
- Waiting for models takes the most time, so that is what two tasks do side by side. Installing packages and running tests takes turns, because a free server has 512 MB of memory and a tenth of a processor.
- Documentation always waits for the code of the same plan, and separate test tasks are dropped from a plan with code, because each developer already writes tests. Both are enforced in code, whatever the project head wrote. What you change in a draft yourself stands.
- Conversations and drafts are stored too, and survive a restart.
- A task can depend on several others. It becomes ready when the last of them is done, also when two finish at the same moment.
- Every step is stored as an event. The task page in the control room is that list.
- Database changes run at startup, once each, under a lock.
- Every query names its columns instead of `*`. Neon's connection pooler remembers queries by their text, also when the server restarts, and after a new column PostgreSQL refuses to run a remembered `SELECT *`. That took the live board down once, so the tests have a stand-in for the pooler.

## Live updates

The browser asks "has anything changed since version 41?" and the server holds the answer back until something has, for at most 15 seconds. This works through every proxy and needs no extra service.

## Limits

- Free models do not match the best paid ones on hard tasks. Small, well described tasks work best.
- The tests of a repository run on the server, in a copy without `.git` and without the server's environment variables. A clean environment alone is not enough: on Linux, programs of the same user can read each other's environment through `/proc`, and a test could read the server's `.env` or change its pages. An experiment showed both. So every such program starts behind a lock of the Linux kernel, Landlock (`core/cage.py`): it can read the tools it needs, change its own copy of the repository, and nothing else. It works without special rights, also on Render's free plan, and costs about 0.3 seconds per command. The network is still shared, so use the team for repositories you trust. [SECURITY.md](../SECURITY.md) has the whole picture.
- Some free plans may train on what you send. Do not use them on private code without reading their terms.
- Version numbers, quotas and results live in one server process. Run one instance.
