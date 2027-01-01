# Open-source projects for every part of this one

Written on 1 January 2027. Here are 271 projects in 13 areas: what each of them does well, and whether it is worth using here. [SIMILAR_PROJECTS.md](SIMILAR_PROJECTS.md) looks closer at the ones that resemble this project most, and [RESEARCH.md](RESEARCH.md) at studies.

**How far you can trust this page.** Stars and licenses come from GitHub on that day, and "see there" means that GitHub did not recognise the license. The README of 41 projects was read from start to end, and of the others the beginning. What a project says about itself is its own claim. Only programs marked with "Ran on us" were started here.

**Whose code is it?** Nothing was copied from these projects. What is marked with "Built" was written anew for this one.

| Mark | Meaning | How many |
| :--- | :--- | ---: |
| In use | Part of this project, or of its tools | 11 |
| Built | The idea was good, and this project can do it now | 16 |
| Have it | This project can do the same already | 21 |
| Ran on us | A program that checked this project | 22 |
| Worth it | One step that only the owner can take | 3 |
| Partly | A piece of the idea is here | 5 |
| For later | Good, but something else comes first | 54 |
| No | Does not fit: needs a server of its own, a paid model or many requests, or does what another one does here | 134 |

The remaining 5 are the one that was taken out (LiteLLM) and four lists of free models.

## What was built from it

