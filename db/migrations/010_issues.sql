-- The issue on GitHub that a plan began with. issue_by names its author when that person cannot write to the repository:
-- what the team builds from it is then never merged without a person.
ALTER TABLE plans ADD COLUMN IF NOT EXISTS issue INTEGER;
ALTER TABLE plans ADD COLUMN IF NOT EXISTS issue_by TEXT;
