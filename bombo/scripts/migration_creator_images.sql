-- Task 9B image workstream. Apply explicitly to an isolated/test database first.
BEGIN;

-- Encrypted user API keys for image providers
CREATE TABLE IF NOT EXISTS user_api_credentials (
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    provider VARCHAR(64) NOT NULL,
    api_key_encrypted TEXT NOT NULL,
    model_id VARCHAR(128) NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, provider)
);

-- Image creation sessions tied to a Task 9A user draft version
CREATE TABLE IF NOT EXISTS creator_image_sessions (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    draft_version_id BIGINT NOT NULL,
    aspect_ratio VARCHAR(8) NOT NULL CHECK (aspect_ratio IN ('3:4', '1:1')),
    image_count SMALLINT NOT NULL CHECK (image_count BETWEEN 1 AND 9),
    status VARCHAR(16) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    provider VARCHAR(64),
    model_id VARCHAR(128),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, id),
    FOREIGN KEY (user_id, draft_version_id)
        REFERENCES creator_draft_versions(user_id, id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_creator_image_sessions_user
    ON creator_image_sessions(user_id, created_at DESC);

-- Async generation tasks (idempotent via client_task_id)
CREATE TABLE IF NOT EXISTS creator_image_tasks (
    id BIGSERIAL PRIMARY KEY,
    image_session_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    client_task_id UUID NOT NULL,
    status VARCHAR(16) NOT NULL DEFAULT 'running'
        CHECK (status IN ('running', 'complete', 'failed', 'cancelled')),
    prompt_set JSONB NOT NULL,
    generated_asset_ids BIGINT[],
    error_message TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, client_task_id),
    FOREIGN KEY (user_id, image_session_id)
        REFERENCES creator_image_sessions(user_id, id) ON DELETE CASCADE
);

-- Image assets: reference uploads, AI-generated, final (canvas-rendered)
CREATE TABLE IF NOT EXISTS creator_image_assets (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    image_session_id BIGINT NOT NULL,
    asset_type VARCHAR(16) NOT NULL CHECK (asset_type IN ('reference', 'generated', 'final')),
    storage_key VARCHAR(512) NOT NULL,
    mime_type VARCHAR(64) NOT NULL,
    byte_size INTEGER NOT NULL CHECK (byte_size > 0),
    width INTEGER,
    height INTEGER,
    ref_index SMALLINT,
    prompt TEXT,
    text_overlay JSONB,
    provider VARCHAR(64),
    model_id VARCHAR(128),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, id),
    FOREIGN KEY (user_id, image_session_id)
        REFERENCES creator_image_sessions(user_id, id) ON DELETE CASCADE
);
CREATE INDEX IF NOT EXISTS idx_creator_image_assets_session_order
    ON creator_image_assets(user_id, image_session_id, ref_index);
CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_image_assets_ref_index
    ON creator_image_assets(user_id, image_session_id, asset_type, ref_index)
    WHERE ref_index IS NOT NULL;

-- Link publications to image sessions (one publication can have multiple image sets)
CREATE TABLE IF NOT EXISTS publication_image_links (
    id BIGSERIAL PRIMARY KEY,
    publication_id BIGINT NOT NULL,
    image_session_id BIGINT NOT NULL,
    link_order SMALLINT NOT NULL DEFAULT 0,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (publication_id, image_session_id),
    FOREIGN KEY (publication_id) REFERENCES content_publications(id) ON DELETE CASCADE,
    FOREIGN KEY (image_session_id) REFERENCES creator_image_sessions(id) ON DELETE CASCADE
);

COMMIT;
