-- Product tables: documents + chunks (RAG), structured profile items,
-- preference memory, approved answers, job analysis, tracker fields,
-- domain approvals and the procedural skill registry.
-- Additive except the applications status constraint, whose existing
-- values are mapped before the new constraint is added.

ALTER TABLE candidate_facts ADD COLUMN IF NOT EXISTS confidence REAL CHECK (confidence IS NULL OR confidence BETWEEN 0 AND 1);
ALTER TABLE candidate_facts ADD COLUMN IF NOT EXISTS document_id BIGINT;

CREATE TABLE IF NOT EXISTS documents (
    id             BIGSERIAL PRIMARY KEY,
    kind           TEXT        NOT NULL CHECK (kind IN ('resume', 'project', 'experience', 'certification', 'answer', 'other')),
    title          TEXT        NOT NULL,
    original_name  TEXT        NOT NULL,
    stored_path    TEXT        NOT NULL,          -- inside the controlled document store
    sha256         TEXT        NOT NULL,
    mime           TEXT        NOT NULL,
    version        INT         NOT NULL DEFAULT 1,
    parent_id      BIGINT REFERENCES documents (id), -- a tailored resume points at its original
    is_original    BOOLEAN     NOT NULL DEFAULT TRUE,
    archived       BOOLEAN     NOT NULL DEFAULT FALSE,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (sha256)
);

CREATE TABLE IF NOT EXISTS chunks (
    id               BIGSERIAL PRIMARY KEY,
    document_id      BIGINT      NOT NULL REFERENCES documents (id) ON DELETE CASCADE,
    ordinal          INT         NOT NULL,
    section          TEXT        NOT NULL DEFAULT '',
    page             INT,
    text             TEXT        NOT NULL,
    tsv              TSVECTOR GENERATED ALWAYS AS (to_tsvector('english', section || ' ' || text)) STORED,
    embedding        REAL[],                       -- portable; pgvector column added when available
    embedding_model  TEXT,
    UNIQUE (document_id, ordinal)
);
CREATE INDEX IF NOT EXISTS chunks_tsv ON chunks USING GIN (tsv);

CREATE TABLE IF NOT EXISTS profile_items (
    id           BIGSERIAL PRIMARY KEY,
    kind         TEXT        NOT NULL CHECK (kind IN ('experience', 'project', 'education', 'certification', 'link')),
    title        TEXT        NOT NULL,
    organization TEXT        NOT NULL DEFAULT '',
    start_date   DATE,
    end_date     DATE,                             -- NULL with is_current = ongoing
    is_current   BOOLEAN     NOT NULL DEFAULT FALSE,
    description  TEXT        NOT NULL DEFAULT '',
    skills       TEXT[]      NOT NULL DEFAULT '{}',
    url          TEXT,
    status       TEXT        NOT NULL CHECK (status IN ('verified', 'user_preference', 'inferred', 'unknown')),
    source       TEXT        NOT NULL,
    confidence   REAL,
    document_id  BIGINT REFERENCES documents (id),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Memory A: user-approved preferences and corrections. Soft-deleted so a
-- "forget" is visible in history but never used again.
CREATE TABLE IF NOT EXISTS preferences (
    id          BIGSERIAL PRIMARY KEY,
    key         TEXT        NOT NULL,
    value       JSONB       NOT NULL,
    origin      TEXT        NOT NULL CHECK (origin IN ('user', 'correction', 'imported')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    deleted_at  TIMESTAMPTZ
);
CREATE UNIQUE INDEX IF NOT EXISTS preferences_live_key ON preferences (key) WHERE deleted_at IS NULL;

CREATE TABLE IF NOT EXISTS approved_answers (
    id             BIGSERIAL PRIMARY KEY,
    question_norm  TEXT        NOT NULL UNIQUE,
    question       TEXT        NOT NULL,
    answer         TEXT        NOT NULL,
    evidence       JSONB       NOT NULL DEFAULT '[]'::jsonb,
    approved_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    use_count      INT         NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS job_analysis (
    job_id      BIGINT PRIMARY KEY REFERENCES jobs (id) ON DELETE CASCADE,
    analysis    JSONB       NOT NULL,
    match       JSONB,
    score       REAL,
    model       TEXT        NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Tracker: wider status set and the fields the user tracks.
UPDATE applications SET status = 'preparing' WHERE status = 'started';
UPDATE applications SET status = 'ready_for_review' WHERE status = 'awaiting_approval';
ALTER TABLE applications DROP CONSTRAINT IF EXISTS applications_status_check;
ALTER TABLE applications ADD CONSTRAINT applications_status_check CHECK (status IN (
    'shortlisted', 'preparing', 'waiting_user', 'ready_for_review', 'submitted', 'submitted_unconfirmed',
    'interview', 'offer', 'rejected', 'withdrawn', 'cancelled', 'stuck', 'failed'));
ALTER TABLE applications ADD COLUMN IF NOT EXISTS resume_document_id BIGINT REFERENCES documents (id);
ALTER TABLE applications ADD COLUMN IF NOT EXISTS match_score REAL;
ALTER TABLE applications ADD COLUMN IF NOT EXISTS follow_up_on DATE;
ALTER TABLE applications ADD COLUMN IF NOT EXISTS notes TEXT NOT NULL DEFAULT '';
DROP INDEX IF EXISTS applications_one_live_per_job;
CREATE UNIQUE INDEX IF NOT EXISTS applications_one_per_job
    ON applications (job_id) WHERE status NOT IN ('cancelled', 'failed', 'withdrawn');

CREATE TABLE IF NOT EXISTS application_answers (
    id              BIGSERIAL PRIMARY KEY,
    application_id  BIGINT      NOT NULL REFERENCES applications (id) ON DELETE CASCADE,
    field_label     TEXT        NOT NULL,
    answer          TEXT        NOT NULL,
    source          TEXT        NOT NULL,         -- 'fact:<key>', 'user', 'generated', 'approved_answer:<id>'
    evidence        JSONB       NOT NULL DEFAULT '[]'::jsonb,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS domains (
    host        TEXT PRIMARY KEY,
    status      TEXT        NOT NULL CHECK (status IN ('approved', 'blocked', 'pending')),
    note        TEXT        NOT NULL DEFAULT '',
    decided_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Memory B: procedural skills, versioned, trusted only after validation.
CREATE TABLE IF NOT EXISTS skills (
    id               BIGSERIAL PRIMARY KEY,
    name             TEXT        NOT NULL UNIQUE,
    domain           TEXT        NOT NULL,
    purpose          TEXT        NOT NULL,
    status           TEXT        NOT NULL CHECK (status IN ('draft', 'validated', 'trusted', 'retired')),
    current_version  INT         NOT NULL DEFAULT 1,
    created_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS skill_versions (
    skill_id       BIGINT      NOT NULL REFERENCES skills (id) ON DELETE CASCADE,
    version        INT         NOT NULL,
    procedure      JSONB       NOT NULL,
    confidence     REAL        NOT NULL DEFAULT 0,
    created_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    validated_at   TIMESTAMPTZ,
    PRIMARY KEY (skill_id, version)
);
CREATE TABLE IF NOT EXISTS skill_runs (
    id        BIGSERIAL PRIMARY KEY,
    skill_id  BIGINT      NOT NULL REFERENCES skills (id) ON DELETE CASCADE,
    version   INT         NOT NULL,
    ok        BOOLEAN     NOT NULL,
    detail    JSONB       NOT NULL DEFAULT '{}'::jsonb,
    at        TIMESTAMPTZ NOT NULL DEFAULT now()
);
