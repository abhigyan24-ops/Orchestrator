# The scoreboard

Which coding tool or model solves the most? The scoreboard gives all of them the same 16 tasks and shows the result on the **Scores** page.

## How a result comes about

1. A participant gets the text of a task and a fresh copy of a small project. Coding tools work in the locked container of the [runner](RUNNER.md).
2. Then the hidden tests are added. The participant never sees them and does not know what they are called.
3. The tests run in a second container, without internet and without rights. The project's own tests are put back first, so changing them does not help.
4. The task is solved when every test passes. No model judges another one.

There are 10 tasks in Python and 6 in JavaScript: 5 easy, 6 medium and 5 hard. Some add something, some describe a fault that has to be found, and the hard ones change several files. Each task is one file in [bench/tasks](../bench/tasks) with the text, the project, the hidden tests and a solution.

`verify` proves that the tasks are fair: the tests must fail at the start and pass with the solution.

```bash
python bench/run.py verify
```

## Measure somebody

You need Docker, as for the runner. Stop the runner first, so that two jobs do not use one sign-in at the same time.

```bash
python bench/run.py tool codex                        # a tool you added to the runner
python bench/run.py model groq openai/gpt-oss-120b    # one model, with your key from .env
python bench/run.py team                              # the whole team of this repository, with your free keys from .env
python bench/run.py show                              # the scoreboard in the terminal
```

`model` knows `groq`, `mistral` and `openrouter`. It uses the variables `GROQ_API_KEY` (or `FALLBACK_PM_KEY`), `MISTRAL_API_KEY` and `OPENROUTER_API_KEY`. Each participant needs 16 jobs or requests from your quota. With a paid plan they cost money.

- **A used-up limit, a lost sign-in or a broken connection is not a failure.** The measurement stops, and the same command goes on from there.
- **Keep the computer awake.** When it sleeps during a task, that task does not count and the measurement stops in the same way.
- **A participant can be incomplete.** The page then says how many tasks are not measured yet. The tasks go from easy to hard, so the missing ones are the hard ones: 11 of 11 is not better than 14 of 16.
- **A plan can be too small for a model.** Groq's free plan allows Qwen 3.8 27B only 1,000 answer tokens a minute, so most tasks cannot be asked. It is not on the board, because that says nothing about the model.
- To measure again from the beginning, delete the participant's file in `bench/results` first.
- When a test turns out to be wrong, correct it and run `python bench/run.py judge`. It judges the saved answers again and asks nobody. It also reads the answers of models again, so that a better way to read them helps the single models as much as the team.

The results are in `bench/results` and belong to the repository. The web page only reads them.

## The whole team

Is a team of free models better than one free model? `team` gives each task to the real team: it reads the project, writes the change, runs the tests, lets another model review it, and repairs what they find. Only GitHub is played, by a repository on the disk.

- **It never sees the hidden tests.** They and the solutions are left out of its container. It gets the text of the task and the project, like everybody else.
- **It starts from nothing every time.** Each task has its own container and an empty database, so no task learns from another one.
- **Its models are those that your keys give it.** The page names the providers. `LLM_PROVIDERS=groq` limits the team to one of them.
- **Its answer is what it would deliver:** the change that it merged, or the pull request that waits for a person. When it gives up, there is no answer.
- **The results also say whether it merged the change itself.** A task that was merged but not solved is the most interesting line: tests and review let a mistake through.
- The difficulty is set as a person would do it in the form: 2 for easy, 3 for medium, 4 for hard.
- The keys are handed over through the input of the container. Its tests run code that models wrote, and that code could read variables.
- The time includes waiting for the limits per minute, because the real team waits as well. When no model is free, the task continues with its saved work after the pause, up to 10 minutes at a time. A longer pause is a daily limit, and then the measurement stops.

One task takes several requests, so the 16 tasks can need more than one day of free quota. The same command goes on where it stopped.

The first measurement, on 1 January 2027 with the free models of Groq alone, gave 9 of 16. One of these models answering once, gpt-oss-120b, solved 11. So with these models the team did not pay off yet. The measurement had to be continued in several sittings, and 07-cache was started twice, because the program that measures gave up when a model returned an empty answer. That has been corrected, and only the second start of 07-cache counts.

## Practice tasks

Whoever improves the team by looking at the tasks it failed ends up with a team that knows these 16 tasks. So there are 12 other ones in [bench/practice](../bench/practice), built in the same way, for trying out a change:

```bash
python bench/run.py practice before                      # the team as it is now, under a name of your choice
python bench/run.py practice no-examiner SWARM_EXAMINER=0   # and once more with another setting
```

The results are in `bench/practice/results`. They are not on the scoreboard, and 12 tasks with one try each only show large differences.

## What the numbers do not say

- **16 tasks are few.** Everybody has one try, and the same participant can do a little better or worse the next time. A lead of one or two tasks can be luck.
- **Tools and models do not have the same job.** A tool may look around, run code and correct itself. A model gives one answer. The page says who is what. The whole team gets several tries and a review.
- The time includes the start of the container for tools, and the network. Waiting for a limit is not counted.
- The tasks are small projects written for this purpose. Work in a large, old code base is different.
- The tasks are public. A model that is trained on this repository later may know the solutions.
