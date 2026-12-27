# The public replay page

`replay/` plays one recorded job, from the first message to the merge, for anybody with the link. It is a few files without a server behind them: no token, no database, no model calls. Your server shows it at `/replay/`. The same folder also works on any host for static files, which is useful when a free server needs a minute to wake up.

## Make a recording

1. Plan a feature on the board, approve it and wait until every task is finished. Use a repository that may be public.
2. Open one of its tasks, choose **The plan it came from**, then **Save recording**.
3. **Read the file before you publish it.**
4. Save it as `replay/recording.json` and commit it.

Tasks from before this feature do not know their plan, so they cannot be recorded.

## What is taken out

[core/recording.py](../core/recording.py) removes keys and tokens, e-mail addresses, database addresses, the names of connected computers, user names in paths and the working folders of the server. It also shortens long texts. It works with patterns, so it cannot know that a sentence or a file name is private. That is why a person reads the file.

The page adds all text as text and never as HTML, because most of it was written by language models.
