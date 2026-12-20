// T10.3.1 fix round 1: isolated repro for the NULL window_hours uniqueness gap.
// Red: a plain UNIQUE constraint on (..., window_hours, ...) allows duplicate rows
// when window_hours IS NULL. Green: a UNIQUE index with a NOT-NULL predicate makes
// the recompute key behave like a total key while still allowing NULL rows.
import { PGlite } from '@electric-sql/pglite';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';

const strategyFeedbackSql = readFileSync(fileURLToPath(new URL('../bombo/scripts/migration_creator_strategy_feedback.sql', import.meta.url)), 'utf8');

const migrationPath = fileURLToPath(new URL('../bombo/scripts/migration_creator_feedback_learning.sql', import.meta.url));
const sql = readFileSync(migrationPath, 'utf8');

const makeDb = async () => {
  const db = new PGlite();
  await db.exec(`
    CREATE TABLE users (id BIGSERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL);
    INSERT INTO users(username) VALUES ('creator-test'), ('creator-test-b');
    CREATE TABLE monitor_pool (
      id BIGSERIAL PRIMARY KEY, bvid VARCHAR(20) UNIQUE NOT NULL, title VARCHAR(500), author VARCHAR(200),
      channel VARCHAR(100), view_today BIGINT DEFAULT 0, like_count BIGINT DEFAULT 0,
      favorite_count BIGINT DEFAULT 0, reply_count BIGINT DEFAULT 0
    );
    CREATE TABLE user_monitor_pool (
      id BIGSERIAL PRIMARY KEY, bvid VARCHAR(20) UNIQUE NOT NULL, title VARCHAR(500), author VARCHAR(200),
      channel VARCHAR(100), view_today BIGINT DEFAULT 0, like_count BIGINT DEFAULT 0,
      favorite_count BIGINT DEFAULT 0, reply_count BIGINT DEFAULT 0
    );
    CREATE TABLE ai_cache (
      id BIGSERIAL PRIMARY KEY, bvid VARCHAR(20) NOT NULL, analysis_type VARCHAR(50) NOT NULL,
      result_data JSONB, UNIQUE (bvid, analysis_type)
    );
  `);
  const experimentsSql = readFileSync(fileURLToPath(new URL('../bombo/scripts/migration_creator_experiments.sql', import.meta.url)), 'utf8');
  const copywritingSql = readFileSync(fileURLToPath(new URL('../bombo/scripts/migration_creator_copywriting.sql', import.meta.url)), 'utf8');
  const imagesSql = readFileSync(fileURLToPath(new URL('../bombo/scripts/migration_creator_images.sql', import.meta.url)), 'utf8');
  await db.exec(strategyFeedbackSql);
  await db.exec(experimentsSql);
  await db.exec(copywritingSql);
  await db.exec(imagesSql);
  const ids = (await db.query(`SELECT id FROM users ORDER BY id`)).rows.map(r => r.id);
  await db.exec(`INSERT INTO users(username) VALUES ('creator-test-c')`);
  const idsAll = (await db.query(`SELECT id FROM users ORDER BY id`)).rows.map(r => r.id);
  await db.exec(`
    INSERT INTO creator_accounts(user_id, platform, platform_account_id, display_name)
      VALUES (${idsAll[0]}, 'bilibili', 'acc-1', 'A'), (${idsAll[1]}, 'bilibili', 'acc-2', 'B');
    INSERT INTO content_publications(user_id, account_id, platform, title, published_at, objective)
      VALUES (${idsAll[0]}, 1, 'bilibili', 'a', NOW(), 'reach'), (${idsAll[1]}, 2, 'bilibili', 'b', NOW(), 'reach');
  `);
  await db.exec(sql); // repeat execution safety
  return db;
};

const base = (uid, pid, metric, window, version) => ({
  uid, pid, metric, window, version,
});

let failed = false;
const check = (name, ok) => {
  console.log(`${ok ? 'PASS' : 'FAIL'} ${name}`);
  if (!ok) failed = true;
};

