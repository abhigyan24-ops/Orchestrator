-- Which conversation a task came from. Tasks from before this change do not know it.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS plan_id INTEGER REFERENCES plans(id) ON DELETE SET NULL;
CREATE INDEX IF NOT EXISTS idx_tasks_plan ON tasks (plan_id) WHERE plan_id IS NOT NULL;
