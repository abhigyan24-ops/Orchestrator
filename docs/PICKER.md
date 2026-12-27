# The trained model that is not used

The router picks a model by a first guess and by how often that model succeeded before. It does not read the task. Could a trained model do better by reading it? This experiment answers that. **The answer is no, so the router works as before.**

## Method

1. **Tasks.** 591 small Python tasks with tests: 164 from HumanEval and 427 from the checked part of MBPP. They are downloaded, not stored here.
2. **Answers.** Seven free models got one try per task: five small ones on a laptop with Ollama, two through Groq. Their code ran in the locked judge container without internet, and the tests decided. That gave 3,051 results, saved in [picker/data.json](../picker/data.json).
3. **Training.** Logistic regression. It sees the pass rate of the model, seven simple numbers about the text (for example length, conditions and digits) and common words.
4. **Practice.** Ideas were compared on three quarters of the tasks, with all answers to one task always on the same side of a split. Sentence embeddings and decision trees were tried as well and did not help clearly.
5. **Exam.** The last quarter was opened once. Before that, two conditions were fixed: the lead has to be more than luck, and the score on the scoreboard's tasks has to be above 0.6.

## Result

| | Score in the exam |
|---|---|
| Guessing | 0.50 |
| Trained model | 0.60 |
| Knowing how the other models did on the same task | 0.84 |

The score says how well the tasks of one model are put in order, from likely solved to unlikely.

- **Lead:** the prediction error fell by 0.0099 compared with the pass rate alone. Drawing the exam tasks again and again moves that number between -0.017 and +0.035, so it can be luck. First condition missed.
- **Scoreboard:** 0.59 on 32 results. Second condition missed.

Tasks do differ in difficulty, as the 0.84 shows. But the text gives little of it away: a short task can be the hard one. Trying a task tells more than reading it.

## Limits

- The training tasks are single functions. The work of the team is whole projects.
- Groq allows 100 requests a day for each of its two models, so they have 100 answers each. Llama 3.2 3B has 487, because Ollama kept failing at one task. The exam was not repeated with more data, since a second try is not a fair exam.
- The two strong models solved nearly everything (91% and 94%), so there was little to learn about when a strong model is needed.
- An early version of the score mixed the practice groups and gave 0.37 to a method that can only reach 0.5. The score is now calculated inside each group.

## Repeat it

You need Docker, Ollama, and `pip install numpy scikit-learn` on your computer. The server needs none of this.

```bash
python picker/collect.py ask ollama qwen2.5-coder:3b
python picker/collect.py judge
python picker/train.py            # practice
python picker/train.py --final    # the exam, writes picker/report.json
```
