-- Add retry_count and worker_provider columns
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS retry_count INTEGER NOT NULL DEFAULT 0;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS worker_provider TEXT;

-- Drop old constraint and recreate with stalled + tests_failed statuses
ALTER TABLE tasks DROP CONSTRAINT IF EXISTS tasks_status_check;
ALTER TABLE tasks ADD CONSTRAINT tasks_status_check CHECK (status IN (
    'pending', 'ready', 'blocked', 'in_progress', 'done',
    'failed', 'waiting_quota', 'tests_failed', 'stalled'
));
