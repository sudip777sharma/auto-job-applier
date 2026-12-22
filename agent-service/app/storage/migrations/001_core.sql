-- Core tables. Additive only: later migrations must not drop or rewrite data.

CREATE TABLE IF NOT EXISTS candidate_facts (
    id             BIGSERIAL PRIMARY KEY,
    key            TEXT        NOT NULL,
    value          JSONB       NOT NULL,
    status         TEXT        NOT NULL CHECK (status IN ('verified', 'user_preference', 'inferred', 'unknown')),
    source         TEXT        NOT NULL CHECK (length(source) > 0),
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    superseded_at  TIMESTAMPTZ
);
-- History is kept; exactly one current row per key.
CREATE UNIQUE INDEX IF NOT EXISTS candidate_facts_current_key
    ON candidate_facts (key) WHERE superseded_at IS NULL;

CREATE TABLE IF NOT EXISTS jobs (
    id              BIGSERIAL PRIMARY KEY,
    source          TEXT        NOT NULL,             -- 'naukri', 'company_site', 'manual'...
    source_job_id   TEXT        NOT NULL,             -- the site's own id, or the URL for manual jobs
    url             TEXT        NOT NULL,
    company         TEXT        NOT NULL,
    title           TEXT        NOT NULL,
    location        TEXT        NOT NULL DEFAULT '',
    canonical_key   TEXT        NOT NULL,             -- same role seen on two sites shares this
    description     TEXT,
    first_seen_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (source, source_job_id)
);
CREATE INDEX IF NOT EXISTS jobs_canonical_key ON jobs (canonical_key);

CREATE TABLE IF NOT EXISTS applications (
    id            BIGSERIAL PRIMARY KEY,
    task_id       TEXT        NOT NULL UNIQUE,
    job_id        BIGINT      NOT NULL REFERENCES jobs (id),
    status        TEXT        NOT NULL CHECK (status IN (
                      'started', 'waiting_user', 'awaiting_approval', 'submitted',
                      'submitted_unconfirmed', 'cancelled', 'stuck', 'failed')),
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    submitted_at  TIMESTAMPTZ
);
-- The database itself refuses a second live or sent application for one job.
CREATE UNIQUE INDEX IF NOT EXISTS applications_one_live_per_job
    ON applications (job_id) WHERE status NOT IN ('cancelled', 'failed');

CREATE TABLE IF NOT EXISTS audit_events (
    id        BIGSERIAL PRIMARY KEY,
    task_id   TEXT        NOT NULL,
    kind      TEXT        NOT NULL,
    data      JSONB       NOT NULL DEFAULT '{}'::jsonb,
    at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS audit_events_task ON audit_events (task_id, id);

-- Audit rows are append-only.
CREATE OR REPLACE FUNCTION audit_events_no_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is append-only';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS audit_events_append_only ON audit_events;
CREATE TRIGGER audit_events_append_only BEFORE UPDATE OR DELETE ON audit_events
    FOR EACH ROW EXECUTE FUNCTION audit_events_no_change();
