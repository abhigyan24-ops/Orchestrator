-- A conversation with the project head about one feature, and the draft of its tasks.
-- Real tasks are only created when a person approves the draft.
CREATE TABLE IF NOT EXISTS plans (
    id              SERIAL PRIMARY KEY,
    project_id      TEXT NOT NULL,
    repo_url        TEXT,
    outline         TEXT NOT NULL DEFAULT '',       -- names of files and functions, never code
    outline_at      TIMESTAMPTZ,
    tasks           JSONB NOT NULL DEFAULT '[]',
    version         INTEGER NOT NULL DEFAULT 1,     -- goes up with every change of the draft
    turn            TEXT,                           -- set while the head thinks. An answer with another token is too late
    error           TEXT,                           -- why the head could not answer the last message
    approved_at     TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_plans_open ON plans (updated_at) WHERE approved_at IS NULL;

CREATE TABLE IF NOT EXISTS plan_messages (
    id              BIGSERIAL PRIMARY KEY,
    plan_id         INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    author          TEXT NOT NULL CHECK (author IN ('you', 'head', 'note')),   -- a note is written by the program
    text            TEXT NOT NULL,
    asks            BOOLEAN NOT NULL DEFAULT FALSE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_plan_messages_plan ON plan_messages (plan_id, id);
