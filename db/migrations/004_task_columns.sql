-- Task fields the code already writes but the schema never had.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS brief TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS acceptance_criteria TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS complexity_score INTEGER NOT NULL DEFAULT 1;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS partial_summary TEXT;
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS working_branch TEXT;
