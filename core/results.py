"""How the team's work on real repositories ended, by kind and by size. People who run such teams found that this shows best
what to give to them: one of them stopped a whole kind of work after seeing that only 8% of it was accepted."""
from core import team
from db.connection import get_connection

SIZES = ((50, "Up to 50 lines"), (200, "51 to 200 lines"), (None, "More than 200 lines"))


def size_of(lines: int) -> str:
    return next(name for most, name in SIZES if most is None or lines <= most)


async def overview() -> dict:
    """Only work that is over counts. Merged is accepted, by the team or by a person. Closed, cancelled and given up is not.
    A cancelled task without a pull request says nothing, because nobody saw a result."""
    async with get_connection() as c:
        rows = await c.fetch("""
            SELECT category, lines, status FROM tasks
            WHERE repo_url IS NOT NULL AND (status IN ('done', 'cancelled') AND pr_url IS NOT NULL OR status IN ('failed', 'tests_failed'))
        """)
    kinds, sizes = {}, {name: [0, 0] for _, name in SIZES}
    for r in rows:
        groups = [kinds.setdefault(team.ROLES[team.developer_for(r["category"])].title, [0, 0])]
        if r["lines"] is not None:
            groups.append(sizes[size_of(r["lines"])])
        for group in groups:
            group[0] += r["status"] == "done"
            group[1] += 1
    listed = lambda groups: [{"name": name, "accepted": a, "all": n} for name, (a, n) in groups if n]        # noqa: E731
    return {"accepted": sum(r["status"] == "done" for r in rows), "all": len(rows),
            "kinds": listed(sorted(kinds.items(), key=lambda k: (-k[1][1], k[0]))), "sizes": listed(sizes.items())}
