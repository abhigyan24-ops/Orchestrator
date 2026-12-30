-- How far a run has come with a task. An interrupted task goes on from here instead of paying for the same work twice.
-- The state is JSON, but it can hold source code with any character in it, and jsonb would refuse some of those.
CREATE TABLE IF NOT EXISTS task_progress (
    task_id     INTEGER PRIMARY KEY REFERENCES tasks(id) ON DELETE CASCADE,
    state       TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- What a person wanted to be different after they saw the result, in the control room or in a review on GitHub.
CREATE TABLE IF NOT EXISTS task_requests (
    id          BIGSERIAL PRIMARY KEY,
    task_id     INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    text        TEXT NOT NULL,
    source      TEXT,                               -- the review or comment on GitHub, so that each one is taken once
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (task_id, source)
);
