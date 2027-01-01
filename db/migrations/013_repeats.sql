-- Jobs that the team does again every night or every week. Each time a new task is created from it.
CREATE TABLE IF NOT EXISTS repeats (
    id                  SERIAL PRIMARY KEY,
    project_id          TEXT NOT NULL,
    repo_url            TEXT NOT NULL,
    title               TEXT NOT NULL,
    category            TEXT NOT NULL,
    description         TEXT,
    acceptance_criteria TEXT,
    complexity_score    INTEGER NOT NULL DEFAULT 2,
    days                INTEGER NOT NULL CHECK (days IN (1, 7)),
    next_at             TIMESTAMPTZ NOT NULL,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
-- The job that a task came from. No reference: the task still has to say so when the job is gone.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS repeat_id INTEGER;
