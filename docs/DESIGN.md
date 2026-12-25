# How the team works

The orchestrator runs a software team made of free language models. This page explains the decisions behind it.

## The idea

No single free plan is enough to build software. Each one allows a limited number of requests a day, and the limits are different everywhere. Several together go a long way, if two things are true:

1. **The work is split by difficulty and by role.** Finding a file does not need the strongest model. Writing a hard change does.
2. **Nobody is trusted.** Free models make mistakes. Code counts only when the tests pass and a model from another family has read the change.

## The team

| Role | What it does | Model |
|---|---|---|
| Project head | Splits a feature into tasks, with order, difficulty and specialist | strong |
| Scout | Picks the files a task needs | small |
| Frontend, backend, database, cloud, general developer | Writes the change and its tests | small for difficulty 1 and 2 (junior), strong for 3 to 5 (senior) |
| Technical writer | README files and guides | small |
| Test engineer | Writes tests when the developer delivered none | strong, other family than the developer |
| Code reviewer | Compares the change with the task | strong, other family than the developer |
| Security reviewer | Second look when a change touches logins, keys, payments or queries | strong, other family than the developer |
| Bug analyst | Finds the cause when tests fail. After a rejected review the reviewer has already named it | strong, other family than the developer |
| Bug fixer | Repairs the change, with the analysis at hand | strong, another model than the one that failed |
| Watchdog | Looks for a common cause when several tasks of a project fail | small |

A role is a set of instructions plus a list of preferred model families ([core/team.py](../core/team.py)). It is not a process of its own. A role costs something only while it is being asked.

## Why the project head does not eat the quota

In many multi-agent systems a "manager" model reads every message and decides every step. That makes the manager the most expensive part. Here the head is asked **once per feature**. It sees the names of the files and functions, at most about 10,000 characters, and never the code itself.

Everything a manager would normally do between the steps is ordinary code and costs no tokens: choosing the next task, waiting for dependencies, counting attempts, picking a model, running tests, deciding whether to merge.

Each step also gets only what it needs. A developer sees the chosen files, not the conversation of the others. A reviewer sees the task and the diff. If a request does not say what should change, the head asks a question instead of inventing work.

The original request travels with every task, because a head that forgets a condition would otherwise go unnoticed.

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
   code review by another family ─── rejected ───────┤
      │                                              │
   (security review, if sensitive) ── rejected ──────┘
      │
   fetch the latest main branch, test again if it moved
      │
   pull request ─ merge, or ask a person
```

There are up to 4 attempts (`SWARM_MAX_ATTEMPTS`), and each new attempt goes to a different model first. After that the task stops and shows what went wrong.

A person decides in these cases, even if everything passed:

- automatic merging is switched off
- no second model family was available for the review
- the change deletes a test file or touches `.github`
- the change is too long for the reviewer to see all of it
- somebody else's change conflicts with this one

## Choosing a model

[core/router.py](../core/router.py) answers one question: who gets this call?

**Discover.** Every provider lists its models. The router reads those lists instead of keeping names in the code, because free models disappear within months. Paid models are never used on OpenRouter: only names ending in `:free` count.

**Filter.** Models that cannot take the prompt drop out, and so do models that rest after an error, and for reviews the family that wrote the code.

**Rank.** The score of a model is the sum of:

- a rough guess about its family (0 to 10)
- up to 4 points up or down for measured results: how often its code passed the tests and the review. This counts fully after 8 tries
- 1.2 points if the role prefers this family
- minus up to 6 points as today's free quota is used up, and a little for every call in the last minute

The preferences differ per role on purpose, so the quotas of all providers are used side by side. They are not a benchmark. Results outweigh them soon.

**Fall back.** When a call fails, a model of another provider gets it, because models of one provider often fail together. A limit puts the model to rest for as long as the provider says. A provider that lets a request hang is asked last for 15 minutes. A refused key puts the whole provider to rest. When every model rests, the task waits and comes back by itself.

The quotas in the code are estimates that only spread the work. The real limit is whatever the provider answers.

## Editing code safely

Models answer with small search-and-replace blocks, or with whole new files ([core/edits.py](../core/edits.py)). All blocks are checked before the first file changes. An answer is refused, with the reason, when

- the text to replace is missing or appears more than once
- it would overwrite a file the model has not seen
- a path leaves the repository or points into `.git`
- the answer was cut off
- a test file would end up with fewer tests than before the task
- a search-and-replace marker would be left in the file
- a documentation task would change code

## Nothing gets lost

The state lives in PostgreSQL, not in memory.

- The GitHub token is checked for write access before any model is asked.
- A worker claims a task with a random token and renews the claim while it works. If the server dies, the claim runs out and the task goes back to the queue. After three lost runs it is marked as failed.
- Every later write checks that token. A worker that lost its task, for example because you cancelled it, cannot merge any more.
- One repository is worked on by one worker at a time, so tasks do not collide.
- Documentation always waits for the code of the same plan, and separate test tasks are dropped from a plan with code, because each developer already writes tests. Both are enforced in code, whatever the project head wrote.
- A task can depend on several others. It becomes ready when the last of them is done, also when two finish at the same moment.
- Every step is stored as an event. The task page in the control room is that list.
- Database changes run at startup, once each, under a lock.

## Live updates

The browser asks "has anything changed since version 41?" and the server holds the answer back until something has, for at most 15 seconds. This works through every proxy and needs no extra service.

## Limits

- Free models do not match the best paid ones on hard tasks. Small, well described tasks work best.
- The tests of a repository run on the server, in a copy without `.git` and without the server's environment variables. That is **not a sandbox**. Run the server in a container, and use it for repositories you trust.
- Some free plans may train on what you send. Do not use them on private code without reading their terms.
- Version numbers, quotas and results live in one server process. Run one instance.
