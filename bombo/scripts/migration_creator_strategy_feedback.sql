-- 新增内容经营模块。只在确认目标数据库并备份后手动执行。
-- 本脚本不会改动现有视频、用户、订阅数据，不会自动连接生产库。
BEGIN;
CREATE TABLE IF NOT EXISTS creator_accounts (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    platform VARCHAR(32) NOT NULL CHECK (platform IN ('xiaohongshu', 'bilibili')),
    platform_account_id VARCHAR(128) NOT NULL,
    display_name VARCHAR(128) NOT NULL,
    profile_url TEXT,
    status VARCHAR(20) NOT NULL DEFAULT 'active',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, platform, platform_account_id)
);
CREATE INDEX IF NOT EXISTS idx_creator_accounts_user_id ON creator_accounts(user_id);

CREATE TABLE IF NOT EXISTS account_strategies (
    account_id BIGINT PRIMARY KEY REFERENCES creator_accounts(id) ON DELETE CASCADE,
    strategy_version INTEGER NOT NULL,
    strategy JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS account_strategy_versions (
    id BIGSERIAL PRIMARY KEY,
    account_id BIGINT NOT NULL REFERENCES creator_accounts(id) ON DELETE CASCADE,
    strategy_version INTEGER NOT NULL,
    strategy JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (account_id, strategy_version)
);
CREATE TABLE IF NOT EXISTS content_publications (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    account_id BIGINT NOT NULL REFERENCES creator_accounts(id) ON DELETE CASCADE,
    platform VARCHAR(32) NOT NULL,
    platform_content_id VARCHAR(128),
    title TEXT NOT NULL,
    content_url TEXT,
    published_at TIMESTAMPTZ NOT NULL,
    objective VARCHAR(32) NOT NULL DEFAULT 'reach',
    content_features JSONB NOT NULL DEFAULT '{}'::jsonb,
    strategy_version INTEGER,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_content_publications_user_time ON content_publications(user_id, published_at DESC);
CREATE UNIQUE INDEX IF NOT EXISTS uq_content_publication_platform_id
    ON content_publications(account_id, platform_content_id) WHERE platform_content_id IS NOT NULL;

-- 每条快照为某时刻的累计值。NULL 表示未知，0 表示已确认没有。
CREATE TABLE IF NOT EXISTS metric_snapshots (
    id BIGSERIAL PRIMARY KEY,
    publication_id BIGINT NOT NULL REFERENCES content_publications(id) ON DELETE CASCADE,
    snapshot_time TIMESTAMPTZ NOT NULL,
    impressions BIGINT CHECK (impressions >= 0),
    views BIGINT CHECK (views >= 0),
    likes BIGINT CHECK (likes >= 0),
    favorites BIGINT CHECK (favorites >= 0),
    comments BIGINT CHECK (comments >= 0),
    shares BIGINT CHECK (shares >= 0),
    followers_gained BIGINT CHECK (followers_gained >= 0),
    profile_visits BIGINT CHECK (profile_visits >= 0),
    source VARCHAR(32) NOT NULL DEFAULT 'manual',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (publication_id, snapshot_time)
);
CREATE INDEX IF NOT EXISTS idx_metric_snapshots_publication_time ON metric_snapshots(publication_id, snapshot_time DESC);
CREATE TABLE IF NOT EXISTS business_events (
    id BIGSERIAL PRIMARY KEY,
    event_key UUID NOT NULL,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    account_id BIGINT NOT NULL REFERENCES creator_accounts(id) ON DELETE CASCADE,
    publication_id BIGINT REFERENCES content_publications(id) ON DELETE RESTRICT,
    event_type VARCHAR(32) NOT NULL CHECK (event_type IN ('consultation', 'valid_lead', 'order', 'refund')),
    event_time TIMESTAMPTZ NOT NULL,
    amount NUMERIC(14,2) NOT NULL DEFAULT 0 CHECK (amount >= 0),
    attribution_method VARCHAR(32) NOT NULL DEFAULT 'user_confirmed',
    source VARCHAR(32) NOT NULL DEFAULT 'manual',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, event_key)
);
CREATE INDEX IF NOT EXISTS idx_business_events_account_time ON business_events(account_id, event_time DESC);
COMMIT;
