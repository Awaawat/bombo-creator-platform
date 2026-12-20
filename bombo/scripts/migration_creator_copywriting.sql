-- Task 9A copywriting data. Apply explicitly to an isolated/test database first.
BEGIN;

CREATE TABLE IF NOT EXISTS creator_writing_skills (
    id BIGSERIAL PRIMARY KEY,
    owner_user_id BIGINT REFERENCES users(id) ON DELETE CASCADE,
    owner_scope BIGINT NOT NULL DEFAULT 0,
    name VARCHAR(80) NOT NULL CHECK (length(btrim(name)) BETWEEN 1 AND 80),
    description VARCHAR(240) NOT NULL DEFAULT '',
    instruction TEXT NOT NULL CHECK (length(btrim(instruction)) BETWEEN 1 AND 8000),
    status VARCHAR(16) NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'archived')),
    version INTEGER NOT NULL DEFAULT 1 CHECK (version > 0),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (id, owner_user_id),
    UNIQUE (id, owner_scope),
    CHECK ((owner_user_id IS NULL AND owner_scope = 0) OR owner_scope = owner_user_id)
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_writing_skills_owner_name
    ON creator_writing_skills(owner_user_id, lower(name)) WHERE owner_user_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_writing_skills_builtin_name
    ON creator_writing_skills(lower(name)) WHERE owner_user_id IS NULL;
INSERT INTO creator_writing_skills(owner_user_id, owner_scope, name, description, instruction)
VALUES (NULL, 0, '故事结构示例', 'BOMBO 提供的写作 Skill 示例，可在每次创作时选择。',
        '遵循创作者提供的故事结构；只使用用户确认的事实，缺少信息时提出问题，不编造人物经历、对话、数据或结果。')
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS creator_draft_sessions (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    account_id BIGINT NOT NULL,
    source_batch_id BIGINT,
    source_experiment_id BIGINT,
    source_topic_index INTEGER,
    source_topic JSONB,
    idea VARCHAR(4000) NOT NULL CHECK (length(btrim(idea)) BETWEEN 1 AND 4000),
    skill_id BIGINT,
    skill_owner_scope BIGINT,
    skill_version INTEGER,
    skill_snapshot JSONB,
    state VARCHAR(16) NOT NULL DEFAULT 'active' CHECK (state IN ('active', 'archived')),
    head_version_id BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, id),
    FOREIGN KEY (user_id, account_id) REFERENCES creator_accounts(user_id, id) ON DELETE CASCADE,
    FOREIGN KEY (skill_id, skill_owner_scope) REFERENCES creator_writing_skills(id, owner_scope) ON DELETE RESTRICT,
    CHECK (skill_owner_scope IS NULL OR skill_owner_scope = 0 OR skill_owner_scope = user_id),
    CHECK ((skill_id IS NULL AND skill_owner_scope IS NULL AND skill_version IS NULL AND skill_snapshot IS NULL) OR
           (skill_id IS NOT NULL AND skill_owner_scope IS NOT NULL AND skill_version > 0 AND skill_snapshot IS NOT NULL)),
    CHECK ((num_nonnulls(source_batch_id, source_experiment_id) = 0 AND source_topic_index IS NULL AND source_topic IS NULL) OR
           (num_nonnulls(source_batch_id, source_experiment_id) = 1 AND source_topic_index IS NOT NULL AND source_topic_index BETWEEN 0 AND 2 AND source_topic IS NOT NULL))
);
CREATE INDEX IF NOT EXISTS idx_creator_draft_sessions_user_account
    ON creator_draft_sessions(user_id, account_id, updated_at DESC);

