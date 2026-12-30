-- The files that a task will probably change, as the project head expects it. Tasks with different files can be worked on at the same time.
ALTER TABLE tasks ADD COLUMN IF NOT EXISTS files TEXT[] NOT NULL DEFAULT '{}';
