-- What a learned skill gets past: the step of the site (path with ids as *, and first heading)
-- and the questions the agent had for the user there. Used to offer the skill again only when
-- the same obstacle comes up on the same site.
ALTER TABLE skills ADD COLUMN IF NOT EXISTS obstacle JSONB NOT NULL DEFAULT '{}'::jsonb;