CREATE TABLE IF NOT EXISTS creator_draft_messages (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    session_id BIGINT NOT NULL,
    client_turn_id UUID,
    reply_to_message_id BIGINT,
    role VARCHAR(16) NOT NULL CHECK (role IN ('user', 'assistant')),
    text TEXT NOT NULL CHECK (length(text) BETWEEN 1 AND CASE WHEN role='user' THEN 4000 ELSE 132000 END),
    state VARCHAR(16) NOT NULL CHECK (state IN ('complete', 'running', 'failed', 'cancelled')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, id),
    UNIQUE (user_id, session_id, id),
    FOREIGN KEY (user_id, session_id) REFERENCES creator_draft_sessions(user_id, id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, session_id, reply_to_message_id)
        REFERENCES creator_draft_messages(user_id, session_id, id) ON DELETE CASCADE,
    CHECK ((role = 'user' AND client_turn_id IS NOT NULL AND reply_to_message_id IS NULL) OR
           (role = 'assistant' AND client_turn_id IS NULL AND reply_to_message_id IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_draft_messages_reply
    ON creator_draft_messages(user_id, session_id, reply_to_message_id) WHERE reply_to_message_id IS NOT NULL;
CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_draft_messages_client_turn
    ON creator_draft_messages(user_id, session_id, client_turn_id) WHERE client_turn_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_creator_draft_messages_session_order
    ON creator_draft_messages(user_id, session_id, id);

CREATE TABLE IF NOT EXISTS creator_draft_versions (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    session_id BIGINT NOT NULL,
    source VARCHAR(20) NOT NULL CHECK (source IN ('agent_original', 'user')),
    title VARCHAR(200) NOT NULL CHECK (length(btrim(title)) BETWEEN 1 AND 200),
    body TEXT NOT NULL CHECK (length(body) <= 20000),
    hashtags JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (
        jsonb_typeof(hashtags) = 'array' AND jsonb_array_length(hashtags) <= 20
    ),
    parent_version_id BIGINT,
    source_message_id BIGINT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, id),
    UNIQUE (user_id, session_id, id),
    FOREIGN KEY (user_id, session_id) REFERENCES creator_draft_sessions(user_id, id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, session_id, parent_version_id)
        REFERENCES creator_draft_versions(user_id, session_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (user_id, session_id, source_message_id)
        REFERENCES creator_draft_messages(user_id, session_id, id) ON DELETE RESTRICT,
    UNIQUE (user_id, session_id, source_message_id),
    CHECK ((source = 'agent_original' AND parent_version_id IS NULL) OR
           (source = 'user' AND parent_version_id IS NOT NULL))
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_draft_original ON creator_draft_versions(user_id,session_id) WHERE source='agent_original';
CREATE INDEX IF NOT EXISTS idx_creator_draft_versions_session_order
    ON creator_draft_versions(user_id, session_id, created_at, id);

DO $$ BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_creator_draft_sessions_head_version') THEN
        ALTER TABLE creator_draft_sessions
            ADD CONSTRAINT fk_creator_draft_sessions_head_version
            FOREIGN KEY (user_id, id, head_version_id)
                REFERENCES creator_draft_versions(user_id, session_id, id) ON DELETE RESTRICT;
    END IF;
END $$;

CREATE OR REPLACE FUNCTION prevent_creator_builtin_skill_mutation() RETURNS trigger AS $$
BEGIN
    IF OLD.owner_user_id IS NULL THEN
        RAISE EXCEPTION 'built-in writing skills are immutable' USING ERRCODE = '23514';
    END IF;
    IF TG_OP = 'UPDATE' AND NEW.owner_user_id IS DISTINCT FROM OLD.owner_user_id THEN
        RAISE EXCEPTION 'writing skill ownership is immutable' USING ERRCODE = '23514';
    END IF;
    RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_creator_writing_skills_protect_builtin ON creator_writing_skills;
CREATE TRIGGER trg_creator_writing_skills_protect_builtin
    BEFORE UPDATE OR DELETE ON creator_writing_skills
    FOR EACH ROW EXECUTE FUNCTION prevent_creator_builtin_skill_mutation();

CREATE OR REPLACE FUNCTION prevent_creator_agent_original_update() RETURNS trigger AS $$
BEGIN
    IF OLD.source = 'agent_original' THEN
        RAISE EXCEPTION 'agent original draft versions are immutable' USING ERRCODE = '23514';
    END IF;
    RAISE EXCEPTION 'draft versions are append only' USING ERRCODE = '23514';
END;
$$ LANGUAGE plpgsql;
DROP TRIGGER IF EXISTS trg_creator_draft_versions_immutable ON creator_draft_versions;
CREATE TRIGGER trg_creator_draft_versions_immutable
    BEFORE UPDATE ON creator_draft_versions
    FOR EACH ROW EXECUTE FUNCTION prevent_creator_agent_original_update();

COMMIT;
