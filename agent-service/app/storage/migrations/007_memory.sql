-- What the app remembers of the user's answers. Next to each answer: the choices that form offered, the company it was
-- given for, and the question's meaning as numbers (from the search model named in meaning_of), so that the same
-- question in other words is found without working them out again.
ALTER TABLE approved_answers ADD COLUMN IF NOT EXISTS options JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE approved_answers ADD COLUMN IF NOT EXISTS company TEXT NOT NULL DEFAULT '';
ALTER TABLE approved_answers ADD COLUMN IF NOT EXISTS source TEXT NOT NULL DEFAULT 'user';
ALTER TABLE approved_answers ADD COLUMN IF NOT EXISTS meaning REAL[];
ALTER TABLE approved_answers ADD COLUMN IF NOT EXISTS meaning_of TEXT;

-- What an answer said before the user changed it. "Forget" deletes these too.
CREATE TABLE IF NOT EXISTS answer_history (
    id             BIGSERIAL PRIMARY KEY,
    question_norm  TEXT        NOT NULL,
    answer         TEXT        NOT NULL,
    answered_at    TIMESTAMPTZ NOT NULL,
    replaced_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS answer_history_question ON answer_history (question_norm, id DESC);
