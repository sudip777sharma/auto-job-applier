-- The texts of open jobs that were worth reading and what the rules read in them, so that the next look downloads and
-- reads only what is new or changed. "rules" names the version of the rules (app/discovery/facts.py).
CREATE TABLE IF NOT EXISTS postings (
    source TEXT NOT NULL,
    source_job_id TEXT NOT NULL,
    updated TEXT NOT NULL DEFAULT '',
    body TEXT NOT NULL DEFAULT '',
    facts JSONB,
    rules TEXT NOT NULL DEFAULT '',
    seen_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (source, source_job_id)
);
