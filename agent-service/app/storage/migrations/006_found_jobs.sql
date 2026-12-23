-- Jobs the app found by itself: the page with the form (it can differ from the page to read), when a
-- company's feed last listed the job as open, and the ones the user said no to.
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS apply_url TEXT;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS last_open_at TIMESTAMPTZ;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS skipped_at TIMESTAMPTZ;
