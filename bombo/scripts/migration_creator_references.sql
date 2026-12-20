-- Apply after migration_creator_strategy_feedback.sql. Keep the saved snapshot
-- independent of monitor pool expiry and of other accounts' preferences.
BEGIN;
CREATE TABLE IF NOT EXISTS creator_references (
    id BIGSERIAL PRIMARY KEY,
    account_id BIGINT NOT NULL REFERENCES creator_accounts(id) ON DELETE CASCADE,
    platform VARCHAR(32) NOT NULL,
    source_id VARCHAR(128) NOT NULL,
    card JSONB NOT NULL,
    preferences JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (account_id, platform, source_id)
);
CREATE INDEX IF NOT EXISTS idx_creator_references_recent
    ON creator_references(account_id, updated_at DESC, id DESC);
COMMIT;
