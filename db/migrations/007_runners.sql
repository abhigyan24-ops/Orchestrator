-- Computers that let their coding tools work for the team. Only a hash of each key is stored.
CREATE TABLE IF NOT EXISTS runners (
    id              SERIAL PRIMARY KEY,
    name            TEXT NOT NULL UNIQUE,
    key_hash        TEXT NOT NULL UNIQUE,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
