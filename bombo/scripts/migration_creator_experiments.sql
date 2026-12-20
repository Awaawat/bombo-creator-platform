-- Isolated, repeatable schema for positioning experiments and their confirmation/results.
-- Apply manually only after confirming and backing up the target database.
BEGIN;

CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_accounts_user_id_id ON creator_accounts(user_id, id);

CREATE TABLE IF NOT EXISTS creator_experiments (
    id BIGSERIAL PRIMARY KEY,
    account_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    strategy_version INTEGER NOT NULL,
    objective VARCHAR(32) NOT NULL,
    original_idea TEXT NOT NULL,
    conflict_reason TEXT NOT NULL,
    risk_level VARCHAR(16) NOT NULL DEFAULT 'high' CHECK (risk_level = 'high'),
    experiment_type VARCHAR(32) NOT NULL DEFAULT 'positioning_test' CHECK (experiment_type = 'positioning_test'),
    user_confirmed_at TIMESTAMPTZ NOT NULL,
    generated_topics JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT fk_creator_experiments_account_user
        FOREIGN KEY (user_id, account_id) REFERENCES creator_accounts(user_id, id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_experiments_id_account_user
    ON creator_experiments(id, account_id, user_id);
CREATE INDEX IF NOT EXISTS idx_creator_experiments_account_time
    ON creator_experiments(account_id, created_at DESC);

ALTER TABLE content_publications
    ADD COLUMN IF NOT EXISTS positioning_experiment_id BIGINT;
DO $$ BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'fk_content_publications_positioning_experiment'
    ) THEN
        ALTER TABLE content_publications
            ADD CONSTRAINT fk_content_publications_positioning_experiment
            FOREIGN KEY (positioning_experiment_id, account_id, user_id)
            REFERENCES creator_experiments(id, account_id, user_id) ON DELETE RESTRICT;
    END IF;
END $$;
CREATE INDEX IF NOT EXISTS idx_content_publications_positioning_experiment
    ON content_publications(positioning_experiment_id) WHERE positioning_experiment_id IS NOT NULL;

CREATE TABLE IF NOT EXISTS creator_experiment_confirmations (
    token_id UUID PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    account_id BIGINT NOT NULL,
    strategy_version INTEGER NOT NULL,
    idea_hash CHAR(64) NOT NULL,
    conflict_reason TEXT NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    consumed_at TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (token_id, user_id, account_id),
    FOREIGN KEY (user_id, account_id) REFERENCES creator_accounts(user_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_creator_experiment_confirmations_expiry
    ON creator_experiment_confirmations(expires_at);

CREATE TABLE IF NOT EXISTS creator_topic_result_staging (
    token_id UUID PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    account_id BIGINT NOT NULL,
    idea_hash CHAR(64) NOT NULL,
    status VARCHAR(16) NOT NULL CHECK (status IN ('pending', 'stored', 'committed')),
    result JSONB NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id, account_id) REFERENCES creator_accounts(user_id, id) ON DELETE CASCADE,
    FOREIGN KEY (token_id, user_id, account_id)
        REFERENCES creator_experiment_confirmations(token_id, user_id, account_id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_creator_topic_result_staging_expiry
    ON creator_topic_result_staging(expires_at);

COMMIT;
