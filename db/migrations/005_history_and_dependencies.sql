-- A task can wait for several others. tasks.depends_on keeps the first one for older clients.
CREATE TABLE IF NOT EXISTS task_dependencies (
    task_id         INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    depends_on_id   INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    PRIMARY KEY (task_id, depends_on_id),
    CHECK (task_id <> depends_on_id)
);
CREATE INDEX IF NOT EXISTS idx_task_dependencies_parent ON task_dependencies (depends_on_id);
INSERT INTO task_dependencies (task_id, depends_on_id)
    SELECT id, depends_on FROM tasks WHERE depends_on IS NOT NULL AND depends_on <> id
    ON CONFLICT DO NOTHING;

-- What happened to a task, in order.
CREATE TABLE IF NOT EXISTS task_events (
    id              BIGSERIAL PRIMARY KEY,
    task_id         INTEGER NOT NULL REFERENCES tasks(id) ON DELETE CASCADE,
    kind            TEXT NOT NULL,
    message         TEXT NOT NULL,
    detail          TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_task_events_task ON task_events (task_id, id);

-- Every call to a language model, including the ones that failed.
CREATE TABLE IF NOT EXISTS llm_calls (
    id                  BIGSERIAL PRIMARY KEY,
    task_id             INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
    role                TEXT NOT NULL,
    provider            TEXT NOT NULL,
    model               TEXT NOT NULL,
    ok                  BOOLEAN NOT NULL,
    prompt_tokens       INTEGER NOT NULL DEFAULT 0,
    completion_tokens   INTEGER NOT NULL DEFAULT 0,
    duration_ms         INTEGER NOT NULL DEFAULT 0,
    error               TEXT,
    created_at          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_llm_calls_created ON llm_calls (created_at);

-- Switches that have to survive a restart.
CREATE TABLE IF NOT EXISTS app_settings (
    key             TEXT PRIMARY KEY,
    value           TEXT NOT NULL
);

-- claim_token belongs to one run of one swarm worker. A run that lost its token may not touch the task any more.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS claim_token TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS recoveries INTEGER NOT NULL DEFAULT 0;

ALTER TABLE tasks DROP CONSTRAINT IF EXISTS tasks_status_check;
ALTER TABLE tasks ADD CONSTRAINT tasks_status_check CHECK (status IN (
    'pending', 'ready', 'blocked', 'in_progress', 'done', 'failed',
    'waiting_quota', 'tests_failed', 'stalled', 'cancelled'
));

-- What became of the code a model wrote. The router prefers the models that do well here.
ALTER TABLE llm_calls ADD COLUMN IF NOT EXISTS outcome TEXT
    CHECK (outcome IN ('passed', 'tests_failed', 'rejected', 'unusable'));
