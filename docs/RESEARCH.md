# What others found out, and what the team took from it

On 1 January 2027 the whole team solved 9 of the 16 tasks of the [scoreboard](SCOREBOARD.md), and one of its models alone solved 11. That was the reason to look at how others build such systems. This page lists what was taken over, what was not, and why.

Most papers were read as abstracts and summaries, not from the first to the last page. Their numbers come from other models and other tasks, so they are a reason to try something and no promise that it works here.

## Taken over

| Finding | Source | In this project |
| :--- | :--- | :--- |
| Checks written from the specification alone find mistakes that the writer's own tests share | [Specification grounding](https://arxiv.org/abs/2607.06636), [AgentCoder](https://arxiv.org/html/2312.13010v3), [tests that copy faulty code](https://arxiv.org/pdf/2409.09464v1.pdf) | The examiner sees the task and the old files, never the change |
| Generated tests are often wrong themselves, mostly in the expected value | [Wrong expected values](https://arxiv.org/pdf/2404.10304), [CoCoEvo](https://arxiv.org/html/2502.10802) | The arbiter must quote the sentence of the task that demands it, and a program looks whether it is there. The bug analyst is told which tests are new |
| Models reject correct code too often when they review it | [Overcorrection](https://arxiv.org/abs/2603.00539), [LLMs as judges of code](https://arxiv.org/html/2508.12358v1) | The reviewer shows the mistake with a test, and that test is run |
| An independent critic helps most when it shows a failing example that can be run | [Rethinking Verification](https://arxiv.org/abs/2610.34577), [Refute-or-Promote](https://arxiv.org/pdf/2604.19049) | The same step |
| Repairs lose most of their effect after two or three tries, and a fresh start helps | [Debugging decay](https://arxiv.org/abs/2506.18403v2) | The fourth attempt starts from the original files |
| Refusing a broken edit at once saves later rounds | [SWE-agent](https://arxiv.org/pdf/2405.15793), [Aider on linting](https://aider.chat/2024/05/22/linting.html) | Answers are checked before a file is written, JavaScript is parsed, and known mechanical mistakes are corrected without a model |
| One writer at a time, and a reviewer with a clean view | [Cognition](https://cognition.ai/blog/multi-agents-working), [Anthropic](https://www.anthropic.com/research/building-effective-agents) | That is how the team worked already, and it stays that way |
| gpt-oss can think until nothing is left for the answer | [A report from the OpenAI forum](https://community.openai.com/t/silent-empty-generations-from-gpt-oss-120b-how-i-tracked-it-down/1395617), [Groq's documentation](https://console.groq.com/docs/reasoning.md) | The same question again at once, with little thinking |
| gpt-oss calls tools that do not exist | [Groq's forum](https://community.groq.com/t/gpt-oss-20b-calling-tools-unasked/650) | The same question again at once, with a word about it |

## Left out

- **More agents.** Studies of [why teams fail](https://arxiv.org/abs/2503.13657v3) and of [small models as agents](https://arxiv.org/pdf/2611.12079) show that a simple team can be worse than one direct answer. Our 9 against 11 says the same. So each new role has to prove itself on the [practice tasks](SCOREBOARD.md#practice-tasks).
- **Many candidates and a vote.** [It helps](https://arxiv.org/abs/2207.10397v2), but costs several times the requests, and models can [agree on the same wrong answer](https://arxiv.org/html/2510.21513). With 100 free requests a day and model there is no room for it.
- **A checklist for the reviewer.** More detailed instructions made [false rejections more frequent](https://arxiv.org/abs/2603.00539), not less.
- **A language server or an index of the code.** In a [small study](https://arxiv.org/pdf/2608.13568) it helped in a noisy repository and made no difference in a clean one. The outline and the search that the team has are enough for small projects.
- **A framework for agents.** The state machine here is a few hundred lines and fits its database. A framework would replace the part that already works.
- **Training a model of our own to write code.** Even a [frugal attempt](https://arxiv.org/html/2601.20789v2) took about 40 days of a strong graphics card. The small model that was trained here picks other models, and [it lost its exam](PICKER.md).

## What came out of it

Measured on the 12 [practice tasks](SCOREBOARD.md#practice-tasks) on 1 January 2027, one try each:

| Team | Models | Solved | Merged although wrong |
| :--- | :--- | :--- | :--- |
| Before these changes | Groq's free models | 4 of the 6 that were tried, then the tokens of the day were used up | 1 |
| Before these changes | Models with 3 to 8 billion parameters on a laptop | 0 of 12 | 0 |
| With the checks above | The same laptop models | 0 of 12 | 0 |
| With forgotten imports put right as well | The same laptop models | 0 of 12 | 1 |

**So no gain is proven.** The laptop models are too weak to show a difference, and the new version has not been measured with Groq's models yet. What the runs did show were mistakes in the team itself:

- Most repairs went into tests that could not run, because a name was not loaded. A program adds these lines now. Such errors were rare in the last run, and the failures that stayed are mostly wrong results.
- Node's test runner ends with 0 when a group of tests breaks before its first test. The team took that for "all tests passed" and merged a wrong change, the one in the last row. That hole was in the version before as well. It was closed after the last run, and tests now cover it.
