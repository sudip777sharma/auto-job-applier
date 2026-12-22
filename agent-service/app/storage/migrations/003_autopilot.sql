-- One row per run of the one-screen flow. `data` is the whole state the home page shows
-- (phase, steps, job, the question or review waiting for the user), so a run that is
-- waiting for the user is still there after the app restarts. The application itself
-- is resumed from its LangGraph checkpoint; this row only says which one.
CREATE TABLE IF NOT EXISTS autopilot_runs (
    id          BIGSERIAL PRIMARY KEY,
    data        JSONB       NOT NULL,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
