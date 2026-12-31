"""The team: who does what, which instructions they get, and which model families they prefer.

The preferences are a deliberate spread, not a benchmark. Each role leans towards other families, so the free quotas
of all providers are used side by side instead of one after the other. Measured results and the remaining quota
(see router.py) soon weigh more than these preferences.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Role:
    title: str
    job: str
    likes: tuple[str, ...]        # model families, see router.family()
    light: bool = False           # done by small models, to save the strong ones
    judges: bool = False          # a merge depends on its approval, so the smallest models never do it while the team has better ones
    brief: bool = False           # answers with a few sentences. A model that may not write more than that in one go can do it
    advice: str = ""              # added to a developer's instructions


ROLES: dict[str, Role] = {
    "head": Role("Project head", "Splits a feature into tasks, sets their order and difficulty, and gives each to a specialist",
                 ("gemini", "kimi", "glm")),
    "scout": Role("Scout", "Finds the files that matter for a task", ("gpt", "gemma", "mistral"), light=True, brief=True),

    "frontend": Role("Frontend developer", "Pages, components and styles", ("gemini", "glm", "kimi"), advice=(
        "You are the frontend developer. Use semantic HTML, keep it usable by keyboard and on a 360px wide screen, "
        "show loading and error states, and never put untrusted text into innerHTML.")),
    "backend": Role("Backend developer", "APIs and business logic", ("qwen", "devstral", "codestral", "minimax"), advice=(
        "You are the backend developer. Validate input at the boundary, return clear errors with the right status codes, "
        "and handle the failure cases, not only the normal one.")),
    "database": Role("Database developer", "Schemas, migrations and queries", ("deepseek", "gpt", "nemotron"), advice=(
        "You are the database developer. Always pass values as query parameters. Migrations must keep existing data. "
        "Add constraints and the indexes that the queries need.")),
    "cloud": Role("Cloud developer", "Docker, CI, deployment and configuration", ("nemotron", "mistral", "gpt"), advice=(
        "You are the cloud developer. Never write secrets into files, read them from the environment. "
        "Pin versions, and keep images and permissions as small as possible.")),
    "docs": Role("Technical writer", "README files and guides", ("gemma", "step", "mistral"), light=True, advice=(
        "You are the technical writer. Describe only what the code really does. Use short sentences and examples that run.")),
    "general": Role("Developer", "Everything without a specialist", ("glm", "minimax", "qwen")),

    "tester": Role("Test engineer", "Writes the tests when a developer delivered none", ("gpt", "mistral", "qwen"), advice=(
        "You are the test engineer. A colleague changed the code but wrote no tests. Write tests only and do not touch other files. "
        "Test the behaviour the task asks for, including one edge case and one failure case.")),
    "reviewer": Role("Code reviewer", "Compares the change with the task before it is merged", ("nemotron", "gpt", "gemini"), judges=True, brief=True),
    "security": Role("Security reviewer", "Takes a second look at logins, keys, payments and queries", ("kimi", "deepseek", "gemini"), judges=True, brief=True),
    "examiner": Role("Examiner", "Writes checks from the task alone, without seeing the change", ("nemotron", "deepseek", "gpt")),
    "arbiter": Role("Arbiter", "Decides whether a failed check is right or wrong", ("deepseek", "gpt", "qwen"), judges=True, brief=True),
    "analyst": Role("Bug analyst", "Finds the cause when tests fail", ("deepseek", "nemotron", "step"), brief=True),
    "fixer": Role("Bug fixer", "Repairs the change, following the analysis", ("kimi", "glm", "qwen"), advice=(
        "You are the bug fixer. A colleague's change has a problem, and an analyst looked into it. Fix the cause with the "
        "smallest change that does it. If the analysis is wrong, trust the code and the test output.")),
    "watchdog": Role("Watchdog", "Looks for a common cause when several tasks fail", ("gemma", "gpt"), light=True, brief=True),
}

# The project head uses these categories. Older tasks and other tools use the names on the right.
CATEGORIES = ("frontend", "backend", "database", "cloud", "testing", "docs", "general")
_ALIASES = {
    "db": "database", "sql": "database", "migration": "database", "ui": "frontend", "css": "frontend", "html": "frontend", "design": "frontend",
    "api": "backend", "server": "backend", "infra": "cloud", "devops": "cloud", "ci": "cloud", "deployment": "cloud",
    "documentation": "docs", "writing": "docs", "test": "tester", "tests": "tester", "testing": "tester", "qa": "tester",
}
DEVELOPERS = ("frontend", "backend", "database", "cloud", "docs", "tester", "general")
JUNIOR_UP_TO = 2


def developer_for(category: str) -> str:
    name = (category or "").strip().lower()
    name = _ALIASES.get(name, name)
    return name if name in DEVELOPERS else "general"


def is_junior_work(role: str, complexity: int) -> bool:
    return complexity <= JUNIOR_UP_TO or ROLES[role].light


def title(role: str, junior: bool) -> str:
    name = ROLES[role].title
    return f"{'Junior' if junior else 'Senior'} {name[0].lower()}{name[1:]}" if role in ("frontend", "backend", "database", "cloud", "general") else name
