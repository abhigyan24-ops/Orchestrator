# Security

No server is completely safe. This page says in plain words what protects this one, what does not, and what to do when something goes wrong. The Keys page of a running server shows the same for that server: open it and look for "Is everything safe?".

## What a thief would want

- **The GitHub token.** With it, somebody could change the code in your repositories.
- **The keys of the model providers.** Somebody could use up your quota, or send requests in your name.
- **The sign-in token of the server.** Whoever has it can do everything that you can do in the control room.

## What protects them

| Against | Protection |
|---|---|
| Strangers on the internet | Everything except the sign-in page, the health check and the public replay needs a key. The key is checked before the server reads what a request contains. After 10 different wrong keys an address has to wait 15 minutes, and the right key is too long to guess |
| A stolen database | Keys are stored encrypted. The key for that is not in the database but only in the server's settings. No page and no API ever shows a stored key again, only its last four characters |
| Dangerous text | Titles, code and reviews come from models and from other people. They are always shown as text and never run as part of the page. The browser is also told to run no scripts but the server's own, and to load nothing from other websites |
| Code that a model wrote | Its tests run behind a lock of the Linux kernel ([Landlock](https://docs.kernel.org/userspace-api/landlock.html)). They can change only their own copy of the repository and the folder for temporary files. The server's files and keys, and the work of other tasks, are closed to them |
| A dangerous repository | Git gets the GitHub token only for the four commands that talk to GitHub, and no other key at all. Scripts that Git would start by itself are switched off |
| Strangers on GitHub | Only the owner, members and collaborators of a repository can ask the team for changes. An issue that a stranger wrote can start a plan, but you have to approve it, and its result never merges by itself |
| Poisoned packages | Every package has an exact version and a fingerprint, and was at least a week old when it was added. When somebody swaps one, the installation fails. The Keys page compares them with the public list of known weaknesses, [OSV](https://osv.dev). When a model adds a package to your project, it is looked up before it is installed: one that is unknown, dangerous or younger than 30 days is refused |
| Connected computers | Each has a key of its own, which can only fetch and return jobs. The server stores just a fingerprint of it. On the computer, the coding tools work in containers |

## What does not protect them

- **Tests can use the internet**, because many projects need it. So code that a model wrote could send away the repository it is part of. Do not use the team for code that nobody may see.
- **Tests share the server's memory and processor.** A bad one can slow the server down until its time limit ends it. The lock also does not stop a test from changing the permissions of files, which could disturb the server, but not show or change what is in them.
- **Windows and macOS have no such lock.** There, a test can read and change whatever you can. Run the server in a container.
- **There is one account.** It has no second factor, so keep the sign-in token in a password manager.
- **Model providers see the code** the team works on. Some free plans may use it for training.
- **Your accounts at GitHub, Render and Neon** stand above all of this. Whoever gets into one of them has everything.

## How it was tested

On 1 January 2027, programs that look for holes went through the code and attacked copies of the running server, as a stranger and as somebody who is signed in. They found no way in. What they did find is repaired, except for two points that only the owner can change. [All results](docs/OPEN_SOURCE.md#what-the-programs-found-here).

That is a good sign and no proof, because such programs only find what they know.

## What you should do yourself

1. Turn on two-step sign-in at GitHub, Render, Neon, and for your email.
2. Use a fine-grained GitHub token, for only the repositories the team works on. A classic token opens all of them.
3. Keep auto-merge off for repositories that matter, and read a change before you merge it.
4. Never send a key in a chat or a screenshot, and never put one into a repository.

## In an emergency

A leaked key cannot be called back. It has to stop working, and that takes a minute.

| What leaked | What to do |
|---|---|
| You do not know | Everything below, from top to bottom |
| The GitHub token | Delete it in GitHub's settings. It stops working at once. Look at the newest commits of your repositories and at your security log, then create a new one |
| The sign-in token | Set a new `MCP_AUTH_TOKEN` on the server. Every browser and every coding tool has to sign in again |
| A key of a model provider | Delete it at the provider and add a new one on the Keys page |
| `DATABASE_URL` | Reset the password of the database at its host, and set the new address on the server |
| `ENCRYPTION_KEY` | Set a new one and enter all keys again. If the database may have leaked too, delete the old keys at their providers |

## Found a weakness?

Please open an issue that only says that you found something, without the details. We will find a private way to talk about it.
