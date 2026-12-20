-- Task 10 feedback learning foundation. Apply after creator copywriting and image migrations.
BEGIN;

CREATE UNIQUE INDEX IF NOT EXISTS uq_content_publications_user_account_id
    ON content_publications(user_id, account_id, id);

CREATE TABLE IF NOT EXISTS creator_publication_sources (
    id BIGSERIAL PRIMARY KEY,
    publication_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    account_id BIGINT NOT NULL,
    draft_session_id BIGINT,
    draft_version_id BIGINT,
    image_session_id BIGINT,
    source_type VARCHAR(32) NOT NULL DEFAULT 'published_content',
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    valid_from TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    supersedes_id BIGINT,
    correction_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, id),
    FOREIGN KEY (user_id, account_id, publication_id)
        REFERENCES content_publications(user_id, account_id, id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, account_id) REFERENCES creator_accounts(user_id, id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, draft_session_id) REFERENCES creator_draft_sessions(user_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (user_id, draft_version_id) REFERENCES creator_draft_versions(user_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (user_id, image_session_id) REFERENCES creator_image_sessions(user_id, id) ON DELETE RESTRICT,
    FOREIGN KEY (supersedes_id) REFERENCES creator_publication_sources(id) ON DELETE RESTRICT
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_publication_sources_current
    ON creator_publication_sources(user_id, publication_id) WHERE supersedes_id IS NULL;
CREATE INDEX IF NOT EXISTS idx_creator_publication_sources_publication
    ON creator_publication_sources(user_id, publication_id, recorded_at DESC);

CREATE TABLE IF NOT EXISTS creator_feedback_observations (
    id BIGSERIAL PRIMARY KEY,
    publication_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    account_id BIGINT NOT NULL,
    occurred_at TIMESTAMPTZ NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    window_hours INTEGER,
    maturity_status VARCHAR(16) NOT NULL DEFAULT 'preliminary'
        CHECK (maturity_status IN ('observing', 'preliminary', 'mature', 'final')),
    metrics JSONB NOT NULL CHECK (jsonb_typeof(metrics) = 'object'),
    source VARCHAR(32) NOT NULL DEFAULT 'manual',
    source_record_hash VARCHAR(128) NOT NULL,
    revision_of_id BIGINT,
    revision_reason TEXT,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, id),
    UNIQUE (user_id, publication_id, source, source_record_hash),
    FOREIGN KEY (user_id, account_id, publication_id)
        REFERENCES content_publications(user_id, account_id, id) ON DELETE CASCADE,
    FOREIGN KEY (revision_of_id) REFERENCES creator_feedback_observations(id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_creator_feedback_observations_asof
    ON creator_feedback_observations(user_id, publication_id, recorded_at DESC);
CREATE INDEX IF NOT EXISTS idx_creator_feedback_observations_window
    ON creator_feedback_observations(user_id, account_id, window_hours, occurred_at DESC);

CREATE TABLE IF NOT EXISTS creator_content_scores (
    id BIGSERIAL PRIMARY KEY,
    publication_id BIGINT NOT NULL,
    user_id BIGINT NOT NULL,
    account_id BIGINT NOT NULL,
    metric_name VARCHAR(64) NOT NULL,
    window_hours INTEGER,
    raw_value NUMERIC,
    denominator NUMERIC,
    normalized_score DOUBLE PRECISION,
    baseline_value DOUBLE PRECISION,
    percentile DOUBLE PRECISION,
    confidence DOUBLE PRECISION NOT NULL,
    freshness_weight DOUBLE PRECISION NOT NULL,
    maturity_status VARCHAR(16) NOT NULL
        CHECK (maturity_status IN ('observing', 'preliminary', 'mature', 'final')),
    comparison_cohort VARCHAR(128) NOT NULL,
    scoring_version VARCHAR(64) NOT NULL,
    calculated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE NULLS NOT DISTINCT (user_id, publication_id, metric_name, window_hours, scoring_version),
    FOREIGN KEY (user_id, account_id, publication_id)
        REFERENCES content_publications(user_id, account_id, id) ON DELETE CASCADE
);
-- NULLS NOT DISTINCT (PostgreSQL 15+) treats repeated NULLs in the key as equal,
-- so the service's plain column-list ON CONFLICT can infer this constraint and
-- trigger DO UPDATE when window_hours is NULL, keeping recompute idempotent.
CREATE INDEX IF NOT EXISTS idx_creator_content_scores_lookup
    ON creator_content_scores(user_id, account_id, metric_name, window_hours, scoring_version);

-- T10.4.2: policy snapshots. Each row records one strategy decision; rows are
-- append-only. The active/partial-unique rule keeps at most one active policy
-- per (user, account) while allowing unlimited inactive history.
CREATE OR REPLACE FUNCTION creator_policy_snapshot_score_owned(
    p_score_id BIGINT, p_user_id BIGINT, p_account_id BIGINT
) RETURNS BOOLEAN LANGUAGE sql STABLE AS $$
    SELECT EXISTS (
        SELECT 1 FROM creator_content_scores s
        WHERE s.id = p_score_id AND s.user_id = p_user_id AND s.account_id = p_account_id
    )
$$;

CREATE OR REPLACE FUNCTION creator_policy_snapshot_check_scores() RETURNS TRIGGER LANGUAGE plpgsql AS $$
DECLARE
    rec record;
BEGIN
    FOR rec IN
        SELECT (elem)::bigint AS score_id
        FROM jsonb_array_elements(NEW.source_score_ids) AS elem
    LOOP
        IF NOT creator_policy_snapshot_score_owned(rec.score_id, NEW.user_id, NEW.account_id) THEN
            RAISE EXCEPTION 'creator_policy_snapshots source_score_id % is not owned by user % account %',
                rec.score_id, NEW.user_id, NEW.account_id;
        END IF;
    END LOOP;
    RETURN NEW;
END;
$$;

CREATE TABLE IF NOT EXISTS creator_policy_snapshots (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    account_id BIGINT NOT NULL,
    objective JSONB NOT NULL CHECK (jsonb_typeof(objective) = 'object'),
    weights_json JSONB NOT NULL CHECK (jsonb_typeof(weights_json) = 'object'),
    preferences_json JSONB NOT NULL CHECK (jsonb_typeof(preferences_json) = 'object'),
    experiences_json JSONB NOT NULL CHECK (jsonb_typeof(experiences_json) = 'object'),
    market_regime TEXT,
    exploration_ratio DOUBLE PRECISION NOT NULL CHECK (exploration_ratio >= 0 AND exploration_ratio <= 1),
    source_score_ids JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(source_score_ids) = 'array'),
    status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'inactive')),
    policy_schema_version TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, id),
    FOREIGN KEY (user_id, account_id) REFERENCES creator_accounts(user_id, id) ON DELETE CASCADE
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_creator_policy_snapshots_active
    ON creator_policy_snapshots(user_id, account_id) WHERE status = 'active';
