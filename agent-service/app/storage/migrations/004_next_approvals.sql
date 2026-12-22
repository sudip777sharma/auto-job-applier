-- Next/Continue buttons the user said only move to the next step, per site and step, so
-- the same button on the same step of the same site isn't asked about again. A press
-- that the page answered by trying to send something removes the row.
CREATE TABLE IF NOT EXISTS next_approvals (
    host        TEXT        NOT NULL,
    step        TEXT        NOT NULL,  -- path with ids replaced by *, first heading, button label
    approved_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (host, step)
);
