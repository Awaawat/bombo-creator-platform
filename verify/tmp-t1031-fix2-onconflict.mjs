// T10.3.1 fix round 2: NULL-window recompute idempotency under the service's exact
// ON CONFLICT column list.
// Red (pre-fix): duplicate key violation 23505 when recomputing a NULL-window row
// via ON CONFLICT(user_id,publication_id,metric_name,window_hours,scoring_version).
// Green (post-fix, UNIQUE NULLS NOT DISTINCT): DO UPDATE triggers, no duplicate row,
// no COALESCE sentinel collision (-1 window still distinct from NULL).
import { PGlite } from '@electric-sql/pglite';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const migrationPath = fileURLToPath(new URL('../bombo/scripts/migration_creator_feedback_learning.sql', import.meta.url));
const sql = readFileSync(migrationPath, 'utf8');

let failed = false;
const check = (name, ok, detail = '') => {
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}${ok ? '' : ' — ' + detail}`);
  if (!ok) failed = true;
};

const db = new PGlite();
await db.exec(`
  CREATE TABLE users (id BIGSERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL);
  INSERT INTO users(username) VALUES ('creator-test');
`);

// Minimal upstream schema (only what the learning migration's FKs need here).
await db.exec(`
  CREATE TABLE creator_accounts (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    platform VARCHAR(32) NOT NULL,
    platform_account_id VARCHAR(128) NOT NULL,
    display_name VARCHAR(128) NOT NULL,
    UNIQUE (user_id, id)
  );
  CREATE TABLE creator_draft_sessions (
    id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES users(id), UNIQUE (user_id, id)
  );
  CREATE TABLE creator_draft_versions (
    id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES users(id), UNIQUE (user_id, id)
  );
  CREATE TABLE creator_image_sessions (
    id BIGSERIAL PRIMARY KEY, user_id BIGINT NOT NULL REFERENCES users(id), UNIQUE (user_id, id)
  );
  CREATE TABLE content_publications (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL,
    account_id BIGINT NOT NULL,
    platform VARCHAR(32) NOT NULL,
    title TEXT NOT NULL,
    published_at TIMESTAMPTZ NOT NULL,
    objective VARCHAR(32) NOT NULL DEFAULT 'reach'
  );
  INSERT INTO creator_accounts(user_id, platform, platform_account_id, display_name)
    VALUES (1, 'bilibili', 'acc-1', 'A');
  INSERT INTO content_publications(user_id, account_id, platform, title, published_at, objective)
    VALUES (1, 1, 'bilibili', 'a', NOW(), 'reach');
`);

// Migration must be repeat-safe: execute twice.
await db.exec(sql);
await db.exec(sql);
check('migration runs twice without error', true);

const serviceUpsert = (window) => `
  INSERT INTO creator_content_scores(
      publication_id, user_id, account_id, metric_name, window_hours, raw_value, denominator,
      normalized_score, baseline_value, percentile, confidence, freshness_weight,
      maturity_status, comparison_cohort, scoring_version, calculated_at)
  VALUES (1, 1, 1, 'views', ${window}, 120, NULL, 0.42, NULL, 0.42, 0.5, 0.9,
          'preliminary', 'account:1:72h', 'deterministic-1', NOW() + INTERVAL '1 hour')
  ON CONFLICT(user_id, publication_id, metric_name, window_hours, scoring_version)
  DO UPDATE SET raw_value = EXCLUDED.raw_value,
      denominator = EXCLUDED.denominator,
      normalized_score = EXCLUDED.normalized_score,
      baseline_value = EXCLUDED.baseline_value,
      percentile = EXCLUDED.percentile,
      confidence = EXCLUDED.confidence,
      freshness_weight = EXCLUDED.freshness_weight,
      maturity_status = EXCLUDED.maturity_status,
      comparison_cohort = EXCLUDED.comparison_cohort,
      calculated_at = EXCLUDED.calculated_at
  RETURNING raw_value, calculated_at`;

// (a) NULL window first insert succeeds.
const firstNull = await db.query(serviceUpsert('NULL'));
check('NULL window row inserts (first time)', firstNull.rows[0]?.raw_value?.toString() === '120');

// (b) NULL window recompute through the service's exact ON CONFLICT list
//     must DO UPDATE, leaving exactly one row for that key.
let dupError = null;
let recomputed;
try {
  recomputed = await db.query(serviceUpsert('NULL'));
} catch (e) {
  dupError = e;
}
const nullCount = (await db.query(
  `SELECT COUNT(*)::int AS n FROM creator_content_scores
   WHERE user_id = 1 AND publication_id = 1 AND metric_name = 'views'
     AND window_hours IS NULL AND scoring_version = 'deterministic-1'`
)).rows[0].n;
check(
  'NULL window recompute triggers DO UPDATE (not 23505)',
  dupError === null && recomputed?.rows?.length === 1 && nullCount === 1,
  dupError ? `error: ${dupError.message}` : `rows=${recomputed?.rows?.length}, nullCount=${nullCount}`
);

// (c) non-NULL window recompute still works.
await db.query(serviceUpsert('72'));
await db.query(serviceUpsert('72'));
const winCount = (await db.query(
  `SELECT COUNT(*)::int AS n FROM creator_content_scores
   WHERE user_id = 1 AND publication_id = 1 AND metric_name = 'views'
     AND window_hours = 72 AND scoring_version = 'deterministic-1'`
)).rows[0].n;
check('non-NULL window recompute stays single-row', winCount === 1, `count=${winCount}`);

// (d) NULL and -1 windows coexist as distinct keys (no sentinel collision).
await db.exec(`
  INSERT INTO creator_content_scores(
      publication_id, user_id, account_id, metric_name, window_hours, confidence,
      freshness_weight, maturity_status, comparison_cohort, scoring_version)
  VALUES (1, 1, 1, 'views', -1, 0.5, 0.9, 'preliminary', 'account:1:72h', 'deterministic-1')`);
const coexist = (await db.query(
  `SELECT COUNT(*)::int AS n FROM creator_content_scores
   WHERE user_id = 1 AND publication_id = 1 AND metric_name = 'views'
     AND scoring_version = 'deterministic-1'
     AND (window_hours IS NULL OR window_hours = -1)`
)).rows[0].n;
check('NULL window and -1 window coexist as distinct keys', coexist === 2, `count=${coexist}`);

// (e) The table-level UNIQUE constraint must be NULLS NOT DISTINCT
//     so the plain column list ON CONFLICT can infer it (PostgreSQL 15+ syntax).
const constraint = (await db.query(`
  SELECT pg_get_constraintdef(oid) AS def
  FROM pg_constraint
  WHERE conrelid = 'creator_content_scores'::regclass
    AND contype = 'u'
`)).rows;
const constraintOk = constraint.length === 1 && /NULLS NOT DISTINCT/i.test(constraint[0].def);
check('UNIQUE constraint uses NULLS NOT DISTINCT', constraintOk, JSON.stringify(constraint));

if (failed) {
  console.error('T10.3.1 fix-round-2 NULL-window ON CONFLICT check FAILED');
  process.exit(1);
}
console.log('T10.3.1 fix-round-2 NULL-window ON CONFLICT check OK');
await db.close();