CREATE INDEX IF NOT EXISTS idx_creator_policy_snapshots_history
    ON creator_policy_snapshots(user_id, account_id, created_at DESC);
-- Active reads are served by uq_creator_policy_snapshots_active; do not add a
-- duplicate (user_id, account_id, status) index in this migration.
DROP TRIGGER IF EXISTS trg_creator_policy_snapshots_check_scores ON creator_policy_snapshots;
CREATE TRIGGER trg_creator_policy_snapshots_check_scores
    BEFORE INSERT OR UPDATE OF source_score_ids, user_id, account_id
    ON creator_policy_snapshots
    FOR EACH ROW
    EXECUTE FUNCTION creator_policy_snapshot_check_scores();

-- T10.6.2: generation contexts. Each row records the inputs of one copy
-- generation decision. Rows are append-only: the service never updates or
-- deletes an existing row, and a later observation revision must not alter
-- the recorded snapshot values. The table keeps the selected case / score ID
-- lists, the model and prompt template identifiers, an input digest (never
-- the full input text), the decision moment and the observation watermark.
CREATE TABLE IF NOT EXISTS creator_generation_contexts (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    account_id BIGINT NOT NULL,
    draft_session_id BIGINT,
    policy_snapshot_id BIGINT,
    selected_case_ids JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(selected_case_ids) = 'array'),
    selected_score_ids JSONB NOT NULL DEFAULT '[]'::jsonb CHECK (jsonb_typeof(selected_score_ids) = 'array'),
    generation_model TEXT,
    generation_model_version TEXT,
    prompt_template_version TEXT,
    input_digest TEXT NOT NULL,
    decision_at TIMESTAMPTZ NOT NULL,
    observation_watermark TIMESTAMPTZ NOT NULL,
    strategy_package_schema_version TEXT NOT NULL DEFAULT 'strategy-package-1',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, id),
    FOREIGN KEY (user_id, account_id) REFERENCES creator_accounts(user_id, id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, draft_session_id) REFERENCES creator_draft_sessions(user_id, id) ON DELETE RESTRICT
);
CREATE INDEX IF NOT EXISTS idx_creator_generation_contexts_decision_at
    ON creator_generation_contexts(user_id, account_id, decision_at);
CREATE INDEX IF NOT EXISTS idx_creator_generation_contexts_session
    ON creator_generation_contexts(user_id, account_id, draft_session_id, decision_at);

-- T10.6.4: strategy confirmations. One row records that the user explicitly
-- confirmed one strategy package: the confirmation is bound to the user, the
-- account, the draft session and the policy snapshot, and it stores the
-- fingerprint of the confirmed strategy inputs. The fingerprint is the
-- content bound of the row: a generation whose inputs differ from the
-- confirmed ones does not match the row. The unique key makes a repeated
-- confirmation idempotent: the same binding and the same fingerprint are one
-- row, never two.
CREATE TABLE IF NOT EXISTS creator_strategy_confirmations (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    account_id BIGINT NOT NULL,
    draft_session_id BIGINT,
    policy_snapshot_id BIGINT NOT NULL,
    fingerprint VARCHAR(128) NOT NULL,
    confirmed_at TIMESTAMPTZ NOT NULL,
    decision_at TIMESTAMPTZ NOT NULL,
    observation_watermark TIMESTAMPTZ NOT NULL,
    expires_at TIMESTAMPTZ NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE NULLS NOT DISTINCT (user_id, account_id, draft_session_id, policy_snapshot_id, fingerprint),
    FOREIGN KEY (user_id, account_id) REFERENCES creator_accounts(user_id, id) ON DELETE CASCADE,
    FOREIGN KEY (user_id, draft_session_id) REFERENCES creator_draft_sessions(user_id, id) ON DELETE RESTRICT
);
-- NULLS NOT DISTINCT (PostgreSQL 15+) treats a repeated NULL draft session as
-- the same key, so the service's plain column-list ON CONFLICT infers this
-- constraint and a repeated confirmation never writes a second row.
CREATE INDEX IF NOT EXISTS idx_creator_strategy_confirmations_lookup
    ON creator_strategy_confirmations(user_id, account_id, policy_snapshot_id, draft_session_id, confirmed_at DESC);

COMMIT;