// 1. Red: demonstrate that WITHOUT a NULL-safe uniqueness mechanism,
//    two rows with window_hours = NULL can coexist under a plain UNIQUE constraint.
{
  const db = new PGlite();
  await db.exec(`
    CREATE TABLE null_gap_demo (
      user_id BIGINT NOT NULL,
      metric_name VARCHAR(64) NOT NULL,
      window_hours INTEGER,
      scoring_version VARCHAR(64) NOT NULL,
      UNIQUE (user_id, metric_name, window_hours, scoring_version)
    );
    INSERT INTO null_gap_demo VALUES (1, 'views', NULL, 'v1'), (1, 'views', NULL, 'v1');
  `).catch(() => {});
  const rows = await db.query('SELECT COUNT(*)::int AS n FROM null_gap_demo');
  check('RED baseline: plain UNIQUE allows duplicate NULL-window rows', rows.rows[0].n === 2);
}

// 2. Green: with the fix, duplicate NULL-window rows for the same
//    (user, publication, metric, version) must be rejected.
{
  const db = await makeDb();
  const insert = (values) => `INSERT INTO creator_content_scores
      (publication_id, user_id, account_id, metric_name, window_hours, raw_value, confidence,
       freshness_weight, maturity_status, comparison_cohort, scoring_version)
    VALUES (${values.join(', ')})`;
  const mkVals = (uid, pid, metric, window, version) => [
    String(pid), String(uid), String(uid), `'${metric}'`,
    window === null ? 'NULL' : String(window),
    '1', '0.5', '1', "'preliminary'", "'cohort'", `'${version}'`,
  ];
  const first = await db.query(insert(mkVals(1, 1, 'views', null, 'v1')));
  check('NULL window row inserts when allowed by business (first row)', first.command === 'INSERT');
  let dupBlocked = false;
  await db.query(insert(mkVals(1, 1, 'views', null, 'v1'))).catch(error => {
    dupBlocked = error.message.includes('duplicate key');
  });
  check('duplicate NULL-window row is blocked by a NULL-safe uniqueness rule', dupBlocked);

  // 3. Field 口径 preserved: non-NULL window duplicates stay blocked via the same key.
  const winA = await db.query(insert(mkVals(1, 1, 'views', 24, 'v1')));
  check('non-NULL window row still inserts', winA.command === 'INSERT');
  let winDupBlocked = false;
  await db.query(insert(mkVals(1, 1, 'views', 24, 'v1'))).catch(error => {
    winDupBlocked = error.message.includes('duplicate key');
  });
  check('non-NULL window duplicate still blocked', winDupBlocked);

  // Cross-user isolation still holds.
  let otherUserOk = true;
  await db.query(insert(mkVals(2, 2, 'views', null, 'v1'))).catch(() => { otherUserOk = false; });
  check('other user NULL-window row unaffected', otherUserOk);

  // 4. Verifier parity: columns + index expectations.
  const cols = await db.query(`SELECT column_name FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'creator_content_scores' ORDER BY ordinal_position`);
  const colSet = new Set(cols.rows.map(r => r.column_name));
  const required = ['publication_id', 'user_id', 'account_id', 'metric_name', 'window_hours',
    'raw_value', 'denominator', 'normalized_score', 'baseline_value', 'percentile',
    'confidence', 'freshness_weight', 'maturity_status', 'comparison_cohort',
    'scoring_version', 'calculated_at'];
  check('all 16 required columns present', required.every(c => colSet.has(c)));
  const idx = await db.query(`SELECT indexdef FROM pg_indexes
    WHERE schemaname = 'public' AND tablename = 'creator_content_scores'
      AND indexname = 'idx_creator_content_scores_lookup'`);
  check('lookup index present', idx.rows.length === 1);
  await db.close();
}

if (failed) {
  console.error('T10.3.1 NULL-window uniqueness check FAILED');
  process.exit(1);
}
console.log('T10.3.1 NULL-window uniqueness check OK');