| New here | Where the idea comes from |
| :--- | :--- |
| **A client of our own for language models** ([core/chat.py](../core/chat.py)) instead of LiteLLM, of which two releases stole keys in March 2026. After its start, the server needs 123 MB of memory instead of 254, and 81 packages instead of 109 | The list behind OSV-Scanner |
| **A look at every new package before it is installed** ([core/packages.py](../core/packages.py)), because models invent names and thieves register them | old-coder, OSV-Scanner |
| **Lines that no test reached** stand in the pull request ([core/reached.py](../core/reached.py)) | farol, coverage.py |
| **An exam for the examiner** ([bench/exam.py](../bench/exam.py)). With new words, its checks notice 85% instead of 75% of the planted mistakes, in tasks that were not used to find these words. [How it was measured](RESEARCH.md#the-words-for-the-examiner-measured-on-their-own) | mutmut, SkillOpt, promptfoo |
| **A lock around the tests of generated code** ([core/cage.py](../core/cage.py)) | landrun |
| **"Is everything safe?"** on the Keys page, and [SECURITY.md](../SECURITY.md) | OSV-Scanner, Scorecard |
| **A stricter rule for the browser.** Our pages load nothing from other websites any more, not even the typeface | ZAP |

## What the programs found here

They ran on the code of 1 January 2027. The attacks went only against copies on a laptop, with invented data and without a way to the internet.

| Program | What it does | Result |
| :--- | :--- | :--- |
| Gitleaks, TruffleHog | Search for keys in all 115 saved versions of the code | None |
| OSV-Scanner, Trivy | Compare the packages with lists of known weaknesses | Before: 100 by Trivy's count, 3 of them critical and 28 high, mostly in packages that had not been updated for a while. **Now: none in 81 packages** |
| ZAP | Attacks a running copy, once as a stranger and once signed in | No way in. Its text `<script>alert(1);</script>` was saved as a name and shown as text. Three remarks: inline styles and the typeface from Google (**changed**), and the simple password of the status page (accepted, because it is sent encrypted and wrong tries are limited) |
| Nuclei | Tries out about 11,700 known holes | 19,670 requests to each of the two copies, no hole. Two rules for browsers were **added** |
| Schemathesis | Sends strange values to every address | **21 addresses answered with an internal error.** They refuse such values clearly now. After that: 1,909 requests without an error |
| Semgrep, Bandit, ESLint's security rules | Look for dangerous patterns | 8 remarks by Semgrep and none of high weight by Bandit. Each was looked at, and none is a hole. Two concern the file for GitHub's tests, see below |
| zizmor, actionlint, Hadolint | Check the files for GitHub's tests and for containers | **Open:** the file for the tests should give fewer rights and name the exact version of two helpers. Only the owner can change this file |
| Scorecard | Gives points for good habits | 2.8 of 10 before this work. It misses a license, a protected main branch and reviews by a second person |
| Ruff, ty, Vulture, aislop, jscpd | Look for mistakes, forgotten code and copies in Python | Nearly only style. Two packages of the [trainer](PICKER.md) were used but not listed (**added**). 0.5% of the code is there twice |
| Oxlint, Stylelint | The same for JavaScript and CSS | No mistakes. 72 remarks about the order of rules in the styles |
| axe-core | Checks all pages for people who cannot see or use a mouse, wide and narrow, light and dark | No problems |
| Lighthouse | Measures the first page on a computer | Speed 82, access 100, search engines 90 of 100. The missing description was **added** |
| oha | Sends many visitors at once | On a copy with the limits of the live server (0.15 processor, 512 MB), 10 at once get the board after 0.5 seconds, and 50 at once after 3.4. No request failed |
| MCP Inspector | Uses this server like a coding tool does | All 12 tools work, and without a key none does. Their values had no explanation (**added**), and a long list left out the newest tasks instead of the oldest (**repaired**) |
| squawk | Looks for changes of the database that block a running page | Only advice for very large tables |
| lychee | Opens every link in the documents | All 103 work |

Programs without a row in the tables below: [actionlint](https://github.com/rhysd/actionlint), [ESLint](https://github.com/eslint/eslint), [jscpd](https://github.com/kucherenko/jscpd), [lychee](https://github.com/lycheeverse/lychee) and [Stylelint](https://github.com/stylelint/stylelint).

## Worth it, but only the owner can do it

1. **[Dependabot](https://github.com/dependabot/dependabot-core) alerts and [CodeQL](https://github.com/github/codeql).** Free for public repositories, one switch each in the settings of the repository, under "Advanced Security". GitHub then reports a weak package or a dangerous line by itself.
2. **[Upptime](https://github.com/upptime/upptime).** GitHub's machines look every few minutes whether the server answers, and open an issue when it does not. It needs a small repository of its own. The board was down once without anybody being told, so this gap is real.

## For later, in this order

1. **No internet for tests that do not need it** (sandlock, fence, sandbox-runtime). This is the largest gap that is left, see [SECURITY.md](../SECURITY.md#what-does-not-protect-them).
2. **"Who else uses this?" for the reviewer** (code-review-graph, codebase-memory-mcp, jedi). It sees the change, but not the places that the change could break.
3. **An exam for the reviewer** (ReviewBench), like the one for the examiner. Only then can its words get better.
4. **Invented inputs for the examiner's checks** (Hypothesis, fast-check): hundreds of values instead of the few that a model thinks of.
5. **Only the failed tests for the bug fixer** (rtk), and not simply the end of the output.

## The projects

### Planning and working together

The board, the plan, and several models on one project.

| Project | Stars | License | What it does well | And here? |
| :--- | ---: | :--- | :--- | :--- |
| [adk-python](https://github.com/google/adk-python) | 22,903 | Apache-2.0 | Ready parts for tools, memory and tests of agents | No: a framework would replace the part that already works |
| [camel](https://github.com/camel-ai/camel) | 18,178 | Apache-2.0 | Studies how very large groups of agents behave | No: studies warn against more agents without a proof |
| [MetaGPT](https://github.com/FoundationAgents/MetaGPT) | 71,908 | MIT | The first "software company" of models. Each role hands over a document | No: no change since January 2026 |
| [ChatDev](https://github.com/OpenBMB/ChatDev) | 35,024 | Apache-2.0 | You draw a team as a picture, without code | No: our team is fixed on purpose |
| [crewAI](https://github.com/crewAIInc/crewAI) | 62,463 | MIT | Roles and steps for any kind of work in a few lines | No: a framework |
| [langgraph](https://github.com/langchain-ai/langgraph) | 47,095 | MIT | Any graph of steps, saved after each one | **Have it**: our steps are saved in PostgreSQL |
| [agno](https://github.com/agno-agi/agno) | 43,673 | Apache-2.0 | Watches GitHub and Slack, and starts work by itself | Partly: a GitHub issue can start a plan here, but a person has to choose it |
| [openai-agents-python](https://github.com/openai/openai-agents-python) | 31,735 | MIT | Small and well explained. Agents hand work to each other | No: a framework, but a good one to read |
| [agent-framework](https://github.com/microsoft/agent-framework) | 584 | MIT | The same for .NET, Python and Go | No: a framework |
| [pydantic-ai](https://github.com/pydantic/pydantic-ai) | 22,033 | MIT | Checks every answer of a model against a typed form | No: we have a handful of forms and check them ourselves |
| [smolagents](https://github.com/huggingface/smolagents) | 31,077 | Apache-2.0 | The whole loop has about 1,000 lines. Its agents write code instead of calling tools | No: a framework, but a good one to read |
| [agentscope](https://github.com/agentscope-ai/agentscope) | 38,209 | Apache-2.0 | Shows agents while they work, and lets you step in | No: a framework |
| [mastra](https://github.com/mastra-ai/mastra) | 30,453 | see there | The same kind of framework for TypeScript | No: another language |
| [deer-flow](https://github.com/bytedance/deer-flow) | 88,535 | MIT | Long research with sub-agents, memory and a sandbox | No: made for strong models and long tasks |
| [paperclip](https://github.com/paperclipai/paperclip) | 126,121 | MIT | Goals, tasks and costs of many agents in one place | No: it leads agents that you bring along. Ours is the team itself |
| [t3code](https://github.com/pingdotgg/t3code) | 120,114 | MIT | Coding agents on your computer, steered from your phone | No: for the subscriptions of one person |
| [herdr](https://github.com/herdrdev/herdr) | 57,106 | Apache-2.0 | Terminals with agents go on when the connection breaks | No: our server works without an open window anyway |
| [paseo](https://github.com/getpaseo/paseo) | 29,551 | see there | Many coding agents on several computers, also from the phone | No: for the subscriptions of one person |
| [agent-orchestrator](https://github.com/OrchestratorInc/agent-orchestrator) | 16,387 | Apache-2.0 | 45 coding tools, and each worker repairs its own failed checks and conflicts | **Have it**, with six tools and free models. Its name is similar, so say which one you mean |
| [ruflo](https://github.com/ruvnet/ruflo) | 85,919 | MIT | Agents, hooks and memory on top of Claude Code and Codex | No: builds on paid tools |
| [emdash](https://github.com/generalaction/emdash) | 6,428 | Apache-2.0 | A desktop app that gives issues from a tracker to agents | No: for one person at a desk |
| [claude-squad](https://github.com/smtg-ai/claude-squad) | 9,040 | AGPL-3.0 | Several agents in one terminal window | No: the same |
| [cli-agent-orchestrator](https://github.com/awslabs/cli-agent-orchestrator) | 2,079 | Apache-2.0 | One coding tool leads the others | No: here the project head does that |
| [gascity](https://github.com/gastownhall/gascity) | 1,759 | MIT | The way of working is a file that you can change | For later: our steps are fixed in the code |
| [gastown](https://github.com/gastownhall/gastown) | 19,236 | MIT | Tests several finished changes together and finds the one that breaks the others | **Built** |
| [sandcastle](https://github.com/mattpocock/sandcastle) | 9,709 | MIT | One function starts a coding agent in a sandbox | **Have it**: the runner |
| [kander](https://github.com/dualface/kander) | 367 | MIT | Independent reviews, with numbers: in its study of 2,865 review runs, 51% of the batches found something that had to be fixed | **Have it**: one independent review and the examiner. A second review would cost one more request |
| [andon](https://github.com/mitaku/andon) | 238 | Apache-2.0 | Three classes of changes: merge when tests pass, merge after an independent review, or ask the owner | **Have it**, as a list of cases in which a person decides |
| [zeroshot](https://github.com/the-open-engine/zeroshot) | 2,518 | MIT | Shows with an experiment why a writer should not check its own work | **Have it**: the examiner never sees the change |
| [shift](https://github.com/chen9965/shift) | 1,420 | MIT | Two writers at the same time and a third that designs the tests. The better patch wins | The third one: **have it**. Two writers: for later, because it doubles the requests |
| [parallel-code](https://github.com/johannesjo/parallel-code) | 1,146 | MIT | Shows next to each version what was checked and what was not | **Have it**: the list in each pull request |
| [OpenSpec](https://github.com/Fission-AI/OpenSpec) | 78,170 | MIT | Keeps what was agreed as files next to the code, for the next change | No: our plans stay in the control room. Good for long projects |
| [spec-kit](https://github.com/github/spec-kit) | 157,878 | MIT | First what and why, then how. Separate ways for a feature, a bug and an idea | **Built**: the project head asks before any work starts |
| [planning-with-files](https://github.com/OthmanAdi/planning-with-files) | 28,913 | MIT | Goal and corrections in files, so that they survive a crash | **Have it**, in the database |
| [clara](https://github.com/sherwinvishesh/clara) | 1,807 | Apache-2.0 | The board is a folder of Markdown files, without a server | No: several workers need the locks of a database |
| [kanzo](https://github.com/emanuele-em/kanzo) | 1,548 | AGPL-3.0 | A whole board in one program of 5 MB | No, but it shows how small a board can be |
| [Backlog.md](https://github.com/MrLesk/Backlog.md) | 8,008 | MIT | Tasks and decisions as files in the repository | No: the same reason as for Clara |
| [claude-task-master](https://github.com/eyaltoledano/claude-task-master) | 28,692 | see there | Splits a long description into tasks with an order | **Have it**: the project head |
| [superplane](https://github.com/superplanehq/superplane) | 11,355 | see there | You draw the steps yourself, with approvals in between | No: our steps are fixed on purpose |
| [FreeHand](https://github.com/microsoft/FreeHand) | 15,594 | MIT | Measured that fixed steps help weaker models and hold back the strongest ones | **Have it**: fixed steps, because our models are free ones |
| [symphony](https://github.com/openai/symphony) | 28,797 | Apache-2.0 | Ends every task with a proof: checks, review, complexity, video | **Built**: the list in each pull request |
| [open-swe](https://github.com/langchain-ai/open-swe) | 11,378 | MIT | Learns what the people of a repository always reject | For later |
| [OpenHands](https://github.com/OpenHands/OpenHands) | 96,825 | MIT | Many agents on one page, and jobs at fixed times | **Built**: work at night and jobs that repeat |
| [worktrunk](https://github.com/max-sixty/worktrunk) | 13,233 | Apache-2.0 | Makes it easy to have many working copies of a repository | No: each task here has a copy of its own |

### Choosing a model

Which free model gets which task, and how we talk to it.

| Project | Stars | License | What it does well | And here? |
| :--- | ---: | :--- | :--- | :--- |
| [litellm](https://github.com/BerriAI/litellm) | 66,506 | see there | Speaks with over 100 providers | **Taken out**: two of its releases stole keys in March 2026, it has 86 entries on the list of known weaknesses over the years, and it took 142 MB of memory |
| [new-api](https://github.com/QuantumNous/new-api) | 54,519 | AGPL-3.0 | Accounts, prices and limits for many users | No: for teams that share one access |
| [gateway](https://github.com/Portkey-AI/gateway) | 13,584 | MIT | Checks questions and answers on their way | No: one more server |
| [bifrost](https://github.com/maximhq/bifrost) | 10,794 | Apache-2.0 | Gives a saved answer when a question comes again | No: one more server, and our questions do not repeat |
| [plano](https://github.com/katanemo/plano) | 7,167 | Apache-2.0 | A small model of its own picks the agent and the model | No: one more server |
| [llmgateway](https://github.com/theopenco/llmgateway) | 1,806 | see there | The cost of every request, for all providers | No: we count requests and tokens ourselves |
| [RouteLLM](https://github.com/lm-sys/RouteLLM) | 5,818 | Apache-2.0 | A trained choice between a strong and a cheap model | No: no change since August 2024, and here the free quota decides first |
| [LLMRouter](https://github.com/ulab-uiuc/LLMRouter) | 3,152 | MIT | Over 16 ways to choose a model, ready to compare | For later: let [our picker](PICKER.md) take part |
| [RouterArena](https://github.com/RouteWorks/RouterArena) | 173 | Apache-2.0 | An exam for programs that choose models | For later, with the same aim |
| [Switchyard](https://github.com/NVIDIA-NeMo/Switchyard) | 3,971 | Apache-2.0 | Chooses again for every step, from what just happened | **Have it** in a simple form: each new attempt goes to another model |
| [llm-router](https://github.com/NVIDIA-AI-Blueprints/llm-router) | 364 | Apache-2.0 | An example to start from | No: NVIDIA itself replaced it with Switchyard |
| [semantic-router](https://github.com/vllm-project/semantic-router) | 7,094 | Apache-2.0 | Chooses by the meaning of the question | No: needs models of its own in memory, and we have 512 MB |
| [optillm](https://github.com/algorithmicsuperintelligence/optillm) | 4,378 | Apache-2.0 | Better answers from the same model, for example by planning in several ways first | For later: each answer costs several requests |
| [awesome-free-llm-apis](https://github.com/mnfst/awesome-free-llm-apis) | 16,173 | CC0-1.0 | Knows the free offers of many providers | Read for our list of providers. Such lists are partly wrong, so each offer was checked at the provider |
| [awesome-freellm-apis](https://github.com/open-free-llm-api/awesome-freellm-apis) | 7,180 | MIT | The same, and tests the offers every three days | Read for our list |
| [Free-LLM](https://github.com/nejib1/Free-LLM) | 1,529 | MIT | The same, with limits | Read for our list |
| [free-ai-models](https://github.com/ClawLabsAI/free-ai-models) | 348 | MIT | The same, sorted by quality | Read for our list |
| [freellmapi](https://github.com/tashfeenahmed/freellmapi) | 71,329 | MIT | 87 free providers behind one address | No: many of these companies are unknown, and all of them would see your code |
| [OmniRoute](https://github.com/cheaper-inference/OmniRoute) | 98,676 | MIT | 78 free providers, and a note where the terms forbid such use | No: the same reason |
| [Janus](https://github.com/janus-sh/Janus) | 6,559 | MIT | Takes the smartest free model that answers right now | **Have it**: the router |
| [freebuff](https://github.com/CodebuffAI/freebuff) | 15,311 | Apache-2.0 | Free and without a key, paid by advertising | No: only works through their server |
| [9router](https://github.com/decolua/9router) | 33,850 | MIT | First uses up subscriptions, then cheap and then free models | No: uses the sign-ins of other tools, and not every maker allows that |
| [ollama](https://github.com/ollama/ollama) | 192,117 | MIT | Models on your own computer | **In use** |
| [llama.cpp](https://github.com/ggml-org/llama.cpp) | 141,529 | MIT | The engine in many such programs, also for weak computers | No: Ollama is easier to install |
| [tensorzero](https://github.com/tensorzero/tensorzero) | 11,704 | Apache-2.0, archived | Learns from its own results which words and which model work better | No: archived |

### Writing code

Agents that change a project.

| Project | Stars | License | What it does well | And here? |
| :--- | ---: | :--- | :--- | :--- |
| [opencode](https://github.com/anomalyco/opencode) | 238,556 | MIT | Explores a project by itself, with any model | **In use**: the first tool of the runner |
| [codex](https://github.com/openai/codex) | 140,956 | Apache-2.0 | The same with OpenAI's models | **In use** in the runner |
| [goose](https://github.com/aaif-goose/goose) | 58,441 | Apache-2.0 | The same, and belongs to the Linux Foundation now | For later: one more tool for the runner |
| [qwen-code](https://github.com/QwenLM/qwen-code) | 31,755 | Apache-2.0 | The same by the makers of Qwen | For later: one more tool for the runner |
| [gemini-cli](https://github.com/google-gemini/gemini-cli) | 110,514 | Apache-2.0 | The same with Google's models | No: free access for private people ended in June 2026 |
| [SWE-agent](https://github.com/SWE-agent/SWE-agent) | 21,064 | MIT | Commands for reading and changing files that were made for models | No: its makers now recommend mini-swe-agent |
| [mini-swe-agent](https://github.com/SWE-agent/mini-swe-agent) | 11,072 | MIT | A very small loop that, by its own account, beats much larger tools | **Built**: first show the problem, then solve it |
| [aider](https://github.com/Aider-AI/aider) | 50,675 | Apache-2.0 | A map of the whole repository instead of all files | **Built**. No change since May 2026 |
| [Agentless](https://github.com/OpenAutoCoder/Agentless) | 2,147 | MIT | Find, repair, check: fixed steps without a free-running agent | **Have it**. No change since December 2024 |
| [kilocode](https://github.com/Kilo-Org/kilocode) | 28,458 | MIT | An agent inside the editor | No: for people at their editor |
| [continue](https://github.com/continuedev/continue) | 36,768 | Apache-2.0 | The same | No: not developed any more |
| [cline](https://github.com/cline/cline) | 72,481 | Apache-2.0 | The same, and as a library | No: for people at their editor |
| [plandex](https://github.com/plandex-ai/plandex) | 15,942 | MIT | Changes wait in a place of their own until you accept them | **Have it**: branches and pull requests. No change since October 2025 |
| [serena](https://github.com/oraios/serena) | 32,666 | see there | Finds and changes whole functions, and everything that uses them | For later: needs a language server in memory |
| [rtk](https://github.com/rtk-ai/rtk) | 92,073 | Apache-2.0 | Shortens the output of a command before a model reads it | For later: we show the last 3,000 characters, and the failed tests alone would be better |
| [TokenEconomizer](https://github.com/microsoft/TokenEconomizer) | 9,827 | MIT | Stops loops and leaves out what was said before. Reports 18 to 31% lower costs | Partly: a version that failed before is not tested again |
| [ast-grep](https://github.com/ast-grep/ast-grep) | 17,338 | MIT | Searches code by its structure, in many languages | For later: for rules like those in core/conventions.py |
| [tree-sitter](https://github.com/tree-sitter/tree-sitter) | 27,911 | MIT | Understands many languages, and files with mistakes in them | For later: our outline reads Python exactly and other languages roughly |
| [weave](https://github.com/Ataraxy-Labs/weave) | 1,394 | Apache-2.0 | Merges by function instead of by line, so that fewer changes collide | For later: for two finished changes in one file |
| [sem](https://github.com/Ataraxy-Labs/sem) | 3,761 | Apache-2.0 | Says which functions changed, and not only which lines | For later: for the reviewer |

### Reviewing and checking

Programs and models that look for mistakes in a change.

| Project | Stars | License | What it does well | And here? |
| :--- | ---: | :--- | :--- | :--- |
| [pr-agent](https://github.com/The-PR-Agent/pr-agent) | 17,385 | MIT | Well tested words for a reviewer: only what this change breaks, no guesses | **Built** |
| [kodus-ai](https://github.com/kodustech/kodus-ai) | 1,783 | see there | Rules of your own in plain language | Partly: the team reads the rules in your AGENTS.md |
| [openqodex](https://github.com/openqodex/openqodex) | 1,700 | Apache-2.0 | A program checks that every line a reviewer quotes really exists | Partly: our reviewer has to prove a mistake with a test |
| [pr-af](https://github.com/Agent-Field/pr-af) | 691 | none | By its own account the best open reviewer: a finding counts only when the code proves it | Partly, in the same way. It has no license, so its code may not be used |
| [vet](https://github.com/imbue-ai/vet) | 473 | AGPL-3.0 | Also compares the change with what the person asked for | **Have it**: the examiner works from the task |
| [claude-code-security-review](https://github.com/anthropics/claude-code-security-review) | 7,557 | MIT | Looks only for security holes and sorts out false alarms | **Have it**: a security review when a change touches something sensitive. This one needs a paid model |
| [open-code-review](https://github.com/spencermarx/open-code-review) | 407 | Apache-2.0 | Several reviewers with different jobs talk about a change | No: several requests for one change |
| [Gito](https://github.com/Nayjest/Gito) | 499 | MIT | Reviews with the model of any provider, on GitHub | **Have it** |
| [ReviewBench](https://github.com/review-bench/ReviewBench) | 152 | MIT | An exam for reviewers | For later: our reviewer could be measured like the examiner |
| [aislop](https://github.com/scanaislop/aislop) | 850 | MIT | Over 50 rules for typical mistakes of models, without a model | **Ran on us**, see above |
| [agent-trace](https://github.com/Siddhant-K-code/agent-trace) | 322 | MIT | Says what a session proved and what it did not | **Built**: the list in each pull request |
| [farol](https://github.com/winnin/farol) | 192 | MIT | Judges the risk of a change from the code alone, and says "unknown" when it does not know | **Built**: the lines that no test reached |
| [reviewdog](https://github.com/reviewdog/reviewdog) | 9,847 | MIT | Puts the remarks of any checker into the pull request | No: made for GitHub's own machines |
| [danger-js](https://github.com/danger/danger-js) | 5,525 | MIT | Your own rules for pull requests, written as code | No: ours are in Python already |
| [crit](https://github.com/tomasz-tomczyk/crit) | 1,490 | MIT | You click on a line of a plan or a change, and the agent gets your comment | For later: here you write one text about the whole change |
| [ruff](https://github.com/astral-sh/ruff) | 52,406 | MIT | Finds mistakes in Python within a second | **Ran on us**, see above |
| [oxc](https://github.com/oxc-project/oxc) | 24,131 | MIT | The same for JavaScript | **Ran on us**, see above |
| [biome](https://github.com/biomejs/biome) | 26,642 | Apache-2.0 | Checks and formats JavaScript and CSS in one | No: the two above and Stylelint were enough |
| [ty](https://github.com/astral-sh/ty) | 20,796 | MIT | Finds values of the wrong type in Python | **Ran on us**, see above |
| [pyright](https://github.com/microsoft/pyright) | 15,797 | see there | The same, known from VS Code | No: does the same job as ty |
| [mypy](https://github.com/python/mypy) | 20,800 | see there | The same, and the oldest one | No: does the same job as ty |

### Testing

How we know that a change works, and that a test would notice a mistake.

| Project | Stars | License | What it does well | And here? |
| :--- | ---: | :--- | :--- | :--- |
| [pytest](https://github.com/pytest-dev/pytest) | 15,165 | MIT | Short tests with good messages | **In use** |
| [pytest-xdist](https://github.com/pytest-dev/pytest-xdist) | 1,955 | MIT | Spreads tests over all processors | No: our tests run side by side in containers |
| [pytest-randomly](https://github.com/pytest-dev/pytest-randomly) | 727 | MIT | A random order shows tests that depend on each other | For later |
| [pytest-testmon](https://github.com/tarpas/pytest-testmon) | 1,065 | MIT | Runs only the tests that a change can touch | For later: the notes about reached lines would be enough to do this |
| [hypothesis](https://github.com/HypothesisWorks/hypothesis) | 9,500 | see there | Invents hundreds of inputs and then shows the smallest one that fails | For later: for the examiner's checks |
| [fast-check](https://github.com/dubzzz/fast-check) | 5,528 | MIT | The same for JavaScript | For later, with the same aim |
| [schemathesis](https://github.com/schemathesis/schemathesis) | 3,964 | MIT | Sends thousands of strange requests to a server | **Ran on us**, see above. It found the most |
| [mutmut](https://github.com/boxed/mutmut) | 1,677 | BSD-3-Clause | Plants small mistakes and looks which tests notice them | **Built**: bench/exam.py measures the examiner this way |
| [cosmic-ray](https://github.com/sixty-north/cosmic-ray) | 673 | MIT | The same | No: does the same job |
| [stryker-js](https://github.com/stryker-mutator/stryker-js) | 3,582 | Apache-2.0 | The same for JavaScript | No: does the same job |
| [mutahunter](https://github.com/codeintegrity-ai/mutahunter) | 307 | AGPL-3.0 | A model plants the mistakes, so they look more like real ones | For later: ours are made by a program and smaller |
| [coveragepy](https://github.com/coveragepy/coveragepy) | 3,443 | Apache-2.0 | Knows exactly which lines and branches ran | **Built** on our own in 170 lines, so that nothing has to be installed in your project |
| [pynguin](https://github.com/se2p/pynguin) | 1,400 | MIT | Writes tests without a model | No: such tests say what the code does, and not what it should do |
| [qodo-cover](https://github.com/qodo-ai/qodo-cover) | 5,698 | AGPL-3.0 | Asks a model for tests until enough lines are reached | **Built**, but only once for each change. This one is not developed any more |
| [playwright](https://github.com/microsoft/playwright) | 104,117 | Apache-2.0 | Clicks through pages in three browsers | For later: for our own pages |
| [vitest](https://github.com/vitest-dev/vitest) | 17,711 | MIT | Fast tests for JavaScript projects | **Have it**: the team runs everything that `npm test` starts |
| [bombadil](https://github.com/antithesishq/bombadil) | 4,712 | MIT | Clicks around by itself and looks for broken rules | For later: for our own pages |
| [kavach](https://github.com/kavachlabs/kavach) | 589 | Apache-2.0 | Repeats a real failure with changed values, and so finds repairs that are too narrow | For later: for tasks that repair a bug |
| [old-coder](https://github.com/AmazingAng/old-coder) | 782 | MIT | A row of checks that code has to survive: reached lines, planted mistakes, packages, secrets | **Built**, apart from planting mistakes during the work. That would cost a whole test run for each one |
| [SWE-bench](https://github.com/SWE-bench/SWE-bench) | 6,393 | MIT | Real tasks from real projects | No: each task needs an image of its own, and hundreds of them a large quota |
| [terminal-bench](https://github.com/harbor-framework/terminal-bench-1) | 2,643 | Apache-2.0 | Hard tasks at a command line | No: the same reason |
| [LiveCodeBench](https://github.com/LiveCodeBench/LiveCodeBench) | 986 | MIT | New puzzles that no model has seen before | No: puzzles in one file are not our kind of work |
| [evalplus](https://github.com/evalplus/evalplus) | 1,856 | Apache-2.0 | Many more tests for well known puzzles | No: the same, and models know these puzzles |
| [bigcodebench](https://github.com/bigcode-project/bigcodebench) | 520 | Apache-2.0, archived | Puzzles that need many libraries | No: archived |
| [Repo2RLEnv](https://github.com/huggingface/Repo2RLEnv) | 920 | Apache-2.0 | Makes tasks with tests out of any repository | For later: more practice tasks |
| [RepoLaunch](https://github.com/microsoft/RepoLaunch) | 316 | MIT | Finds out by itself how to build and test a repository | For later: for other languages than Python and JavaScript |

### Running foreign code safely

Tests of generated code on the server, and coding tools on your computer.

| Project | Stars | License | What it does well | And here? |
| :--- | ---: | :--- | :--- | :--- |
| [landrun](https://github.com/Zouuup/landrun) | 2,382 | MIT | Puts the same lock of the Linux kernel around any command | **Built** on our own in 73 lines (core/cage.py) |
| [sandlock](https://github.com/multikernel/sandlock) | 675 | Apache-2.0 | Also limits memory, processes and the internet for each command | For later: today tests may use the internet, see [SECURITY.md](../SECURITY.md) |
| [fence](https://github.com/fencesandbox/fence) | 1,046 | Apache-2.0 | No internet unless a rule allows an address | For later, with the same aim |
| [greywall](https://github.com/GreyhavenHQ/greywall) | 323 | Apache-2.0 | The same, and shows first what a program would like to do | For later, with the same aim |
| [sandbox-runtime](https://github.com/anthropics/sandbox-runtime) | 8,839 | Apache-2.0 | Sends all traffic through a program that checks each address | For later, with the same aim |
| [bubblewrap](https://github.com/containers/bubblewrap) | 10,192 | see there | Hides files completely | No: it needs rights that our host does not give (tried out on the server) |
| [nsjail](https://github.com/google/nsjail) | 4,263 | Apache-2.0 | The same, and limits for everything | No: the same reason |
| [gvisor](https://github.com/gvisor/gvisor) | 20,489 | Apache-2.0 | A kernel of its own between the code and the machine | No: needs a machine of our own |
| [firecracker](https://github.com/firecracker-microvm/firecracker) | 38,865 | Apache-2.0 | A tiny virtual machine for each run | No: needs a machine of our own |
| [microsandbox](https://github.com/superradcompany/microsandbox) | 9,692 | Apache-2.0 | The same, easy to start | No: needs a machine of our own |
| [smolvm](https://github.com/smol-machines/smolvm) | 7,538 | Apache-2.0 | The same, to build into a program | No: needs a machine of our own |
| [OpenSandbox](https://github.com/opensandbox-group/OpenSandbox) | 18,738 | Apache-2.0 | Sandboxes for many agents, with one way to talk to them | No: needs a machine of our own |
| [sandstorm](https://github.com/deeplethe/sandstorm) | 6,091 | Apache-2.0 | Thousands of sandboxes on one machine, because idle ones sleep | No: needs a machine of our own |
| [E2B](https://github.com/e2b-dev/E2B) | 15,458 | Apache-2.0 | Ready sandboxes in the cloud | No: one more account and, after a start, one more bill |
| [daytona](https://github.com/daytonaio/daytona) | 71,013 | none, archived | The same | No: archived |
| [monty](https://github.com/pydantic/monty) | 10,556 | MIT | Runs Python that can reach nothing at all, without any start time | No: real test programs and packages do not run in it |
| [SWE-ReX](https://github.com/SWE-agent/SWE-ReX) | 693 | MIT | The same commands on any kind of machine | No: we have only two kinds |
| [judge0](https://github.com/judge0/judge0) | 4,551 | GPL-3.0 | Runs code in many languages as a service | No: one more server |
| [piston](https://github.com/engineer-man/piston) | 2,853 | MIT | The same | No: one more server |
| [act](https://github.com/nektos/act) | 73,086 | MIT | Runs GitHub's checks on your own computer | For later: useful before a push |
| [container-use](https://github.com/dagger/container-use) | 4,124 | Apache-2.0, archived | A container for each agent | No: archived |
| [wasmtime](https://github.com/bytecodealliance/wasmtime) | 19,077 | Apache-2.0 | Runs small programs that can reach nothing | No: Node and most Python packages do not run in it |
| [agentos](https://github.com/rivet-dev/agentos) | 4,980 | Apache-2.0 | A Linux for agents that starts at once | No: made for TypeScript programs |

### Database and waiting tasks

Where everything is saved, and how a task is never done twice.

| Project | Stars | License | What it does well | And here? |
| :--- | ---: | :--- | :--- | :--- |
| [asyncpg](https://github.com/MagicStack/asyncpg) | 8,144 | Apache-2.0 | Very fast way to PostgreSQL | **In use** |
| [neon](https://github.com/neondatabase/neon) | 23,596 | Apache-2.0 | PostgreSQL that sleeps when nobody uses it | **In use**: our host for the database |
| [procrastinate](https://github.com/procrastinate-org/procrastinate) | 1,494 | MIT | A ready queue in PostgreSQL: retries, fixed times, locks | **Have it**, with the same trick (SKIP LOCKED) |
| [pgmq](https://github.com/pgmq/pgmq) | 5,467 | PostgreSQL | A queue as an extension of PostgreSQL | No: we have a few tasks at a time |
| [river](https://github.com/riverqueue/river) | 6,067 | MPL-2.0 | A queue that programs in several languages share | No: we have one language |
| [pg-boss](https://github.com/timgit/pg-boss) | 4,256 | MIT | A ready queue for Node | No: another language |
| [worker](https://github.com/graphile/worker) | 2,476 | MIT | The same | No: another language |
| [dbos-transact-py](https://github.com/dbos-inc/dbos-transact-py) | 1,804 | MIT | After a crash, a program goes on behind its last finished step | **Have it** for the steps of a task |
| [temporal](https://github.com/temporalio/temporal) | 25,371 | MIT | The same for very large systems | No: servers of its own |
| [hatchet](https://github.com/hatchet-dev/hatchet) | 8,985 | MIT | The same, with a page that shows every step | No: a server of its own |
| [inngest](https://github.com/inngest/inngest) | 6,175 | see there | The same | No: a server of its own |
| [PgQue](https://github.com/NikolayS/PgQue) | 1,898 | Apache-2.0 | Stays fast under heavy load for months | No: we have a few tasks at a time |
| [squawk](https://github.com/sbdchd/squawk) | 1,325 | Apache-2.0 | Finds changes of tables that would block a running page | **Ran on us**, see above |
| [pgroll](https://github.com/xataio/pgroll) | 6,654 | Apache-2.0 | Changes tables while old and new program versions run side by side | For later: useful with many users |
| [dbmate](https://github.com/amacneil/dbmate) | 7,617 | MIT | Can also undo a change of the tables | No: ours are plain files that only go forward |
| [alembic](https://github.com/sqlalchemy/alembic) | 4,524 | MIT | The same, and writes changes by itself | No: we write plain SQL |
| [pghero](https://github.com/ankane/pghero) | 8,965 | MIT | Shows slow questions and indexes that nobody uses | No: Neon's own page shows that |

### Website

The control room and how it looks.

| Project | Stars | License | What it does well | And here? |
| :--- | ---: | :--- | :--- | :--- |
| [plane](https://github.com/makeplane/plane) | 64,903 | AGPL-3.0 | Cycles, own fields and filters for teams of people | No: a planning tool for people |
| [planka](https://github.com/plankanban/planka) | 12,775 | see there | The same, with five looks and several views | No: a planning tool for people |
| [fizzy](https://github.com/basecamp/fizzy) | 8,355 | see there | A very calm look | No: a planning tool for people |
| [kanboard](https://github.com/kanboard/kanboard) | 10,031 | MIT | Simple, and finished for years | No: a planning tool for people |
| [kaneo](https://github.com/usekaneo/kaneo) | 10,214 | MIT | Boards, calendars and search without clutter | No: a planning tool for people |
| [axe-core](https://github.com/dequelabs/axe-core) | 8,108 | MPL-2.0 | Finds what people with a screen reader or a keyboard cannot use | **Ran on us**, see above |
| [pa11y](https://github.com/pa11y/pa11y) | 4,622 | LGPL-3.0 | The same for a whole site with one command | No: axe-core does the job |
| [lighthouse](https://github.com/GoogleChrome/lighthouse) | 31,485 | Apache-2.0 | Measures speed, access and search engines | **Ran on us**, see above |
| [open-props](https://github.com/argyleink/open-props) | 5,647 | MIT | Good ready-made colours, distances and movements | No: ours are chosen already |
| [pico](https://github.com/picocss/pico) | 16,783 | MIT, archived | Makes plain HTML look good | No: archived |
| [diff2html](https://github.com/rtfpessoa/diff2html) | 3,444 | MIT | Old and new version side by side | For later: ours shows a change line by line |
| [shiki](https://github.com/shikijs/shiki) | 14,001 | MIT | Colours code like an editor | For later: our page colours only what is new and what is gone |
| [dagre](https://github.com/dagrejs/dagre) | 5,903 | MIT | Arranges boxes and arrows by itself | For later: a picture of which task builds on which |
| [elkjs](https://github.com/kieler/elkjs) | 2,975 | see there | The same, for large pictures | No: larger than we need |
| [htmx](https://github.com/bigskysoftware/htmx) | 49,722 | see there | Live pages with almost no JavaScript of your own | No: a new beginning for a page that works |
| [preact](https://github.com/preactjs/preact) | 39,101 | MIT | React in 4 kB | No: the same reason |
| [geist-font](https://github.com/vercel/geist-font) | 3,879 | OFL-1.1 | A clear typeface for programs | **In use** |
| [impeccable](https://github.com/pbakaus/impeccable) | 134,979 | Apache-2.0 | A list of typical mistakes in AI-made design | **In use**: it guided the new look of the control room |
| [web-quality-skills](https://github.com/addyosmani/web-quality-skills) | 3,386 | MIT | Instructions for fast and accessible pages | No: Lighthouse and axe-core measure it |
| [sitespeed.io](https://github.com/sitespeedio/sitespeed.io) | 5,065 | MIT | Measures a page every hour and shows how it changes | For later |

### Speed and watching

What a running system does, and when somebody should be told.

| Project | Stars | License | What it does well | And here? |
| :--- | ---: | :--- | :--- | :--- |
| [langfuse](https://github.com/langfuse/langfuse) | 39,279 | see there | Every question to a model with its answer, cost and a grade | No: a server of its own. We save steps, models and tokens ourselves |
| [phoenix](https://github.com/Arize-ai/phoenix) | 12,903 | see there | The same, and turns failures into an exam | No: a server of its own |
| [opik](https://github.com/comet-ml/opik) | 23,749 | Apache-2.0 | The same, and compares wordings | No: a server of its own |
| [helicone](https://github.com/Helicone/helicone) | 6,338 | Apache-2.0 | The same, as a stop on the way to the model | No: a server of its own |
| [openlit](https://github.com/openlit/openlit) | 3,193 | Apache-2.0 | The same, in the common format OpenTelemetry | No: a server of its own |
| [opentelemetry-python](https://github.com/open-telemetry/opentelemetry-python) | 2,779 | Apache-2.0 | The common format for such data | For later: when somebody wants to read ours with another tool |
| [uptime-kuma](https://github.com/louislam/uptime-kuma) | 96,159 | MIT | Tells you when a page is down | No: it would need a second server |
| [gatus](https://github.com/TwiN/gatus) | 13,278 | Apache-2.0 | The same, set up with one file | No: it would need a second server |
| [upptime](https://github.com/upptime/upptime) | 17,243 | MIT | The same for free, on GitHub's machines | **Worth it**, your decision: it needs a small repository of its own |
| [py-spy](https://github.com/benfred/py-spy) | 15,720 | MIT | Shows where a running program loses its time, without stopping it | For later: when the server gets slow |
| [memray](https://github.com/bloomberg/memray) | 15,544 | Apache-2.0 | Shows where the memory goes | For later: the memory was measured by hand so far |
| [scalene](https://github.com/plasma-umass/scalene) | 13,591 | Apache-2.0 | Time and memory for each line | No: does the same job as the two above |
| [viztracer](https://github.com/gaogaotiantian/viztracer) | 7,832 | Apache-2.0 | Everything a program did, as a picture over time | No: does the same job |
| [oha](https://github.com/hatoo/oha) | 10,843 | MIT | Many visitors at once, with one command | **Ran on us**, see above |
| [locust](https://github.com/locustio/locust) | 28,386 | MIT | The same, with visits that you write in Python | No: this site has one user |
| [k6](https://github.com/grafana/k6) | 32,667 | AGPL-3.0 | The same, written in JavaScript | No: this site has one user |
| [sentry](https://github.com/getsentry/sentry) | 46,082 | see there | Collects errors with everything around them, and warns you | For later: today they are only in the log of the host |

### Security

Keys, packages and attacks.

| Project | Stars | License | What it does well | And here? |
| :--- | ---: | :--- | :--- | :--- |
| [gitleaks](https://github.com/gitleaks/gitleaks) | 32,305 | MIT | Finds keys in every old version of the code | **Ran on us**, see above |
| [trufflehog](https://github.com/trufflesecurity/trufflehog) | 30,477 | AGPL-3.0 | The same, and can try whether a key still works | **Ran on us**, see above |
| [trivy](https://github.com/aquasecurity/trivy) | 41,545 | Apache-2.0 | Packages, containers and settings in one | **Ran on us**, see above |
| [grype](https://github.com/anchore/grype) | 13,573 | Apache-2.0 | Known weaknesses in packages | No: does the same job as Trivy and OSV-Scanner |
| [syft](https://github.com/anchore/syft) | 10,161 | Apache-2.0 | Lists everything that is inside a container | No: our list of packages is complete already |
| [osv-scanner](https://github.com/google/osv-scanner) | 12,455 | Apache-2.0 | Known weaknesses in packages, from the largest open list | **Ran on us**, see above. The Keys page and the check of new packages use the same list |
| [pip-audit](https://github.com/pypa/pip-audit) | 1,440 | Apache-2.0 | The same for Python | No: does the same job |
| [semgrep](https://github.com/semgrep/semgrep) | 18,633 | LGPL-2.1 | Finds dangerous patterns in many languages | **Ran on us**, see above |
| [opengrep](https://github.com/opengrep/opengrep) | 3,584 | LGPL-2.1 | A free branch of Semgrep that follows values further | No: uses the same rules |
| [bandit](https://github.com/PyCQA/bandit) | 8,463 | Apache-2.0 | Finds dangerous patterns in Python | **Ran on us**, see above |
| [codeql](https://github.com/github/codeql) | 10,587 | MIT | Follows a value from a request through the whole program | **Worth it**, your decision: free for public repositories, one switch on GitHub |
| [zizmor](https://github.com/zizmorcore/zizmor) | 7,412 | MIT | Finds holes in the files for GitHub's checks | **Ran on us**, see above |
| [scorecard](https://github.com/ossf/scorecard) | 5,986 | Apache-2.0 | Gives a repository points for its habits | **Ran on us**, see above |
| [hadolint](https://github.com/hadolint/hadolint) | 12,635 | GPL-3.0 | Checks Dockerfiles | **Ran on us**, see above |
| [harden-runner](https://github.com/step-security/harden-runner) | 1,330 | Apache-2.0 | Watches what GitHub's test machine sends away | For later |
| [checkov](https://github.com/bridgecrewio/checkov) | 9,264 | Apache-2.0 | Checks the settings of clouds | No: we have no such files |
| [zaproxy](https://github.com/zaproxy/zaproxy) | 16,624 | Apache-2.0 | Attacks a running site | **Ran on us**, see above |
| [nuclei](https://github.com/projectdiscovery/nuclei) | 34,187 | MIT | Tries thousands of known holes | **Ran on us**, see above |
| [garak](https://github.com/NVIDIA/garak) | 13,849 | Apache-2.0 | Over 190 attacks on a language model | For later: an issue of a stranger could contain one |
| [promptfoo](https://github.com/promptfoo/promptfoo) | 29,124 | MIT | Compares wordings with many examples, and attacks them | The first: **built** (bench/exam.py). The second: for later. It belongs to OpenAI now |
| [llm-guard](https://github.com/protectai/llm-guard) | 3,237 | MIT, archived | Looks for attacks in texts for models | No: not developed any more |
| [PurpleLlama](https://github.com/meta-llama/PurpleLlama) | 4,552 | see there | Small models that recognise such attacks | For later, with the same aim |
| [AI-Infra-Guard](https://github.com/Tencent/AI-Infra-Guard) | 8,147 | Apache-2.0 | Checks servers that offer tools to models, like ours | For later |
| [agent-scan](https://github.com/snyk/agent-scan) | 3,422 | Apache-2.0 | The same | No: needs an account, and sends our data there |
| [sops](https://github.com/getsops/sops) | 24,210 | MPL-2.0 | Keys in the repository, but encrypted | No: ours are only on the server and, encrypted, in the database |
| [infisical](https://github.com/Infisical/infisical) | 34,632 | see there | A safe for keys that also changes them regularly | No: one more service that must be safe itself |
| [dependabot-core](https://github.com/dependabot/dependabot-core) | 5,939 | MIT | Opens a pull request when a package has a known weakness | **Worth it**, your decision: one switch on GitHub |
| [renovate](https://github.com/renovatebot/renovate) | 23,698 | AGPL-3.0 | The same, with more settings | No: Dependabot is one switch |
| [vulture](https://github.com/jendrikseipp/vulture) | 5,074 | MIT | Finds code that nobody uses | **Ran on us**, see above |
| [pipelock](https://github.com/pipelab-org/pipelock) | 1,081 | Apache-2.0 | Stops keys on their way out to a model | For later |

### Knowing a project

What a model should see of a repository.

| Project | Stars | License | What it does well | And here? |
| :--- | ---: | :--- | :--- | :--- |
| [repomix](https://github.com/yamadashy/repomix) | 30,264 | MIT | The whole repository in one text | No: with Groq's free plan a question has about 8,000 tokens |
| [gitingest](https://github.com/coderamp-labs/gitingest) | 16,472 | MIT | The same, from an address | No: the same reason |
| [codebase-memory-mcp](https://github.com/DeusData/codebase-memory-mcp) | 50,536 | MIT | Knows which code uses which | For later: "who calls this?" would help the reviewer |
| [code-review-graph](https://github.com/tirth8205/code-review-graph) | 33,353 | MIT | The same, made for reviews | For later, with the same aim |
| [graphify](https://github.com/Graphify-Labs/graphify) | 167,884 | Apache-2.0 | The same, with documents and databases | For later, with the same aim |
| [context7](https://github.com/upstash/context7) | 67,239 | MIT | The documentation of exactly the version that you use | For later: models know last year's versions |
| [sourcebot](https://github.com/sourcebot-dev/sourcebot) | 4,076 | MIT | Searches all repositories at once | No: a task has one repository |
| [claude-context](https://github.com/zilliztech/claude-context) | 12,802 | MIT | Searches by meaning | No: needs a second database, and searching for words was enough so far |
| [lat.md](https://github.com/vercel-labs/lat.md) | 2,126 | MIT | Notes about the code that point to each other | No: notes written by models made results worse in [a study](SIMILAR_PROJECTS.md#tips-from-people-who-run-agents-every-day) |
| [agents.md](https://github.com/agentsmd/agents.md) | 26,329 | MIT | One agreed place for instructions | **In use**: the team reads it |
| [jedi](https://github.com/davidhalter/jedi) | 6,203 | see there | Finds where a name in Python comes from and who uses it | For later: "who calls this?" without a server |

### Learning from results

Better words and better decisions, with a measurement.

| Project | Stars | License | What it does well | And here? |
| :--- | ---: | :--- | :--- | :--- |
| [dspy](https://github.com/stanfordnlp/dspy) | 39,949 | MIT | Finds good wordings by itself, with a measurement | For later: bench/exam.py would be the measurement |
| [gepa](https://github.com/gepa-ai/gepa) | 8,077 | MIT | The same with few tries, because it reads why something failed | For later, with the same aim |
| [SkillOpt](https://github.com/microsoft/SkillOpt) | 20,435 | MIT | Keeps a new rule only when tasks it has not seen get better | **Built**, by hand: this is how the examiner's words were chosen |
| [AutoSaddler](https://github.com/microsoft/AutoSaddler) | 289 | MIT | Changes the program around a model as well | For later |
| [inspect_ai](https://github.com/UKGovernmentBEIS/inspect_ai) | 3,736 | MIT | Many ready exams for models | No: we have tasks of our own |
| [deepeval](https://github.com/confident-ai/deepeval) | 20,570 | Apache-2.0 | Ready grades for answers, such as "stays on the topic" | No: here tests decide |
| [giskard-oss](https://github.com/Giskard-AI/giskard-oss) | 6,043 | Apache-2.0 | The same, and searches for weak points by itself | No: here tests decide |
| [awesome-evals](https://github.com/benchflow-ai/awesome-evals) | 1,571 | see there | A chosen list of good texts about measuring agents | For later: a reading list |
| [openevolve](https://github.com/algorithmicsuperintelligence/openevolve) | 8,175 | Apache-2.0 | Improves a program through many generations | No: needs thousands of requests |

### Connecting with others

Protocols between tools, models and GitHub.

| Project | Stars | License | What it does well | And here? |
| :--- | ---: | :--- | :--- | :--- |
| [python-sdk](https://github.com/modelcontextprotocol/python-sdk) | 25,359 | MIT | The standard for giving tools to models | **In use**, through FastMCP |
| [fastmcp](https://github.com/PrefectHQ/fastmcp) | 29,200 | Apache-2.0 | Makes it short | **In use**: our own MCP server |
| [inspector](https://github.com/modelcontextprotocol/inspector) | 11,615 | see there | Tries out such a server | **Ran on us**, see above |
| [A2A](https://github.com/a2aproject/A2A) | 27,148 | Apache-2.0 | Agents of different makers talk to each other | No: nobody has asked for it yet |
| [agent-client-protocol](https://github.com/agentclientprotocol/agent-client-protocol) | 4,982 | Apache-2.0 | One language for all coding tools | For later: our runner has a small adapter for each tool |
| [ag-ui](https://github.com/ag-ui-protocol/ag-ui) | 24,159 | MIT | A common format for live news on a page | No: ours is small and works |
| [github-mcp-server](https://github.com/github/github-mcp-server) | 35,683 | MIT | All of GitHub as tools for a model | No: here no model touches GitHub, only a program does |
| [cli](https://github.com/cli/cli) | 47,971 | MIT | GitHub at the command line | No: the server talks to GitHub directly |
