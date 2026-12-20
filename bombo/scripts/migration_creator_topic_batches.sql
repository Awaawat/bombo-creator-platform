-- Verified topic cards available as creator copywriting sources.
BEGIN;
CREATE TABLE IF NOT EXISTS creator_topic_batches (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    account_id BIGINT NOT NULL,
    strategy_version INTEGER NOT NULL,
    idea TEXT NOT NULL CHECK (length(btrim(idea)) BETWEEN 1 AND 500),
    objective VARCHAR(32) NOT NULL,
    assessment JSONB NOT NULL,
    topics JSONB NOT NULL CHECK (jsonb_typeof(topics) = 'array' AND jsonb_array_length(topics) = 3),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, id),
    UNIQUE (id, user_id, account_id),
    FOREIGN KEY (user_id, account_id) REFERENCES creator_accounts(user_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_creator_topic_batches_owner ON creator_topic_batches(user_id, account_id, created_at DESC);
ALTER TABLE creator_draft_sessions ADD COLUMN IF NOT EXISTS source_batch_id BIGINT;
DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_creator_draft_sessions_source_batch') THEN
        ALTER TABLE creator_draft_sessions ADD CONSTRAINT fk_creator_draft_sessions_source_batch
          FOREIGN KEY (user_id, account_id, source_batch_id) REFERENCES creator_topic_batches(user_id, account_id, id) ON DELETE RESTRICT;
    END IF;
END $$;
COMMIT;
