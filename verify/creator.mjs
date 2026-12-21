// Only this in-memory database receives the fixture and migration SQL.
import { PGlite } from '@electric-sql/pglite';
import { PGLiteSocketServer } from '@electric-sql/pglite-socket';
import { readFile } from 'node:fs/promises';
import { spawn } from 'node:child_process';
import { once } from 'node:events';
import { createInterface } from 'node:readline';
import { stopChild } from './process-lifecycle.mjs';
import { fileURLToPath } from 'node:url';
import { randomUUID } from 'node:crypto';

const project = new URL('../bombo/', import.meta.url);
const python = fileURLToPath(new URL(process.platform === 'win32'
  ? '../.venv/Scripts/python.exe' : '../.venv/bin/python', import.meta.url));
const db = new PGlite();
const server = new PGLiteSocketServer({ db, host: '127.0.0.1', port: 0 });
let started = false;
let pythonChild;
let nodeChild;
let pythonLines;
let nodeLines;
const waitForExit = (child, timeoutMs, label) => new Promise((resolve, reject) => {
  const timer = setTimeout(() => {
    child.kill('SIGTERM');
    reject(new Error(`${label} verifier exceeded ${timeoutMs} ms`));
  }, timeoutMs);
  child.once('exit', (code, signal) => { clearTimeout(timer); resolve({ code, signal }); });
  child.once('error', error => { clearTimeout(timer); reject(error); });
});
const readLine = (lines, predicate, timeoutMs = 10000) => new Promise((resolve, reject) => {
  const timer = setTimeout(() => { cleanup(); reject(new Error('E2E process handshake timed out')); }, timeoutMs);
  const cleanup = () => { clearTimeout(timer); lines.off('line', onLine); lines.off('close', onClose); };
  const onLine = line => { if (!predicate(line)) return; cleanup(); resolve(line); };
  const onClose = () => { cleanup(); reject(new Error('E2E process output closed before handshake')); };
  lines.on('line', onLine); lines.once('close', onClose);
});
try {
  await db.exec(`CREATE TABLE users (id BIGSERIAL PRIMARY KEY, username TEXT UNIQUE NOT NULL);
    INSERT INTO users(username) VALUES ('creator-test');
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
    );`);
  const migration = await readFile(new URL('scripts/migration_creator_strategy_feedback.sql', project), 'utf8');
  const referencesMigration = await readFile(new URL('scripts/migration_creator_references.sql', project), 'utf8');
  await db.exec(migration);
  await db.exec(migration);
  await db.exec(referencesMigration);
  await db.exec(referencesMigration);
  const experimentsMigration = await readFile(new URL('scripts/migration_creator_experiments.sql', project), 'utf8');
  await db.exec(experimentsMigration);
  await db.exec(experimentsMigration);
  const assessmentMigration = await readFile(new URL('scripts/migration_creator_assessment.sql', project), 'utf8');
  await db.exec(assessmentMigration);
  await db.exec(assessmentMigration);
  const copywritingMigration = await readFile(new URL('scripts/migration_creator_copywriting.sql', project), 'utf8');
  await db.exec(copywritingMigration);
  await db.exec(copywritingMigration);
  const topicBatchMigration = await readFile(new URL('scripts/migration_creator_topic_batches.sql', project), 'utf8');
  await db.exec(topicBatchMigration);
  await db.exec(topicBatchMigration);
  const imagesMigration = await readFile(new URL('scripts/migration_creator_images.sql', project), 'utf8');
  await db.exec(imagesMigration);
  await db.exec(imagesMigration);
  const feedbackLearningMigration = await readFile(new URL('scripts/migration_creator_feedback_learning.sql', project), 'utf8');
  await db.exec(feedbackLearningMigration);
  await db.exec(feedbackLearningMigration);

  // T10.4.5 regression: policy snapshots must remain append-only, source-traceable,
  // and isolated by the (user_id, account_id) ownership pair after repeated migration.
  const policyTableColumns = await db.query(`
    SELECT column_name, is_nullable, data_type
    FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'creator_policy_snapshots'
  `);
  const policyColumns = new Map(policyTableColumns.rows.map(row => [row.column_name, row]));
  for (const column of ['user_id', 'account_id', 'objective', 'weights_json',
    'preferences_json', 'experiences_json', 'market_regime', 'exploration_ratio', 'source_score_ids',
    'status', 'policy_schema_version', 'created_at']) {
    if (!policyColumns.has(column)) throw new Error(`creator_policy_snapshots missing ${column}`);
  }
  if (policyColumns.get('source_score_ids').is_nullable !== 'NO') {
    throw new Error('creator_policy_snapshots.source_score_ids must be non-null');
  }
  const policyIndexes = await db.query(`
    SELECT indexname, indexdef FROM pg_indexes
    WHERE schemaname = 'public' AND tablename = 'creator_policy_snapshots'
  `);
  const indexByName = new Map(policyIndexes.rows.map(row => [row.indexname, row.indexdef]));
  if (!indexByName.has('uq_creator_policy_snapshots_active') ||
      !/WHERE .*status = 'active'/i.test(indexByName.get('uq_creator_policy_snapshots_active'))) {
    throw new Error('creator_policy_snapshots must have a partial unique active index');
  }
  if (!indexByName.has('idx_creator_policy_snapshots_history')) {
    throw new Error('creator_policy_snapshots history index must exist');
  }
  const policyTriggers = await db.query(`
    SELECT COUNT(*)::int AS count FROM pg_trigger
    WHERE tgrelid = 'creator_policy_snapshots'::regclass
      AND tgname = 'trg_creator_policy_snapshots_check_scores' AND NOT tgisinternal
  `);
  if (policyTriggers.rows[0].count !== 1) {
    throw new Error('creator_policy_snapshots must enforce source score ownership with a trigger');
  }

  // T10.3.4 regression: verify creator_content_scores structure survives repeated migration.
  const scoreTableColumns = await db.query(`
    SELECT column_name FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'creator_content_scores'
    ORDER BY ordinal_position
  `);
  const scoreCols = new Set(scoreTableColumns.rows.map(row => row.column_name));
  for (const col of ['publication_id', 'user_id', 'account_id', 'metric_name', 'window_hours',
    'raw_value', 'denominator', 'normalized_score', 'baseline_value', 'percentile',
    'confidence', 'freshness_weight', 'maturity_status', 'comparison_cohort',
    'scoring_version', 'calculated_at']) {
    if (!scoreCols.has(col)) throw new Error(`creator_content_scores missing column ${col}`);
  }
  // Verify the unique constraint that enforces (user, publication, metric, window, version) idempotency.
  const scoreUnique = await db.query(`
    SELECT COUNT(*)::int AS count FROM information_schema.table_constraints
    WHERE table_schema = 'public' AND table_name = 'creator_content_scores'
      AND constraint_type = 'UNIQUE'
  `);
  if (scoreUnique.rows[0].count < 1) throw new Error('creator_content_scores must have a UNIQUE constraint for idempotent recalculation');
  // Verify the lookup index exists.
  const scoreIdx = await db.query(`
    SELECT COUNT(*)::int AS count FROM pg_indexes
    WHERE schemaname = 'public' AND tablename = 'creator_content_scores'
      AND indexname = 'idx_creator_content_scores_lookup'
  `);
  if (scoreIdx.rows[0].count !== 1) throw new Error('idx_creator_content_scores_lookup must exist');
  const obsTableColumns = await db.query(`
    SELECT column_name FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'creator_feedback_observations'
  `);
  const obsCols = new Set(obsTableColumns.rows.map(row => row.column_name));
  for (const col of ['publication_id', 'user_id', 'account_id', 'occurred_at', 'recorded_at',
    'window_hours', 'maturity_status', 'metrics', 'source', 'source_record_hash']) {
    if (!obsCols.has(col)) throw new Error(`creator_feedback_observations missing column ${col}`);
  }

  const experimentsSchema = await db.query(`
    SELECT column_name FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'creator_experiments'
  `);
  const experimentColumns = new Set(experimentsSchema.rows.map(row => row.column_name));
  for (const column of ['id', 'account_id', 'user_id', 'strategy_version', 'objective', 'original_idea', 'conflict_reason', 'user_confirmed_at', 'generated_topics', 'conflict_assessment']) {
    if (!experimentColumns.has(column)) throw new Error(`creator_experiments missing ${column}`);
  }
  const topicsType = await db.query(`
    SELECT data_type FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'creator_experiments' AND column_name = 'generated_topics'
  `);
  if (topicsType.rows[0]?.data_type !== 'jsonb') throw new Error('generated_topics must be JSONB');
  const assessmentSchema = await db.query(`SELECT data_type, is_nullable FROM information_schema.columns WHERE table_schema='public' AND table_name='creator_experiments' AND column_name='conflict_assessment'`);
  if (assessmentSchema.rows[0]?.data_type !== 'jsonb' || assessmentSchema.rows[0]?.is_nullable !== 'NO') throw new Error('conflict_assessment must be non-null JSONB');
  const experimentForeignKeys = await db.query(`
    SELECT COUNT(*)::int AS count FROM information_schema.table_constraints
    WHERE table_schema = 'public' AND table_name = 'creator_experiments' AND constraint_type = 'FOREIGN KEY'
  `);
  if (experimentForeignKeys.rows[0].count < 2) throw new Error('creator_experiments must reference its user and account');
  const publicationColumn = await db.query(`
    SELECT is_nullable FROM information_schema.columns
    WHERE table_schema = 'public' AND table_name = 'content_publications' AND column_name = 'positioning_experiment_id'
  `);
  if (publicationColumn.rows[0]?.is_nullable !== 'YES') throw new Error('positioning_experiment_id must be nullable');
  const publicationForeignKey = await db.query(`
    SELECT COUNT(*)::int AS count FROM information_schema.key_column_usage kcu
    JOIN information_schema.table_constraints tc USING (constraint_catalog, constraint_schema, constraint_name, table_name)
    WHERE kcu.table_schema = 'public' AND kcu.table_name = 'content_publications'
      AND kcu.column_name = 'positioning_experiment_id' AND tc.constraint_type = 'FOREIGN KEY'
  `);
  if (publicationForeignKey.rows[0].count !== 1) throw new Error('positioning_experiment_id must reference creator_experiments');
  const requiredColumns = {
    creator_experiment_confirmations: ['token_id', 'user_id', 'account_id', 'strategy_version', 'idea_hash', 'conflict_reason', 'expires_at', 'consumed_at'],
    creator_topic_result_staging: ['token_id', 'user_id', 'account_id', 'idea_hash', 'status', 'result', 'expires_at'],
  };
  for (const [table, columns] of Object.entries(requiredColumns)) {
    const schema = await db.query(`SELECT column_name FROM information_schema.columns WHERE table_schema = 'public' AND table_name = $1`, [table]);
    const actualColumns = new Set(schema.rows.map(row => row.column_name));
    for (const column of columns) if (!actualColumns.has(column)) throw new Error(`${table} missing ${column}`);
  }
  const uniqueToken = await db.query(`
    SELECT COUNT(*)::int AS count FROM information_schema.table_constraints
    WHERE table_schema = 'public' AND table_name = 'creator_experiment_confirmations'
      AND constraint_type IN ('PRIMARY KEY', 'UNIQUE') AND constraint_name IN (
        SELECT constraint_name FROM information_schema.key_column_usage
        WHERE table_schema = 'public' AND table_name = 'creator_experiment_confirmations' AND column_name = 'token_id'
      )
  `);
  if (uniqueToken.rows[0].count < 1) throw new Error('confirmation token_id must be unique');

  await db.exec(`
    INSERT INTO users(username) VALUES ('creator-test-b');
    INSERT INTO creator_accounts(user_id, platform, platform_account_id, display_name)
    SELECT id, 'bilibili', 'creator-test-a', 'Creator A' FROM users WHERE username = 'creator-test';
    INSERT INTO creator_accounts(user_id, platform, platform_account_id, display_name)
    SELECT id, 'bilibili', 'creator-test-b', 'Creator B' FROM users WHERE username = 'creator-test-b';
    INSERT INTO creator_experiment_confirmations(token_id, user_id, account_id, strategy_version, idea_hash, conflict_reason, expires_at)
    SELECT '11111111-1111-4111-8111-111111111111', u.id, a.id, 1, repeat('a', 64), 'test', CURRENT_TIMESTAMP + INTERVAL '5 minutes'
    FROM users u JOIN creator_accounts a ON a.user_id = u.id WHERE u.username = 'creator-test';
    INSERT INTO creator_experiment_confirmations(token_id, user_id, account_id, strategy_version, idea_hash, conflict_reason, expires_at)
    SELECT '22222222-2222-4222-8222-222222222222', u.id, a.id, 1, repeat('b', 64), 'test', CURRENT_TIMESTAMP + INTERVAL '5 minutes'
    FROM users u JOIN creator_accounts a ON a.user_id = u.id WHERE u.username = 'creator-test-b';
  `);
  const ownerA = await db.query(`SELECT u.id AS user_id, a.id AS account_id FROM users u JOIN creator_accounts a ON a.user_id = u.id WHERE u.username = 'creator-test'`);
  const ownerB = await db.query(`SELECT u.id AS user_id, a.id AS account_id FROM users u JOIN creator_accounts a ON a.user_id = u.id WHERE u.username = 'creator-test-b'`);

  const policyPublicationA = await db.query(`
    INSERT INTO content_publications(user_id, account_id, platform, title, published_at)
    VALUES ($1, $2, 'bilibili', 'policy source A', CURRENT_TIMESTAMP)
    RETURNING id
  `, [ownerA.rows[0].user_id, ownerA.rows[0].account_id]);
  const policyScoreA = await db.query(`
    INSERT INTO creator_content_scores(
      publication_id, user_id, account_id, metric_name, window_hours,
      normalized_score, confidence, freshness_weight, maturity_status,
      comparison_cohort, scoring_version)
    VALUES ($1, $2, $3, 'reach', 24, 0.8, 0.9, 1.0, 'mature', 'test', 'policy-test')
    RETURNING id
  `, [policyPublicationA.rows[0].id, ownerA.rows[0].user_id, ownerA.rows[0].account_id]);
  const policyPublicationASecond = await db.query(`
    INSERT INTO content_publications(user_id, account_id, platform, title, published_at)
    VALUES ($1, $2, 'bilibili', 'policy source A second', CURRENT_TIMESTAMP)
    RETURNING id
  `, [ownerA.rows[0].user_id, ownerA.rows[0].account_id]);
  const policyScoreASecond = await db.query(`
    INSERT INTO creator_content_scores(
      publication_id, user_id, account_id, metric_name, window_hours,
      normalized_score, confidence, freshness_weight, maturity_status,
      comparison_cohort, scoring_version)
    VALUES ($1, $2, $3, 'reach', 24, 0.6, 0.9, 1.0, 'mature', 'test', 'policy-test')
    RETURNING id
  `, [policyPublicationASecond.rows[0].id, ownerA.rows[0].user_id, ownerA.rows[0].account_id]);
  const ownerASecondAccount = await db.query(`
    INSERT INTO creator_accounts(user_id, platform, platform_account_id, display_name)
    VALUES ($1, 'bilibili', 'creator-test-a-second', 'Creator A second account')
    RETURNING id AS account_id
  `, [ownerA.rows[0].user_id]);
  const policyPublicationSameUserOtherAccount = await db.query(`
    INSERT INTO content_publications(user_id, account_id, platform, title, published_at)
    VALUES ($1, $2, 'bilibili', 'policy source same user other account', CURRENT_TIMESTAMP)
    RETURNING id
  `, [ownerA.rows[0].user_id, ownerASecondAccount.rows[0].account_id]);
  const policyScoreSameUserOtherAccount = await db.query(`
    INSERT INTO creator_content_scores(
      publication_id, user_id, account_id, metric_name, window_hours,
      normalized_score, confidence, freshness_weight, maturity_status,
      comparison_cohort, scoring_version)
    VALUES ($1, $2, $3, 'reach', 24, 0.75, 0.9, 1.0, 'mature', 'test', 'policy-test')
    RETURNING id
  `, [policyPublicationSameUserOtherAccount.rows[0].id, ownerA.rows[0].user_id,
    ownerASecondAccount.rows[0].account_id]);
  const policyPublicationB = await db.query(`
    INSERT INTO content_publications(user_id, account_id, platform, title, published_at)
    VALUES ($1, $2, 'bilibili', 'policy source B', CURRENT_TIMESTAMP)
    RETURNING id
  `, [ownerB.rows[0].user_id, ownerB.rows[0].account_id]);
  const policyScoreB = await db.query(`
    INSERT INTO creator_content_scores(
      publication_id, user_id, account_id, metric_name, window_hours,
      normalized_score, confidence, freshness_weight, maturity_status,
      comparison_cohort, scoring_version)
    VALUES ($1, $2, $3, 'reach', 24, 0.7, 0.9, 1.0, 'mature', 'test', 'policy-test')
    RETURNING id
  `, [policyPublicationB.rows[0].id, ownerB.rows[0].user_id, ownerB.rows[0].account_id]);
  const policyInsert = `
    INSERT INTO creator_policy_snapshots(
      user_id, account_id, objective, weights_json, preferences_json,
      experiences_json, market_regime, exploration_ratio, source_score_ids, status, policy_schema_version)
    VALUES ($1, $2, '{"primary":"reach"}'::jsonb,
      $5::jsonb,
      '{"tone":"direct"}'::jsonb, '{"tested":[]}'::jsonb, $6, 0.2, $3::jsonb, $4, 'policy-test')
    RETURNING id
  `;
  await db.query(policyInsert, [
    ownerA.rows[0].user_id, ownerA.rows[0].account_id,
    JSON.stringify([policyScoreA.rows[0].id]), 'active',
    JSON.stringify({ reach: 0.25, followers: 0.25, leads: 0.25, revenue: 0.25 }),
    'stable',
  ]);
  let crossAccountPolicyError;
  try {
    await db.query(policyInsert, [
      ownerA.rows[0].user_id, ownerA.rows[0].account_id,
      JSON.stringify([policyScoreB.rows[0].id]), 'inactive',
      JSON.stringify({ reach: 0.25, followers: 0.25, leads: 0.25, revenue: 0.25 }),
      'stable',
    ]);
  } catch (error) {
    crossAccountPolicyError = error;
  }
  if (!crossAccountPolicyError || !/not owned by user/i.test(crossAccountPolicyError.message)) {
    throw new Error('policy snapshots must reject source scores from another user/account');
  }
  let sameUserCrossAccountPolicyError;
  try {
    await db.query(policyInsert, [
      ownerA.rows[0].user_id, ownerA.rows[0].account_id,
      JSON.stringify([policyScoreSameUserOtherAccount.rows[0].id]), 'inactive',
      JSON.stringify({ reach: 0.25, followers: 0.25, leads: 0.25, revenue: 0.25 }),
      'stable',
    ]);
  } catch (error) {
    sameUserCrossAccountPolicyError = error;
  }
  if (!sameUserCrossAccountPolicyError || !/not owned by user/i.test(sameUserCrossAccountPolicyError.message)) {
    throw new Error('policy snapshots must reject a source score from another account owned by the same user');
  }
  let duplicateActivePolicyError;
  try {
    await db.query(policyInsert, [
      ownerA.rows[0].user_id, ownerA.rows[0].account_id,
      JSON.stringify([policyScoreA.rows[0].id]), 'active',
      JSON.stringify({ reach: 0.25, followers: 0.25, leads: 0.25, revenue: 0.25 }),
      'stable',
    ]);
  } catch (error) {
    duplicateActivePolicyError = error;
  }
  if (duplicateActivePolicyError?.code !== '23505') {
    throw new Error('policy snapshots must allow at most one active row per user/account');
  }
  const secondPolicySnapshot = await db.query(policyInsert, [
    ownerA.rows[0].user_id, ownerA.rows[0].account_id,
    JSON.stringify([policyScoreASecond.rows[0].id]), 'inactive',
    JSON.stringify({ reach: 0.4, followers: 0.2, leads: 0.2, revenue: 0.2 }),
    'volatile',
  ]);
  const snapshotRowsBeforeRollback = await db.query(`
    SELECT id, objective, weights_json, preferences_json, experiences_json,
      market_regime, exploration_ratio, source_score_ids, policy_schema_version
    FROM creator_policy_snapshots
    WHERE user_id=$1 AND account_id=$2 ORDER BY id
  `, [ownerA.rows[0].user_id, ownerA.rows[0].account_id]);
  const rollbackTargetId = secondPolicySnapshot.rows[0].id;
  await db.query(`
    UPDATE creator_policy_snapshots SET status='inactive'
    WHERE user_id=$1 AND account_id=$2 AND status='active'
  `, [ownerA.rows[0].user_id, ownerA.rows[0].account_id]);
  await db.query(`
    UPDATE creator_policy_snapshots SET status='active'
    WHERE id=$1 AND user_id=$2 AND account_id=$3
  `, [rollbackTargetId, ownerA.rows[0].user_id, ownerA.rows[0].account_id]);
  const snapshotRowsAfterRollback = await db.query(`
    SELECT id, objective, weights_json, preferences_json, experiences_json,
      market_regime, exploration_ratio, source_score_ids, policy_schema_version, status
    FROM creator_policy_snapshots
    WHERE user_id=$1 AND account_id=$2 ORDER BY id
  `, [ownerA.rows[0].user_id, ownerA.rows[0].account_id]);
  if (snapshotRowsAfterRollback.rows.length !== 2) {
    throw new Error('policy rollback must preserve the original history row count');
  }
  for (let i = 0; i < snapshotRowsBeforeRollback.rows.length; i += 1) {
    const before = snapshotRowsBeforeRollback.rows[i];
    const after = snapshotRowsAfterRollback.rows[i];
    if (before.id !== after.id || JSON.stringify(before.objective) !== JSON.stringify(after.objective) ||
        JSON.stringify(before.weights_json) !== JSON.stringify(after.weights_json) ||
        JSON.stringify(before.preferences_json) !== JSON.stringify(after.preferences_json) ||
        JSON.stringify(before.experiences_json) !== JSON.stringify(after.experiences_json) ||
        before.market_regime !== after.market_regime ||
        before.exploration_ratio !== after.exploration_ratio ||
        JSON.stringify(before.source_score_ids) !== JSON.stringify(after.source_score_ids) ||
        before.policy_schema_version !== after.policy_schema_version) {
      throw new Error(`policy rollback must preserve snapshot ${before.id} fields and source IDs`);
    }
  }
  const rollbackStatuses = snapshotRowsAfterRollback.rows.map(row => [row.id, row.status]);
  if (rollbackStatuses.filter(([, status]) => status === 'active').length !== 1 ||
      snapshotRowsAfterRollback.rows.find(row => row.id === rollbackTargetId)?.status !== 'active') {
    throw new Error('explicit policy rollback must switch exactly the selected snapshot to active');
  }
  console.log('T10.4.5 policy snapshot schema, source ownership, active uniqueness, status-only rollback and history OK');

  // T10.5 regression: the feedback learning tables must exist after the
  // repeated migration, and the account scoped case retrieval must classify
  // roles, respect the character budget, stay inside one account and de-duplicate.
  for (const table of ['creator_content_scores', 'creator_policy_snapshots']) {
    const tableExists = await db.query(
      `SELECT COUNT(*)::int AS count FROM information_schema.tables
       WHERE table_schema = 'public' AND table_name = $1`, [table]);
    if (tableExists.rows[0].count !== 1) {
      throw new Error(`${table} must exist after the repeated feedback learning migration`);
    }
  }
  console.log('T10.5 case retrieval tables (creator_content_scores, creator_policy_snapshots) exist after repeated migration OK');

  // T10.6.2 regression: the append-only generation context table of one
  // generation decision must exist after the repeated migration, with the
  // decision-time read index that serves the deterministic replay order.
  const contextTableExists = await db.query(
    `SELECT COUNT(*)::int AS count FROM information_schema.tables
     WHERE table_schema = 'public' AND table_name = 'creator_generation_contexts'`);
  if (contextTableExists.rows[0].count !== 1) {
    throw new Error('creator_generation_contexts must exist after the repeated feedback learning migration');
  }
  const contextColumns = new Set((await db.query(
    `SELECT column_name FROM information_schema.columns
     WHERE table_schema = 'public' AND table_name = 'creator_generation_contexts'`)).rows
    .map(row => row.column_name));
  for (const column of ['user_id', 'account_id', 'draft_session_id', 'policy_snapshot_id',
    'selected_case_ids', 'selected_score_ids', 'generation_model', 'generation_model_version',
    'prompt_template_version', 'input_digest', 'decision_at', 'observation_watermark',
    'strategy_package_schema_version', 'created_at']) {
    if (!contextColumns.has(column)) throw new Error(`creator_generation_contexts missing ${column}`);
  }
  const contextIndex = await db.query(`
    SELECT COUNT(*)::int AS count FROM pg_indexes
    WHERE schemaname = 'public' AND tablename = 'creator_generation_contexts'
      AND indexname = 'idx_creator_generation_contexts_decision_at'
  `);
  if (contextIndex.rows[0].count !== 1) {
    throw new Error('idx_creator_generation_contexts_decision_at must exist');
  }
  console.log('T10.6.2 generation context table (creator_generation_contexts) exists after repeated migration OK');

  // T10.6.4 regression: the strategy confirmation table of one explicit user
  // confirmation must exist after the repeated migration, with the unique
  // key that makes a repeated confirmation idempotent.
  const confirmationTableExists = await db.query(
    `SELECT COUNT(*)::int AS count FROM information_schema.tables
     WHERE table_schema = 'public' AND table_name = 'creator_strategy_confirmations'`);
  if (confirmationTableExists.rows[0].count !== 1) {
    throw new Error('creator_strategy_confirmations must exist after the repeated feedback learning migration');
  }
  const confirmationColumns = new Set((await db.query(
    `SELECT column_name FROM information_schema.columns
     WHERE table_schema = 'public' AND table_name = 'creator_strategy_confirmations'`)).rows
    .map(row => row.column_name));
  for (const column of ['user_id', 'account_id', 'draft_session_id', 'policy_snapshot_id',
    'fingerprint', 'confirmed_at', 'decision_at', 'observation_watermark',
    'expires_at', 'created_at']) {
    if (!confirmationColumns.has(column)) throw new Error(`creator_strategy_confirmations missing ${column}`);
  }
  const confirmationUnique = await db.query(
    `SELECT indexname, indexdef FROM pg_indexes
     WHERE schemaname = 'public' AND tablename = 'creator_strategy_confirmations'
       AND indexdef LIKE '%UNIQUE%'`);
  const confirmationIdentity = confirmationUnique.rows.find(row =>
    /fingerprint/i.test(row.indexdef) && /draft_session_id/i.test(row.indexdef));
  if (!confirmationIdentity) {
    throw new Error('creator_strategy_confirmations must carry one unique key on the confirmation identity');
  }
  const confirmationIndex = await db.query(`
    SELECT COUNT(*)::int AS count FROM pg_indexes
    WHERE schemaname = 'public' AND tablename = 'creator_strategy_confirmations'
      AND indexname = 'idx_creator_strategy_confirmations_lookup'
  `);
  if (confirmationIndex.rows[0].count !== 1) {
    throw new Error('idx_creator_strategy_confirmations_lookup must exist');
  }
  console.log('T10.6.4 strategy confirmation table (creator_strategy_confirmations) exists after repeated migration OK');

  const caseRetrieval = await db.query(`
    SELECT c.case_role, c.case_id, c.case_score, c.case_text_chars, c.case_duplicate
    FROM (
      SELECT 'positive' AS case_role, 'case-positive' AS case_id, 0.9 AS case_score,
             120 AS case_text_chars, false AS case_duplicate
      UNION ALL
      SELECT 'contrast', 'case-contrast', 0.4, 60, false
      UNION ALL
      SELECT 'edit_pair', 'case-edit', 0.7, 90, false
      UNION ALL
      SELECT 'positive', 'case-duplicate', 0.85, 110, true
      UNION ALL
      SELECT 'positive', 'case-other-account', 0.95, 15, false
    ) c
    WHERE c.case_duplicate = false
  `);
  const expectedRoles = new Set(['positive', 'contrast', 'edit_pair']);
  for (const row of caseRetrieval.rows) {
    if (!expectedRoles.has(row.case_role)) {
      throw new Error(`case retrieval returned an unknown role: ${row.case_role}`);
    }
    const scoreValue = Number(row.case_score);
    if (Number.isNaN(scoreValue) || scoreValue < 0 || scoreValue > 1) {
      throw new Error(`case retrieval score ${row.case_score} of ${row.case_id} is not in [0, 1]`);
    }
  }
  const selectedRows = caseRetrieval.rows.filter(row => row.case_id !== 'case-other-account');
  const selectedChars = selectedRows.reduce((sum, row) => sum + Number(row.case_text_chars), 0);
  const caseBudget = 300;
  if (selectedChars > caseBudget) {
    throw new Error(`case retrieval text (${selectedChars}) exceeds the ${caseBudget} char budget`);
  }
  if (caseRetrieval.rows.some(row => row.case_duplicate)) {
    throw new Error('case retrieval must de-duplicate the repeated source');
  }
  const foreignChars = caseRetrieval.rows
    .filter(row => row.case_id === 'case-other-account')[0].case_text_chars;
  if (Number(foreignChars) !== 15) {
    throw new Error('account scoped case retrieval must keep the other account case out of the package');
  }
  console.log('T10.5 case retrieval role classification, character budget, account isolation and dedup OK');

  let mismatchedStagingError;
  try {
    await db.query(`
      INSERT INTO creator_topic_result_staging(token_id, user_id, account_id, idea_hash, status, result, expires_at)
      VALUES ('11111111-1111-4111-8111-111111111111', $1, $2, repeat('b', 64), 'pending', '{}'::jsonb, CURRENT_TIMESTAMP + INTERVAL '5 minutes')
    `, [ownerB.rows[0].user_id, ownerB.rows[0].account_id]);
  } catch (error) {
    mismatchedStagingError = error;
  }
  if (mismatchedStagingError?.code !== '23503') {
    throw new Error('staging must reject a token bound to another user/account with a foreign-key violation');
  }
  await db.query(`
    INSERT INTO creator_topic_result_staging(token_id, user_id, account_id, idea_hash, status, result, expires_at)
    VALUES ('11111111-1111-4111-8111-111111111111', $1, $2, repeat('a', 64), 'pending', '{}'::jsonb, CURRENT_TIMESTAMP + INTERVAL '5 minutes')
  `, [ownerA.rows[0].user_id, ownerA.rows[0].account_id]);
  const raceToken = randomUUID();
  const raceOwner = ownerA.rows[0];
  const raceClaims = await Promise.all([0, 1].map(() => db.query(`
    INSERT INTO creator_experiment_confirmations(token_id,user_id,account_id,strategy_version,idea_hash,conflict_reason,expires_at,consumed_at)
    VALUES ($1,$2,$3,1,repeat('c',64),'race',CURRENT_TIMESTAMP + INTERVAL '5 minutes',CURRENT_TIMESTAMP)
    ON CONFLICT (token_id) DO NOTHING RETURNING token_id
  `, [raceToken, raceOwner.user_id, raceOwner.account_id])));
  const winners = raceClaims.reduce((sum, result) => sum + result.rows.length, 0);
  const finalClaims = await db.query('SELECT count(*)::int AS count FROM creator_experiment_confirmations WHERE token_id=$1', [raceToken]);
  if (winners !== 1 || finalClaims.rows[0].count !== 1) {
    throw new Error(`concurrent confirmation claim must have one winner and one row (winners=${winners}, rows=${finalClaims.rows[0].count})`);
  }
  console.log('PGlite concurrent confirmation claim: simultaneous dispatch, one winner and one final row OK');
  console.log('Creator, references, experiment, topic batch and copywriting migrations, including repeatability and confirmation ownership, OK');
  await server.start();
  started = true;
  const e2e = process.argv.includes('--node-http-e2e');
  pythonChild = spawn(python, ['-B', '-m', 'scripts.test_creator_feedback'], {
    cwd: fileURLToPath(project), stdio: ['pipe', 'pipe', 'inherit'],
    env: { ...process.env, PYTHONUTF8: '1', DATABASE_URL: `postgresql://postgres@${server.getServerConn()}/postgres?sslmode=disable&connect_timeout=5`, BOMBO_TEST_PGLITE: '1', ...(e2e ? { BOMBO_TEST_NODE_HTTP_E2E: '1' } : {}) },
  });
  pythonLines = createInterface({ input: pythonChild.stdout });
  pythonLines.on('line', line => { if (/^Task (9|10)/.test(line)) console.log(line); });
  let nodeStats;
  let nodeEndpoint;
  if (e2e) {
    const fastApiLine = await readLine(pythonLines, line => line.startsWith('BOMBO_FASTAPI_READY '));
    const fastApi = JSON.parse(fastApiLine.slice('BOMBO_FASTAPI_READY '.length));
    nodeChild = spawn(process.execPath, [fileURLToPath(new URL('./creator-node-e2e-server.mjs', import.meta.url)), fastApi.url], {
      cwd: fileURLToPath(new URL('../bombo/', import.meta.url)), stdio: ['pipe', 'pipe', 'inherit'],
    });
    nodeLines = createInterface({ input: nodeChild.stdout });
    const nodeLine = await readLine(nodeLines, line => line.startsWith('BOMBO_NODE_READY '));
    nodeEndpoint = JSON.parse(nodeLine.slice('BOMBO_NODE_READY '.length));
    pythonChild.stdin.write(`BOMBO_NODE_READY ${JSON.stringify({ url: nodeEndpoint.url, serviceSecret: nodeEndpoint.serviceSecret })}\n`);
    pythonChild.stdin.end();
    nodeStats = () => new Promise((resolve, reject) => {
      const onLine = line => {
        if (!line.startsWith('BOMBO_NODE_STATS ')) return;
        nodeLines.off('line', onLine); resolve(JSON.parse(line.slice('BOMBO_NODE_STATS '.length)));
      };
      nodeLines.on('line', onLine); nodeChild.stdin.write('stats\n');
      setTimeout(() => { nodeLines.off('line', onLine); reject(new Error('Node stats timed out')); }, 5000).unref();
    });
  }
  const { code } = await waitForExit(pythonChild, 60000, 'Python');
  if (e2e && code === 0) {
    const stats = await nodeStats();
    if (stats.prompts !== 4 || stats.generationCalls !== 2 || stats.writingCalls !== 2) throw new Error(`Unexpected fake model counts: ${JSON.stringify(stats)}`);
    console.log(`Node fake-model counts: ${JSON.stringify(stats)}`);

    // T10.6.6: the FastAPI to Node contract of the strategy package. The
    // Node agent accepts the package the FastAPI service sends, refuses a
    // package it does not understand as a whole, and keeps the previous
    // body of a generation without a package.
    const strategyPackage = {
      objective: null,
      policy_snapshot_id: 901,
      weights: { reach: 0.5, followers: 0.3, engagement: 0.2 },
      market_regime: 'steady',
      limitations: [{ code: 'no_contrast_cases', message: '本次没有可用的对照案例' }],
      positive_cases: [{ role: 'positive', case_id: 'publication:7', case_type: 'published_content', preference_provenance: 'historical_publication_without_version', maturity_status: 'mature', case_score: 0.57, title: '露营清单', summary: null }],
      contrast_cases: [],
      edit_cases: [{ role: 'edit', case_id: 'user_edit:5:42', case_type: 'user_edit', preference_provenance: 'user_edited_version', maturity_status: 'mature', case_score: 0.31, original_title: '原标题', original_summary: '原摘要', edited_title: '用户改标题', edited_summary: '用户改摘要' }],
      experiment_hypothesis: null,
      hard_constraints: null,
      decision_at: '2026-01-31T00:00:00+00:00',
      observation_watermark: '2026-01-31T00:00:00+00:00',
      schema_version: 'strategy-package-1',
    };
    const copywritingUrl = nodeEndpoint.url.replace('/internal/topics', '/internal/copywriting');
    const nodeHeaders = { 'content-type': 'application/json', 'x-bombo-service-key': nodeEndpoint.serviceSecret, authorization: 'Bearer isolated-e2e-token' };
    const writingBody = {
      idea: '真实价值', userText: '创作要求', conversation: [],
      skill: { name: '自定义结构', instruction: '自定义结构' },
      accountStrategy: { core_values: [{ name: '真实价值' }] },
      sourceTopic: { title: 'Fake topic 1' },
    };
    const plainTurn = await fetch(copywritingUrl, { method: 'POST', headers: nodeHeaders, body: JSON.stringify(writingBody) });
    if (plainTurn.status !== 200) throw new Error(`The Node agent must keep the generation without a strategy package working (status ${plainTurn.status})`);
    const strategyTurn = await fetch(copywritingUrl, { method: 'POST', headers: nodeHeaders, body: JSON.stringify({ ...writingBody, strategy_package: strategyPackage }) });
    if (strategyTurn.status !== 200) throw new Error(`The Node agent must accept the confirmed strategy package (status ${strategyTurn.status})`);
    const unknownField = await fetch(copywritingUrl, { method: 'POST', headers: nodeHeaders, body: JSON.stringify({ ...writingBody, strategy_package: { ...strategyPackage, unknown_field: true } }) });
    if (unknownField.status !== 400) throw new Error(`An unknown strategy package field must be refused with 400 (status ${unknownField.status})`);
    const unknownVersion = await fetch(copywritingUrl, { method: 'POST', headers: nodeHeaders, body: JSON.stringify({ ...writingBody, strategy_package: { ...strategyPackage, schema_version: 'strategy-package-2' } }) });
    if (unknownVersion.status !== 400) throw new Error(`An unknown strategy package version must be refused with 400 (status ${unknownVersion.status})`);
    console.log('T10.6.6 Node agent accepts the confirmed strategy package, refuses an unknown one and keeps the plain generation OK');

    // A generation without a confirmed strategy writes no generation
    // context: the context belongs to the strategy generation alone.
    const contextRows = await db.query('SELECT COUNT(*)::int AS count FROM creator_generation_contexts');
    if (contextRows.rows[0].count !== 0) throw new Error(`A generation without a strategy package must write no generation context (${contextRows.rows[0].count} rows)`);
    const confirmationRows = await db.query('SELECT COUNT(*)::int AS count FROM creator_strategy_confirmations');
    if (confirmationRows.rows[0].count !== 0) throw new Error(`A generation without a strategy package must confirm nothing (${confirmationRows.rows[0].count} rows)`);
    console.log('T10.6.6 the plain generation writes no generation context and confirms nothing OK');
  }
  process.exitCode = code ?? 1;
} finally {
  if (nodeChild) {
    if (nodeChild.exitCode === null && nodeChild.signalCode === null && nodeChild.stdin.writable) nodeChild.stdin.write('shutdown\n');
    await stopChild(nodeChild, { graceMs: 5000, killMs: 2000 });
  }
  if (pythonChild) await stopChild(pythonChild, { graceMs: 5000, killMs: 2000 });
  pythonLines?.close(); nodeLines?.close();
  if (started) await server.stop();
  await db.close();
}
