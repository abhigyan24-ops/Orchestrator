-- When the team may begin with a task. Empty means right away.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS start_at TIMESTAMPTZ;
-- How many lines the change adds and removes, to see which sizes work out.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS lines INTEGER;
