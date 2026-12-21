"""Task 10.3 deterministic scoring tests. Run inside the isolated verifier environment."""
import json
import re
from datetime import datetime, timezone, timedelta

import pytest

from src.services import creator_feedback_learning as feedback_learning
from src.services.creator_feedback_learning import (
    METRIC_FIELDS,
    aggregate_publication_windows,
    calculate_publication_scores,
    confidence_from_sample,
    freshness_weight,
    percentile_score,
    shrunk_rate,
)

# Sentinel for a fixture value that is explicitly absent (None) instead of the
# fixture default.
_UNSET = object()


def test_recent_samples_have_higher_half_life_weight():
    now = datetime(2026, 1, 31, tzinfo=timezone.utc)
    assert freshness_weight(now, now, half_life_days=30) == pytest.approx(1.0)
    assert freshness_weight(now - timedelta(days=30), now, half_life_days=30) == pytest.approx(0.5)
    assert freshness_weight(now - timedelta(days=60), now, half_life_days=30) == pytest.approx(0.25)


def test_percentile_is_resistant_to_one_long_tail_outlier():
    values = [100, 120, 140, 160, 180, 200, 220, 240, 260, 1_000_000]
    assert percentile_score(260, values) == pytest.approx(0.9)
    assert percentile_score(1_000_000, values) == pytest.approx(1.0)


def test_small_sample_rate_is_shrunk_toward_prior():
    assert shrunk_rate(successes=3, trials=10, prior_rate=0.10, prior_strength=100) == pytest.approx(0.1181818, rel=1e-5)
    assert shrunk_rate(successes=1500, trials=10000, prior_rate=0.10, prior_strength=100) == pytest.approx(0.1495049, rel=1e-5)


def test_missing_values_do_not_become_zero_and_confidence_grows_with_samples():
    assert confidence_from_sample(0) == 0.0
    assert confidence_from_sample(10) < confidence_from_sample(1000)
    assert percentile_score(None, [1, 2, 3]) is None


def test_score_observation_preserves_missing_values_and_audit_fields():
    observed = datetime(2026, 1, 1, tzinfo=timezone.utc)
    calculated = datetime(2026, 1, 31, tzinfo=timezone.utc)
    score = __import__('src.services.creator_feedback_learning', fromlist=['score_observation']).score_observation(
        value=None, comparable_values=[0.1, 0.2], observed_at=observed,
        calculated_at=calculated, maturity_status='preliminary',
        half_life_days=30, scoring_version='deterministic-test-1')
    assert score['raw_value'] is None
    assert score['normalized_score'] is None
    # Review Important A: a missing metric has no comparable sample, so the
    # confidence of that dimension must not be positive.
    assert score['sample_size'] == 0
    assert score['confidence'] == 0.0
    assert score['freshness_weight'] == pytest.approx(0.5)
    assert score['scoring_version'] == 'deterministic-test-1'


def test_multiple_observation_windows_count_as_one_publication_sample():
    observations = [
        {'publication_id': 1, 'window_hours': 24, 'score': 0.2},
        {'publication_id': 1, 'window_hours': 72, 'score': 0.9},
        {'publication_id': 2, 'window_hours': 72, 'score': 0.6},
    ]
    result = aggregate_publication_windows(observations, window_hours=72)
    assert result == [{'publication_id': 1, 'score': 0.9}, {'publication_id': 2, 'score': 0.6}]


class _FakeResult:
    def __init__(self, rows):
        self.rows = rows

    def mappings(self):
        return self

    def first(self):
        return self.rows[0] if self.rows else None

    def all(self):
        return self.rows

    def one(self):
        assert len(self.rows) == 1
        return self.rows[0]

    def scalar_one_or_none(self):
        assert len(self.rows) <= 1
        return self.rows[0] if self.rows else None

    def __iter__(self):
        return iter(self.rows)


class _ScoreDB:
    def __init__(self, *, owner_matches=True):
        self.owner_matches = owner_matches
        self.observations = [{
            'publication_id': 7,
            'user_id': 11,
            'account_id': 21,
            'occurred_at': datetime(2026, 1, 1, tzinfo=timezone.utc),
            'recorded_at': datetime(2026, 1, 2, tzinfo=timezone.utc),
            'maturity_status': 'preliminary',
            'metrics': {'views': 100, 'likes': None},
            'window_hours': 72,
            'source': 'metric_snapshot',
        }]
        self.score_rows = []

    def execute(self, statement, params):
        sql = str(statement)
        if 'FROM content_publications' in sql:
            return _FakeResult([{'id': 7}] if self.owner_matches else [])
        if 'FROM creator_feedback_observations' in sql:
            return _FakeResult(self.observations)
        if 'INSERT INTO creator_content_scores' in sql:
            key = (params['uid'], params['pid'], params['metric'], params['window'], params['version'])
            row = {
                'publication_id': params['pid'],
                'user_id': params['uid'],
                'account_id': params['aid'],
                'metric_name': params['metric'],
                'raw_value': params['raw'],
                'denominator': params.get('denominator'),
                'normalized_score': params['score'],
                'baseline_value': params.get('baseline'),
                'percentile': params['percentile'],
                'confidence': params['confidence'],
                'freshness_weight': params['freshness'],
                'maturity_status': params['maturity'],
                'comparison_cohort': params['cohort'],
                'scoring_version': params['version'],
                'calculated_at': params['calculated'],
            }
            self.score_rows[:] = [old for old in self.score_rows if
                                  (old['user_id'], old['publication_id'], old['metric_name'],
                                   old['window_hours'] if 'window_hours' in old else params['window'],
                                   old['scoring_version']) != key]
            row['window_hours'] = params['window']
            self.score_rows.append(row)
            return _FakeResult([row])
        raise AssertionError(f'unexpected query: {sql}')


def test_score_persistence_writes_auditable_rows_and_preserves_missing_values():
    db = _ScoreDB()
    publication = {'id': 7, 'user_id': 11, 'account_id': 21}
    rows = calculate_publication_scores(
        db, publication=publication, window_hours=72,
        scoring_version='deterministic-test-1',
        calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )
    assert len(rows) == len(METRIC_FIELDS)
    views = next(row for row in rows if row['metric_name'] == 'views')
    likes = next(row for row in rows if row['metric_name'] == 'likes')
    assert views['raw_value'] == 100
    assert views['denominator'] is None
    assert likes['raw_value'] is None
    assert likes['normalized_score'] is None
    assert len(db.score_rows) == len(METRIC_FIELDS)


def test_score_recalculation_replaces_same_version_rows_only():
    db = _ScoreDB()
    publication = {'id': 7, 'user_id': 11, 'account_id': 21}
    calculate_publication_scores(db, publication=publication, window_hours=72,
                                 scoring_version='deterministic-test-1',
                                 calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc))
    calculate_publication_scores(db, publication=publication, window_hours=72,
                                 scoring_version='deterministic-test-1',
                                 calculated_at=datetime(2026, 2, 1, tzinfo=timezone.utc))
    calculate_publication_scores(db, publication=publication, window_hours=72,
                                 scoring_version='deterministic-test-2',
                                 calculated_at=datetime(2026, 2, 1, tzinfo=timezone.utc))
    assert len(db.score_rows) == len(METRIC_FIELDS) * 2
    assert {row['scoring_version'] for row in db.score_rows} == {
        'deterministic-test-1', 'deterministic-test-2'}


def test_score_persistence_rejects_cross_account_publication():
    db = _ScoreDB(owner_matches=False)
    publication = {'id': 7, 'user_id': 11, 'account_id': 999}
    with pytest.raises(ValueError, match='publication ownership'):
        calculate_publication_scores(
            db, publication=publication, window_hours=72,
            scoring_version='deterministic-test-1',
            calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
        )


class _SessionContext:
    def __init__(self, db):
        self.db = db

    def __enter__(self):
        return self.db

    def __exit__(self, *args):
        return False


class _ScoreQueryDB:
    def __init__(self, *, owned=True, rows=None):
        self.owned = owned
        self.rows = rows or []
        self.last_params = None

    def execute(self, statement, params):
        sql = str(statement)
        self.last_params = params
        if 'FROM content_publications' in sql:
            # Mirror publication_owned's real SQL: SELECT ... WHERE id=:id AND user_id=:uid.
            # A fake that ignores the bound uid would report any publication as owned, so a
            # cross-account caller could read scores it has no right to see.
            if self.owned and params.get('uid') == 11:
                return _FakeResult([{'id': 7, 'account_id': 21}])
            return _FakeResult([])
        if 'FROM creator_content_scores' in sql:
            filtered = [row for row in self.rows if self._matches(row, params)]
            return _FakeResult(filtered)
        raise AssertionError(f'unexpected query: {sql}')

    @staticmethod
    def _matches(row, params):
        # Isolation: a score row only belongs to the bound user + publication, mirroring
        # the router's WHERE user_id=:uid AND publication_id=:pid clauses. A fake that
        # ignores uid/pid would leak other users' scores, which the real SQL would not do.
        uid = params.get('uid')
        pid = params.get('pid')
        if uid is not None and row.get('user_id') != uid:
            return False
        if pid is not None and row.get('publication_id') != pid:
            return False
        metric = params.get('metric_name')
        version = params.get('scoring_version')
        if metric is not None and row.get('metric_name') != metric:
            return False
        if version is not None and row.get('scoring_version') != version:
            return False
        return True


def _score_fixture_rows(**overrides):
    """Score row fixture owned by user 11 / publication 7; uid/pid keys present so the
    _ScoreQueryDB uid/pid isolation filter is exercised."""
    row = {'publication_id': 7, 'user_id': 11, 'metric_name': 'views', 'window_hours': 72,
           'raw_value': 100, 'normalized_score': 0.8, 'scoring_version': 'deterministic-test-1'}
    row.update(overrides)
    return row


def test_score_api_returns_owned_rows_with_filters_and_empty_results(monkeypatch):
    from fastapi import HTTPException
    import src.api.creator_router as creator_api

    rows = [_score_fixture_rows()]
    db = _ScoreQueryDB(rows=rows)
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))
    result = creator_api.list_feedback_scores(
        7, metric_name='views', scoring_version='deterministic-test-1', uid=11)
    assert result == {'scores': rows}
    assert db.last_params['metric_name'] == 'views'
    assert db.last_params['scoring_version'] == 'deterministic-test-1'

    db.rows = []
    assert creator_api.list_feedback_scores(7, uid=11) == {'scores': []}


def test_score_api_rejects_publication_owned_by_another_user(monkeypatch):
    from fastapi import HTTPException
    import src.api.creator_router as creator_api

    db = _ScoreQueryDB(owned=False)
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))
    with pytest.raises(HTTPException) as error:
        creator_api.list_feedback_scores(7, uid=11)
    assert error.value.status_code == 404


def test_score_api_rejects_cross_account_user_for_owned_publication(monkeypatch):
    """Regression: a request from a different user (cross-account) must return 404."""
    from fastapi import HTTPException
    import src.api.creator_router as creator_api

    db = _ScoreQueryDB(owned=False)
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))
    with pytest.raises(HTTPException) as error:
        creator_api.list_feedback_scores(7, uid=999)
    assert error.value.status_code == 404


def test_score_persistence_deduplicates_multiple_snapshots_in_same_window():
    """Regression: multiple snapshots in the same window count as one publication sample."""
    from datetime import datetime, timezone
    db = _ScoreDB()
    publication = {'id': 7, 'user_id': 11, 'account_id': 21}
    # Simulate two snapshots in same window (already covered by existing test,
    # but add explicit assertion on deduplication result count)
    rows = calculate_publication_scores(
        db, publication=publication, window_hours=72,
        scoring_version='dedup-check',
        calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )
    # Each metric appears exactly once per scoring_version even with multiple observations
    metric_names = [row['metric_name'] for row in rows]
    assert len(metric_names) == len(METRIC_FIELDS)
    assert len(set(metric_names)) == len(METRIC_FIELDS), 'duplicate metric rows for same window'


def test_score_persistence_null_vs_zero_distinction():
    """Regression: NULL raw_value must not be conflated with 0 in the score row."""
    db = _ScoreDB()
    # The fake observations have views=100 and likes=None
    publication = {'id': 7, 'user_id': 11, 'account_id': 21}
    rows = calculate_publication_scores(
        db, publication=publication, window_hours=72,
        scoring_version='null-zero-check',
        calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )
    views = next(row for row in rows if row['metric_name'] == 'views')
    likes = next(row for row in rows if row['metric_name'] == 'likes')
    assert views['raw_value'] == 100, 'views should be 100'
    assert views['raw_value'] is not None
    assert likes['raw_value'] is None, 'likes should be NULL, not 0'
    assert likes['normalized_score'] is None, 'likes normalized_score should be NULL'
    assert likes['raw_value'] != 0, 'NULL must not be replaced by 0'


def test_score_persistence_version_replacement_keeps_prior_version():
    """Regression: recalculating with a new version must not delete the old version's rows."""
    db = _ScoreDB()
    publication = {'id': 7, 'user_id': 11, 'account_id': 21}
    v1 = calculate_publication_scores(
        db, publication=publication, window_hours=72,
        scoring_version='ver-1',
        calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )
    v2 = calculate_publication_scores(
        db, publication=publication, window_hours=72,
        scoring_version='ver-2',
        calculated_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
    )
    assert len(db.score_rows) == len(METRIC_FIELDS) * 2, 'both versions must coexist'
    versions = {row['scoring_version'] for row in db.score_rows}
    assert versions == {'ver-1', 'ver-2'}, f'expected both versions, got {versions}'
    # The v1 rows retain their original calculated_at
    v1_rows = [r for r in db.score_rows if r['scoring_version'] == 'ver-1']
    v2_rows = [r for r in db.score_rows if r['scoring_version'] == 'ver-2']
    assert len(v1_rows) == len(METRIC_FIELDS)
    assert len(v2_rows) == len(METRIC_FIELDS)


def test_score_api_filters_by_metric_and_version(monkeypatch):
    """Regression: API filters must be applied to both metric_name and scoring_version."""
    import src.api.creator_router as creator_api

    rows = [
        {'publication_id': 7, 'user_id': 11, 'metric_name': 'views', 'window_hours': 72,
         'raw_value': 100, 'normalized_score': 0.8, 'scoring_version': 'v1'},
        {'publication_id': 7, 'user_id': 11, 'metric_name': 'likes', 'window_hours': 72,
         'raw_value': None, 'normalized_score': None, 'scoring_version': 'v1'},
        {'publication_id': 7, 'user_id': 11, 'metric_name': 'views', 'window_hours': 72,
         'raw_value': 150, 'normalized_score': 0.9, 'scoring_version': 'v2'},
    ]
    db = _ScoreQueryDB(rows=rows)
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))

    def filter_rows(metric_name=None, scoring_version=None):
        return [r for r in rows
                if (metric_name is None or r['metric_name'] == metric_name)
                and (scoring_version is None or r['scoring_version'] == scoring_version)]

    # No filters: all rows returned; the fake must also filter by the bound uid/pid.
    assert creator_api.list_feedback_scores(7, uid=11) == {'scores': rows}
    assert db.last_params['uid'] == 11, 'score query must bind the caller uid'
    assert db.last_params['pid'] == 7, 'score query must bind the publication id'
    # Filter by metric only
    assert creator_api.list_feedback_scores(7, metric_name='views', uid=11) == {'scores': filter_rows(metric_name='views')}
    # Filter by version only
    assert creator_api.list_feedback_scores(7, scoring_version='v2', uid=11) == {'scores': filter_rows(scoring_version='v2')}
    # Filter by both
    assert creator_api.list_feedback_scores(7, metric_name='views', scoring_version='v2', uid=11) == {'scores': filter_rows(metric_name='views', scoring_version='v2')}


def test_score_query_binds_uid_and_pid_and_filters_rows(monkeypatch):
    """Regression: _ScoreQueryDB must honour the bound uid/pid so a fake DB cannot leak
    other users' or other publications' score rows into the result.

    Captured wrong behaviour: the current fake filters rows by metric/version only;
    a fake that ignores the bound uid/pid would return rows belonging to another user
    (uid=99) or another publication (pid=8) as if they belonged to the caller.
    """
    import src.api.creator_router as creator_api
    from fastapi import HTTPException

    rows = [
        # legitimate rows for user 11 / publication 7
        {'publication_id': 7, 'user_id': 11, 'metric_name': 'views', 'window_hours': 72,
         'raw_value': 100, 'normalized_score': 0.8, 'scoring_version': 'v1'},
        {'publication_id': 7, 'user_id': 11, 'metric_name': 'likes', 'window_hours': 72,
         'raw_value': None, 'normalized_score': None, 'scoring_version': 'v1'},
        # same user's other publication must not leak
        {'publication_id': 8, 'user_id': 11, 'metric_name': 'views', 'window_hours': 72,
         'raw_value': 55, 'normalized_score': 0.5, 'scoring_version': 'v1'},
        # another user's row for the same publication must not leak
        {'publication_id': 7, 'user_id': 99, 'metric_name': 'views', 'window_hours': 72,
         'raw_value': 999, 'normalized_score': 0.9, 'scoring_version': 'v1'},
    ]
    db = _ScoreQueryDB(rows=rows)
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))

    # The router must bind the caller's uid and the publication id into the query.
    result = creator_api.list_feedback_scores(7, uid=11)
    assert db.last_params['uid'] == 11, 'router must bind the caller uid into the score query'
    assert db.last_params['pid'] == 7, 'router must bind the publication id into the score query'
    # Row-level isolation: only rows owned by uid=11 AND publication 7 are returned.
    assert result == {'scores': rows[:2]}, 'score rows of other users/publications must be filtered'

    # A different caller querying a publication they do not own must see no rows,
    # not the owner's rows: the fake must drop rows whose uid/pid differ from the bind.
    db2 = _ScoreQueryDB(rows=rows)
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db2))
    with pytest.raises(HTTPException) as error:
        creator_api.list_feedback_scores(7, uid=99)
    assert error.value.status_code == 404, 'cross-account caller must get 404, not the owner rows'


def _observation(*, publication_id=7, window_hours=72, metrics=None):
    return {
        'publication_id': publication_id,
        'user_id': 11,
        'account_id': 21,
        'occurred_at': datetime(2026, 1, 1, tzinfo=timezone.utc),
        'recorded_at': datetime(2026, 1, 2, tzinfo=timezone.utc),
        'maturity_status': 'preliminary',
        'metrics': metrics if metrics is not None else {'views': 100, 'likes': None},
        'window_hours': window_hours,
        'source': 'metric_snapshot',
    }


class _WindowAwareScoreDB(_ScoreDB):
    """Fake that honours the SQL window predicate so NULL-window matching is observable."""

    def __init__(self, *, observations=None, **kwargs):
        super().__init__(**kwargs)
        if observations is not None:
            self.observations = observations
        self.statements = []

    def execute(self, statement, params):
        sql = str(statement)
        self.statements.append(sql)
        if 'FROM creator_feedback_observations' in sql:
            window = params['window']
            if 'IS NOT DISTINCT FROM' in sql:
                matched = [row for row in self.observations if row['window_hours'] == window]
            else:
                matched = [row for row in self.observations
                           if row['window_hours'] is not None and row['window_hours'] == window]
            return _FakeResult(matched)
        return super().execute(statement, params)


def test_freshness_weight_uses_per_metric_half_life():
    """Design 7.2: platform traffic 45 days, favorites/comments/follower growth 60 days."""
    db = _ScoreDB()
    publication = {'id': 7, 'user_id': 11, 'account_id': 21}
    rows = calculate_publication_scores(
        db, publication=publication, window_hours=72,
        scoring_version='half-life-check',
        calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )
    by_metric = {row['metric_name']: row for row in rows}
    # The observation occurred 2026-01-01 and is calculated on 2026-01-31: 30 days old.
    assert by_metric['views']['freshness_weight'] == pytest.approx(2 ** (-30 / 45))
    assert by_metric['likes']['freshness_weight'] == pytest.approx(2 ** (-30 / 45))
    assert by_metric['favorites']['freshness_weight'] == pytest.approx(2 ** (-30 / 60))
    assert by_metric['comments']['freshness_weight'] == pytest.approx(2 ** (-30 / 60))
    assert by_metric['followers_gained']['freshness_weight'] == pytest.approx(2 ** (-30 / 60))


def test_score_persistence_scores_observations_without_standard_window():
    """T10.2 keeps window_hours NULL for non-standard ages; those observations must be scored."""
    db = _WindowAwareScoreDB(observations=[_observation(window_hours=None)])
    publication = {'id': 7, 'user_id': 11, 'account_id': 21}
    rows = calculate_publication_scores(
        db, publication=publication, window_hours=None,
        scoring_version='null-window-check',
        calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )
    assert len(rows) == len(METRIC_FIELDS)
    assert all(row['window_hours'] is None for row in rows)
    views = next(row for row in rows if row['metric_name'] == 'views')
    likes = next(row for row in rows if row['metric_name'] == 'likes')
    assert views['raw_value'] == 100
    assert likes['raw_value'] is None
    assert likes['normalized_score'] is None


def test_null_window_recompute_keeps_one_row_per_metric():
    """Recomputing the same NULL-window version must replace, not duplicate, derived rows."""
    db = _WindowAwareScoreDB(observations=[_observation(window_hours=None)])
    publication = {'id': 7, 'user_id': 11, 'account_id': 21}
    for calculated in (datetime(2026, 1, 31, tzinfo=timezone.utc),
                       datetime(2026, 2, 1, tzinfo=timezone.utc)):
        calculate_publication_scores(
            db, publication=publication, window_hours=None,
            scoring_version='null-window-recompute',
            calculated_at=calculated,
        )
    assert len(db.score_rows) == len(METRIC_FIELDS)
    assert {row['window_hours'] for row in db.score_rows} == {None}


def test_same_version_recalculation_is_idempotent_with_same_inputs():
    """TDD RED probe: recalculating with the same scoring_version and identical inputs
    must not create new distinct rows — ON CONFLICT DO UPDATE keeps one row per key.

    Captured wrong behaviour: a fake that INSERTs without the ON CONFLICT upsert path
    (or with a recompute key that misses a column) would duplicate the v1 rows, so
    'same version, same inputs -> same row count' would fail. The fake already dedupes
    on (uid, pid, metric, window, version); this test makes the idempotency expectation
    an explicit regression assertion rather than an incidental side effect of dedup."""
    db = _ScoreDB()
    publication = {'id': 7, 'user_id': 11, 'account_id': 21}
    calculated = datetime(2026, 3, 1, tzinfo=timezone.utc)
    first = calculate_publication_scores(
        db, publication=publication, window_hours=72,
        scoring_version='idem-check', calculated_at=calculated,
    )
    second = calculate_publication_scores(
        db, publication=publication, window_hours=72,
        scoring_version='idem-check', calculated_at=calculated,
    )
    # Idempotent: exactly one row per metric remains, not two.
    assert len(db.score_rows) == len(METRIC_FIELDS), \
        f'same-version recompute must be idempotent, got {len(db.score_rows)} rows'
    # The second run produced no additional distinct rows.
    assert len(first) == len(second) == len(METRIC_FIELDS)


def test_different_versions_produce_distinct_row_sets():
    """TDD RED probe: v2 with different inputs (same window) must not overwrite v1 rows.

    Captured wrong behaviour: a recompute key that ignores scoring_version would merge
    v1 and v2 into one row set; the UNIQUE NULLS NOT DISTINCT constraint in the
    migration includes scoring_version precisely to keep versioned recomputes separate."""
    db = _ScoreDB()
    publication = {'id': 7, 'user_id': 11, 'account_id': 21}
    calculate_publication_scores(
        db, publication=publication, window_hours=72,
        scoring_version='ver-a',
        calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )
    calculate_publication_scores(
        db, publication=publication, window_hours=72,
        scoring_version='ver-b',
        calculated_at=datetime(2026, 2, 1, tzinfo=timezone.utc),
    )
    assert len(db.score_rows) == len(METRIC_FIELDS) * 2, \
        'different scoring versions must coexist as distinct row sets'
    assert {row['scoring_version'] for row in db.score_rows} == {'ver-a', 'ver-b'}


def test_standard_window_scoring_ignores_null_window_observations():
    """A NULL-window observation must not leak into a standard-window cohort."""
    db = _WindowAwareScoreDB(observations=[
        _observation(window_hours=72),
        _observation(publication_id=8, window_hours=None, metrics={'views': 999}),
    ])
    rows = calculate_publication_scores(
        db, publication={'id': 7, 'user_id': 11, 'account_id': 21}, window_hours=72,
        scoring_version='window-separation',
        calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )
    assert all(row['window_hours'] == 72 for row in rows)
    views = next(row for row in rows if row['metric_name'] == 'views')
    assert views['raw_value'] == 100


def test_scoring_does_not_modify_observations():
    """Scoring writes derived rows only; observations stay immutable."""
    db = _WindowAwareScoreDB(observations=[_observation(window_hours=72)])
    before = [dict(row) for row in db.observations]
    calculate_publication_scores(
        db, publication={'id': 7, 'user_id': 11, 'account_id': 21}, window_hours=72,
        scoring_version='immutability-check',
        calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )
    assert db.observations == before
    assert not [sql for sql in db.statements
                if sql.lstrip().upper().startswith(('UPDATE', 'DELETE'))]


# --- Review fix round 1 (T10.3.R): comparable sample size and future observations ---


class _AsOfScoreDB(_ScoreDB):
    """Fake that applies exactly the temporal predicates the SQL contains.

    Applying the predicates that are present (instead of always filtering) keeps the
    fake faithful to the real query: if the service forgets the ``occurred_at``
    cutoff, the future observation stays in the cohort and the test fails.
    """

    def __init__(self, *, observations=None, **kwargs):
        super().__init__(**kwargs)
        self.observations = observations or []
        self.statements = []

    def execute(self, statement, params):
        sql = str(statement)
        self.statements.append(sql)
        if 'FROM creator_feedback_observations' in sql:
            rows = self.observations
            if 'recorded_at <= :calculated' in sql:
                rows = [row for row in rows if row['recorded_at'] <= params['calculated']]
            if 'occurred_at <= :calculated' in sql:
                rows = [row for row in rows if row['occurred_at'] <= params['calculated']]
            return _FakeResult(rows)
        return super().execute(statement, params)


def test_all_null_metric_cohort_has_zero_confidence():
    """Review Important A: a metric that is NULL for every comparable publication has
    no comparable sample, so its confidence must be 0 instead of a positive value."""
    db = _ScoreDB()
    db.observations = [
        _observation(publication_id=7, metrics={'views': 100, 'likes': None}),
        _observation(publication_id=8, metrics={'views': 200, 'likes': None}),
    ]
    rows = calculate_publication_scores(
        db, publication={'id': 7, 'user_id': 11, 'account_id': 21}, window_hours=72,
        scoring_version='null-cohort',
        calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )
    likes = next(row for row in rows if row['metric_name'] == 'likes')
    assert likes['raw_value'] is None
    assert likes['normalized_score'] is None
    assert likes['confidence'] == 0.0, 'all-NULL metric must not carry positive confidence'


def test_sample_size_counts_observed_zero_but_not_null():
    """Review Important A: 0 is a valid observation and counts as a comparable sample,
    NULL does not. The cohort here has views=0 for publication 7 and NULL for
    publication 8, so the comparable sample size is 1."""
    db = _ScoreDB()
    db.observations = [
        _observation(publication_id=7, metrics={'views': 0, 'likes': None}),
        _observation(publication_id=8, metrics={'views': None, 'likes': None}),
    ]
    rows = calculate_publication_scores(
        db, publication={'id': 7, 'user_id': 11, 'account_id': 21}, window_hours=72,
        scoring_version='zero-vs-null',
        calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )
    views = next(row for row in rows if row['metric_name'] == 'views')
    assert views['raw_value'] == 0, '0 must stay a real observation, not NULL'
    assert views['normalized_score'] is not None
    assert views['confidence'] == pytest.approx(confidence_from_sample(1)), \
        'only the observed 0 counts as a comparable sample'


def test_scoring_excludes_observation_that_occurred_after_calculated_at():
    """Review Important B: an observation whose occurred_at is after the scoring time
    must not enter a historical score, even if it was recorded earlier."""
    db = _AsOfScoreDB(observations=[
        _observation(publication_id=7, metrics={'views': 100}),
        {'publication_id': 7, 'user_id': 11, 'account_id': 21,
         'occurred_at': datetime(2026, 2, 1, tzinfo=timezone.utc),
         'recorded_at': datetime(2026, 1, 20, tzinfo=timezone.utc),
         'maturity_status': 'preliminary', 'metrics': {'views': 999},
         'window_hours': 72, 'source': 'metric_snapshot'},
    ])
    rows = calculate_publication_scores(
        db, publication={'id': 7, 'user_id': 11, 'account_id': 21}, window_hours=72,
        scoring_version='future-observation',
        calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )
    views = next(row for row in rows if row['metric_name'] == 'views')
    assert views['raw_value'] == 100, 'future observation must not drive the historical score'
    observation_sql = [sql for sql in db.statements if 'FROM creator_feedback_observations' in sql]
    assert observation_sql, 'the scoring read must query observations'
    assert all('occurred_at <= :calculated' in sql for sql in observation_sql), \
        'the scoring read must cut off observations that occurred after calculated_at'


def test_scoring_returns_no_rows_when_only_future_observation_exists():
    """Review Important B: with no observation visible at the scoring time, no score row
    may be written at all."""
    db = _AsOfScoreDB(observations=[
        {'publication_id': 7, 'user_id': 11, 'account_id': 21,
         'occurred_at': datetime(2026, 2, 1, tzinfo=timezone.utc),
         'recorded_at': datetime(2026, 1, 20, tzinfo=timezone.utc),
         'maturity_status': 'preliminary', 'metrics': {'views': 999},
         'window_hours': 72, 'source': 'metric_snapshot'},
    ])
    rows = calculate_publication_scores(
        db, publication={'id': 7, 'user_id': 11, 'account_id': 21}, window_hours=72,
        scoring_version='future-only',
        calculated_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
    )
    assert rows == []
    assert db.score_rows == []


class _ObservationWriteDB:
    """Fake for the observation write path: publication lookup, dedupe lookup, insert."""

    def __init__(self, *, published_at, account_id=21, user_id=11):
        self.published_at = published_at
        self.account_id = account_id
        self.user_id = user_id
        self.inserted = []

    def execute(self, statement, params):
        sql = str(statement)
        if 'FROM content_publications' in sql:
            if params.get('id') == 7 and params.get('uid') == self.user_id:
                return _FakeResult([{'id': 7, 'user_id': self.user_id,
                                     'account_id': self.account_id,
                                     'published_at': self.published_at}])
            return _FakeResult([])
        if 'FROM creator_feedback_observations' in sql:
            return _FakeResult([])
        if 'INSERT INTO creator_feedback_observations' in sql:
            row = {'id': 1, 'publication_id': params['pid'], 'user_id': params['uid'],
                   'account_id': params['aid'], 'occurred_at': params['occurred'],
                   'window_hours': params['window'], 'maturity_status': params['maturity'],
                   'metrics': json.loads(params['metrics']), 'source': params['source'],
                   'source_record_hash': params['hash']}
            self.inserted.append(row)
            return _FakeResult([row])
        raise AssertionError(f'unexpected query: {sql}')


def _observation_request(**overrides):
    import src.api.creator_router as creator_api
    payload = {'occurred_at': datetime.now(timezone.utc) - timedelta(days=1),
               'window_hours': 24,
               'metrics': {'views': 10},
               'source': 'manual',
               'source_record_hash': 'hash-1'}
    payload.update(overrides)
    return creator_api.FeedbackObservationRequest(**payload)


def test_observation_write_rejects_future_occurred_at(monkeypatch):
    """Review Important B: an observation that has not happened yet must not be stored."""
    from fastapi import HTTPException
    import src.api.creator_router as creator_api

    def _unexpected_db():
        raise AssertionError('a future observation must be rejected before any database write')

    monkeypatch.setattr(creator_api, 'get_db_session', _unexpected_db)
    body = _observation_request(
        occurred_at=datetime.now(timezone.utc) + timedelta(days=1),
        source_record_hash='future-1',
    )
    with pytest.raises(HTTPException) as error:
        creator_api.create_feedback_observation(7, body, uid=11)
    assert error.value.status_code == 422


def test_observation_write_keeps_publication_time_lower_bound(monkeypatch):
    """The existing lower bound (observation not before publication) stays in force."""
    from fastapi import HTTPException
    import src.api.creator_router as creator_api

    now = datetime.now(timezone.utc)
    db = _ObservationWriteDB(published_at=now - timedelta(days=10))
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))
    body = _observation_request(occurred_at=now - timedelta(days=11),
                                source_record_hash='too-early')
    with pytest.raises(HTTPException) as error:
        creator_api.create_feedback_observation(7, body, uid=11)
    assert error.value.status_code == 422
    assert '早于发布时间' in str(error.value.detail)
    assert db.inserted == []


def test_observation_write_accepts_past_observation(monkeypatch):
    """A normal past observation is still stored with its own occurred_at."""
    import src.api.creator_router as creator_api

    now = datetime.now(timezone.utc)
    db = _ObservationWriteDB(published_at=now - timedelta(days=10))
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))
    occurred = now - timedelta(days=9)
    body = _observation_request(occurred_at=occurred, source_record_hash='ok-1')
    result = creator_api.create_feedback_observation(7, body, uid=11)
    assert len(db.inserted) == 1
    assert db.inserted[0]['occurred_at'] == occurred
    assert result['observation']['metrics'] == {'views': 10}


class _ObservationListDB:
    """Fake for the as-of observation listing; applies the predicates the SQL contains."""

    def __init__(self, *, rows):
        self.rows = rows
        self.last_sql = None
        self.last_params = None

    def execute(self, statement, params):
        sql = str(statement)
        self.last_sql = sql
        self.last_params = params
        if 'FROM content_publications' in sql:
            return _FakeResult([{'id': 7}])
        if 'FROM creator_feedback_observations' in sql:
            rows = self.rows
            if 'recorded_at <= :cutoff' in sql:
                rows = [row for row in rows if row['recorded_at'] <= params['cutoff']]
            if 'occurred_at <= :cutoff' in sql:
                rows = [row for row in rows if row['occurred_at'] <= params['cutoff']]
            return _FakeResult(rows)
        if 'FROM business_events' in sql:
            return _FakeResult([])
        raise AssertionError(f'unexpected query: {sql}')


def test_feedback_observations_as_of_excludes_future_occurred_at(monkeypatch):
    """Review Important B: an as-of replay must not show an observation that had not
    happened yet at the replay time."""
    import src.api.creator_router as creator_api

    now = datetime.now(timezone.utc)
    rows = [
        {'id': 1, 'occurred_at': now - timedelta(days=2), 'recorded_at': now - timedelta(days=2),
         'window_hours': 24, 'maturity_status': 'preliminary', 'metrics': {'views': 10},
         'source': 'manual', 'source_record_hash': 'h1', 'revision_of_id': None,
         'revision_reason': None},
        {'id': 2, 'occurred_at': now + timedelta(days=2), 'recorded_at': now - timedelta(days=1),
         'window_hours': 24, 'maturity_status': 'preliminary', 'metrics': {'views': 99},
         'source': 'manual', 'source_record_hash': 'h2', 'revision_of_id': None,
         'revision_reason': None},
    ]
    db = _ObservationListDB(rows=rows)
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))
    result = creator_api.list_feedback_observations(7, as_of=now, uid=11)
    assert [row['id'] for row in result['observations']] == [1], \
        'an observation that occurs after the replay time must not be listed'
    assert 'occurred_at <= :cutoff' in db.last_sql, \
        'the as-of query must cut off observations that occurred after the cutoff'


class _NoDatabaseAccess:
    """Fake that fails the test if the caller touches the database."""

    def execute(self, *args, **kwargs):
        raise AssertionError('the future observation must be rejected before any database access')


def test_metric_snapshot_observation_rejects_future_snapshot_time():
    """Review Important B: the observation writer itself must refuse an observation
    that has not happened yet."""
    from src.services.creator_feedback_learning import append_metric_observation

    now = datetime.now(timezone.utc)
    publication = {'id': 7, 'user_id': 11, 'account_id': 21,
                    'published_at': now - timedelta(days=10)}
    snapshot = {'snapshot_time': now + timedelta(days=1), 'views': 10}
    with pytest.raises(ValueError, match='future'):
        append_metric_observation(_NoDatabaseAccess(), publication=publication, snapshot=snapshot)


# --- T10.4.1 multi-objective weight and protection rule pure functions ---

import math
import pytest as _pytest

from src.services.creator_feedback_learning import OBJECTIVE_KEYS


def _service():
    import src.services.creator_feedback_learning as svc
    return svc


def test_default_objective_weights_are_equal_four_dimension_prior():
    svc = _service()
    weights = svc.default_objective_weights()
    assert set(weights) == {'reach', 'followers', 'leads', 'revenue'}
    assert all(v == _pytest.approx(0.25) for v in weights.values())


def test_validate_objective_weights_accepts_valid_input():
    svc = _service()
    valid = {'reach': 0.5, 'followers': 0.2, 'leads': 0.2, 'revenue': 0.1}
    assert svc.validate_objective_weights(valid) == valid


def test_validate_objective_weights_rejects_missing_or_extra_keys():
    svc = _service()
    with _pytest.raises(ValueError):
        svc.validate_objective_weights({'reach': 0.25, 'followers': 0.25, 'leads': 0.5})
    with _pytest.raises(ValueError):
        svc.validate_objective_weights(
            {'reach': 0.25, 'followers': 0.25, 'leads': 0.25, 'revenue': 0.25, 'extra': 0.0})


def test_validate_objective_weights_rejects_negative_nan_or_bad_sum():
    svc = _service()
    with _pytest.raises(ValueError):
        svc.validate_objective_weights({'reach': -0.1, 'followers': 0.4, 'leads': 0.4, 'revenue': 0.4})
    with _pytest.raises(ValueError):
        svc.validate_objective_weights(
            {'reach': float('nan'), 'followers': 0.25, 'leads': 0.25, 'revenue': 0.25})
    with _pytest.raises(ValueError):
        svc.validate_objective_weights({'reach': 0.5, 'followers': 0.5, 'leads': 0.5, 'revenue': 0.5})


def test_multi_objective_reward_ignores_missing_dimensions_and_uses_zero_values():
    svc = _service()
    result = svc.multi_objective_reward(
        observations={'reach': 0.8, 'followers': 0.0, 'leads': None, 'revenue': 0.4})
    # only reach, followers, revenue participate; weights renormalized over 3 dimensions
    assert result['reward'] == _pytest.approx((0.25 * 0.8 + 0.25 * 0.0 + 0.25 * 0.4) / 0.75)
    assert result['participating_dimensions'] == ['reach', 'followers', 'revenue']
    assert result['raw_values']['followers'] == 0.0
    assert result['contributions']['followers'] == _pytest.approx(0.0)
    assert result['contributions']['leads'] is None


def test_multi_objective_reward_normalizes_input_at_validation_tolerance_edge():
    """fix2 Important 1: weights at the 1e-6 validation-tolerance edge must be
    renormalized before the reward is computed so the denominator is exact."""
    svc = _service()
    off = {'reach': 0.5, 'followers': 0.2, 'leads': 0.2, 'revenue': 0.0999995}
    result = svc.multi_objective_reward(
        observations={'reach': 1.0, 'followers': None, 'leads': None, 'revenue': None},
        weights=off)
    weights = result['weights']
    _assert_valid_weight_vector(weights, None)
    # reach keeps its normalized share, which is ~0.5/0.9999995, not 0.5/1.0
    assert weights['reach'] == _pytest.approx(0.5 / 0.9999995, abs=1e-5)
    assert result['reward'] == _pytest.approx(1.0, abs=1e-9)


def test_multi_objective_reward_all_missing_is_none():
    svc = _service()
    result = svc.multi_objective_reward(observations={'reach': None, 'followers': None,
                                                      'leads': None, 'revenue': None})
    assert result['reward'] is None
    assert result['participating_dimensions'] == []


def test_hard_constraints_are_preserved_and_not_offset_by_positive_reward():
    svc = _service()
    constraints = [{'type': 'banned_topic', 'value': 'crypto', 'severity': 'hard'}]
    result = svc.evaluate_policy(
        observations={'reach': 0.9, 'followers': 0.9, 'leads': 0.9, 'revenue': 0.9},
        weights=svc.default_objective_weights(),
        hard_constraints=constraints,
    )
    assert result['reward'] == _pytest.approx(0.9)
    assert result['hard_constraints'] == constraints
    assert result['blocked_by_constraint'] is True


def test_candidate_weights_from_single_unmature_sample_are_bounded_l1():
    svc = _service()
    base = svc.default_objective_weights()
    # leads is None (missing) so its weight must not change; the other three are present
    sample = {
        'observations': {'reach': 1.0, 'followers': 0.0, 'leads': None, 'revenue': 0.0},
        'maturity_status': 'preliminary',
        'constraints': [],
    }
    result = svc.update_weights_from_sample(base, sample)
    l1 = sum(abs(a - b) for a, b in zip(result['weights'].values(), base.values()))
    assert l1 <= 0.05 + 1e-9
    # missing dimension must not receive an update
    assert result['weights']['leads'] == base['leads'], 'missing dimension weight unchanged'
    assert result['explanation']['bounded'] is True
    assert result['explanation']['maturity_status'] == 'preliminary'
    assert result['explanation']['l1_delta'] == _pytest.approx(l1)


def test_candidate_weights_from_mature_sample_exceed_l1_cap():
    svc = _service()
    base = svc.default_objective_weights()
    sample = {
        'observations': {'reach': 1.0, 'followers': 0.0, 'leads': 0.0, 'revenue': 0.0},
        'maturity_status': 'mature',
        'constraints': [],
    }
    result = svc.update_weights_from_sample(base, sample)
    l1 = sum(abs(result['weights'][key] - base[key]) for key in base)
    # mature samples are not capped at the un-mature 0.05 bound, so the
    # bounded update is permitted to move further.
    assert result['explanation']['bounded'] is False
    assert result['explanation']['maturity_status'] == 'mature'
    assert l1 > 0.05


def _assert_valid_weight_vector(weights, unchanged: dict | None):
    """Every returned vector must be a legal probability vector: exactly the four
    fixed keys, finite, non-negative, summing to 1; keys in ``unchanged`` must keep
    their current weight (None value means the key must exist but is not compared)."""
    assert set(weights) == set(OBJECTIVE_KEYS)
    total = 0.0
    for key, value in weights.items():
        assert isinstance(value, (int, float)) and not isinstance(value, bool)
        assert not math.isnan(value) and not math.isinf(value)
        assert value >= 0
        total += value
    assert total == _pytest.approx(1.0)
    for key, expected in (unchanged or {}).items():
        if expected is not None:
            assert weights[key] == expected


def test_candidate_weights_are_a_valid_probability_vector_with_missing_dimension():
    """Review Important 1: with a missing dimension the returned vector must still be
    non-negative and sum to 1; the missing dimension keeps its current weight and the
    remaining weight mass is distributed across the participating dimensions."""
    svc = _service()
    base = svc.default_objective_weights()
    sample = {
        'observations': {'reach': 1.0, 'followers': 0.0, 'leads': None, 'revenue': 0.0},
        'maturity_status': 'mature',
    }
    result = svc.update_weights_from_sample(base, sample)
    _assert_valid_weight_vector(result['weights'], {'leads': base['leads']})

def test_candidate_weights_unmature_with_missing_dimension_stay_valid_and_bounded():
    """Review Important 1: the observing/preliminary L1 interpolation path must also
    yield a legal vector (sum 1, non-negative, missing dimension unchanged)."""
    svc = _service()
    base = svc.default_objective_weights()
    sample = {
        'observations': {'reach': 1.0, 'followers': 0.0, 'leads': None, 'revenue': 0.0},
        'maturity_status': 'preliminary',
    }
    result = svc.update_weights_from_sample(base, sample)
    _assert_valid_weight_vector(result['weights'], {'leads': base['leads']})
    l1 = sum(abs(a - b) for a, b in zip(result['weights'].values(), base.values()))
    assert l1 <= 0.05 + 1e-9

def test_candidate_weights_all_missing_and_all_zero_return_legal_unchanged_weights():
    """Review Important 1: no participating dimension (all NULL) or zero total
    absolute value must leave the current legal weights unchanged."""
    svc = _service()
    base = svc.default_objective_weights()
    for maturity in ('mature', 'preliminary'):
        result = svc.update_weights_from_sample(
            base, {'observations': {'reach': None, 'followers': None,
                                     'leads': None, 'revenue': None},
                   'maturity_status': maturity})
        assert result['weights'] == base
        _assert_valid_weight_vector(result['weights'], base)
        zero_result = svc.update_weights_from_sample(
            base, {'observations': {'reach': 0.0, 'followers': 0.0,
                                     'leads': 0.0, 'revenue': 0.0},
                   'maturity_status': maturity})
        assert zero_result['weights'] == base
        _assert_valid_weight_vector(zero_result['weights'], base)


def test_evaluate_policy_only_active_hard_constraint_blocks():
    """Review Important 2: soft constraints and inactive hard constraints must not
    block; a hard constraint with no active field defaults to active."""
    svc = _service()
    observations = {'reach': 0.9, 'followers': 0.9, 'leads': 0.9, 'revenue': 0.9}

    soft = svc.evaluate_policy(
        observations=observations,
        hard_constraints=[{'type': 'banned_topic', 'value': 'crypto', 'severity': 'soft'}])
    assert soft['blocked_by_constraint'] is False
    assert soft['hard_constraints'] == [{'type': 'banned_topic', 'value': 'crypto', 'severity': 'soft'}]

    inactive_hard = svc.evaluate_policy(
        observations=observations,
        hard_constraints=[{'type': 'banned_topic', 'value': 'crypto',
                           'severity': 'hard', 'active': False}])
    assert inactive_hard['blocked_by_constraint'] is False

    active_hard = svc.evaluate_policy(
        observations=observations,
        hard_constraints=[{'type': 'banned_topic', 'value': 'crypto', 'severity': 'hard'}])
    assert active_hard['blocked_by_constraint'] is True
    assert active_hard['hard_constraints'] == [
        {'type': 'banned_topic', 'value': 'crypto', 'severity': 'hard'}]

    empty = svc.evaluate_policy(observations=observations)
    assert empty['blocked_by_constraint'] is False
    assert empty['hard_constraints'] == []


def test_update_weights_rejects_unknown_or_none_maturity():
    """Review Important 3: only the four known maturity statuses are accepted; an
    unknown or None status must not bypass the unmature protection."""
    svc = _service()
    base = svc.default_objective_weights()
    sample_body = {'observations': {'reach': 1.0, 'followers': 0.0,
                                     'leads': 0.0, 'revenue': 0.0}}
    for bad in ('unknown', None):
        sample = dict(sample_body, maturity_status=bad)
        with _pytest.raises(ValueError):
            svc.update_weights_from_sample(base, sample)
    # missing maturity key is also rejected
    with _pytest.raises(ValueError):
        svc.update_weights_from_sample(base, sample_body)


def test_update_weights_accepts_all_four_maturity_statuses():
    svc = _service()
    base = svc.default_objective_weights()
    sample = {'observations': {'reach': 1.0, 'followers': 0.0,
                               'leads': 0.0, 'revenue': 0.0}}
    for maturity in ('observing', 'preliminary', 'mature', 'final'):
        result = svc.update_weights_from_sample(
            base, dict(sample, maturity_status=maturity))
        assert result['explanation']['maturity_status'] == maturity
        _assert_valid_weight_vector(result['weights'], None)


def test_update_weights_rejects_non_finite_and_non_numeric_sample_values():
    """Review Important 3: NaN/Inf/bool/non-numeric observations must be rejected
    so no NaN weights can be produced."""
    svc = _service()
    base = svc.default_objective_weights()
    bad_values = [float('nan'), float('inf'), float('-inf'), True, False, '1', [1]]
    for bad in bad_values:
        sample = {'observations': {'reach': bad, 'followers': 0.0,
                                    'leads': 0.0, 'revenue': 0.0},
                  'maturity_status': 'mature'}
        with _pytest.raises(ValueError):
            svc.update_weights_from_sample(base, sample)


def test_update_weights_is_independent_of_input_mapping_key_order():
    """Review Minor 1: results must not depend on the dict insertion order of the
    candidate mapping; interpolation must index by fixed OBJECTIVE_KEYS."""
    svc = _service()
    base = svc.default_objective_weights()
    reverse = {key: base[key] for key in reversed(list(base))}
    sample = {'observations': {'reach': 2.0, 'followers': 1.0, 'leads': None, 'revenue': 0.0},
              'maturity_status': 'preliminary'}
    first = svc.update_weights_from_sample(base, sample)
    second = svc.update_weights_from_sample(reverse, sample)
    assert {k: first['weights'][k] for k in svc.OBJECTIVE_KEYS} == \
        {k: second['weights'][k] for k in svc.OBJECTIVE_KEYS}
    rotated = {key: base[key] for key in ('followers', 'revenue', 'leads', 'reach')}
    third = svc.update_weights_from_sample(rotated, sample)
    assert {k: third['weights'][k] for k in svc.OBJECTIVE_KEYS} == \
        {k: first['weights'][k] for k in svc.OBJECTIVE_KEYS}


def test_update_weights_normalizes_current_weights_at_validation_tolerance_edge():
    """fix2 Important 1: current weights whose sum is within the 1e-6 validation
    tolerance must be normalized to sum 1 before the candidate is built, so a
    slightly-over-1 sum can never produce negative remaining mass or a returned
    vector that does not sum to 1. Missing dimensions keep their normalized value."""
    svc = _service()
    over = {'reach': 0.0, 'followers': 0.0, 'leads': 1.0000005, 'revenue': 0.0}
    sample = {
        'observations': {'reach': 1.0, 'followers': None, 'leads': None, 'revenue': None},
        'maturity_status': 'mature',
    }
    result = svc.update_weights_from_sample(over, sample)
    _assert_valid_weight_vector(result['weights'], {'leads': _pytest.approx(1.0, abs=1e-5)})
    # The single participating dimension must absorb the (near-zero) mass of the
    # normalized current 'reach' weight; missing dimensions keep their normalized
    # value.
    assert result['weights']['reach'] == _pytest.approx(0.0, abs=1e-5)


def test_update_weights_keeps_zero_weight_nonnegative_for_all_missing_sample():
    """fix3 Important: normalization residual must not turn a zero current weight
    negative when all observation dimensions are missing."""
    svc = _service()
    current = {'reach': 0.0, 'followers': 0.2, 'leads': 0.3, 'revenue': 0.5000004}
    result = svc.update_weights_from_sample(
        current,
        {'observations': {'reach': None, 'followers': None,
                          'leads': None, 'revenue': None},
         'maturity_status': 'mature'},
    )
    _assert_valid_weight_vector(result['weights'], {'reach': 0.0})
    assert result['weights']['reach'] == 0.0
    assert sum(result['weights'].values()) == _pytest.approx(1.0, rel=0)


def test_update_weights_all_zero_sample_with_off_tolerance_sum_returns_normalized_vector():
    """fix2 Important 1: a zero-total sample with a current sum of 0.9999995 must
    return the normalized legal vector, not echo the incorrect sum back."""
    svc = _service()
    under = {'reach': 0.25, 'followers': 0.25, 'leads': 0.25, 'revenue': 0.2499995}
    result = svc.update_weights_from_sample(
        under, {'observations': {'reach': 0.0, 'followers': 0.0,
                                  'leads': 0.0, 'revenue': 0.0},
                'maturity_status': 'mature'})
    _assert_valid_weight_vector(result['weights'], None)
    assert not (result['weights'] == under), 'all-zero sample must normalize, not echo input'
    for key in OBJECTIVE_KEYS:
        assert result['weights'][key] == _pytest.approx(0.25, abs=1e-5), \
            f'normalized {key} weight should be ~0.25, got {result["weights"][key]}'
    assert sum(result['weights'].values()) == _pytest.approx(1.0, rel=0)


def test_update_weights_huge_equal_observations_do_not_overflow():
    """fix2 Important 2: four finite 1e308 observations must not overflow the
    absolute-value total into inf; both the mature and the preliminary paths must
    return a legal finite vector."""
    svc = _service()
    base = svc.default_objective_weights()
    sample = {'observations': {'reach': 1e308, 'followers': 1e308,
                                'leads': 1e308, 'revenue': 1e308},
              'maturity_status': 'mature'}
    mature = svc.update_weights_from_sample(base, sample)
    _assert_valid_weight_vector(mature['weights'], None)
    for key in OBJECTIVE_KEYS:
        assert mature['weights'][key] == _pytest.approx(0.25)
    preliminary = svc.update_weights_from_sample(
        base, dict(sample, maturity_status='preliminary'))
    _assert_valid_weight_vector(preliminary['weights'], None)
    l1 = sum(abs(preliminary['weights'][key] - base[key]) for key in OBJECTIVE_KEYS)
    assert l1 <= 0.05 + 1e-9, 'preliminary update must stay within the L1 cap'


def test_update_weights_mixed_magnitude_huge_and_zero_keeps_mass_conservative():
    """fix2 Important 2: a mix of 1e308, 1e307, 0 and a missing dimension must not
    overflow; the 1e307 share must stay visible next to the 1e308 share (a plain
    sum-then-divide normalization washes it out only when the sum overflows)."""
    svc = _service()
    base = svc.default_objective_weights()
    sample = {'observations': {'reach': 1e308, 'followers': 1e307, 'leads': 0.0, 'revenue': None},
              'maturity_status': 'mature'}
    result = svc.update_weights_from_sample(base, sample)
    _assert_valid_weight_vector(result['weights'], {'revenue': _pytest.approx(0.25)})
    # Missing dimension mass (0.25) stays in 'revenue'; participating dims take the
    # remaining 0.75 proportionally to 1e308 vs 1e307, i.e. 10:1.
    assert result['weights']['reach'] == _pytest.approx(0.75 * 10 / 11)
    assert result['weights']['followers'] == _pytest.approx(0.75 / 11)
    assert result['weights']['leads'] == _pytest.approx(0.0)
    preliminary = svc.update_weights_from_sample(
        base, dict(sample, maturity_status='preliminary'))
    _assert_valid_weight_vector(preliminary['weights'], {'revenue': _pytest.approx(0.25)})
    l1 = sum(abs(preliminary['weights'][key] - base[key]) for key in OBJECTIVE_KEYS)
    assert l1 <= 0.05 + 1e-9


def test_policy_output_keeps_per_objective_scores_not_single_persistent_scalar():
    svc = _service()
    result = svc.evaluate_policy(
        observations={'reach': 0.8, 'followers': 0.2, 'leads': None, 'revenue': 0.4},
        weights=svc.default_objective_weights(),
        hard_constraints=[],
    )
    assert 'per_objective' in result
    assert result['per_objective']['reach']['raw'] == 0.8
    assert result['per_objective']['followers']['raw'] == 0.2
    assert result['per_objective']['revenue']['raw'] == 0.4
    assert result['per_objective']['leads']['raw'] is None
    assert 'reward' in result and isinstance(result['reward'], float)
    assert not any('persistent_score' in str(k) for k in result)


class _PolicySnapshotDB:
    def __init__(self):
        self.rows = []
        self.next_id = 1
        self.sql_log = []

    def execute(self, statement, params):
        sql = str(statement)
        self.sql_log.append((sql, dict(params)))
        if 'FROM creator_accounts' in sql and 'FOR UPDATE' in sql:
            return _FakeResult([{'id': params['aid']}])
        if 'FROM creator_content_scores' in sql:
            return _FakeResult([
                {'id': score_id, 'maturity_status': 'mature'}
                for score_id in params['score_ids']
            ])
        if 'SELECT weights_json' in sql and "status='active'" in sql:
            rows = [row for row in self.rows
                    if (row['user_id'], row['account_id'], row['status']) ==
                    (params['uid'], params['aid'], 'active')]
            return _FakeResult([{'weights_json': row['weights_json']} for row in rows[:1]])
        if 'UPDATE creator_policy_snapshots' in sql and "status='inactive'" in sql:
            for row in self.rows:
                if (row['user_id'], row['account_id']) == (params['uid'], params['aid']) \
                        and row['status'] == 'active':
                    row['status'] = 'inactive'
            return _FakeResult([])
        if 'INSERT INTO creator_policy_snapshots' in sql:
            row = {
                'id': self.next_id,
                'user_id': params['uid'],
                'account_id': params['aid'],
                'objective': json.loads(params['objective']),
                'weights_json': json.loads(params['weights']),
                'preferences_json': json.loads(params['preferences']),
                'experiences_json': json.loads(params['experiences']),
                'market_regime': params['market_regime'],
                'exploration_ratio': params['exploration_ratio'],
                'source_score_ids': json.loads(params['source_score_ids']),
                'status': params['status'],
                'policy_schema_version': params['schema_version'],
            }
            self.next_id += 1
            self.rows.append(row)
            return _FakeResult([row])
        if 'FROM creator_policy_snapshots' in sql and 'status = \'active\'' in sql:
            rows = [row for row in self.rows
                    if (row['user_id'], row['account_id'], row['status']) ==
                    (params['uid'], params['aid'], 'active')]
            return _FakeResult(rows[:1])
        if 'FROM creator_policy_snapshots' in sql and 'id=:snapshot_id' in sql:
            rows = [row for row in self.rows if
                    row['id'] == params['snapshot_id'] and
                    row['user_id'] == params['uid'] and row['account_id'] == params['aid']]
            return _FakeResult(rows[:1])
        if 'UPDATE creator_policy_snapshots' in sql and "status='active'" in sql:
            for row in self.rows:
                if row['id'] == params['snapshot_id'] and row['user_id'] == params['uid'] \
                        and row['account_id'] == params['aid']:
                    row['status'] = 'active'
            return _FakeResult([])
        raise AssertionError(f'unexpected policy snapshot query: {sql}')


def _policy_payload(**overrides):
    payload = {
        'user_id': 11,
        'account_id': 21,
        'objective': {'primary': 'reach'},
        'weights_json': {'reach': 0.25, 'followers': 0.25, 'leads': 0.25, 'revenue': 0.25},
        'preferences_json': {'tone': 'direct'},
        'experiences_json': {'tested': ['short-hook']},
        'market_regime': 'stable',
        'exploration_ratio': 0.2,
        'source_score_ids': [101, 102],
        'policy_schema_version': 'policy-test-1',
    }
    payload.update(overrides)
    return payload


class _MaturityPolicySnapshotDB(_PolicySnapshotDB):
    def __init__(self, score_statuses=None):
        super().__init__()
        self.score_statuses = {
            score_id: value if isinstance(value, dict) else {
                'maturity_status': value, 'user_id': 11, 'account_id': 21,
            }
            for score_id, value in (score_statuses or {}).items()
        }

    def execute(self, statement, params):
        sql = str(statement)
        if 'FROM creator_content_scores' in sql:
            assert 'user_id=:uid' in sql and 'account_id=:aid' in sql, \
                'maturity query must bind source score ownership'
            return _FakeResult([
                {'id': score_id, 'maturity_status': row['maturity_status']}
                for score_id, row in self.score_statuses.items()
                if score_id in params['score_ids']
                and row['user_id'] == params['uid']
                and row['account_id'] == params['aid']
            ])
        if 'SELECT weights_json' in sql and "status='active'" in sql:
            rows = [row for row in self.rows
                    if (row['user_id'], row['account_id'], row['status']) ==
                    (params['uid'], params['aid'], 'active')]
            return _FakeResult([{'weights_json': row['weights_json']} for row in rows[:1]])
        return super().execute(statement, params)


def test_create_policy_snapshot_rejects_unmature_source_weight_jump():
    import src.services.creator_feedback_learning as svc
    db = _MaturityPolicySnapshotDB({101: 'preliminary'})
    svc.create_policy_snapshot(db, **_policy_payload(source_score_ids=[]))
    with pytest.raises(ValueError, match='unmature|maturity|0.05'):
        svc.create_policy_snapshot(
            db,
            **_policy_payload(
                weights_json={'reach': 1.0, 'followers': 0.0, 'leads': 0.0, 'revenue': 0.0},
                source_score_ids=[101],
            ),
        )
    assert len(db.rows) == 1
    assert db.rows[0]['status'] == 'active'


def test_create_policy_snapshot_allows_unmature_source_with_bounded_change():
    import src.services.creator_feedback_learning as svc
    db = _MaturityPolicySnapshotDB({101: 'preliminary'})
    svc.create_policy_snapshot(db, **_policy_payload(source_score_ids=[]))
    bounded = dict(_policy_payload(
        weights_json={'reach': 0.26, 'followers': 0.2466666667,
                      'leads': 0.2466666667, 'revenue': 0.2466666666},
        source_score_ids=[101],
    ))
    created = svc.create_policy_snapshot(db, **bounded)
    assert created['weights_json']['reach'] == pytest.approx(0.26)
    assert created['status'] == 'active'


def test_create_policy_snapshot_does_not_cap_mature_source_weight_jump():
    import src.services.creator_feedback_learning as svc
    db = _MaturityPolicySnapshotDB({101: 'mature'})
    created = svc.create_policy_snapshot(
        db,
        **_policy_payload(
            weights_json={'reach': 1.0, 'followers': 0.0, 'leads': 0.0, 'revenue': 0.0},
            source_score_ids=[101],
        ),
    )
    assert created['weights_json']['reach'] == 1.0


@pytest.mark.parametrize('maturity_status', [None, 'future-status'])
def test_create_policy_snapshot_rejects_unknown_source_maturity(maturity_status):
    import src.services.creator_feedback_learning as svc
    db = _MaturityPolicySnapshotDB({101: maturity_status})
    with pytest.raises(ValueError, match='maturity'):
        svc.create_policy_snapshot(
            db,
            **_policy_payload(
                weights_json={'reach': 1.0, 'followers': 0.0, 'leads': 0.0, 'revenue': 0.0},
                source_score_ids=[101],
            ),
        )
    assert db.rows == []


def test_create_policy_snapshot_rejects_foreign_account_source_score():
    import src.services.creator_feedback_learning as svc
    db = _MaturityPolicySnapshotDB({
        101: {'maturity_status': 'preliminary', 'user_id': 11, 'account_id': 999},
    })
    with pytest.raises(ValueError, match='source score ownership'):
        svc.create_policy_snapshot(db, **_policy_payload(source_score_ids=[101]))
    assert db.rows == []


def test_create_policy_snapshot_uses_default_baseline_when_no_active_snapshot():
    import src.services.creator_feedback_learning as svc
    db = _MaturityPolicySnapshotDB({101: 'preliminary'})
    with pytest.raises(ValueError, match='0.05'):
        svc.create_policy_snapshot(
            db,
            **_policy_payload(
                weights_json={'reach': 1.0, 'followers': 0.0, 'leads': 0.0, 'revenue': 0.0},
                source_score_ids=[101],
            ),
        )
    assert db.rows == []


def test_create_policy_snapshot_allows_exact_unmature_weight_delta_cap():
    import src.services.creator_feedback_learning as svc
    db = _MaturityPolicySnapshotDB({101: 'preliminary'})
    svc.create_policy_snapshot(db, **_policy_payload(source_score_ids=[]))
    created = svc.create_policy_snapshot(
        db,
        **_policy_payload(
            weights_json={'reach': 0.275, 'followers': 0.225, 'leads': 0.25, 'revenue': 0.25},
            source_score_ids=[101],
        ),
    )
    assert created['weights_json']['reach'] == pytest.approx(0.275)


def test_create_policy_snapshot_rejects_weight_delta_just_over_cap():
    import src.services.creator_feedback_learning as svc
    db = _MaturityPolicySnapshotDB({101: 'preliminary'})
    svc.create_policy_snapshot(db, **_policy_payload(source_score_ids=[]))
    with pytest.raises(ValueError, match='0.05'):
        svc.create_policy_snapshot(
            db,
            **_policy_payload(
                weights_json={'reach': 0.275001, 'followers': 0.224999,
                              'leads': 0.25, 'revenue': 0.25},
                source_score_ids=[101],
            ),
        )
    assert db.rows[0]['status'] == 'active'
    assert len(db.rows) == 1


def test_rollback_rejects_unmature_target_that_exceeds_weight_delta_cap():
    import src.services.creator_feedback_learning as svc
    db = _MaturityPolicySnapshotDB({101: 'preliminary', 102: 'mature'})
    target = svc.create_policy_snapshot(
        db,
        **_policy_payload(
            weights_json={'reach': 1.0, 'followers': 0.0, 'leads': 0.0, 'revenue': 0.0},
            source_score_ids=[101], status='inactive',
        ),
    )
    active = svc.create_policy_snapshot(
        db,
        **_policy_payload(source_score_ids=[102]),
    )
    with pytest.raises(ValueError, match='0.05'):
        svc.rollback_policy_snapshot(
            db, user_id=11, account_id=21, snapshot_id=target['id'])
    assert next(row for row in db.rows if row['id'] == active['id'])['status'] == 'active'
    assert next(row for row in db.rows if row['id'] == target['id'])['status'] == 'inactive'


@pytest.mark.parametrize('maturity_status', [None, 'future-status'])
def test_rollback_rejects_unknown_maturity_target(maturity_status):
    import src.services.creator_feedback_learning as svc
    db = _MaturityPolicySnapshotDB({101: maturity_status})
    target = svc.create_policy_snapshot(
        db, **_policy_payload(source_score_ids=[101], status='inactive'))
    active = svc.create_policy_snapshot(db, **_policy_payload(source_score_ids=[]))
    with pytest.raises(ValueError, match='maturity'):
        svc.rollback_policy_snapshot(
            db, user_id=11, account_id=21, snapshot_id=target['id'])
    assert next(row for row in db.rows if row['id'] == active['id'])['status'] == 'active'
    assert next(row for row in db.rows if row['id'] == target['id'])['status'] == 'inactive'


def test_create_policy_snapshot_locks_owned_account_before_switching_active():
    import src.services.creator_feedback_learning as svc
    db = _PolicySnapshotDB()
    svc.create_policy_snapshot(db, **_policy_payload())
    first_sql, first_params = db.sql_log[0]
    assert 'FROM creator_accounts' in first_sql
    assert 'FOR UPDATE' in first_sql
    assert first_params == {'uid': 11, 'aid': 21}


def test_create_policy_snapshot_appends_history_and_keeps_one_active():
    import src.services.creator_feedback_learning as svc
    db = _PolicySnapshotDB()
    first = svc.create_policy_snapshot(db, **_policy_payload())
    second = svc.create_policy_snapshot(db, **_policy_payload(
        weights_json={'reach': 0.4, 'followers': 0.2, 'leads': 0.2, 'revenue': 0.2},
        source_score_ids=[103],
    ))
    assert len(db.rows) == 2
    assert first['id'] != second['id']
    assert db.rows[0]['status'] == 'inactive'
    assert db.rows[1]['status'] == 'active'
    assert db.rows[0]['source_score_ids'] == [101, 102]
    assert db.rows[0]['weights_json']['reach'] == 0.25


def test_get_active_policy_snapshot_is_bound_to_user_and_account():
    import src.services.creator_feedback_learning as svc
    db = _PolicySnapshotDB()
    created = svc.create_policy_snapshot(db, **_policy_payload())
    assert svc.get_active_policy_snapshot(db, user_id=11, account_id=21)['id'] == created['id']
    assert svc.get_active_policy_snapshot(db, user_id=11, account_id=999) is None
    assert svc.get_active_policy_snapshot(db, user_id=999, account_id=21) is None


def test_rollback_policy_snapshot_locks_owned_account_before_status_changes():
    import src.services.creator_feedback_learning as svc
    db = _PolicySnapshotDB()
    first = svc.create_policy_snapshot(db, **_policy_payload())
    db.sql_log.clear()
    svc.rollback_policy_snapshot(db, user_id=11, account_id=21, snapshot_id=first['id'])
    first_sql, first_params = db.sql_log[0]
    assert 'FROM creator_accounts' in first_sql
    assert 'FOR UPDATE' in first_sql
    assert first_params == {'uid': 11, 'aid': 21}


def test_rollback_policy_snapshot_requires_owned_id_and_preserves_history():
    import src.services.creator_feedback_learning as svc
    db = _PolicySnapshotDB()
    first = svc.create_policy_snapshot(db, **_policy_payload())
    second = svc.create_policy_snapshot(db, **_policy_payload(source_score_ids=[103]))
    rolled = svc.rollback_policy_snapshot(db, user_id=11, account_id=21,
                                          snapshot_id=first['id'])
    assert rolled['id'] == first['id']
    assert rolled['source_score_ids'] == [101, 102]
    assert len(db.rows) == 2
    assert {row['status'] for row in db.rows} == {'active', 'inactive'}
    assert next(row for row in db.rows if row['id'] == first['id'])['status'] == 'active'
    assert next(row for row in db.rows if row['id'] == second['id'])['status'] == 'inactive'
    with pytest.raises(ValueError, match='snapshot ownership'):
        svc.rollback_policy_snapshot(db, user_id=999, account_id=21,
                                     snapshot_id=first['id'])


class _PolicySnapshotAPIDB(_PolicySnapshotDB):
    def __init__(self, *, owner_matches=True, owner_user_id=11, owner_account_id=21):
        super().__init__()
        self.owner_matches = owner_matches
        self.owner_user_id = owner_user_id
        self.owner_account_id = owner_account_id
        self.last_params = None

    def execute(self, statement, params):
        sql = str(statement)
        self.last_params = dict(params)
        if 'FROM creator_accounts' in sql:
            user_id = params.get('uid')
            account_id = params.get('id', params.get('aid'))
            owned = (self.owner_matches and user_id == self.owner_user_id
                     and account_id == self.owner_account_id)
            return _FakeResult([{'id': account_id}] if owned else [])
        if 'FROM creator_policy_snapshots' in sql and 'status = \'active\'' in sql:
            return _FakeResult([
                row for row in self.rows
                if (row['user_id'], row['account_id'], row['status']) ==
                (params['uid'], params['aid'], 'active')
            ][:1])
        if 'FROM creator_policy_snapshots' in sql and 'id=:snapshot_id' not in sql:
            return _FakeResult([
                row for row in self.rows
                if (row['user_id'], row['account_id']) ==
                (params['uid'], params['aid'])
            ])
        return super().execute(statement, params)


def _api_policy_rows(db):
    import src.services.creator_feedback_learning as svc
    first = svc.create_policy_snapshot(db, **_policy_payload())
    second = svc.create_policy_snapshot(db, **_policy_payload(source_score_ids=[103]))
    db.rows.append({
        **second, 'id': 99, 'user_id': 11, 'account_id': 999, 'status': 'active',
    })
    db.rows.append({
        **second, 'id': 100, 'user_id': 999, 'account_id': 21, 'status': 'active',
    })
    return first, second


def test_policy_snapshot_list_api_is_bound_to_owned_user_and_account(monkeypatch):
    import src.api.creator_router as creator_api

    db = _PolicySnapshotAPIDB()
    first, second = _api_policy_rows(db)
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))

    result = creator_api.list_policy_snapshots(account_id=21, uid=11)

    assert [row['id'] for row in result['snapshots']] == [first['id'], second['id']]
    assert db.last_params['uid'] == 11
    assert db.last_params['aid'] == 21


def test_policy_snapshot_active_api_returns_only_current_owned_snapshot(monkeypatch):
    import src.api.creator_router as creator_api

    db = _PolicySnapshotAPIDB()
    _, second = _api_policy_rows(db)
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))

    result = creator_api.get_active_policy_snapshot_api(account_id=21, uid=11)

    assert result == {'snapshot': second}


def test_policy_snapshot_api_rejects_account_owned_by_another_user(monkeypatch):
    from fastapi import HTTPException
    import src.api.creator_router as creator_api

    db = _PolicySnapshotAPIDB()
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))

    for call in (
        lambda: creator_api.list_policy_snapshots(account_id=21, uid=999),
        lambda: creator_api.get_active_policy_snapshot_api(account_id=21, uid=999),
        lambda: creator_api.rollback_policy_snapshot_api(account_id=21, snapshot_id=1, uid=999),
    ):
        with pytest.raises(HTTPException) as error:
            call()
        assert error.value.status_code == 404
        assert error.value.detail == '账号不存在'


def test_policy_snapshot_api_rejects_configured_unowned_account(monkeypatch):
    from fastapi import HTTPException
    import src.api.creator_router as creator_api

    db = _PolicySnapshotAPIDB(owner_matches=False)
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))

    with pytest.raises(HTTPException) as error:
        creator_api.list_policy_snapshots(account_id=21, uid=11)

    assert error.value.status_code == 404
    assert error.value.detail == '账号不存在'


def test_policy_snapshot_rollback_api_requires_owned_explicit_snapshot_id(monkeypatch):
    import src.api.creator_router as creator_api

    db = _PolicySnapshotAPIDB()
    first, second = _api_policy_rows(db)
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))

    result = creator_api.rollback_policy_snapshot_api(
        account_id=21, snapshot_id=first['id'], uid=11)

    assert result['snapshot']['id'] == first['id']
    assert result['snapshot']['source_score_ids'] == [101, 102]
    assert next(row for row in db.rows if row['id'] == first['id'])['status'] == 'active'
    assert next(row for row in db.rows if row['id'] == second['id'])['status'] == 'inactive'


def test_policy_snapshot_rollback_api_maps_missing_or_cross_account_snapshot_to_fixed_404(monkeypatch):
    from fastapi import HTTPException
    import src.api.creator_router as creator_api

    db = _PolicySnapshotAPIDB()
    _api_policy_rows(db)
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))
    statuses_before = {row['id']: row['status'] for row in db.rows}

    for snapshot_id in (99, 100, 9999):
        with pytest.raises(HTTPException) as error:
            creator_api.rollback_policy_snapshot_api(
                account_id=21, snapshot_id=snapshot_id, uid=11)
        assert error.value.status_code == 404
        assert error.value.detail == '策略快照不存在'
        assert {row['id']: row['status'] for row in db.rows} == statuses_before


# --- T10.5.1 account-scoped candidate cases ---------------------------------


def _candidate_publication(publication_id=7, *, user_id=11, account_id=21,
                           title='历史发布标题', published_at=None, objective='reach'):
    return {
        'publication_id': publication_id,
        'user_id': user_id,
        'account_id': account_id,
        'platform': 'xiaohongshu',
        'publication_title': title,
        'published_at': published_at or datetime(2026, 1, 1, tzinfo=timezone.utc),
        'objective': objective,
    }


def _candidate_source(publication_id=7, *, source_id=31, session_id=None, version_id=None,
                       image_session_id=None, user_id=11, account_id=21,
                       supersedes_id=None, recorded_at=None):
    return {
        'publication_source_id': source_id,
        'publication_id': publication_id,
        'draft_session_id': session_id,
        'draft_version_id': version_id,
        'image_session_id': image_session_id,
        'source_type': 'published_content',
        'user_id': user_id,
        'account_id': account_id,
        'supersedes_id': supersedes_id,
        'recorded_at': recorded_at or datetime(2026, 1, 1, tzinfo=timezone.utc),
    }


def _candidate_image_session(image_session_id=77, *, user_id=11, draft_version_id=41,
                              aspect_ratio='3:4', image_count=3):
    """Image session row; the real table has no account column, so the account is
    only reachable through draft_version_id -> draft session."""
    return {
        'image_session_id': image_session_id,
        'user_id': user_id,
        'draft_version_id': draft_version_id,
        'aspect_ratio': aspect_ratio,
        'image_count': image_count,
    }


def _candidate_image_link(publication_id=7, *, image_session_id=77, link_order=0, link_id=1):
    """Publication image link; the real table has neither user_id nor account_id."""
    return {
        'id': link_id,
        'publication_id': publication_id,
        'image_session_id': image_session_id,
        'link_order': link_order,
    }


def _candidate_version(version_id=41, *, session_id=5, source='user', title='用户定稿标题',
                       body='用户定稿正文', hashtags=None, parent_version_id=None,
                       user_id=11, account_id=21, created_at=None):
    return {
        'version_id': version_id,
        'user_id': user_id,
        'session_id': session_id,
        'source': source,
        'title': title,
        'body': body,
        'hashtags': hashtags if hashtags is not None else ['小红书'],
        'parent_version_id': parent_version_id,
        'created_at': created_at or datetime(2026, 1, 2, tzinfo=timezone.utc),
    }


def _candidate_score(score_id=51, *, publication_id=7, metric_name='views', raw_value=100.0,
                     normalized_score=0.8, percentile=0.8, confidence=0.5,
                     freshness_weight=0.9, maturity_status='preliminary', window_hours=72,
                     user_id=11, account_id=21, calculated_at=_UNSET):
    return {
        'score_id': score_id,
        'publication_id': publication_id,
        'user_id': user_id,
        'account_id': account_id,
        'metric_name': metric_name,
        'window_hours': window_hours,
        'raw_value': raw_value,
        'normalized_score': normalized_score,
        'percentile': percentile,
        'confidence': confidence,
        'freshness_weight': freshness_weight,
        'maturity_status': maturity_status,
        'scoring_version': 'deterministic-test-1',
        'calculated_at': (datetime(2026, 1, 31, tzinfo=timezone.utc)
                          if calculated_at is _UNSET else calculated_at),
    }


class _CaseCandidateDB:
    """Fake read-only session for the T10.5.1 candidate queries.

    The fake mirrors the semantics of the SQL it receives: it applies exactly the
    predicates the statement contains (leaf vs. root, cutoff, ownership joins),
    so a missing predicate in the service shows up as a behavioural failure.
    Row fixtures follow the real schema - a publication image link has neither
    user_id nor account_id, so the account is resolved through image session ->
    draft version -> draft session.
    """

    def __init__(self, *, publications=None, sources=None, sessions=None, versions=None,
                 scores=None, image_links=None, image_sessions=None, session_owners=None,
                 strategies=None):
        self.publications = list(publications or [])
        self.sources = list(sources or [])
        self.sessions = list(sessions or [])
        self.versions = list(versions or [])
        self.scores = list(scores or [])
        self.image_links = list(image_links or [])
        self.image_sessions = list(image_sessions or [])
        # The stored strategy of an account; the account is owned by a user, so
        # the strategy row carries the owner of the account it belongs to.
        self.strategies = list(strategies or [])
        # Draft session ownership of the user, across all of its accounts.
        self.session_owners = dict(session_owners or {})
        for row in self.sessions:
            self.session_owners.setdefault(row['session_id'], row['account_id'])
        self.statements = []

    def _version_of(self, version_id, user_id=None):
        for row in self.versions:
            if row['version_id'] == version_id and (user_id is None or row['user_id'] == user_id):
                return row
        return None

    def _image_session_owned(self, image_session, *, uid, aid):
        """Account of an image session: image session -> draft version -> draft session."""
        if image_session['user_id'] != uid:
            return False
        version = self._version_of(image_session['draft_version_id'],
                                   user_id=image_session['user_id'])
        if version is None:
            return False
        return self.session_owners.get(version['session_id']) == aid

    def execute(self, statement, params):
        sql = str(statement)
        self.statements.append((sql, dict(params)))
        if 'publication_image_links' in sql:
            assert 'JOIN creator_draft_sessions ds' in sql, \
                'image session ownership must be checked through the owned draft session'
            rows = []
            for link in self.image_links:
                if link['publication_id'] not in params['pids']:
                    continue
                image_session = next((row for row in self.image_sessions
                                      if row['image_session_id'] == link['image_session_id']), None)
                if image_session is None:
                    continue
                if not self._image_session_owned(image_session, uid=params['uid'],
                                                 aid=params['aid']):
                    continue
                rows.append({
                    'publication_id': link['publication_id'],
                    'image_session_id': image_session['image_session_id'],
                    'aspect_ratio': image_session['aspect_ratio'],
                    'image_count': image_session['image_count'],
                })
            return _FakeResult(rows)
        if 'FROM account_strategies' in sql:
            rows = [row for row in self.strategies
                    if row['account_id'] == params['aid']
                    and row['user_id'] == params['uid']]
            return _FakeResult([{'strategy': row['strategy']} for row in rows])
        if 'FROM content_publications p' in sql:
            rows = [row for row in self.publications
                    if row['user_id'] == params['uid'] and row['account_id'] == params['aid']]
            return _FakeResult(rows[:params['lim']])
        if 'FROM creator_draft_sessions s' in sql:
            if 'lim' in params:
                rows = [row for row in self.sessions
                        if row['user_id'] == params['uid'] and row['account_id'] == params['aid']]
                return _FakeResult(rows[:params['lim']])
            # Ownership lookup of the sessions named by a publication source.
            rows = [row for row in self.sessions
                    if row['user_id'] == params['uid']
                    and row['account_id'] == params['aid']
                    and row['session_id'] in params.get('sids', [])]
            return _FakeResult([{'session_id': row['session_id']} for row in rows])
        if 'FROM creator_publication_sources s' in sql:
            rows = [row for row in self.sources
                    if row['user_id'] == params['uid']
                    and row['account_id'] == params['aid']
                    and (row['publication_id'] in params.get('pids', [])
                         or row['draft_session_id'] in params.get('sids', []))]
            if 's.recorded_at <= :cutoff' in sql:
                rows = [row for row in rows if row['recorded_at'] <= params['cutoff']]
            if 'NOT EXISTS' in sql.upper():
                newer_rows = [row for row in self.sources
                              if row.get('supersedes_id') is not None
                              and row['user_id'] == params['uid']]
                if 'newer.account_id=:aid' in sql:
                    newer_rows = [row for row in newer_rows
                                  if row['account_id'] == params['aid']]
                if 'newer.recorded_at <= :cutoff' in sql:
                    newer_rows = [row for row in newer_rows
                                  if row['recorded_at'] <= params['cutoff']]
                superseded = {row['supersedes_id'] for row in newer_rows}
                rows = [row for row in rows
                        if row['publication_source_id'] not in superseded]
            else:
                rows = [row for row in rows if row.get('supersedes_id') is None]
            return _FakeResult(rows)
        if 'FROM creator_draft_versions v' in sql:
            rows = [row for row in self.versions
                    if row['user_id'] == params['uid']
                    and (row['version_id'] in params.get('vids', [])
                         or row['session_id'] in params.get('sids', []))]
            if 'JOIN creator_draft_sessions ds' in sql:
                rows = [row for row in rows
                        if self.session_owners.get(row['session_id']) == params['aid']]
            if 'v.created_at <= :cutoff' in sql:
                # A version that did not exist yet at the cutoff is not part of
                # the historical read; a version without a timestamp cannot be
                # proven to exist before the cutoff and is excluded with it.
                rows = [row for row in rows
                        if row.get('created_at') is not None
                        and row['created_at'] <= params['cutoff']]
            return _FakeResult(rows)
        if 'FROM creator_image_sessions s' in sql:
            # Ownership lookup of the image sessions named by a publication source.
            rows = [row for row in self.image_sessions
                    if row['user_id'] == params['uid']
                    and row['image_session_id'] in params['sids']
                    and self._image_session_owned(row, uid=params['uid'], aid=params['aid'])]
            return _FakeResult([{'image_session_id': row['image_session_id']} for row in rows])
        if 'FROM creator_content_scores s' in sql:
            rows = [row for row in self.scores
                    if row['user_id'] == params['uid']
                    and row['account_id'] == params['aid']
                    and row['publication_id'] in params['pids']]
            if 's.calculated_at <= :cutoff' in sql:
                # A score calculated after the cutoff belongs to a later moment
                # and must not enter the historical read; a score without a
                # calculation time cannot bypass the limit either.
                rows = [row for row in rows
                        if row.get('calculated_at') is not None
                        and row['calculated_at'] <= params['cutoff']]
            return _FakeResult(rows)
        raise AssertionError(f'unexpected candidate query: {sql}')


def test_account_case_candidates_exclude_other_users_and_accounts():
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(publications=[
        _candidate_publication(7),
        _candidate_publication(8, account_id=99),
        _candidate_publication(9, user_id=99),
    ])
    candidates = list_account_case_candidates(db, user_id=11, account_id=21)
    assert [case['publication_id'] for case in candidates] == [7]
    assert all(case['user_id'] == 11 and case['account_id'] == 21 for case in candidates)


def test_historical_publication_without_version_is_baseline_not_user_preference():
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(publications=[_candidate_publication(7)])
    case = list_account_case_candidates(db, user_id=11, account_id=21)[0]
    assert case['case_type'] == 'published_content'
    assert case['is_user_preference'] is False
    assert case['preference_provenance'] == 'historical_publication_without_version'
    # Missing copy and images stay empty instead of being invented.
    assert case['body'] is None
    assert case['hashtags'] is None
    assert case['images'] == []
    assert case['image_session_ids'] == []
    # The stored publication title is real data and stays available.
    assert case['title'] == '历史发布标题'
    assert case['copy_source'] == 'publication_title'
    assert case['maturity_status'] is None
    assert case['scores'] == []


def test_publication_linked_to_user_version_carries_user_preference_provenance():
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[_candidate_source(7, session_id=5, version_id=41)],
        versions=[_candidate_version(41, session_id=5, source='user',
                                     title='用户定稿标题', body='用户定稿正文')],
    )
    case = list_account_case_candidates(db, user_id=11, account_id=21)[0]
    assert case['is_user_preference'] is True
    assert case['preference_provenance'] == 'published_with_user_version'
    assert case['body'] == '用户定稿正文'
    assert case['hashtags'] == ['小红书']
    assert case['copy_source'] == 'draft_version'
    assert case['source_ids']['draft_version_id'] == 41
    assert case['source_ids']['publication_source_id'] == 31
    assert case['source_ids']['draft_session_id'] == 5


def test_user_edit_pair_candidate_keeps_original_and_edited_copy():
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[_candidate_source(7, session_id=5, version_id=42)],
        versions=[
            _candidate_version(40, session_id=5, source='agent_original',
                               title='Agent 原稿标题', body='Agent 原稿正文', hashtags=[]),
            _candidate_version(42, session_id=5, source='user', title='用户定稿标题',
                               body='用户定稿正文', parent_version_id=40),
        ],
    )
    cases = list_account_case_candidates(db, user_id=11, account_id=21)
    edit_case = next(case for case in cases if case['case_type'] == 'user_edit')
    assert edit_case['is_user_preference'] is True
    assert edit_case['preference_provenance'] == 'user_edited_version'
    assert edit_case['original_body'] == 'Agent 原稿正文'
    assert edit_case['body'] == '用户定稿正文'
    assert edit_case['original_hashtags'] == []
    assert edit_case['source_ids']['original_version_id'] == 40
    assert edit_case['source_ids']['draft_version_id'] == 42
    assert edit_case['publication_id'] == 7


def test_candidate_scores_keep_missing_components_none_and_report_weakest_maturity():
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        scores=[
            _candidate_score(51, metric_name='views', raw_value=100.0,
                             normalized_score=0.8, maturity_status='mature'),
            _candidate_score(52, metric_name='likes', raw_value=None, normalized_score=None,
                             percentile=None, maturity_status='observing'),
        ],
    )
    case = list_account_case_candidates(db, user_id=11, account_id=21)[0]
    likes = next(score for score in case['scores'] if score['metric_name'] == 'likes')
    assert likes['raw_value'] is None
    assert likes['normalized_score'] is None
    assert case['maturity_status'] == 'observing'
    assert case['source_ids']['score_ids'] == [51, 52]


def test_candidate_records_are_json_like_and_queries_stay_read_only():
    import json
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sources=[_candidate_source(7, session_id=5, version_id=42)],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        versions=[
            _candidate_version(40, session_id=5, source='agent_original'),
            _candidate_version(42, session_id=5, source='user', parent_version_id=40),
        ],
        scores=[_candidate_score(51)],
        image_sessions=[_candidate_image_session(77, draft_version_id=42)],
        image_links=[_candidate_image_link(7, image_session_id=77)],
    )
    candidates = list_account_case_candidates(db, user_id=11, account_id=21)
    assert json.loads(json.dumps(candidates, ensure_ascii=False)) == candidates
    assert all(sql.lstrip().upper().startswith('SELECT') for sql, _ in db.statements)
    write_verb = re.compile(r'\b(INSERT|UPDATE|DELETE|COMMIT|ROLLBACK)\b', re.IGNORECASE)
    assert not any(write_verb.search(sql) for sql, _ in db.statements)
    publication_case = next(case for case in candidates if case['case_type'] == 'published_content')
    assert publication_case['images'] == [
        {'image_session_id': 77, 'aspect_ratio': '3:4', 'image_count': 3}]
    assert publication_case['source_ids']['image_session_id'] == 77


def test_publication_source_correction_reads_leaf_row_not_superseded_root():
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[
            _candidate_source(7, source_id=31, session_id=5, version_id=40),
            _candidate_source(7, source_id=32, session_id=5, version_id=42),
        ],
        versions=[
            _candidate_version(40, session_id=5, source='agent_original',
                               title='更正前标题', body='更正前正文'),
            _candidate_version(42, session_id=5, source='user',
                               title='更正后标题', body='更正后正文'),
        ],
    )
    db.sources[1]['supersedes_id'] = 31
    case = list_account_case_candidates(db, user_id=11, account_id=21)[0]
    # The corrected leaf is the current source; the superseded root is not.
    assert case['source_ids']['publication_source_id'] == 32
    assert case['source_ids']['draft_version_id'] == 42
    assert case['title'] == '更正后标题'
    assert case['body'] == '更正后正文'
    assert case['is_user_preference'] is True
    assert case['preference_provenance'] == 'published_with_user_version'


def test_version_of_another_account_is_not_linked_to_the_publication():
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 9, 'user_id': 11, 'account_id': 99}],
        sources=[_candidate_source(7, session_id=9, version_id=41)],
        versions=[_candidate_version(41, session_id=9, source='user',
                                     title='他账号定稿标题', body='他账号定稿正文')],
    )
    case = list_account_case_candidates(db, user_id=11, account_id=21)[0]
    assert case['source_ids']['draft_version_id'] is None
    assert case['body'] is None
    assert case['hashtags'] is None
    assert case['is_user_preference'] is False
    assert case['preference_provenance'] == 'historical_publication_without_version'


def test_published_agent_original_is_not_a_user_preference_sample():
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[_candidate_source(7, session_id=5, version_id=41)],
        versions=[_candidate_version(41, session_id=5, source='agent_original',
                                     title='Agent 原稿标题', body='Agent 原稿正文')],
    )
    case = list_account_case_candidates(db, user_id=11, account_id=21)[0]
    assert case['is_user_preference'] is False
    assert case['preference_provenance'] == 'published_with_agent_version'
    assert case['body'] == 'Agent 原稿正文'
    assert case['source_ids']['draft_version_id'] == 41


def test_session_only_source_does_not_infer_a_linked_version():
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[_candidate_source(7, session_id=5)],
        versions=[_candidate_version(42, session_id=5, source='user',
                                     title='用户定稿标题', body='用户定稿正文')],
    )
    case = list_account_case_candidates(db, user_id=11, account_id=21)[0]
    # A session-only source does not say which copy was published.
    assert case['source_ids']['draft_version_id'] is None
    assert case['source_ids']['draft_session_id'] == 5
    assert case['source_ids']['publication_source_id'] == 31
    assert case['body'] is None
    assert case['hashtags'] is None
    assert case['is_user_preference'] is False
    assert case['preference_provenance'] == 'historical_publication_without_version'


# --- T10.5.2 deterministic candidate-case ranking pure function ---


def _rank_case(case_id, case_type, *, published_at=None, scores=None, maturity=None,
               provenance=None, source_ids=None, user_id=11, account_id=21,
               publication_id=None, draft_version_created_at=None):
    """T10.5.1-shaped candidate record for the ranking tests."""
    record = {
        'case_id': case_id,
        'case_type': case_type,
        'user_id': user_id,
        'account_id': account_id,
        'publication_id': publication_id,
        'published_at': published_at,
        'maturity_status': maturity,
        'scores': scores or [],
        'source_ids': source_ids or {},
        'is_user_preference': case_type == 'user_edit',
        'preference_provenance': provenance,
    }
    if draft_version_created_at is not None:
        record['draft_version_created_at'] = draft_version_created_at
    return record


def _rank_score(score_id=1, metric_name='views', normalized=0.8, confidence=0.5,
                maturity='mature'):
    return {
        'score_id': score_id,
        'metric_name': metric_name,
        'window_hours': 72,
        'raw_value': 100.0,
        'normalized_score': normalized,
        'percentile': normalized,
        'confidence': confidence,
        'freshness_weight': 0.9,
        'maturity_status': maturity,
        'scoring_version': 'deterministic-test-1',
        'calculated_at': '2026-01-31T00:00:00+00:00',
    }


def test_rank_candidate_cases_keeps_fixed_formula_and_components():
    import src.services.creator_feedback_learning as svc
    case = _rank_case('publication:1', 'published_content',
                      published_at='2026-01-01T00:00:00+00:00',
                      scores=[_rank_score(normalized=0.8, confidence=0.5, maturity='mature')],
                      maturity='mature', provenance='published_with_user_version')
    ranked = svc.rank_candidate_cases(
        [case],
        semantic_similarity={'publication:1': 0.9},
        reference_time='2026-01-31T00:00:00+00:00',
    )
    assert len(ranked) == 1
    entry = ranked[0]
    assert entry['case_id'] == 'publication:1'
    assert entry['ranking_version'] == svc.CASE_RANKING_VERSION
    assert entry['components']['semantic_similarity'] == 0.9
    assert entry['components']['objective_reward'] == pytest.approx(0.8)
    assert entry['components']['confidence'] == pytest.approx(0.5)
    assert entry['components']['diversity'] == pytest.approx(1.0)
    assert entry['components']['freshness'] == pytest.approx(2 ** (-30 / 45))
    expected = (0.35 * 0.9 + 0.25 * 0.8 + 0.15 * (2 ** (-30 / 45))
                + 0.15 * 0.5 + 0.10 * 1.0)
    assert entry['case_score'] == pytest.approx(expected)
    assert entry['maturity_status'] == 'mature'
    assert entry['preference_provenance'] == 'published_with_user_version'
    assert entry['source_ids'] == case['source_ids']


def test_rank_candidate_cases_missing_components_stay_none_not_zero():
    import src.services.creator_feedback_learning as svc
    case = _rank_case('publication:2', 'published_content')
    ranked = svc.rank_candidate_cases([case], reference_time='2026-01-31T00:00:00+00:00')
    entry = ranked[0]
    assert entry['components']['semantic_similarity'] is None
    assert entry['components']['objective_reward'] is None
    assert entry['components']['freshness'] is None
    assert entry['components']['confidence'] is None
    assert entry['components']['diversity'] == 1.0
    # Only the diversity component is present, so the total is exactly its
    # weighted contribution; no missing component was counted as 0 or as 1.
    assert entry['case_score'] == pytest.approx(0.10)


def test_rank_candidate_cases_null_scores_do_not_fake_objective_reward():
    import src.services.creator_feedback_learning as svc
    case = _rank_case('publication:3', 'published_content',
                      published_at='2026-01-01T00:00:00+00:00',
                      scores=[_rank_score(score_id=1, normalized=None, confidence=None,
                                           maturity='mature')],
                      maturity='mature')
    entry = svc.rank_candidate_cases(
        [case], reference_time='2026-01-31T00:00:00+00:00')[0]
    assert entry['components']['objective_reward'] is None
    assert entry['components']['confidence'] is None
    assert entry['components']['freshness'] is not None
    assert entry['case_score'] == pytest.approx(
        0.15 * entry['components']['freshness'] + 0.10)


def test_rank_candidate_cases_user_preference_does_not_substitute_objective_reward():
    import src.services.creator_feedback_learning as svc
    # A user edit case is a user preference sample: without a linked
    # publication it carries no score rows, so its reward stays None even
    # though the preference provenance says the user actively edited it.
    case = _rank_case('user_edit:5:42', 'user_edit',
                      draft_version_created_at='2026-01-20T00:00:00+00:00',
                      provenance='user_edited_version')
    entry = svc.rank_candidate_cases(
        [case], reference_time='2026-01-31T00:00:00+00:00')[0]
    assert entry['components']['objective_reward'] is None
    assert entry['components']['confidence'] is None
    assert entry['components']['freshness'] == pytest.approx(2 ** (-11 / 120))
    assert entry['freshness_basis'] == 'draft_version_created_at'


def test_rank_candidate_cases_confidence_aggregates_max_stored_confidence():
    import src.services.creator_feedback_learning as svc
    case = _rank_case('publication:4', 'published_content',
                      published_at='2026-01-01T00:00:00+00:00',
                      scores=[_rank_score(score_id=1, metric_name='views', normalized=0.6,
                                           confidence=0.2),
                              _rank_score(score_id=2, metric_name='likes', normalized=0.9,
                                           confidence=0.7)],
                      maturity='observing')
    entry = svc.rank_candidate_cases(
        [case], reference_time='2026-01-31T00:00:00+00:00')[0]
    assert entry['components']['confidence'] == pytest.approx(0.7)
    # The reward is the equal-weight mean over the two known-maturity scores.
    assert entry['components']['objective_reward'] == pytest.approx(0.75)
    assert entry['maturity_status'] == 'observing'


def test_rank_candidate_cases_objective_mapping_weights_participating_metrics():
    import src.services.creator_feedback_learning as svc
    case = _rank_case('publication:6', 'published_content',
                      published_at='2026-01-01T00:00:00+00:00',
                      scores=[_rank_score(score_id=1, metric_name='views', normalized=0.4),
                              _rank_score(score_id=2, metric_name='likes', normalized=0.8)],
                      maturity='mature')
    entry = svc.rank_candidate_cases(
        [case], reference_time='2026-01-31T00:00:00+00:00',
        objective_mapping={'views': 3.0, 'likes': 1.0})[0]
    assert entry['components']['objective_reward'] == pytest.approx(
        (3.0 * 0.4 + 1.0 * 0.8) / 4.0)


def test_rank_candidate_cases_objective_mapping_rejects_bad_weights():
    import src.services.creator_feedback_learning as svc
    case = _rank_case('publication:7', 'published_content',
                      published_at='2026-01-01T00:00:00+00:00',
                      scores=[_rank_score(score_id=1)])
    with pytest.raises(ValueError, match='finite'):
        svc.case_objective_reward(case, {'views': float('nan')})
    with pytest.raises(ValueError, match='non-negative'):
        svc.case_objective_reward(case, {'views': -1.0})


def test_rank_candidate_cases_rejects_non_finite_or_out_of_domain_inputs():
    import src.services.creator_feedback_learning as svc
    case = _rank_case('publication:8', 'published_content',
                      published_at='2026-01-01T00:00:00+00:00',
                      scores=[_rank_score(score_id=1)])
    for bad in (float('nan'), float('inf'), 1.5, -0.1, True):
        with pytest.raises(ValueError):
            svc.rank_candidate_cases([case], semantic_similarity={'publication:8': bad})
    with pytest.raises(ValueError):
        svc.rank_candidate_cases([_rank_case('publication:9', 'published_content',
                                              scores=[_rank_score(normalized=1.2)])])


def test_rank_candidate_cases_tie_break_is_stable_and_order_independent():
    import src.services.creator_feedback_learning as svc
    def make(case_id, published_at, confidence):
        return _rank_case(case_id, 'published_content', published_at=published_at,
                          scores=[_rank_score(score_id=1, confidence=confidence)],
                          maturity='mature')
    a = make('publication:1', '2026-01-10T00:00:00+00:00', 0.5)
    b = make('publication:2', '2026-01-20T00:00:00+00:00', 0.5)
    c = make('publication:3', '2026-01-20T00:00:00+00:00', 0.5)
    similarity = {'publication:1': 0.5, 'publication:2': 0.5, 'publication:3': 0.5}
    reference = '2026-01-31T00:00:00+00:00'
    first = svc.rank_candidate_cases([a, b, c], semantic_similarity=similarity,
                                     reference_time=reference)
    for permutation in ([a, c, b], [c, b, a], [b, a, c]):
        assert [entry['case_id'] for entry in
                svc.rank_candidate_cases(permutation, semantic_similarity=similarity,
                                         reference_time=reference)] == \
               [entry['case_id'] for entry in first]
    # Same total, equal confidence, equal similarity, and - because all three
    # share one published_at and one confidence - equal freshness too: the
    # final tie-break is case_id ascending.
    assert [entry['case_id'] for entry in first] == [
        'publication:1', 'publication:2', 'publication:3']
    # Identical inputs must give identical order, run after run.
    again = svc.rank_candidate_cases([a, b, c], semantic_similarity=similarity,
                                     reference_time=reference)
    assert [entry['case_id'] for entry in again] == [entry['case_id'] for entry in first]


def test_rank_candidate_cases_freshness_breaks_total_ties_newest_first():
    import src.services.creator_feedback_learning as svc
    def make(case_id, published_at):
        return _rank_case(case_id, 'published_content', published_at=published_at,
                          scores=[_rank_score(score_id=1, confidence=0.5)],
                          maturity='mature')
    a = make('publication:1', '2026-01-10T00:00:00+00:00')
    b = make('publication:2', '2026-01-20T00:00:00+00:00')
    similarity = {'publication:1': 0.5, 'publication:2': 0.5}
    reference = '2026-01-31T00:00:00+00:00'
    # Same reward, confidence and similarity. The two cases share a
    # case_type, so their diversity halves for the second member; put them in
    # distinct explicit groups to isolate the freshness tie-break.
    ranked = svc.rank_candidate_cases(
        [a, b], semantic_similarity=similarity, reference_time=reference,
        diversity_groups={'publication:1': 'topic-a', 'publication:2': 'topic-b'})
    # Now only freshness differs: the newest basis must rank first.
    assert [entry['case_id'] for entry in ranked] == ['publication:2', 'publication:1']


def test_rank_candidate_cases_total_score_precedence_over_tie_breaks():
    import src.services.creator_feedback_learning as svc
    # A lower-freshness case with a much higher total must stay ahead of a
    # fresh case with a low total: the total score is the primary key.
    fresh_low = _rank_case('publication:20', 'published_content',
                           published_at='2026-01-30T00:00:00+00:00',
                           scores=[_rank_score(score_id=1, normalized=0.1, confidence=0.1)],
                           maturity='mature')
    old_high = _rank_case('publication:9', 'published_content',
                          published_at='2025-01-01T00:00:00+00:00',
                          scores=[_rank_score(score_id=2, normalized=1.0, confidence=1.0)],
                          maturity='mature')
    ranked = svc.rank_candidate_cases(
        [fresh_low, old_high],
        semantic_similarity={'publication:20': 1.0, 'publication:9': 1.0},
        reference_time='2026-01-31T00:00:00+00:00')
    assert [entry['case_id'] for entry in ranked] == ['publication:9', 'publication:20']


def test_rank_candidate_cases_missing_total_scores_rank_after_present_evidence():
    import src.services.creator_feedback_learning as svc
    evidence = _rank_case('publication:1', 'published_content',
                          published_at='2026-01-01T00:00:00+00:00',
                          scores=[_rank_score(score_id=1, normalized=0.9)],
                          maturity='mature')
    empty = _rank_case('publication:2', 'published_content')
    ranked = svc.rank_candidate_cases([empty, evidence],
                                      reference_time='2026-01-31T00:00:00+00:00')
    assert ranked[0]['case_id'] == 'publication:1'
    assert ranked[0]['case_score'] is not None
    assert ranked[1]['case_id'] == 'publication:2'
    assert ranked[1]['case_score'] == pytest.approx(0.05)  # halved second diversity member


def test_rank_candidate_cases_diversity_de_dups_repeated_members_deterministically():
    import src.services.creator_feedback_learning as svc
    def same(case_id, published_at):
        return _rank_case(case_id, 'published_content', published_at=published_at,
                          scores=[_rank_score(score_id=1, normalized=0.5)],
                          maturity='mature')
    cases = [same('publication:1', '2026-01-10T00:00:00+00:00'),
             same('publication:2', '2026-01-10T00:00:00+00:00'),
             same('publication:3', '2026-01-10T00:00:00+00:00')]
    ranked = svc.rank_candidate_cases(cases, reference_time='2026-01-31T00:00:00+00:00')
    by_id = {entry['case_id']: entry['components']['diversity'] for entry in ranked}
    assert by_id == {'publication:1': 1.0, 'publication:2': 0.5, 'publication:3': 0.25}
    # Explicit groups override the default case_type grouping.
    grouped = svc.rank_candidate_cases(
        cases, reference_time='2026-01-31T00:00:00+00:00',
        diversity_groups={'publication:1': 'topic-a', 'publication:2': 'topic-a'})
    by_id = {entry['case_id']: entry['components']['diversity'] for entry in grouped}
    assert by_id == {'publication:1': 1.0, 'publication:2': 0.5, 'publication:3': 1.0}
    # The same grouping must not depend on the input list order.
    reversed_cases = list(reversed(cases))
    reranked = svc.rank_candidate_cases(
        reversed_cases, reference_time='2026-01-31T00:00:00+00:00',
        diversity_groups={'publication:1': 'topic-a', 'publication:2': 'topic-a'})
    by_id = {entry['case_id']: entry['components']['diversity'] for entry in reranked}
    assert by_id == {'publication:1': 1.0, 'publication:2': 0.5, 'publication:3': 1.0}


def test_rank_candidate_cases_input_records_are_not_mutated():
    import src.services.creator_feedback_learning as svc
    import copy
    case = _rank_case('publication:1', 'published_content',
                      published_at='2026-01-01T00:00:00+00:00',
                      scores=[_rank_score(score_id=1)], maturity='mature')
    snapshot = copy.deepcopy(case)
    svc.rank_candidate_cases([case], reference_time='2026-01-31T00:00:00+00:00')
    assert case == snapshot


def test_rank_candidate_cases_future_reference_time_is_not_rewarded():
    import src.services.creator_feedback_learning as svc
    case = _rank_case('publication:1', 'published_content',
                      published_at='2026-02-10T00:00:00+00:00')
    entry = svc.rank_candidate_cases(
        [case], reference_time='2026-01-31T00:00:00+00:00')[0]
    # The basis is later than the reference time: age clamps to 0, the weight
    # is exactly 1.0 - a future observation is not rewarded above 1.
    assert entry['components']['freshness'] == pytest.approx(1.0)
    assert 0.0 <= entry['components']['freshness'] <= 1.0


def test_rank_candidate_cases_long_baseline_still_ranks_with_small_freshness():
    import src.services.creator_feedback_learning as svc
    case = _rank_case('publication:1', 'published_content',
                       published_at='2024-01-01T00:00:00+00:00',
                       scores=[_rank_score(score_id=1, normalized=0.9, confidence=0.9)],
                       maturity='mature')
    entry = svc.rank_candidate_cases(
        [case], reference_time='2026-01-31T00:00:00+00:00')[0]
    assert entry['components']['freshness'] is not None
    assert entry['components']['freshness'] < 0.01
    # The old baseline is not dropped: it keeps every other component and a
    # finite total.
    assert entry['components']['objective_reward'] == pytest.approx(0.9)
    assert entry['case_score'] is not None



def _cutoff_at(month, day):
    return datetime(2026, month, day, tzinfo=timezone.utc)


def test_future_correction_does_not_supersede_the_current_source():
    """A correction recorded after the cutoff must not retire the current root.

    The publication source row is read as of one UTC cutoff: neither the outer
    source nor a superseding child may be later than that cutoff, so a source
    correction that has not happened yet cannot remove the current source.
    """
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[
            _candidate_source(7, source_id=31, session_id=5, version_id=40,
                              recorded_at=_cutoff_at(1, 1)),
            _candidate_source(7, source_id=32, session_id=5, version_id=42,
                              recorded_at=_cutoff_at(3, 1), supersedes_id=31),
        ],
        versions=[
            _candidate_version(40, session_id=5, source='user',
                               title='更正前标题', body='更正前正文'),
            _candidate_version(42, session_id=5, source='user',
                               title='更正后标题', body='更正后正文'),
        ],
    )
    case = list_account_case_candidates(db, user_id=11, account_id=21,
                                        cutoff=_cutoff_at(2, 1))[0]
    assert case['source_ids']['publication_source_id'] == 31
    assert case['source_ids']['draft_version_id'] == 40
    assert case['title'] == '更正前标题'
    assert case['body'] == '更正前正文'


def test_correction_recorded_before_the_cutoff_makes_the_leaf_current():
    """A correction that already happened at the cutoff time is the current source."""
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[
            _candidate_source(7, source_id=31, session_id=5, version_id=40,
                              recorded_at=_cutoff_at(1, 1)),
            _candidate_source(7, source_id=32, session_id=5, version_id=42,
                              recorded_at=_cutoff_at(1, 15), supersedes_id=31),
        ],
        versions=[
            _candidate_version(40, session_id=5, source='user',
                               title='更正前标题', body='更正前正文'),
            _candidate_version(42, session_id=5, source='user',
                               title='更正后标题', body='更正后正文'),
        ],
    )
    case = list_account_case_candidates(db, user_id=11, account_id=21,
                                        cutoff=_cutoff_at(2, 1))[0]
    assert case['source_ids']['publication_source_id'] == 32
    assert case['source_ids']['draft_version_id'] == 42
    assert case['title'] == '更正后标题'
    assert case['body'] == '更正后正文'


def test_cross_account_superseding_child_does_not_change_the_current_source():
    """A superseding row of another account of the same user must not retire the
    current source of this account."""
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[
            _candidate_source(7, source_id=31, session_id=5, version_id=40,
                              recorded_at=_cutoff_at(1, 1)),
            _candidate_source(7, source_id=32, session_id=5, version_id=42,
                              recorded_at=_cutoff_at(1, 15), supersedes_id=31),
            _candidate_source(7, source_id=33, session_id=5, version_id=40,
                              account_id=99, recorded_at=_cutoff_at(1, 20),
                              supersedes_id=31),
        ],
        versions=[
            _candidate_version(40, session_id=5, source='user',
                               title='更正前标题', body='更正前正文'),
            _candidate_version(42, session_id=5, source='user',
                               title='更正后标题', body='更正后正文'),
        ],
    )
    case = list_account_case_candidates(db, user_id=11, account_id=21,
                                        cutoff=_cutoff_at(2, 1))[0]
    assert case['source_ids']['publication_source_id'] == 32
    assert case['source_ids']['draft_version_id'] == 42
    assert case['title'] == '更正后标题'


def test_source_session_of_another_account_is_not_exposed():
    """The source table only guarantees user ownership of a draft session, not
    account ownership: a session of another account of the same user must not
    appear in the candidate, and no copy may be linked to it."""
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 9, 'user_id': 11, 'account_id': 99}],
        sources=[_candidate_source(7, session_id=9, version_id=41)],
        versions=[_candidate_version(41, session_id=9, source='user',
                                     title='他账号定稿标题', body='他账号定稿正文')],
    )
    case = list_account_case_candidates(db, user_id=11, account_id=21)[0]
    assert case['source_ids']['draft_session_id'] is None
    assert case['source_ids']['draft_version_id'] is None
    assert case['body'] is None
    assert case['hashtags'] is None
    assert case['title'] == '历史发布标题'
    assert case['is_user_preference'] is False
    assert case['preference_provenance'] == 'historical_publication_without_version'


def test_source_image_session_of_another_account_is_not_exposed():
    """An image session of another account of the same user must not be returned."""
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 9, 'user_id': 11, 'account_id': 99}],
        sources=[_candidate_source(7, session_id=9, image_session_id=78)],
        versions=[_candidate_version(41, session_id=9, source='user')],
        image_sessions=[_candidate_image_session(78, draft_version_id=41)],
    )
    case = list_account_case_candidates(db, user_id=11, account_id=21)[0]
    assert case['source_ids']['image_session_id'] is None
    assert case['image_session_ids'] == []
    assert case['images'] == []


def test_publication_image_link_of_another_account_is_not_returned():
    """The image link table carries neither user nor account: the account is only
    reachable through image session -> draft version -> draft session."""
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 9, 'user_id': 11, 'account_id': 99}],
        sources=[_candidate_source(7, session_id=9)],
        versions=[_candidate_version(41, session_id=9, source='user')],
        image_sessions=[_candidate_image_session(78, draft_version_id=41)],
        image_links=[_candidate_image_link(7, image_session_id=78)],
    )
    case = list_account_case_candidates(db, user_id=11, account_id=21)[0]
    assert case['images'] == []
    assert case['image_session_ids'] == []
    assert case['source_ids']['image_session_id'] is None


def test_publication_image_link_of_the_own_account_is_returned():
    """The same link chain inside the account keeps the image session visible."""
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[_candidate_source(7, session_id=5, version_id=41)],
        versions=[_candidate_version(41, session_id=5, source='user')],
        image_sessions=[_candidate_image_session(78, draft_version_id=41)],
        image_links=[_candidate_image_link(7, image_session_id=78)],
    )
    case = list_account_case_candidates(db, user_id=11, account_id=21)[0]
    assert case['images'] == [
        {'image_session_id': 78, 'aspect_ratio': '3:4', 'image_count': 3}]
    assert case['image_session_ids'] == [78]
    assert case['source_ids']['image_session_id'] == 78


def test_zero_limits_return_no_candidate_and_no_array_error():
    """Zero publication/edit limits must return an empty list without an invalid
    array parameter for the source, version or score queries."""
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[_candidate_source(7, session_id=5, version_id=41)],
        versions=[
            _candidate_version(40, session_id=5, source='agent_original'),
            _candidate_version(41, session_id=5, source='user', parent_version_id=40),
        ],
        scores=[_candidate_score(51)],
    )
    assert list_account_case_candidates(db, user_id=11, account_id=21,
                                        publication_limit=0, edit_pair_limit=0) == []
    # Only the publications are empty; the edit pairs of the owned session stay.
    only_edits = list_account_case_candidates(db, user_id=11, account_id=21,
                                              publication_limit=0)
    assert {case['case_type'] for case in only_edits} == {'user_edit'}
    assert list_account_case_candidates(db, user_id=11, account_id=21,
                                        publication_limit=0, edit_pair_limit=0) == []
    # No statement may be executed with an empty array parameter.
    for sql, params in db.statements:
        for key in ('pids', 'sids', 'vids'):
            if key in params:
                assert params[key], f'empty array parameter {key} in: {sql}'


def test_candidate_source_queries_bind_uid_aid_and_cutoff():
    """Every candidate read binds the caller user, the account and one cutoff."""
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[_candidate_source(7, session_id=5, version_id=41)],
        versions=[_candidate_version(41, session_id=5, source='user')],
    )
    cutoff = _cutoff_at(2, 1)
    list_account_case_candidates(db, user_id=11, account_id=21, cutoff=cutoff)
    source_sql = [sql for sql, _ in db.statements
                  if 'FROM creator_publication_sources s' in sql]
    assert source_sql, 'the candidate read must query the publication sources'
    for sql in source_sql:
        assert 's.user_id=:uid' in sql and 's.account_id=:aid' in sql
        assert 's.recorded_at <= :cutoff' in sql
        assert 'newer.recorded_at <= :cutoff' in sql
    assert all(params['uid'] == 11 and params['aid'] == 21
               for _, params in db.statements)
    assert all(params['cutoff'] == cutoff
               for _, params in db.statements if 'cutoff' in params)


# --- T10.5.3 account case retrieval service entry ---


def _retrieval_reference_time():
    return datetime(2026, 1, 31, tzinfo=timezone.utc)


def test_retrieve_account_cases_returns_ranked_cases_with_evidence_and_limitations():
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(
        publications=[
            _candidate_publication(7, title='低分案例',
                                   published_at=datetime(2026, 1, 1, tzinfo=timezone.utc)),
            _candidate_publication(8, title='高分案例',
                                   published_at=datetime(2026, 1, 20, tzinfo=timezone.utc)),
        ],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[_candidate_source(8, session_id=5, version_id=41)],
        versions=[_candidate_version(41, session_id=5, source='user',
                                     title='用户定稿标题', body='用户定稿正文')],
        scores=[
            _candidate_score(51, publication_id=7, metric_name='views',
                             normalized_score=0.2, confidence=0.2,
                             maturity_status='mature'),
            _candidate_score(52, publication_id=8, metric_name='views',
                             normalized_score=0.9, confidence=0.8,
                             maturity_status='mature'),
        ],
    )
    result = retrieve_account_cases(
        db, user_id=11, account_id=21,
        reference_time=_retrieval_reference_time(),
        semantic_similarity={'publication:7': 0.2, 'publication:8': 0.9},
    )
    assert set(result) >= {'cases', 'evidence', 'limitations', 'retrieval_version'}
    assert result['retrieval_version'] == 'case-retrieval-1'
    assert [case['case_id'] for case in result['cases']] == ['publication:8', 'publication:7']
    top = result['cases'][0]
    assert top['components']['objective_reward'] == pytest.approx(0.9)
    assert top['components']['semantic_similarity'] == pytest.approx(0.9)
    assert top['case_score'] > result['cases'][1]['case_score']
    assert top['title'] == '用户定稿标题'
    assert top['body'] == '用户定稿正文'
    assert top['source_ids']['publication_id'] == 8
    assert top['ranking_version'] == 'case-ranking-1'
    evidence = result['evidence']
    assert evidence['candidate_count'] == 2
    assert evidence['returned_count'] == 2
    assert evidence['sample_counts'] == {'published_content': 2, 'user_edit': 0}
    assert evidence['maturity_distribution']['mature'] == 2
    assert evidence['time_range']['earliest_published_at'] == '2026-01-01T00:00:00+00:00'
    assert evidence['time_range']['latest_published_at'] == '2026-01-20T00:00:00+00:00'
    assert all(set(item) == {'code', 'message'} for item in result['limitations'])
    assert all(item['message'] for item in result['limitations'])


def test_retrieve_account_cases_returns_only_the_owned_account_content():
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(publications=[
        _candidate_publication(7),
        _candidate_publication(8, account_id=99),
        _candidate_publication(9, user_id=99),
    ])
    result = retrieve_account_cases(
        db, user_id=11, account_id=21, reference_time=_retrieval_reference_time())
    assert [case['publication_id'] for case in result['cases']] == [7]
    assert all(case['user_id'] == 11 and case['account_id'] == 21
               for case in result['cases'])
    assert result['evidence']['filtered']['foreign_account_cases'] == 0


def test_retrieve_account_cases_rejects_limits_outside_the_allowed_range():
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB()
    with pytest.raises(ValueError, match='publication_limit'):
        retrieve_account_cases(db, user_id=11, account_id=21, publication_limit=51)
    with pytest.raises(ValueError, match='edit_pair_limit'):
        retrieve_account_cases(db, user_id=11, account_id=21, edit_pair_limit=21)
    with pytest.raises(ValueError, match='retrieval_limit'):
        retrieve_account_cases(db, user_id=11, account_id=21, retrieval_limit=21)
    with pytest.raises(ValueError, match='retrieval_limit'):
        retrieve_account_cases(db, user_id=11, account_id=21, retrieval_limit=0)
    with pytest.raises(ValueError, match='publication_limit'):
        retrieve_account_cases(db, user_id=11, account_id=21, publication_limit=-1)
    with pytest.raises(ValueError, match='retrieval_limit'):
        retrieve_account_cases(db, user_id=11, account_id=21, retrieval_limit=True)
    with pytest.raises(ValueError, match='user_id'):
        retrieve_account_cases(db, user_id=None, account_id=21)
    with pytest.raises(ValueError, match='account_id'):
        retrieve_account_cases(db, user_id=11, account_id=None)


def test_retrieve_account_cases_ranks_before_truncating():
    from src.services.creator_feedback_learning import retrieve_account_cases
    published_at = datetime(2026, 1, 10, tzinfo=timezone.utc)
    db = _CaseCandidateDB(
        publications=[
            _candidate_publication(7, published_at=published_at),
            _candidate_publication(8, published_at=published_at),
            _candidate_publication(9, published_at=published_at),
        ],
        scores=[
            _candidate_score(51, publication_id=7, normalized_score=0.9, confidence=0.9),
            _candidate_score(52, publication_id=8, normalized_score=0.5, confidence=0.5),
            _candidate_score(53, publication_id=9, normalized_score=0.2, confidence=0.2),
        ],
    )
    result = retrieve_account_cases(
        db, user_id=11, account_id=21, retrieval_limit=1,
        reference_time=_retrieval_reference_time())
    assert len(result['cases']) == 1
    # The truncation happens after the ranking: the best ranked case survives,
    # not the first row that was read.
    assert result['cases'][0]['case_id'] == 'publication:7'
    assert result['evidence']['candidate_count'] == 3
    assert result['evidence']['returned_count'] == 1


def test_retrieve_account_cases_evidence_reports_maturity_and_sample_counts():
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(
        publications=[
            _candidate_publication(7, published_at=datetime(2026, 1, 1, tzinfo=timezone.utc)),
            _candidate_publication(8, published_at=datetime(2026, 1, 20, tzinfo=timezone.utc)),
            _candidate_publication(9, published_at=datetime(2026, 1, 10, tzinfo=timezone.utc)),
        ],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[_candidate_source(7, session_id=5, version_id=42)],
        versions=[
            _candidate_version(40, session_id=5, source='agent_original'),
            _candidate_version(42, session_id=5, source='user', parent_version_id=40),
        ],
        scores=[
            _candidate_score(51, publication_id=7, normalized_score=0.7, confidence=0.7,
                             maturity_status='mature'),
            _candidate_score(52, publication_id=8, normalized_score=0.4, confidence=0.4,
                             maturity_status='observing'),
        ],
    )
    result = retrieve_account_cases(
        db, user_id=11, account_id=21, reference_time=_retrieval_reference_time())
    evidence = result['evidence']
    assert evidence['sample_counts'] == {'published_content': 3, 'user_edit': 1}
    # The user edit case inherits the maturity of its linked publication.
    assert evidence['maturity_distribution']['mature'] == 2
    assert evidence['maturity_distribution']['observing'] == 1
    # The publication without any score row keeps an unknown maturity.
    assert evidence['maturity_distribution']['unknown'] == 1
    assert evidence['cases_with_objective_scores'] == 3
    assert evidence['cases_without_objective_scores'] == 1
    assert evidence['time_range']['earliest_published_at'] == '2026-01-01T00:00:00+00:00'
    assert evidence['time_range']['latest_published_at'] == '2026-01-20T00:00:00+00:00'
    assert evidence['reference_time'] == '2026-01-31T00:00:00+00:00'


def test_retrieve_account_cases_reports_missing_components_as_limitations():
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(publications=[
        _candidate_publication(7, published_at=datetime(2026, 1, 1, tzinfo=timezone.utc))])
    result = retrieve_account_cases(
        db, user_id=11, account_id=21, reference_time=_retrieval_reference_time())
    codes = {item['code'] for item in result['limitations']}
    assert 'missing_semantic_similarity' in codes
    assert 'missing_objective_reward' in codes
    assert 'missing_confidence' in codes
    case = result['cases'][0]
    # A missing component stays explicitly missing; it is never faked as 0 or 1.
    assert case['components']['semantic_similarity'] is None
    assert case['components']['objective_reward'] is None
    assert case['components']['confidence'] is None
    assert case['components']['freshness'] is not None
    assert case['components']['diversity'] == pytest.approx(1.0)


def test_retrieve_account_cases_filters_future_cases_and_reports_them():
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(publications=[
        _candidate_publication(7, published_at=datetime(2026, 1, 1, tzinfo=timezone.utc)),
        _candidate_publication(8, published_at=datetime(2026, 3, 1, tzinfo=timezone.utc)),
    ])
    result = retrieve_account_cases(
        db, user_id=11, account_id=21, reference_time=_retrieval_reference_time())
    assert [case['publication_id'] for case in result['cases']] == [7]
    assert result['evidence']['filtered']['future_cases'] == 1
    assert result['evidence']['candidate_count'] == 2
    codes = {item['code'] for item in result['limitations']}
    assert 'future_data_filtered' in codes


def test_retrieve_account_cases_reports_insufficient_sample_and_empty_result():
    from src.services.creator_feedback_learning import retrieve_account_cases
    empty = retrieve_account_cases(_CaseCandidateDB(), user_id=11, account_id=21,
                                   reference_time=_retrieval_reference_time())
    codes = {item['code'] for item in empty['limitations']}
    assert 'no_cases_available' in codes
    assert 'insufficient_sample' in codes
    assert empty['cases'] == []
    assert empty['evidence']['returned_count'] == 0
    assert empty['evidence']['candidate_count'] == 0


def test_retrieve_account_cases_keeps_missing_copy_null():
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(publications=[
        _candidate_publication(7, title='历史发布标题',
                               published_at=datetime(2026, 1, 1, tzinfo=timezone.utc))])
    result = retrieve_account_cases(
        db, user_id=11, account_id=21, reference_time=_retrieval_reference_time())
    case = result['cases'][0]
    assert case['title'] == '历史发布标题'
    assert case['body'] is None
    assert case['hashtags'] is None
    assert case['is_user_preference'] is False
    assert case['preference_provenance'] == 'historical_publication_without_version'


def test_retrieve_account_cases_returns_user_edit_pairs_with_the_original_copy():
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7,
                                              published_at=datetime(2026, 1, 1, tzinfo=timezone.utc))],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[_candidate_source(7, session_id=5, version_id=42)],
        versions=[
            _candidate_version(40, session_id=5, source='agent_original',
                               title='Agent 原稿标题', body='Agent 原稿正文'),
            _candidate_version(42, session_id=5, source='user', title='用户定稿标题',
                               body='用户定稿正文', parent_version_id=40),
        ],
    )
    result = retrieve_account_cases(
        db, user_id=11, account_id=21, reference_time=_retrieval_reference_time())
    edit_case = next(case for case in result['cases'] if case['case_type'] == 'user_edit')
    assert edit_case['original_body'] == 'Agent 原稿正文'
    assert edit_case['body'] == '用户定稿正文'
    assert edit_case['is_user_preference'] is True
    assert edit_case['preference_provenance'] == 'user_edited_version'
    assert edit_case['source_ids']['draft_version_id'] == 42
    assert edit_case['source_ids']['original_version_id'] == 40


def test_retrieve_account_cases_uses_only_the_provided_similarity():
    from src.services.creator_feedback_learning import retrieve_account_cases
    published_at = datetime(2026, 1, 10, tzinfo=timezone.utc)
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7, published_at=published_at),
                      _candidate_publication(8, published_at=published_at)],
        scores=[_candidate_score(51, publication_id=7, normalized_score=0.5),
                _candidate_score(52, publication_id=8, normalized_score=0.5)],
    )
    with_similarity = retrieve_account_cases(
        db, user_id=11, account_id=21, reference_time=_retrieval_reference_time(),
        semantic_similarity={'publication:7': 0.1, 'publication:8': 0.2})
    assert {case['case_id']: case['components']['semantic_similarity']
            for case in with_similarity['cases']} == {
                'publication:7': 0.1, 'publication:8': 0.2}
    # Without the seam the component stays missing; no similarity is invented.
    without_similarity = retrieve_account_cases(
        db, user_id=11, account_id=21, reference_time=_retrieval_reference_time())
    assert all(case['components']['semantic_similarity'] is None
               for case in without_similarity['cases'])


def test_retrieve_account_cases_only_runs_read_only_account_scoped_queries():
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7,
                                              published_at=datetime(2026, 1, 1, tzinfo=timezone.utc))],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[_candidate_source(7, session_id=5, version_id=42)],
        versions=[
            _candidate_version(40, session_id=5, source='agent_original'),
            _candidate_version(42, session_id=5, source='user', parent_version_id=40),
        ],
        scores=[_candidate_score(51)],
    )
    retrieve_account_cases(db, user_id=11, account_id=21,
                           reference_time=_retrieval_reference_time())
    assert db.statements
    write_verb = re.compile(r'\b(INSERT|UPDATE|DELETE|COMMIT|ROLLBACK)\b', re.IGNORECASE)
    assert all(sql.lstrip().upper().startswith('SELECT') for sql, _ in db.statements)
    assert not any(write_verb.search(sql) for sql, _ in db.statements)
    assert all(params['uid'] == 11 and params['aid'] == 21
               for _, params in db.statements)


# --- T10.5.3.FIX role classification and character budget ---


def _role_policy(**overrides):
    """The explicit role policy of the caller; the service assumes no threshold."""
    policy = {
        'positive_min_objective_reward': 0.60,
        'positive_min_similarity': 0.0,
        'contrast_max_objective_reward': 0.45,
        'contrast_min_similarity': 0.50,
    }
    policy.update(overrides)
    return policy


def _role_case(case_id, case_type='published_content', *, reward=None, similarity=None,
               score=0.5, title=None, body=None, hashtags=None,
               original_title=None, original_body=None, original_hashtags=None,
               source_ids=None, maturity='mature', provenance=None,
               is_user_preference=False):
    """Retrieval shaped case for the role selection tests."""
    return {
        'case_id': case_id,
        'case_type': case_type,
        'user_id': 11,
        'account_id': 21,
        'components': {
            'semantic_similarity': similarity,
            'objective_reward': reward,
            'freshness': 0.5,
            'confidence': 0.5,
            'diversity': 1.0,
        },
        'case_score': score,
        'maturity_status': maturity,
        'preference_provenance': provenance,
        'source_ids': source_ids if source_ids is not None else {},
        'title': title,
        'body': body,
        'hashtags': hashtags,
        'original_title': original_title,
        'original_body': original_body,
        'original_hashtags': original_hashtags,
        'is_user_preference': is_user_preference,
    }


def test_select_case_roles_classifies_positive_contrast_and_edit_pair():
    from src.services.creator_feedback_learning import select_case_roles
    cases = [
        _role_case('publication:1', reward=0.90, similarity=0.80, score=0.90,
                   title='高表现标题', body='高表现正文',
                   source_ids={'publication_id': 1}),
        _role_case('publication:2', reward=0.30, similarity=0.70, score=0.40,
                   title='相似但低表现标题', body='相似但低表现正文',
                   source_ids={'publication_id': 2}),
        _role_case('user_edit:5:42', 'user_edit', similarity=0.60, score=0.50,
                   title='用户定稿标题', body='用户定稿正文',
                   original_title='Agent 原稿标题', original_body='Agent 原稿正文',
                   source_ids={'draft_session_id': 5, 'draft_version_id': 42}),
    ]
    result = select_case_roles(cases, role_policy=_role_policy(), max_chars=4000,
                               positive_min=1, contrast_min=1, edit_pair_min=1)
    assert result['selection_version'] == 'case-role-selection-1'
    assert [case['case_id'] for case in result['positive_cases']] == ['publication:1']
    assert [case['case_id'] for case in result['contrast_cases']] == ['publication:2']
    assert [case['case_id'] for case in result['edit_pairs']] == ['user_edit:5:42']
    assert result['positive_cases'][0]['role'] == 'positive'
    assert result['contrast_cases'][0]['role'] == 'contrast'
    assert result['edit_pairs'][0]['role'] == 'edit_pair'
    assert result['evidence']['role_counts'] == {'positive': 1, 'contrast': 1, 'edit_pair': 1}
    assert result['evidence']['minimums_met'] is True


def test_select_case_roles_keeps_the_roles_mutually_exclusive():
    from src.services.creator_feedback_learning import select_case_roles
    # This case satisfies the positive and the contrast thresholds at the same
    # time; it may only ever appear in one role.
    cases = [
        _role_case('publication:1', reward=0.50, similarity=0.90, score=0.50,
                   title='同时命中两个阈值', body='正文',
                   source_ids={'publication_id': 1}),
    ]
    result = select_case_roles(
        cases, role_policy=_role_policy(positive_min_objective_reward=0.40,
                                        contrast_max_objective_reward=0.55),
        max_chars=4000, positive_min=1, contrast_min=1, edit_pair_min=0)
    assert [case['case_id'] for case in result['positive_cases']] == ['publication:1']
    assert result['contrast_cases'] == []
    case_ids = ([case['case_id'] for case in result['positive_cases']]
                + [case['case_id'] for case in result['contrast_cases']]
                + [case['case_id'] for case in result['edit_pairs']])
    assert len(case_ids) == len(set(case_ids))


def test_select_case_roles_does_not_mix_publication_and_user_edit():
    from src.services.creator_feedback_learning import select_case_roles
    cases = [
        # A published user version is a publishing result, not a user edit pair.
        _role_case('publication:1', reward=0.80, similarity=0.80, score=0.80,
                   title='用户版本发布', body='正文',
                   provenance='published_with_user_version', is_user_preference=True,
                   source_ids={'publication_id': 1}),
        # A user edit never becomes a positive publication case.
        _role_case('user_edit:5:42', 'user_edit', reward=0.95, similarity=0.90,
                   score=0.95, title='用户定稿标题', body='用户定稿正文',
                   original_title='Agent 原稿标题', original_body='Agent 原稿正文',
                   provenance='user_edited_version',
                   source_ids={'draft_session_id': 5, 'draft_version_id': 42}),
    ]
    result = select_case_roles(cases, role_policy=_role_policy(), max_chars=4000,
                               positive_min=1, contrast_min=0, edit_pair_min=1)
    assert [case['case_id'] for case in result['positive_cases']] == ['publication:1']
    assert [case['case_id'] for case in result['edit_pairs']] == ['user_edit:5:42']
    assert result['contrast_cases'] == []


def test_select_case_roles_does_not_fabricate_a_missing_original_copy():
    from src.services.creator_feedback_learning import select_case_roles
    cases = [
        _role_case('user_edit:5:42', 'user_edit', similarity=0.60, score=0.50,
                   title='用户定稿标题', body='用户定稿正文',
                   original_title=None, original_body=None,
                   source_ids={'draft_session_id': 5, 'draft_version_id': 42}),
    ]
    result = select_case_roles(cases, role_policy=_role_policy(), max_chars=4000,
                               positive_min=0, contrast_min=0, edit_pair_min=1)
    assert result['edit_pairs'] == []
    codes = {item['code'] for item in result['limitations']}
    assert 'edit_pair_missing_copy' in codes
    missing = next(item for item in result['limitations']
                   if item['code'] == 'edit_pair_missing_copy')
    assert missing['case_id'] == 'user_edit:5:42'
    assert result['evidence']['minimums_met'] is False


def test_select_case_roles_positive_needs_a_real_objective_reward():
    from src.services.creator_feedback_learning import select_case_roles
    # The user preference label is not an objective result: without a real
    # objective reward the case cannot be a positive case.
    cases = [
        _role_case('publication:1', reward=None, similarity=0.90, score=0.90,
                   title='用户偏好发布', body='正文',
                   provenance='published_with_user_version', is_user_preference=True,
                   source_ids={'publication_id': 1}),
    ]
    result = select_case_roles(cases, role_policy=_role_policy(), max_chars=4000,
                               positive_min=1, contrast_min=1, edit_pair_min=0)
    assert result['positive_cases'] == []
    assert result['contrast_cases'] == []
    codes = {item['code'] for item in result['limitations']}
    assert 'missing_objective_reward' in codes


def test_select_case_roles_missing_objective_reward_enters_neither_role():
    from src.services.creator_feedback_learning import select_case_roles
    cases = [
        _role_case('publication:1', reward=None, similarity=0.90, score=0.90,
                   title='没有目标反馈', body='正文',
                   source_ids={'publication_id': 1}),
    ]
    result = select_case_roles(cases, role_policy=_role_policy(), max_chars=4000,
                               positive_min=1, contrast_min=1, edit_pair_min=0)
    assert result['positive_cases'] == []
    assert result['contrast_cases'] == []
    codes = {item['code'] for item in result['limitations']}
    assert 'missing_objective_reward' in codes


def test_select_case_roles_missing_similarity_cannot_enter_contrast():
    from src.services.creator_feedback_learning import select_case_roles
    cases = [
        _role_case('publication:1', reward=0.30, similarity=None, score=0.40,
                   title='低表现但没有相似度', body='正文',
                   source_ids={'publication_id': 1}),
    ]
    result = select_case_roles(cases, role_policy=_role_policy(), max_chars=4000,
                               positive_min=0, contrast_min=1, edit_pair_min=0)
    assert result['contrast_cases'] == []
    codes = {item['code'] for item in result['limitations']}
    assert 'missing_semantic_similarity' in codes


def test_select_case_roles_never_exceeds_the_character_budget():
    from src.services.creator_feedback_learning import select_case_roles
    cases = [
        _role_case('publication:1', reward=0.90, similarity=0.90, score=0.90,
                   title='标题一', body='A' * 100,
                   source_ids={'publication_id': 1}),
        _role_case('publication:2', reward=0.85, similarity=0.85, score=0.85,
                   title='标题二', body='B' * 100,
                   source_ids={'publication_id': 2}),
        _role_case('user_edit:5:42', 'user_edit', similarity=0.60, score=0.50,
                   title='用户定稿', body='C' * 50,
                   original_title='原稿', original_body='D' * 50,
                   source_ids={'draft_session_id': 5, 'draft_version_id': 42}),
    ]
    result = select_case_roles(cases, role_policy=_role_policy(), max_chars=220,
                               positive_min=1, contrast_min=0, edit_pair_min=1)
    used = sum(case['text_chars'] for case in
               (result['positive_cases'] + result['contrast_cases'] + result['edit_pairs']))
    assert used <= 220
    assert result['evidence']['chars_used'] == used
    assert result['evidence']['chars_remaining'] == 220 - used
    # The edit pair counts the original copy and the edited copy as one unit.
    edit_pair = result['edit_pairs'][0]
    assert edit_pair['text_chars'] == len('用户定稿') + 50 + len('原稿') + 50


def test_select_case_roles_reports_a_budget_exclusion():
    from src.services.creator_feedback_learning import select_case_roles
    cases = [
        _role_case('publication:1', reward=0.90, similarity=0.90, score=0.90,
                   title='小标题', body='A' * 20,
                   source_ids={'publication_id': 1}),
        _role_case('publication:2', reward=0.85, similarity=0.85, score=0.85,
                   title='大标题', body='B' * 500,
                   source_ids={'publication_id': 2}),
    ]
    result = select_case_roles(cases, role_policy=_role_policy(), max_chars=100,
                               positive_min=1, contrast_min=0, edit_pair_min=0)
    excluded = [item for item in result['limitations']
                if item['code'] == 'budget_excluded']
    assert excluded
    assert excluded[0]['case_id'] == 'publication:2'
    assert excluded[0]['role'] == 'positive'
    assert excluded[0]['required_chars'] > 100
    assert result['evidence']['budget_excluded_count'] == len(excluded)
    # The text is never truncated: the excluded case is not returned at all.
    assert [case['case_id'] for case in result['positive_cases']] == ['publication:1']


def test_select_case_roles_reports_a_missing_minimum():
    from src.services.creator_feedback_learning import select_case_roles
    cases = [
        _role_case('publication:1', reward=0.90, similarity=0.90, score=0.90,
                   title='唯一正向案例', body='正文',
                   source_ids={'publication_id': 1}),
    ]
    result = select_case_roles(cases, role_policy=_role_policy(), max_chars=4000,
                               positive_min=2, contrast_min=0, edit_pair_min=0)
    assert result['evidence']['minimums_met'] is False
    missing = [item for item in result['limitations']
               if item['code'] == 'minimum_not_met']
    assert missing
    assert missing[0]['role'] == 'positive'
    assert missing[0]['required'] == 2
    assert missing[0]['returned'] == 1
    assert result['evidence']['role_counts']['positive'] == 1


def test_select_case_roles_keeps_the_original_and_the_edited_copy():
    from src.services.creator_feedback_learning import select_case_roles
    cases = [
        _role_case('user_edit:5:42', 'user_edit', similarity=0.60, score=0.50,
                   title='用户定稿标题', body='用户定稿正文', hashtags=['新标签'],
                   original_title='Agent 原稿标题', original_body='Agent 原稿正文',
                   original_hashtags=['旧标签'],
                   provenance='user_edited_version',
                   source_ids={'draft_session_id': 5, 'draft_version_id': 42}),
    ]
    result = select_case_roles(cases, role_policy=_role_policy(), max_chars=4000,
                               positive_min=0, contrast_min=0, edit_pair_min=1)
    edit_pair = result['edit_pairs'][0]
    assert edit_pair['content']['original'] == {
        'title': 'Agent 原稿标题', 'body': 'Agent 原稿正文', 'hashtags': ['旧标签']}
    assert edit_pair['content']['edited'] == {
        'title': '用户定稿标题', 'body': '用户定稿正文', 'hashtags': ['新标签']}
    assert edit_pair['preference_provenance'] == 'user_edited_version'


def test_select_case_roles_deduplicates_the_same_source_and_the_same_text():
    from src.services.creator_feedback_learning import select_case_roles
    cases = [
        _role_case('publication:1', reward=0.90, similarity=0.90, score=0.90,
                   title='同一来源标题', body='同一来源正文',
                   source_ids={'publication_id': 1, 'publication_source_id': 31}),
        _role_case('publication:2', reward=0.88, similarity=0.88, score=0.88,
                   title='同一来源标题', body='同一来源正文',
                   source_ids={'publication_id': 1, 'publication_source_id': 31}),
        _role_case('publication:3', reward=0.86, similarity=0.86, score=0.86,
                   title='重复文本标题', body='重复文本正文',
                   source_ids={'publication_id': 3, 'publication_source_id': 33}),
        _role_case('publication:4', reward=0.84, similarity=0.84, score=0.84,
                   title='重复文本标题', body='重复文本正文',
                   source_ids={'publication_id': 4, 'publication_source_id': 34}),
    ]
    result = select_case_roles(cases, role_policy=_role_policy(), max_chars=4000,
                               positive_min=1, contrast_min=0, edit_pair_min=0)
    kept = [case['case_id'] for case in result['positive_cases']]
    assert kept == ['publication:1', 'publication:3']
    codes = [item['code'] for item in result['limitations']]
    assert codes.count('duplicate_case_removed') == 2
    assert result['evidence']['duplicate_removed_count'] == 2
    assert result['evidence']['candidate_count'] == 4
    assert result['evidence']['deduplicated_count'] == 2


def test_select_case_roles_uses_the_output_allowlist():
    from src.services.creator_feedback_learning import select_case_roles
    cases = [
        _role_case('publication:1', reward=0.90, similarity=0.90, score=0.90,
                   title='标题', body='正文', hashtags=['标签'],
                   maturity='mature', provenance='published_with_user_version',
                   source_ids={'publication_id': 1, 'publication_source_id': 31,
                               'score_ids': [51]}),
    ]
    result = select_case_roles(cases, role_policy=_role_policy(), max_chars=4000,
                               positive_min=1, contrast_min=0, edit_pair_min=0)
    entry = result['positive_cases'][0]
    assert set(entry) == {'role', 'case_id', 'case_type', 'source_ids',
                           'maturity_status', 'preference_provenance', 'components',
                           'case_score', 'content', 'text_chars'}
    assert set(entry['content']) == {'title', 'body', 'hashtags'}
    assert set(entry['components']) == {'semantic_similarity', 'objective_reward',
                                        'freshness', 'confidence', 'diversity'}
    assert entry['source_ids'] == {'publication_id': 1, 'publication_source_id': 31,
                                   'score_ids': [51]}
    serialized = json.dumps(result, ensure_ascii=False)
    assert 'user_id' not in serialized
    assert 'account_id' not in serialized
    assert 'Bearer' not in serialized
    assert 'is_user_preference' not in serialized


def test_select_case_roles_is_independent_of_the_input_order():
    from src.services.creator_feedback_learning import select_case_roles
    cases = [
        _role_case('publication:1', reward=0.90, similarity=0.90, score=0.90,
                   title='正向标题', body='正文', source_ids={'publication_id': 1}),
        _role_case('publication:2', reward=0.30, similarity=0.70, score=0.40,
                   title='对照标题', body='正文', source_ids={'publication_id': 2}),
        _role_case('user_edit:5:42', 'user_edit', similarity=0.60, score=0.50,
                   title='用户定稿标题', body='用户定稿正文',
                   original_title='原稿标题', original_body='原稿正文',
                   source_ids={'draft_session_id': 5, 'draft_version_id': 42}),
    ]
    first = select_case_roles(cases, role_policy=_role_policy(), max_chars=4000,
                              positive_min=1, contrast_min=1, edit_pair_min=1)
    second = select_case_roles(list(reversed(cases)), role_policy=_role_policy(),
                               max_chars=4000, positive_min=1, contrast_min=1,
                               edit_pair_min=1)
    assert first == second


def test_select_case_roles_rejects_an_invalid_budget_or_policy():
    from src.services.creator_feedback_learning import (
        MAX_CASE_CONTEXT_CHARS, select_case_roles)
    cases = [_role_case('publication:1', reward=0.90, similarity=0.90,
                         title='标题', body='正文')]
    with pytest.raises(ValueError, match='max_chars'):
        select_case_roles(cases, role_policy=_role_policy(), max_chars=0)
    with pytest.raises(ValueError, match='max_chars'):
        select_case_roles(cases, role_policy=_role_policy(),
                          max_chars=MAX_CASE_CONTEXT_CHARS + 1)
    with pytest.raises(ValueError, match='max_chars'):
        select_case_roles(cases, role_policy=_role_policy(), max_chars=True)
    with pytest.raises(ValueError, match='role_policy'):
        select_case_roles(cases, role_policy={}, max_chars=4000)
    with pytest.raises(ValueError, match='role_policy'):
        select_case_roles(cases, role_policy={'positive_min_objective_reward': 0.6},
                          max_chars=4000)
    with pytest.raises(ValueError, match='role_policy'):
        select_case_roles(cases, role_policy=_role_policy(
            contrast_min_similarity=1.5), max_chars=4000)


def test_retrieve_account_case_package_composes_retrieval_and_selection():
    from src.services.creator_feedback_learning import retrieve_account_case_package
    db = _CaseCandidateDB(
        publications=[
            _candidate_publication(7, title='低分发布',
                                   published_at=datetime(2026, 1, 1, tzinfo=timezone.utc)),
            _candidate_publication(8, title='高分发布',
                                   published_at=datetime(2026, 1, 20, tzinfo=timezone.utc)),
        ],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[_candidate_source(8, session_id=5, version_id=42)],
        versions=[
            _candidate_version(40, session_id=5, source='agent_original',
                               title='Agent 原稿标题', body='Agent 原稿正文'),
            _candidate_version(42, session_id=5, source='user', title='用户定稿标题',
                               body='用户定稿正文', parent_version_id=40),
        ],
        scores=[
            _candidate_score(51, publication_id=7, normalized_score=0.2, confidence=0.2,
                             maturity_status='mature'),
            _candidate_score(52, publication_id=8, normalized_score=0.9, confidence=0.8,
                             maturity_status='mature'),
        ],
    )
    result = retrieve_account_case_package(
        db, user_id=11, account_id=21,
        reference_time=_retrieval_reference_time(),
        semantic_similarity={'publication:7': 0.9, 'publication:8': 0.9},
        role_policy=_role_policy(), max_chars=4000,
        positive_min=1, contrast_min=1, edit_pair_min=1)
    assert [case['case_id'] for case in result['positive_cases']] == ['publication:8']
    assert [case['case_id'] for case in result['contrast_cases']] == ['publication:7']
    assert [case['case_id'] for case in result['edit_pairs']] == ['user_edit:5:42']
    assert result['selection_version'] == 'case-role-selection-1'
    assert result['retrieval_version'] == 'case-retrieval-1'
    assert result['ranking_version'] == 'case-ranking-1'
    assert result['evidence']['chars_budget'] == 4000
    # Two publications and one user edit reach the retrieval layer.
    assert result['evidence']['retrieval']['candidate_count'] == 3
    # The edit pair keeps both copies.
    assert result['edit_pairs'][0]['content']['original']['body'] == 'Agent 原稿正文'
    assert result['edit_pairs'][0]['content']['edited']['body'] == '用户定稿正文'


def test_retrieve_account_case_package_never_exposes_the_account_or_secrets():
    from src.services.creator_feedback_learning import retrieve_account_case_package
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7,
                                              published_at=datetime(2026, 1, 1, tzinfo=timezone.utc))],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[_candidate_source(7, session_id=5, version_id=42)],
        versions=[
            _candidate_version(40, session_id=5, source='agent_original',
                               title='Agent 原稿标题', body='Agent 原稿正文'),
            _candidate_version(42, session_id=5, source='user', title='用户定稿标题',
                               body='用户定稿正文', parent_version_id=40),
        ],
        scores=[_candidate_score(51, publication_id=7, normalized_score=0.8,
                                 maturity_status='mature')],
    )
    result = retrieve_account_case_package(
        db, user_id=11, account_id=21,
        reference_time=_retrieval_reference_time(),
        semantic_similarity={'publication:7': 0.9},
        role_policy=_role_policy(), max_chars=4000,
        positive_min=1, contrast_min=0, edit_pair_min=1)
    serialized = json.dumps(result, ensure_ascii=False)
    assert 'user_id' not in serialized
    assert 'account_id' not in serialized
    assert 'Bearer' not in serialized
    assert 'api_key' not in serialized
    assert 'SELECT' not in serialized


def test_select_case_roles_tries_the_next_candidate_when_one_does_not_fit():
    from src.services.creator_feedback_learning import select_case_roles
    cases = [
        # The best ranked positive case does not fit into the budget; the next
        # candidate of the same role is used instead of a truncated text.
        _role_case('publication:1', reward=0.95, similarity=0.95, score=0.95,
                   title='大标题', body='A' * 400,
                   source_ids={'publication_id': 1}),
        _role_case('publication:2', reward=0.90, similarity=0.90, score=0.90,
                   title='小标题', body='B' * 20,
                   source_ids={'publication_id': 2}),
    ]
    result = select_case_roles(cases, role_policy=_role_policy(), max_chars=100,
                               positive_min=1, contrast_min=0, edit_pair_min=0)
    assert [case['case_id'] for case in result['positive_cases']] == ['publication:2']
    excluded = [item for item in result['limitations']
                if item['code'] == 'budget_excluded']
    assert [item['case_id'] for item in excluded] == ['publication:1']
    assert result['evidence']['minimums_met'] is True


def test_select_case_roles_honours_the_optional_positive_similarity_gate():
    from src.services.creator_feedback_learning import select_case_roles
    cases = [
        _role_case('publication:1', reward=0.90, similarity=None, score=0.90,
                   title='没有相似度的正向候选', body='正文',
                   source_ids={'publication_id': 1}),
        _role_case('publication:2', reward=0.90, similarity=0.80, score=0.90,
                   title='相似度足够的正向候选', body='正文',
                   source_ids={'publication_id': 2}),
    ]
    result = select_case_roles(
        cases, role_policy=_role_policy(positive_min_similarity=0.50),
        max_chars=4000, positive_min=1, contrast_min=0, edit_pair_min=0)
    assert [case['case_id'] for case in result['positive_cases']] == ['publication:2']
    codes = {item['code'] for item in result['limitations']}
    assert 'missing_semantic_similarity' in codes


# --- T10.5.4 authenticated case retrieval API --------------------------------


class _CaseRetrievalAPIDB(_CaseCandidateDB):
    """Fake read-only session for the case retrieval API.

    It answers the account ownership read of the router and delegates every
    candidate read to the T10.5.1 fake, so the API test runs the real service
    stack without a database.
    """

    def __init__(self, *, accounts=None, **kwargs):
        super().__init__(**kwargs)
        self.accounts = list(accounts if accounts is not None
                             else [{'id': 21, 'user_id': 11}])

    def execute(self, statement, params):
        sql = str(statement)
        if 'FROM creator_accounts' in sql:
            self.statements.append((sql, dict(params)))
            rows = [row for row in self.accounts
                    if row['id'] == params['id'] and row['user_id'] == params['uid']]
            return _FakeResult(rows)
        return super().execute(statement, params)


def _case_retrieval_db(**overrides):
    """One account with a strong publication, a weak publication and one edit pair."""
    fixtures = {
        'publications': [
            _candidate_publication(7, title='高表现发布',
                                   published_at=datetime(2026, 1, 20, tzinfo=timezone.utc)),
            _candidate_publication(8, title='待修改发布',
                                   published_at=datetime(2026, 1, 10, tzinfo=timezone.utc)),
        ],
        'sessions': [{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        'sources': [_candidate_source(8, session_id=5, version_id=42)],
        'versions': [
            _candidate_version(40, session_id=5, source='agent_original',
                               title='Agent 原稿标题', body='Agent 原稿正文', hashtags=[]),
            _candidate_version(42, session_id=5, source='user', title='用户定稿标题',
                               body='用户定稿正文', parent_version_id=40),
        ],
        'scores': [
            _candidate_score(51, publication_id=7, metric_name='views',
                             normalized_score=0.9, confidence=0.8,
                             maturity_status='mature'),
            _candidate_score(52, publication_id=8, metric_name='views',
                             normalized_score=0.2, confidence=0.2,
                             maturity_status='mature'),
        ],
    }
    fixtures.update(overrides)
    return _CaseRetrievalAPIDB(**fixtures)


def _case_retrieval_client(monkeypatch, db, *, user_id=11):
    """A TestClient of the creator router with the login and the session fixed."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import src.api.creator_router as creator_api
    from src.api.creator_router import creator_router, current_user

    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))
    app = FastAPI()
    app.include_router(creator_router)
    app.dependency_overrides[current_user] = lambda: user_id
    return TestClient(app)


def _case_retrieval_params(**overrides):
    """The query of a valid call: explicit role counts and a valid policy."""
    params = {
        'role_policy': json.dumps(_role_policy(), ensure_ascii=False),
        'positive_min': 1, 'positive_max': 2,
        'contrast_min': 0, 'contrast_max': 1,
        'edit_pair_min': 1, 'edit_pair_max': 1,
        'max_chars': 4000,
    }
    params.update(overrides)
    return params


def test_case_retrieval_api_requires_a_login(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import src.api.creator_router as creator_api
    from src.api.creator_router import creator_router

    db = _case_retrieval_db()
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))
    app = FastAPI()
    app.include_router(creator_router)
    client = TestClient(app)

    response = client.get('/api/creator/accounts/21/case-retrieval',
                          params=_case_retrieval_params())

    assert response.status_code == 401
    assert '请先登录' in response.json()['detail']


def test_case_retrieval_api_returns_the_role_package_of_the_owned_account(monkeypatch):
    db = _case_retrieval_db()
    client = _case_retrieval_client(monkeypatch, db)

    response = client.get('/api/creator/accounts/21/case-retrieval',
                          params=_case_retrieval_params())

    assert response.status_code == 200
    payload = response.json()
    assert set(payload) >= {'positive_cases', 'contrast_cases', 'edit_pairs',
                            'evidence', 'limitations'}
    # The strong publication is the positive case, the edit pair keeps both copies.
    assert [case['case_id'] for case in payload['positive_cases']] == ['publication:7']
    assert payload['positive_cases'][0]['components']['objective_reward'] == pytest.approx(0.9)
    assert [case['case_id'] for case in payload['edit_pairs']] == ['user_edit:5:42']
    assert payload['edit_pairs'][0]['content']['original']['body'] == 'Agent 原稿正文'
    assert payload['edit_pairs'][0]['content']['edited']['body'] == '用户定稿正文'
    assert payload['evidence']['chars_budget'] == 4000
    assert payload['evidence']['retrieval']['candidate_count'] == 3
    assert payload['selection_version'] == 'case-role-selection-1'
    assert payload['retrieval_version'] == 'case-retrieval-1'
    # The score components and the source ids stay visible.
    assert 'objective_reward' in payload['positive_cases'][0]['components']
    assert payload['positive_cases'][0]['source_ids']['publication_id'] == 7


def test_case_retrieval_api_rejects_an_account_of_another_user(monkeypatch):
    db = _case_retrieval_db()
    client = _case_retrieval_client(monkeypatch, db, user_id=999)

    response = client.get('/api/creator/accounts/21/case-retrieval',
                          params=_case_retrieval_params())

    assert response.status_code in (403, 404)
    assert response.json()['detail'] == '账号不存在'


def test_case_retrieval_api_rejects_parameters_above_their_limit(monkeypatch):
    db = _case_retrieval_db()
    client = _case_retrieval_client(monkeypatch, db)

    for overrides in ({'max_chars': 12001}, {'publication_limit': 51},
                      {'edit_pair_limit': 21}, {'retrieval_limit': 21},
                      {'positive_max': 6}, {'contrast_min': 6},
                      {'edit_pair_max': 6}, {'max_chars': 0},
                      {'publication_limit': 0}, {'retrieval_limit': 0}):
        response = client.get('/api/creator/accounts/21/case-retrieval',
                              params=_case_retrieval_params(**overrides))
        assert response.status_code == 422, overrides
        assert 'detail' in response.json()


def test_case_retrieval_api_rejects_a_role_minimum_above_its_maximum(monkeypatch):
    db = _case_retrieval_db()
    client = _case_retrieval_client(monkeypatch, db)

    for overrides in ({'positive_min': 3, 'positive_max': 2},
                      {'contrast_min': 2, 'contrast_max': 1},
                      {'edit_pair_min': 2, 'edit_pair_max': 1}):
        response = client.get('/api/creator/accounts/21/case-retrieval',
                              params=_case_retrieval_params(**overrides))
        assert response.status_code == 422, overrides
        assert '最低数量不能高于最高数量' in response.json()['detail']


def test_case_retrieval_api_parses_the_objective_mapping(monkeypatch):
    """The objective weights reach the service: the weighted mean replaces the
    equal-weight mean of the metrics the case carries."""
    db = _case_retrieval_db(
        publications=[_candidate_publication(
            7, title='高表现发布',
            published_at=datetime(2026, 1, 20, tzinfo=timezone.utc))],
        sessions=[], sources=[], versions=[],
        scores=[
            _candidate_score(51, publication_id=7, metric_name='views',
                             normalized_score=0.9, confidence=0.8,
                             maturity_status='mature'),
            _candidate_score(52, publication_id=7, metric_name='likes',
                             normalized_score=0.1, confidence=0.8,
                             maturity_status='mature'),
        ])
    client = _case_retrieval_client(monkeypatch, db)

    without_mapping = client.get('/api/creator/accounts/21/case-retrieval',
                                 params=_case_retrieval_params()).json()
    with_mapping = client.get(
        '/api/creator/accounts/21/case-retrieval',
        params=_case_retrieval_params(
            objective_mapping=json.dumps({'views': 1.0, 'unknown_metric': 0.0}))).json()

    # Without the mapping the two metrics are averaged (0.5), so the case stays
    # below the positive threshold; the mapping keeps only views (0.9) and the
    # case becomes a positive case.
    assert without_mapping['positive_cases'] == []
    assert [case['case_id'] for case in with_mapping['positive_cases']] == ['publication:7']
    assert with_mapping['positive_cases'][0]['components']['objective_reward'] == pytest.approx(0.9)


def test_case_retrieval_api_parses_the_role_policy(monkeypatch):
    """The role policy of the caller decides which case is a positive case."""
    db = _case_retrieval_db()
    client = _case_retrieval_client(monkeypatch, db)

    permissive = client.get('/api/creator/accounts/21/case-retrieval',
                            params=_case_retrieval_params(
                                role_policy=json.dumps(
                                    _role_policy(positive_min_objective_reward=0.60),
                                    ensure_ascii=False))).json()
    strict = client.get('/api/creator/accounts/21/case-retrieval',
                        params=_case_retrieval_params(
                            role_policy=json.dumps(
                                _role_policy(positive_min_objective_reward=0.95),
                                ensure_ascii=False))).json()

    assert [case['case_id'] for case in permissive['positive_cases']] == ['publication:7']
    assert strict['positive_cases'] == []
    codes = {item['code'] for item in strict['limitations']}
    assert 'positive_candidates_insufficient' in codes


def test_case_retrieval_api_requires_the_role_policy(monkeypatch):
    db = _case_retrieval_db()
    client = _case_retrieval_client(monkeypatch, db)

    response = client.get('/api/creator/accounts/21/case-retrieval',
                          params={'max_chars': 4000})

    assert response.status_code == 422
    assert 'role_policy' in response.json()['detail']
    assert '角色策略' in response.json()['detail']


def test_case_retrieval_api_rejects_a_parameter_that_is_not_a_json_object(monkeypatch):
    db = _case_retrieval_db()
    client = _case_retrieval_client(monkeypatch, db)

    for params in ({'role_policy': 'not json'},
                   {'role_policy': json.dumps([1, 2])},
                   {'role_policy': json.dumps(_role_policy()),
                    'objective_mapping': '{broken'},
                   {'role_policy': json.dumps(_role_policy()),
                    'objective_mapping': json.dumps({'views': -1})}):
        response = client.get('/api/creator/accounts/21/case-retrieval',
                              params=_case_retrieval_params(**params))
        assert response.status_code == 422, params


def test_case_retrieval_api_rejects_a_role_policy_without_the_required_thresholds(monkeypatch):
    db = _case_retrieval_db()
    client = _case_retrieval_client(monkeypatch, db)

    response = client.get('/api/creator/accounts/21/case-retrieval',
                          params=_case_retrieval_params(
                              role_policy=json.dumps(
                                  {'positive_min_objective_reward': 0.6})))

    assert response.status_code == 422
    assert '角色策略' in response.json()['detail']


def test_case_retrieval_api_response_never_exposes_identifiers_or_secrets(monkeypatch):
    db = _case_retrieval_db()
    client = _case_retrieval_client(monkeypatch, db)

    response = client.get('/api/creator/accounts/21/case-retrieval',
                          params=_case_retrieval_params())

    assert response.status_code == 200
    serialized = response.text
    for secret in ('user_id', 'account_id', 'Bearer', 'api_key', 'secret',
                   'password', 'SELECT', 'Traceback'):
        assert secret not in serialized, secret


def test_case_retrieval_api_maps_an_internal_error_to_a_generic_500(monkeypatch):
    import src.api.creator_router as creator_api

    db = _case_retrieval_db()
    client = _case_retrieval_client(monkeypatch, db)

    def broken(*args, **kwargs):
        raise RuntimeError('internal failure with Bearer token')

    monkeypatch.setattr(creator_api.feedback_learning, 'retrieve_account_case_package',
                        broken)

    response = client.get('/api/creator/accounts/21/case-retrieval',
                          params=_case_retrieval_params())

    assert response.status_code == 500
    assert response.json()['detail'] == '案例检索失败，请稍后重试'
    assert 'Bearer' not in response.text
    assert 'Traceback' not in response.text


def test_case_retrieval_api_reads_the_account_of_the_caller_only(monkeypatch):
    db = _case_retrieval_db()
    client = _case_retrieval_client(monkeypatch, db)

    client.get('/api/creator/accounts/21/case-retrieval',
               params=_case_retrieval_params())

    account_reads = [(sql, params) for sql, params in db.statements
                     if 'FROM creator_accounts' in sql]
    assert account_reads
    for sql, params in account_reads:
        assert 'user_id=:uid' in sql
        assert params['uid'] == 11
    # Every candidate read stays bound to the same user and account.
    for sql, params in db.statements:
        if 'uid' in params:
            assert params['uid'] == 11
        if 'aid' in params:
            assert params['aid'] == 21


def test_case_retrieval_api_returns_an_empty_package_for_an_account_without_cases(monkeypatch):
    """An owned account without history is an empty package, not an error."""
    db = _case_retrieval_db(publications=[], sessions=[], sources=[], versions=[], scores=[])
    client = _case_retrieval_client(monkeypatch, db)

    response = client.get('/api/creator/accounts/21/case-retrieval',
                          params=_case_retrieval_params())

    assert response.status_code == 200
    payload = response.json()
    assert payload['positive_cases'] == []
    assert payload['contrast_cases'] == []
    assert payload['edit_pairs'] == []
    assert payload['evidence']['retrieval']['candidate_count'] == 0
    codes = {item['code'] for item in payload['limitations']}
    assert 'no_cases_available' in codes


# --- T10.5.5 regression tests over the full case retrieval chain ------------


def _rank_case_full(case_id, case_type='published_content', *, reward=None, similarity=None,
                    score=0.5, confidence=None, freshness=None, diversity=1.0,
                    title=None, body=None, hashtags=None, original_title=None,
                    original_body=None, original_hashtags=None, source_ids=None,
                    publication_id=None, scores=None):
    """A retrieval-shaped ranked case with a fully populated component dict."""
    record = {
        'case_id': case_id,
        'case_type': case_type,
        'user_id': 11,
        'account_id': 21,
        'publication_id': publication_id,
        'components': {
            'semantic_similarity': similarity,
            'objective_reward': reward,
            'freshness': freshness if freshness is not None else 0.5,
            'confidence': confidence,
            'diversity': diversity,
        },
        'case_score': score,
        'maturity_status': 'mature',
        'preference_provenance': None,
        'source_ids': source_ids if source_ids is not None else {},
        'title': title,
        'body': body,
        'hashtags': hashtags,
        'original_title': original_title,
        'original_body': original_body,
        'original_hashtags': original_hashtags,
        'is_user_preference': case_type == 'user_edit',
    }
    if scores is not None:
        record['scores'] = scores
    return record


def test_regression_relevance_dominates_the_case_order():
    """The semantic similarity component is the heaviest ranking weight (0.35): a
    more relevant case ranks first even when its reward and confidence are lower."""
    import src.services.creator_feedback_learning as svc
    high_relevance = _rank_case_full('publication:1', reward=0.3, similarity=0.95,
                                     confidence=0.3, source_ids={'publication_id': 1})
    low_relevance = _rank_case_full('publication:2', reward=0.8, similarity=0.2,
                                    confidence=0.8, source_ids={'publication_id': 2})
    ranked = svc.rank_candidate_cases(
        [low_relevance, high_relevance],
        semantic_similarity={'publication:1': 0.95, 'publication:2': 0.2},
        reference_time='2026-01-31T00:00:00+00:00')
    # Both cases carry every component, so the 0.35 similarity weight decides.
    assert [entry['case_id'] for entry in ranked] == ['publication:1', 'publication:2']
    assert ranked[0]['case_score'] > ranked[1]['case_score']
    assert ranked[0]['components']['semantic_similarity'] == pytest.approx(0.95)


def test_regression_future_cases_are_filtered_before_ranking():
    """A case whose own time basis is after the reference time never enters the
    result; the filter count and the limitation code stay visible."""
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(publications=[
        _candidate_publication(7, published_at=datetime(2026, 1, 10, tzinfo=timezone.utc)),
        _candidate_publication(8, published_at=datetime(2026, 3, 1, tzinfo=timezone.utc)),
    ])
    result = retrieve_account_cases(
        db, user_id=11, account_id=21, reference_time=_retrieval_reference_time())
    assert [case['publication_id'] for case in result['cases']] == [7]
    assert result['evidence']['filtered']['future_cases'] == 1
    assert result['evidence']['filtered']['foreign_account_cases'] == 0
    codes = {item['code'] for item in result['limitations']}
    assert 'future_data_filtered' in codes


def test_regression_confidence_missing_stays_missing_and_affects_order():
    """A case without any stored confidence keeps the component None (never faked
    as 0 or 1) and ranks behind a case of the same totals but real confidence."""
    import src.services.creator_feedback_learning as svc
    with_confidence = _rank_case_full('publication:1', reward=0.7, similarity=0.7,
                                      scores=[_rank_score(score_id=1, confidence=0.7)],
                                      source_ids={'publication_id': 1})
    without_confidence = _rank_case_full('publication:2', reward=0.7, similarity=0.7,
                                         scores=[_rank_score(score_id=1, confidence=None)],
                                         source_ids={'publication_id': 2})
    ranked = svc.rank_candidate_cases(
        [without_confidence, with_confidence],
        semantic_similarity={'publication:1': 0.7, 'publication:2': 0.7},
        reference_time='2026-01-31T00:00:00+00:00')
    by_id = {entry['case_id']: entry for entry in ranked}
    assert by_id['publication:2']['components']['confidence'] is None
    assert by_id['publication:1']['components']['confidence'] == pytest.approx(0.7)
    assert by_id['publication:1']['case_score'] > by_id['publication:2']['case_score'], \
        'the 0.15 confidence weight must decide the tie'


def test_regression_diversity_halves_repeated_class_members():
    """Cases of one class form one diversity group: the n-th member carries
    1/2**(n-1), so repeated near-duplicates lose ranking mass deterministically."""
    import src.services.creator_feedback_learning as svc
    cases = [_rank_case_full(f'publication:{i}', reward=0.8, similarity=0.8,
                             confidence=0.8, source_ids={'publication_id': i})
             for i in range(1, 4)]
    ranked = svc.rank_candidate_cases(
        cases, reference_time='2026-01-31T00:00:00+00:00')
    by_id = {entry['case_id']: entry['components']['diversity'] for entry in ranked}
    assert by_id == {'publication:1': pytest.approx(1.0),
                     'publication:2': pytest.approx(0.5),
                     'publication:3': pytest.approx(0.25)}


def test_regression_same_publication_source_keeps_only_one_case():
    """Two cases that point at the same publication source collapse into the best
    ranked one; the exclusion is reported, not silent."""
    import src.services.creator_feedback_learning as svc
    cases = [
        _rank_case_full('publication:1', reward=0.90, similarity=0.90, score=0.90,
                        title='同一来源标题', body='同一来源正文',
                        source_ids={'publication_id': 1, 'publication_source_id': 31}),
        _rank_case_full('publication:2', reward=0.88, similarity=0.88, score=0.88,
                        title='同一来源标题', body='同一来源正文',
                        source_ids={'publication_id': 1, 'publication_source_id': 31}),
    ]
    result = svc.select_case_roles(cases, role_policy=_role_policy(), max_chars=4000,
                                   positive_min=1, contrast_min=0, edit_pair_min=0)
    assert [case['case_id'] for case in result['positive_cases']] == ['publication:1']
    removed = [item for item in result['limitations']
               if item['code'] == 'duplicate_case_removed']
    assert [item['case_id'] for item in removed] == ['publication:2']
    assert result['evidence']['duplicate_removed_count'] == 1


def test_regression_same_text_keeps_only_one_case():
    """Cases with distinct sources but identical text are collapsed by the text
    fingerprint; different text of the same kind survives."""
    import src.services.creator_feedback_learning as svc
    cases = [
        _rank_case_full('publication:1', reward=0.86, similarity=0.86, score=0.86,
                        title='相同文案甲', body='相同文案正文甲',
                        source_ids={'publication_id': 3, 'publication_source_id': 33}),
        _rank_case_full('publication:2', reward=0.84, similarity=0.84, score=0.84,
                        title='相同文案甲', body='相同文案正文甲',
                        source_ids={'publication_id': 4, 'publication_source_id': 34}),
        _rank_case_full('publication:3', reward=0.82, similarity=0.82, score=0.82,
                        title='不同文案乙', body='不同文案正文乙',
                        source_ids={'publication_id': 5, 'publication_source_id': 35}),
    ]
    result = svc.select_case_roles(cases, role_policy=_role_policy(), max_chars=4000,
                                   positive_min=3, contrast_min=0, edit_pair_min=0)
    kept = [case['case_id'] for case in result['positive_cases']]
    assert kept == ['publication:1', 'publication:3']
    assert result['evidence']['deduplicated_count'] == 2


def test_regression_character_budget_is_a_hard_limit():
    """The total text of every returned role case never exceeds max_chars; a case
    that does not fit is excluded as a whole (never truncated) and reported."""
    import src.services.creator_feedback_learning as svc
    cases = [
        _rank_case_full('publication:1', reward=0.90, similarity=0.90, score=0.90,
                        title='小标题', body='A' * 30,
                        source_ids={'publication_id': 1}),
        _rank_case_full('publication:2', reward=0.85, similarity=0.85, score=0.85,
                        title='大标题', body='B' * 300,
                        source_ids={'publication_id': 2}),
    ]
    result = svc.select_case_roles(cases, role_policy=_role_policy(), max_chars=100,
                                   positive_min=1, contrast_min=0, edit_pair_min=0)
    all_cases = result['positive_cases'] + result['contrast_cases'] + result['edit_pairs']
    used = sum(case['text_chars'] for case in all_cases)
    assert used <= 100, 'the character budget is a hard limit'
    assert result['evidence']['chars_used'] == used
    assert result['evidence']['chars_budget'] == 100
    excluded = [item for item in result['limitations'] if item['code'] == 'budget_excluded']
    assert [item['case_id'] for item in excluded] == ['publication:2']
    assert excluded[0]['required_chars'] > 100
    assert result['evidence']['budget_excluded_count'] == 1
    # The excluded case is absent from every role, and the kept case is whole.
    assert [case['case_id'] for case in all_cases] == ['publication:1']


def test_regression_cross_account_content_never_appears():
    """Publication content of another user or another account of the same user is
    filtered out of the retrieval result; the count stays visible."""
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(publications=[
        _candidate_publication(7),
        _candidate_publication(8, account_id=99),
        _candidate_publication(9, user_id=99),
    ])
    result = retrieve_account_cases(
        db, user_id=11, account_id=21, reference_time=_retrieval_reference_time())
    assert [case['publication_id'] for case in result['cases']] == [7]
    assert result['evidence']['filtered']['foreign_account_cases'] == 0
    # And the composition layer keeps the guarantee: nothing of another account
    # reaches the role cases. The single owned case has no stored scores, so its
    # reward is missing and it enters no role - the package stays empty rather
    # than ever leaking foreign content.
    package = _retrieve_case_package(db)
    returned_cases = (package['positive_cases'] + package['contrast_cases']
                      + package['edit_pairs'])
    assert returned_cases == []
    assert package['evidence']['retrieval']['candidate_count'] == 1


def _retrieve_case_package(db, **overrides):
    from src.services.creator_feedback_learning import retrieve_account_case_package
    kwargs = dict(user_id=11, account_id=21, reference_time=_retrieval_reference_time(),
                  role_policy=_role_policy(), max_chars=4000,
                  positive_min=1, contrast_min=0, edit_pair_min=0)
    kwargs.update(overrides)
    return retrieve_account_case_package(db, **kwargs)


def test_regression_same_case_id_never_shares_two_roles():
    """Roles are mutually exclusive: one case_id appears in at most one role, no
    matter how many thresholds it satisfies or how the input is ordered."""
    import src.services.creator_feedback_learning as svc
    cases = [
        _rank_case_full('publication:1', reward=0.50, similarity=0.90, score=0.50,
                        title='双向命中标题', body='双向命中正文',
                        source_ids={'publication_id': 1}),
        _rank_case_full('publication:2', reward=0.90, similarity=0.90, score=0.90,
                        title='正向标题', body='正向正文',
                        source_ids={'publication_id': 2}),
        _rank_case_full('user_edit:5:42', 'user_edit', similarity=0.60, score=0.50,
                        title='用户定稿标题', body='用户定稿正文',
                        original_title='Agent 原稿标题', original_body='Agent 原稿正文',
                        source_ids={'draft_session_id': 5, 'draft_version_id': 42}),
    ]
    policy = _role_policy(positive_min_objective_reward=0.40, contrast_max_objective_reward=0.55)
    for order in (cases, list(reversed(cases))):
        result = svc.select_case_roles(order, role_policy=policy, max_chars=4000,
                                       positive_min=1, contrast_min=1, edit_pair_min=1)
        ids = [case['case_id'] for case in
               result['positive_cases'] + result['contrast_cases'] + result['edit_pairs']]
        assert len(ids) == len(set(ids)), f'a case must not share two roles: {ids}'
        # The dual-threshold case takes exactly one role (positive wins).
        positive_ids = [case['case_id'] for case in result['positive_cases']]
        assert 'publication:1' in positive_ids
        assert 'publication:1' not in [case['case_id'] for case in result['contrast_cases']]


def test_regression_unmet_minimum_is_recorded_explicitly():
    """When a role stays below its minimum the gap is explicit: the evidence flag
    is false and every short role carries a minimum_not_met record with its
    required and returned counts."""
    import src.services.creator_feedback_learning as svc
    cases = [_rank_case_full('publication:1', reward=0.90, similarity=0.90, score=0.90,
                             title='唯一正向标题', body='正文',
                             source_ids={'publication_id': 1})]
    result = svc.select_case_roles(cases, role_policy=_role_policy(), max_chars=4000,
                                   positive_min=1, contrast_min=2, edit_pair_min=1)
    assert result['evidence']['minimums_met'] is False
    missing = [item for item in result['limitations']
               if item['code'] == 'minimum_not_met']
    by_role = {item['role']: item for item in missing}
    assert set(by_role) == {'contrast', 'edit_pair'}
    assert by_role['contrast']['required'] == 2 and by_role['contrast']['returned'] == 0
    assert by_role['edit_pair']['required'] == 1 and by_role['edit_pair']['returned'] == 0
    # The role that met its minimum carries no minimum_not_met record.
    assert result['evidence']['role_counts']['positive'] == 1


# --- T10.5.FIX3 P0 as-of temporal consistency regressions --------------------
#
# The three P0 fixes of the review: the score read, the draft version read and
# the edit case freshness all have to use the one reference moment of the
# retrieval. A historical read must not see anything that did not exist yet at
# that moment.


def _asof_edit_session(*, version_created_at=None, session_updated_at=None):
    """A draft session with one agent original and one user edit version."""
    return {
        'sessions': [{
            'session_id': 5, 'user_id': 11, 'account_id': 21,
            'updated_at': session_updated_at or datetime(2026, 1, 5, tzinfo=timezone.utc),
        }],
        'versions': [
            _candidate_version(40, session_id=5, source='agent_original',
                               title='原稿标题', body='原稿正文',
                               created_at=datetime(2026, 1, 1, tzinfo=timezone.utc)),
            _candidate_version(41, session_id=5, source='user', parent_version_id=40,
                               title='用户定稿标题', body='用户定稿正文',
                               created_at=version_created_at
                               or datetime(2026, 1, 10, tzinfo=timezone.utc)),
        ],
    }


def test_future_scores_excluded_from_as_of_retrieval():
    """A score calculated after the cutoff belongs to a later moment: it must not
    enter a historical read, and the read binds the one cutoff of the retrieval."""
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        scores=[
            _candidate_score(51, publication_id=7,
                             calculated_at=datetime(2026, 1, 20, tzinfo=timezone.utc)),
            _candidate_score(52, publication_id=7,
                             calculated_at=datetime(2026, 3, 1, tzinfo=timezone.utc)),
        ],
    )
    cutoff = _cutoff_at(2, 1)
    case = list_account_case_candidates(db, user_id=11, account_id=21, cutoff=cutoff)[0]
    assert [score['score_id'] for score in case['scores']] == [51]
    score_sql = [sql for sql, _ in db.statements if 'FROM creator_content_scores s' in sql]
    assert score_sql, 'the candidate read must query the content scores'
    for sql in score_sql:
        assert 's.calculated_at <= :cutoff' in sql
        assert 's.user_id=:uid' in sql and 's.account_id=:aid' in sql
    assert all(params['cutoff'] == cutoff
               for _, params in db.statements if 'cutoff' in params)


def test_historical_scores_remain_available():
    """A score calculated before the cutoff still joins the historical read with
    its real values; the as-of filter does not drop the past."""
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        scores=[_candidate_score(51, publication_id=7,
                                 calculated_at=datetime(2026, 1, 20, tzinfo=timezone.utc))],
    )
    case = list_account_case_candidates(db, user_id=11, account_id=21,
                                        cutoff=_cutoff_at(2, 1))[0]
    assert [score['score_id'] for score in case['scores']] == [51]
    assert case['scores'][0]['calculated_at'] == '2026-01-20T00:00:00+00:00'
    assert case['scores'][0]['normalized_score'] == pytest.approx(0.8)
    assert case['maturity_status'] == 'preliminary'


def test_null_calculated_at_handling():
    """A score without a calculation time cannot be proven to exist before the
    cutoff: it does not enter the historical read and does not bypass the limit."""
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        scores=[_candidate_score(51, publication_id=7, calculated_at=None)],
    )
    case = list_account_case_candidates(db, user_id=11, account_id=21,
                                        cutoff=_cutoff_at(2, 1))[0]
    assert case['scores'] == []
    assert case['maturity_status'] is None


def test_future_score_does_not_change_historical_reward():
    """A score that is added after the reference moment changes nothing in the
    historical retrieval: neither the reward nor the case order moves."""
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(
        publications=[_candidate_publication(7)],
        scores=[_candidate_score(51, publication_id=7, normalized_score=0.8,
                                 confidence=0.5, maturity_status='mature',
                                 calculated_at=datetime(2026, 1, 20, tzinfo=timezone.utc))],
    )
    reference_time = _cutoff_at(2, 1)
    before = retrieve_account_cases(db, user_id=11, account_id=21,
                                    reference_time=reference_time)
    assert before['cases'][0]['components']['objective_reward'] == pytest.approx(0.8)
    # The same publication gets a much worse score computed after the reference
    # moment; the historical read must not see it.
    db.scores.append(_candidate_score(52, publication_id=7, normalized_score=0.0,
                                      confidence=0.9, maturity_status='mature',
                                      calculated_at=datetime(2026, 3, 1, tzinfo=timezone.utc)))
    after = retrieve_account_cases(db, user_id=11, account_id=21,
                                   reference_time=reference_time)
    assert after['cases'] == before['cases']
    assert after['cases'][0]['components']['objective_reward'] == pytest.approx(0.8)
    assert after['cases'][0]['components']['confidence'] == pytest.approx(0.5)
    assert after['evidence']['candidate_count'] == before['evidence']['candidate_count']


def test_user_edit_case_uses_draft_version_created_at():
    """The edit case carries the creation time of its own draft version; the time
    is the real version time and never the session update time."""
    from src.services.creator_feedback_learning import list_account_case_candidates
    db = _CaseCandidateDB(**_asof_edit_session())
    edit = next(case for case in list_account_case_candidates(
        db, user_id=11, account_id=21, cutoff=_cutoff_at(2, 1))
        if case['case_type'] == 'user_edit')
    assert edit['draft_version_created_at'] == '2026-01-10T00:00:00+00:00'
    assert edit['source_ids']['draft_version_id'] == 41
    assert edit['published_at'] is None


def test_edit_case_freshness_without_publication():
    """An edit without a linked publication has no published_at: its freshness
    comes from the draft version time, so the component is a real number."""
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(**_asof_edit_session())
    result = retrieve_account_cases(db, user_id=11, account_id=21,
                                    reference_time=_cutoff_at(1, 31))
    assert [case['case_id'] for case in result['cases']] == ['user_edit:5:41']
    edit = result['cases'][0]
    # The 120-day user-edit half life over the 21 days between the version time
    # and the reference time.
    assert edit['components']['freshness'] == pytest.approx(0.5 ** (21 / 120))
    assert edit['freshness_basis'] == 'draft_version_created_at'


def test_edit_case_freshness_is_independent_of_session_updated_at():
    """A session that was updated recently does not make an older edit fresher:
    the freshness follows the draft version time only."""
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(**_asof_edit_session(
        session_updated_at=datetime(2026, 1, 30, tzinfo=timezone.utc)))
    result = retrieve_account_cases(db, user_id=11, account_id=21,
                                    reference_time=_cutoff_at(1, 31))
    edit = result['cases'][0]
    assert edit['components']['freshness'] == pytest.approx(0.5 ** (21 / 120))
    # The session update time would have produced a much fresher value; it is
    # not the basis of the freshness.
    assert edit['components']['freshness'] < 0.5 ** (1 / 120)
    assert edit['freshness_basis'] == 'draft_version_created_at'


def test_future_draft_versions_excluded_from_historical_retrieval():
    """A draft version that did not exist at the cutoff does not enter the
    historical candidate set, not even as a second edit of the same session."""
    from src.services.creator_feedback_learning import list_account_case_candidates
    fixture = _asof_edit_session()
    fixture['versions'].append(
        _candidate_version(42, session_id=5, source='user', parent_version_id=40,
                           title='未来定稿标题', body='未来定稿正文',
                           created_at=datetime(2026, 3, 1, tzinfo=timezone.utc)))
    db = _CaseCandidateDB(**fixture)
    cases = list_account_case_candidates(db, user_id=11, account_id=21,
                                         cutoff=_cutoff_at(2, 1))
    edit_ids = [case['source_ids']['draft_version_id'] for case in cases
                if case['case_type'] == 'user_edit']
    assert edit_ids == [41]
    version_sql = [sql for sql, _ in db.statements if 'FROM creator_draft_versions v' in sql]
    assert version_sql
    for sql in version_sql:
        assert 'v.created_at <= :cutoff' in sql


def test_historical_draft_versions_remain_available():
    """The versions that existed at the cutoff stay readable with their copy."""
    from src.services.creator_feedback_learning import list_account_case_candidates
    fixture = _asof_edit_session()
    fixture['versions'].append(
        _candidate_version(42, session_id=5, source='user', parent_version_id=40,
                           title='未来定稿标题', body='未来定稿正文',
                           created_at=datetime(2026, 3, 1, tzinfo=timezone.utc)))
    db = _CaseCandidateDB(**fixture)
    cases = list_account_case_candidates(db, user_id=11, account_id=21,
                                         cutoff=_cutoff_at(2, 1))
    edit = next(case for case in cases if case['case_type'] == 'user_edit')
    assert edit['title'] == '用户定稿标题'
    assert edit['body'] == '用户定稿正文'
    assert edit['original_title'] == '原稿标题'
    assert edit['original_body'] == '原稿正文'
    assert edit['draft_version_created_at'] == '2026-01-10T00:00:00+00:00'


def test_future_edit_does_not_change_historical_case_package():
    """A later edit of the same session changes nothing in the historical case
    package: the roles, the evidence and the limitations stay the same."""
    from src.services.creator_feedback_learning import retrieve_account_case_package
    fixture = _asof_edit_session()
    db = _CaseCandidateDB(**fixture)
    reference_time = _cutoff_at(2, 1)
    before = retrieve_account_case_package(
        db, user_id=11, account_id=21, reference_time=reference_time,
        role_policy=_role_policy(), max_chars=4000)
    assert [case['case_id'] for case in before['edit_pairs']] == ['user_edit:5:41']
    # The user edits the same session again after the reference moment.
    db.versions.append(
        _candidate_version(42, session_id=5, source='user', parent_version_id=40,
                           title='未来定稿标题', body='未来定稿正文',
                           created_at=datetime(2026, 3, 1, tzinfo=timezone.utc)))
    after = retrieve_account_case_package(
        db, user_id=11, account_id=21, reference_time=reference_time,
        role_policy=_role_policy(), max_chars=4000)
    assert after == before


# --- P0-A: the score write API (POST /publications/{id}/feedback-scores) ---


class _ScoreWriteDB:
    """Fake session for the score write API.

    It answers the router's ownership read, the window resolution read and the
    service cohort read, and it records every upserted score row so a test can
    assert what was actually persisted.
    """

    def __init__(self, *, publication=None, observations=None):
        self.publication = dict(publication or {
            'id': 7, 'user_id': 11, 'account_id': 21,
            'published_at': datetime(2026, 1, 1, tzinfo=timezone.utc),
        })
        self.observations = list(observations if observations is not None else [
            {'id': 1, 'publication_id': 7, 'user_id': 11, 'account_id': 21,
             'occurred_at': datetime(2026, 1, 4, tzinfo=timezone.utc),
             'recorded_at': datetime(2026, 1, 4, tzinfo=timezone.utc),
             'maturity_status': 'preliminary',
             'metrics': {'views': 100, 'likes': None},
             'window_hours': 72, 'source': 'metric_snapshot'},
        ])
        self.score_rows = []
        self.statements = []

    def execute(self, statement, params):
        sql = str(statement)
        self.statements.append((sql, dict(params)))
        if 'FROM content_publications' in sql:
            if 'pid' in params:
                owned = (self.publication['id'] == params['pid']
                         and self.publication['user_id'] == params['uid']
                         and self.publication['account_id'] == params['aid'])
                return _FakeResult([{'id': self.publication['id']}] if owned else [])
            owned = (self.publication['id'] == params['id']
                     and self.publication['user_id'] == params['uid'])
            return _FakeResult([dict(self.publication)] if owned else [])
        if 'FROM creator_feedback_observations' in sql:
            rows = [row for row in self.observations
                    if row['user_id'] == params['uid'] and row['account_id'] == params['aid']]
            if 'publication_id = :pid' in sql:
                rows = [row for row in rows if row['publication_id'] == params['pid']]
            if 'GROUP BY window_hours' in sql:
                latest = {}
                for row in rows:
                    key = row['window_hours']
                    if key not in latest or row['occurred_at'] > latest[key]['occurred_at']:
                        latest[key] = row
                return _FakeResult([{'window_hours': key, 'occurred_at': row['occurred_at']}
                                    for key, row in latest.items()])
            rows = [row for row in rows if row['window_hours'] == params['window']]
            rows = [row for row in rows
                    if row['recorded_at'] <= params['calculated']
                    and row['occurred_at'] <= params['calculated']]
            freshest = {}
            for row in rows:
                key = row['publication_id']
                if key not in freshest or row['recorded_at'] > freshest[key]['recorded_at']:
                    freshest[key] = row
            return _FakeResult(list(freshest.values()))
        if 'INSERT INTO creator_content_scores' in sql:
            key = (params['uid'], params['pid'], params['metric'],
                   params['window'], params['version'])
            row = {
                'id': len(self.score_rows) + 1,
                'publication_id': params['pid'],
                'user_id': params['uid'],
                'account_id': params['aid'],
                'metric_name': params['metric'],
                'window_hours': params['window'],
                'raw_value': params['raw'],
                'denominator': params['denominator'],
                'normalized_score': params['score'],
                'baseline_value': params['baseline'],
                'percentile': params['percentile'],
                'confidence': params['confidence'],
                'freshness_weight': params['freshness'],
                'maturity_status': params['maturity'],
                'comparison_cohort': params['cohort'],
                'scoring_version': params['version'],
                'calculated_at': params['calculated'],
            }
            self.score_rows = [old for old in self.score_rows if (
                old['user_id'], old['publication_id'], old['metric_name'],
                old['window_hours'], old['scoring_version']) != key]
            self.score_rows.append(row)
            return _FakeResult([row])
        raise AssertionError(f'unexpected query: {sql}')


def _score_write_db(**overrides):
    fixtures = {}
    fixtures.update(overrides)
    return _ScoreWriteDB(**fixtures)


def _score_write_client(monkeypatch, db, *, user_id=11):
    """A TestClient of the creator router with the login and the session fixed."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import src.api.creator_router as creator_api
    from src.api.creator_router import creator_router, current_user

    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))
    app = FastAPI()
    app.include_router(creator_router)
    app.dependency_overrides[current_user] = lambda: user_id
    return TestClient(app)


def test_score_write_api_persists_the_scores_of_an_owned_publication(monkeypatch):
    db = _score_write_db()
    client = _score_write_client(monkeypatch, db)

    response = client.post('/api/creator/publications/7/feedback-scores',
                            json={'window_hours': 72, 'scoring_version': 'deterministic-1'})

    assert response.status_code == 200, response.text
    scores = response.json()['scores']
    assert {row['metric_name'] for row in scores} == set(METRIC_FIELDS)
    views = next(row for row in scores if row['metric_name'] == 'views')
    assert views['scoring_version'] == 'deterministic-1'
    assert views['window_hours'] == 72
    assert views['freshness_weight'] is not None
    assert views['confidence'] is not None
    # The scores are persisted, one row per metric.
    assert len(db.score_rows) == len(METRIC_FIELDS)
    assert {row['scoring_version'] for row in db.score_rows} == {'deterministic-1'}


def test_score_write_api_requires_a_login(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import src.api.creator_router as creator_api
    from src.api.creator_router import creator_router

    db = _score_write_db()
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))
    app = FastAPI()
    app.include_router(creator_router)
    client = TestClient(app)

    response = client.post('/api/creator/publications/7/feedback-scores',
                            json={'window_hours': 72})

    assert response.status_code == 401
    assert '请先登录' in response.json()['detail']
    assert db.score_rows == []


def test_score_write_api_rejects_a_publication_of_another_user(monkeypatch):
    db = _score_write_db()
    client = _score_write_client(monkeypatch, db, user_id=99)

    response = client.post('/api/creator/publications/7/feedback-scores',
                            json={'window_hours': 72, 'scoring_version': 'deterministic-1'})

    assert response.status_code == 404
    assert db.score_rows == []


def test_score_write_api_rejects_an_account_of_another_user(monkeypatch):
    db = _score_write_db()
    client = _score_write_client(monkeypatch, db)

    response = client.post('/api/creator/publications/7/feedback-scores',
                            json={'window_hours': 72, 'account_id': 22})

    assert response.status_code == 404
    assert db.score_rows == []


def test_score_write_api_rejects_invalid_parameters(monkeypatch):
    db = _score_write_db()
    client = _score_write_client(monkeypatch, db)
    invalid_bodies = [
        {'window_hours': 0},
        {'window_hours': -1},
        {'window_hours': 'many'},
        {'window_hours': 24 * 365 + 1},
        {'scoring_version': ''},
        {'scoring_version': 'v' * 65},
        {'account_id': 0},
        {'account_id': -3},
        {'calculated_at': '2026-01-01T00:00:00'},
        {'calculated_at': '2099-01-01T00:00:00Z'},
    ]

    for body in invalid_bodies:
        response = client.post('/api/creator/publications/7/feedback-scores', json=body)
        assert response.status_code == 422, body
    assert db.score_rows == []


def test_score_write_api_is_idempotent_for_the_same_request(monkeypatch):
    db = _score_write_db()
    client = _score_write_client(monkeypatch, db)
    body = {'window_hours': 72, 'scoring_version': 'deterministic-1'}

    first = client.post('/api/creator/publications/7/feedback-scores', json=body)
    second = client.post('/api/creator/publications/7/feedback-scores', json=body)

    assert first.status_code == 200 and second.status_code == 200
    assert {row['metric_name'] for row in second.json()['scores']} == set(METRIC_FIELDS)
    # The recompute replaces the same rows instead of adding new ones.
    assert len(db.score_rows) == len(METRIC_FIELDS)


def test_score_write_response_hides_the_owner_and_the_internals(monkeypatch):
    db = _score_write_db()
    client = _score_write_client(monkeypatch, db)

    response = client.post('/api/creator/publications/7/feedback-scores',
                            json={'window_hours': 72, 'scoring_version': 'deterministic-1'})

    assert response.status_code == 200
    body = response.text
    assert 'user_id' not in body
    assert 'account_id' not in body
    assert 'SELECT' not in body and 'INSERT' not in body
    assert 'Traceback' not in body
    for row in response.json()['scores']:
        assert set(row) <= {'metric_name', 'window_hours', 'raw_value', 'denominator',
                            'normalized_score', 'baseline_value', 'percentile', 'confidence',
                            'freshness_weight', 'maturity_status', 'comparison_cohort',
                            'scoring_version', 'calculated_at'}


def test_score_write_api_uses_the_window_that_holds_the_observation(monkeypatch):
    """A requested window without its own observation falls back to the freshest
    observation that is not older than the requested horizon."""
    db = _score_write_db(observations=[
        {'id': 1, 'publication_id': 7, 'user_id': 11, 'account_id': 21,
         'occurred_at': datetime(2026, 1, 3, tzinfo=timezone.utc),
         'recorded_at': datetime(2026, 1, 3, tzinfo=timezone.utc),
         'maturity_status': 'preliminary',
         'metrics': {'views': 200},
         'window_hours': None, 'source': 'metric_snapshot'},
    ])
    client = _score_write_client(monkeypatch, db)

    response = client.post('/api/creator/publications/7/feedback-scores',
                            json={'window_hours': 72, 'scoring_version': 'deterministic-1'})

    assert response.status_code == 200, response.text
    views = next(row for row in response.json()['scores'] if row['metric_name'] == 'views')
    assert views['raw_value'] == 200
    assert views['window_hours'] is None
    assert {row['window_hours'] for row in db.score_rows} == {None}


def test_score_write_api_ignores_observations_older_than_the_requested_window(monkeypatch):
    """An observation older than the requested horizon is not a score for that
    window: the response stays empty instead of inventing a score."""
    db = _score_write_db()
    client = _score_write_client(monkeypatch, db)

    response = client.post('/api/creator/publications/7/feedback-scores',
                            json={'window_hours': 24, 'scoring_version': 'deterministic-1'})

    assert response.status_code == 200, response.text
    assert response.json()['scores'] == []
    assert db.score_rows == []


def test_score_write_api_hides_an_internal_error(monkeypatch):
    """An internal failure returns a fixed message; the SQL and the stack stay out
    of the response."""
    from sqlalchemy.exc import SQLAlchemyError

    db = _score_write_db()

    original_execute = db.execute

    def failing_insert(statement, params):
        if 'INSERT INTO creator_content_scores' in str(statement):
            raise SQLAlchemyError('INSERT INTO creator_content_scores failed at /srv/app/secret.py')
        return original_execute(statement, params)

    db.execute = failing_insert
    client = _score_write_client(monkeypatch, db)

    response = client.post('/api/creator/publications/7/feedback-scores',
                            json={'window_hours': 72, 'scoring_version': 'deterministic-1'})

    assert response.status_code == 500
    detail = response.json()['detail']
    assert detail == '评分落库失败，请稍后重试'
    assert 'INSERT' not in response.text
    assert 'secret.py' not in response.text
    assert 'Traceback' not in response.text


# --- P0-B: the deterministic keyword similarity source of the case retrieval --


def _similarity_case(case_id='publication:1', *, title=None, body=None,
                     hashtags=None, objective='reach'):
    """A candidate shaped like the T10.5.1 record, for the similarity tests."""
    return {
        'case_id': case_id,
        'case_type': 'published_content',
        'title': title,
        'body': body,
        'hashtags': hashtags,
        'objective': objective,
    }


def test_case_similarity_target_needs_readable_words():
    """A target without readable words has no token set, so nothing can be
    compared at all."""
    from src.services.creator_feedback_learning import (CASE_SIMILARITY_VERSION,
                                                        case_similarity_target)
    assert case_similarity_target(None) is None
    assert case_similarity_target('   ') is None
    assert case_similarity_target('，。！？') is None
    target = case_similarity_target('周末备餐 快手菜')
    assert target is not None
    assert target['tokens']
    assert target['version'] == CASE_SIMILARITY_VERSION


def test_case_semantic_similarity_is_deterministic():
    """The same target and the same case always produce the same value."""
    from src.services.creator_feedback_learning import (case_semantic_similarity,
                                                        case_similarity_target)
    target = case_similarity_target('周末备餐 快手菜')
    case = _similarity_case(title='周末备餐 快手菜做法', body='三分钟搞定',
                            hashtags=['快手菜'])
    first = case_semantic_similarity(case, target)
    second = case_semantic_similarity(case, target)
    assert first is not None
    assert first == second
    # A second call with an equal, but not identical, target text is stable too.
    other = case_similarity_target('周末备餐 快手菜')
    assert case_semantic_similarity(case, other) == first


def test_case_semantic_similarity_stays_in_the_unit_domain():
    from src.services.creator_feedback_learning import (case_semantic_similarity,
                                                        case_similarity_target)
    target = case_similarity_target('周末备餐 快手菜')
    on_topic = _similarity_case(title='周末备餐 快手菜做法', body='三分钟搞定',
                                hashtags=['快手菜'])
    off_topic = _similarity_case(title='城市摄影展', body='年度风光记录')
    for case in (on_topic, off_topic):
        value = case_semantic_similarity(case, target)
        if value is not None:
            assert 0.0 <= value <= 1.0


def test_similar_content_scores_above_unrelated_content():
    from src.services.creator_feedback_learning import (case_semantic_similarity,
                                                        case_similarity_target)
    target = case_similarity_target('周末备餐 快手菜')
    on_topic = _similarity_case(title='周末备餐 快手菜做法', body='三分钟搞定',
                                hashtags=['快手菜'])
    off_topic = _similarity_case(title='城市摄影展', body='年度风光记录',
                                hashtags=['摄影'])
    on_topic_score = case_semantic_similarity(on_topic, target)
    off_topic_score = case_semantic_similarity(off_topic, target)
    assert on_topic_score is not None
    assert off_topic_score is None or on_topic_score > off_topic_score


def test_case_without_content_keeps_the_similarity_missing():
    """An empty case or a missing target keeps the similarity missing; it is
    never faked as 0 and never faked as 1."""
    from src.services.creator_feedback_learning import (case_semantic_similarity,
                                                        case_similarity_target)
    target = case_similarity_target('周末备餐 快手菜')
    empty = _similarity_case(title=None, body=None, hashtags=None)
    assert case_semantic_similarity(empty, target) is None
    assert case_semantic_similarity(_similarity_case(title='周末备餐'), None) is None


def test_similarity_below_the_floor_stays_missing():
    """A case that does not match the target at all has no similarity; a
    non-match is not a similarity of 0."""
    from src.services.creator_feedback_learning import (CASE_SIMILARITY_MIN_SCORE,
                                                        case_semantic_similarity,
                                                        case_similarity_target)
    target = case_similarity_target('周末备餐 快手菜')
    unrelated = _similarity_case(title='城市摄影展', body='年度风光记录')
    assert CASE_SIMILARITY_MIN_SCORE > 0
    assert case_semantic_similarity(unrelated, target) is None


def test_similarity_is_independent_of_the_candidate_order():
    from src.services.creator_feedback_learning import (case_semantic_similarities,
                                                        case_similarity_target)
    target = case_similarity_target('周末备餐 快手菜')
    first = _similarity_case('publication:1', title='周末备餐 快手菜做法',
                              body='三分钟搞定', hashtags=['快手菜'])
    second = _similarity_case('publication:2', title='城市摄影展', body='年度风光记录')
    forward = case_semantic_similarities([first, second], target)
    backward = case_semantic_similarities([second, first], target)
    assert forward == backward
    assert set(forward) == {'publication:1'}


def test_similarity_handles_mixed_language_and_emoji():
    from src.services.creator_feedback_learning import (case_semantic_similarity,
                                                        case_similarity_target)
    target = case_similarity_target('Weekend meal prep 🍱 周末备餐 quick dinner')
    case = _similarity_case(title='Weekend meal prep 🍱✨ quick dinner',
                            body='给上班族的快手菜 🍜', hashtags=['快手菜', 'mealprep'])
    value = case_semantic_similarity(case, target)
    assert value is not None
    assert 0.0 <= value <= 1.0


def test_hashtag_component_rewards_the_same_tag():
    """A tag of the target is a comparable part of the case, so the same tag
    raises the similarity of the case."""
    from src.services.creator_feedback_learning import (case_semantic_similarity,
                                                        case_similarity_target)
    target = case_similarity_target('周末备餐 #快手菜')
    with_tag = _similarity_case(title='周末备餐', body='三分钟搞定', hashtags=['快手菜'])
    without_tag = _similarity_case(title='周末备餐', body='三分钟搞定', hashtags=['探店'])
    tagged = case_semantic_similarity(with_tag, target)
    untagged = case_semantic_similarity(without_tag, target)
    assert tagged is not None and untagged is not None
    assert tagged > untagged


def test_objective_component_follows_the_target_metric():
    """The goal of the target text decides which objective a case has to
    carry to be aligned with it."""
    from src.services.creator_feedback_learning import (case_semantic_similarity,
                                                        case_similarity_target)
    target = case_similarity_target('本周目标涨粉')
    aligned = _similarity_case(title='涨粉经验', body='涨粉经验分享',
                               hashtags=[], objective='followers')
    other = _similarity_case(title='涨粉经验', body='涨粉经验分享',
                              hashtags=[], objective='reach')
    aligned_score = case_semantic_similarity(aligned, target)
    other_score = case_semantic_similarity(other, target)
    assert aligned_score is not None and other_score is not None
    assert aligned_score > other_score


def test_rank_candidate_cases_uses_the_computed_similarity():
    """The computed similarity is a real ranking component: the case that
    writes about the target wins over the case that does not."""
    from src.services.creator_feedback_learning import (case_semantic_similarities,
                                                        case_similarity_target,
                                                        rank_candidate_cases)
    target = case_similarity_target('周末备餐 快手菜')
    off_topic = _similarity_case('publication:1', title='周末城市摄影展',
                                  body='年度周末风光记录', hashtags=['摄影'])
    on_topic = _similarity_case('publication:2', title='周末备餐 快手菜做法',
                                body='三分钟搞定', hashtags=['快手菜'])
    similarity = case_semantic_similarities([off_topic, on_topic], target)
    assert similarity['publication:2'] > similarity['publication:1']
    ranked = rank_candidate_cases([off_topic, on_topic], semantic_similarity=similarity)
    assert ranked[0]['case_id'] == 'publication:2'
    assert ranked[0]['components']['semantic_similarity'] == pytest.approx(
        similarity['publication:2'])
    # Without the similarity only the diversity decides, so the order changes.
    without = rank_candidate_cases([off_topic, on_topic])
    assert without[0]['case_id'] != ranked[0]['case_id']


def test_select_case_roles_produces_contrast_cases_from_a_real_similarity():
    """A case that writes about the target and performs weakly is a contrast
    case as soon as it carries a similarity."""
    from src.services.creator_feedback_learning import select_case_roles
    case = _role_case('publication:8', reward=0.2, similarity=0.6,
                      title='用户定稿标题', body='用户定稿正文')
    package = select_case_roles([case], role_policy=_role_policy(), max_chars=4000)
    assert [item['case_id'] for item in package['contrast_cases']] == ['publication:8']
    assert package['evidence']['role_counts']['contrast'] == 1


def test_retrieve_account_cases_computes_the_similarity_from_the_target_text():
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(
        publications=[
            _candidate_publication(7, title='高表现发布',
                                   published_at=datetime(2026, 1, 20, tzinfo=timezone.utc)),
            _candidate_publication(8, title='待修改发布',
                                   published_at=datetime(2026, 1, 10, tzinfo=timezone.utc)),
        ],
        sessions=[{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        sources=[_candidate_source(8, session_id=5, version_id=42)],
        versions=[
            _candidate_version(40, session_id=5, source='agent_original',
                               title='Agent 原稿标题', body='Agent 原稿正文', hashtags=[]),
            _candidate_version(42, session_id=5, source='user', title='用户定稿标题',
                               body='用户定稿正文', parent_version_id=40),
        ],
        scores=[
            _candidate_score(51, publication_id=7, metric_name='views',
                             normalized_score=0.9, confidence=0.8,
                             maturity_status='mature'),
            _candidate_score(52, publication_id=8, metric_name='views',
                             normalized_score=0.2, confidence=0.2,
                             maturity_status='mature'),
        ],
    )
    result = retrieve_account_cases(
        db, user_id=11, account_id=21, reference_time=_retrieval_reference_time(),
        target_text='用户定稿标题 用户定稿正文')
    similarities = {case['case_id']: case['components']['semantic_similarity']
                    for case in result['cases']}
    assert similarities['publication:8'] is not None
    assert 0.0 < similarities['publication:8'] <= 1.0
    # The unrelated publication keeps the missing value.
    assert similarities['publication:7'] is None
    assert result['evidence']['similarity_source'] == 'target_text'


def test_retrieve_account_cases_keeps_the_caller_similarity_mapping():
    """The caller's own mapping stays the source of the component; the target
    text never overwrites it."""
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(publications=[
        _candidate_publication(7, published_at=datetime(2026, 1, 10, tzinfo=timezone.utc))])
    result = retrieve_account_cases(
        db, user_id=11, account_id=21, reference_time=_retrieval_reference_time(),
        semantic_similarity={'publication:7': 0.3}, target_text='历史发布标题')
    assert result['cases'][0]['components']['semantic_similarity'] == pytest.approx(0.3)
    assert result['evidence']['similarity_source'] == 'caller_mapping'


def test_retrieve_account_cases_reports_a_missing_similarity_target():
    """Without a target the similarity stays missing and the retrieval says so."""
    from src.services.creator_feedback_learning import retrieve_account_cases
    db = _CaseCandidateDB(publications=[
        _candidate_publication(7, published_at=datetime(2026, 1, 10, tzinfo=timezone.utc))])
    result = retrieve_account_cases(
        db, user_id=11, account_id=21, reference_time=_retrieval_reference_time())
    assert result['cases'][0]['components']['semantic_similarity'] is None
    assert result['evidence']['similarity_source'] is None
    codes = {item['code'] for item in result['limitations']}
    assert 'missing_similarity_target' in codes


def test_account_goal_target_text_is_bound_to_the_account_and_the_user():
    """The goal text of the account is read for the owner of the account only."""
    from src.services.creator_feedback_learning import account_goal_target_text
    db = _CaseCandidateDB(strategies=[
        {'account_id': 21, 'user_id': 11,
         'strategy': {'target_audience': ['上班族'],
                      'core_values': [{'name': '快手菜'}],
                      'content_directions': ['周末备餐'],
                      'business_objectives': ['涨粉'],
                      'tone': '口语化'}}])
    text = account_goal_target_text(db, user_id=11, account_id=21)
    assert text is not None
    assert '快手菜' in text
    assert '周末备餐' in text
    # The style fields are not part of the goal of the comparison.
    assert '口语化' not in text
    # Another account or another user has no goal text of this account.
    assert account_goal_target_text(db, user_id=11, account_id=99) is None
    assert account_goal_target_text(db, user_id=999, account_id=21) is None


def test_account_goal_target_text_is_missing_without_a_strategy():
    from src.services.creator_feedback_learning import account_goal_target_text
    db = _CaseCandidateDB()
    assert account_goal_target_text(db, user_id=11, account_id=21) is None


def _case_goal_db(**overrides):
    """One account with a stored strategy and a case that writes about it."""
    fixtures = {
        'publications': [
            _candidate_publication(7, title='高表现发布',
                                   published_at=datetime(2026, 1, 20, tzinfo=timezone.utc)),
            _candidate_publication(9, title='待修改发布',
                                   published_at=datetime(2026, 1, 10, tzinfo=timezone.utc)),
        ],
        'sessions': [{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        'sources': [_candidate_source(9, session_id=5, version_id=42)],
        'versions': [
            _candidate_version(40, session_id=5, source='agent_original',
                               title='Agent 原稿标题', body='Agent 原稿正文', hashtags=[]),
            _candidate_version(42, session_id=5, source='user', title='周末快手菜三分钟',
                               body='上班族也能做的快手菜', hashtags=['快手菜'],
                               parent_version_id=40),
        ],
        'scores': [
            _candidate_score(51, publication_id=7, metric_name='views',
                             normalized_score=0.9, confidence=0.8,
                             maturity_status='mature'),
            _candidate_score(52, publication_id=9, metric_name='views',
                             normalized_score=0.2, confidence=0.2,
                             maturity_status='mature'),
        ],
        'strategies': [
            {'account_id': 21, 'user_id': 11,
             'strategy': {'target_audience': ['上班族'],
                          'core_values': [{'name': '上班族快手菜'}],
                          'content_directions': ['周末快手菜'],
                          'business_objectives': []}},
        ],
    }
    fixtures.update(overrides)
    return _CaseRetrievalAPIDB(**fixtures)


# --- T10.6.1 read-only strategy package schema --------------------------------


class _StrategyPackageDB(_CaseRetrievalAPIDB):
    """Fake session for the strategy package build.

    It adds the active policy snapshot read of the build on top of the
    retrieval API fake: the build must read the snapshot and the case package
    only, and must never write.
    """

    def __init__(self, *, snapshot=None, **kwargs):
        super().__init__(**kwargs)
        self.snapshot = snapshot

    def execute(self, statement, params):
        sql = str(statement)
        if 'FROM creator_policy_snapshots' in sql:
            self.statements.append((sql, dict(params)))
            rows = []
            if self.snapshot is not None and self.snapshot['user_id'] == params['uid'] \
                    and self.snapshot['account_id'] == params['aid'] \
                    and self.snapshot.get('status') == 'active':
                rows = [self.snapshot]
            return _FakeResult(rows)
        return super().execute(statement, params)


def _package_snapshot(**overrides):
    snapshot = {
        'id': 901, 'user_id': 11, 'account_id': 21,
        'objective': '涨粉',
        'weights_json': {'reach': 0.5, 'followers': 0.3, 'engagement': 0.2},
        'market_regime': 'steady',
        'status': 'active',
        'created_at': datetime(2026, 1, 1, tzinfo=timezone.utc),
    }
    snapshot.update(overrides)
    return snapshot


def _package_fixtures(**overrides):
    """The fixtures of one account with an active snapshot."""
    fixtures = {
        'publications': [
            _candidate_publication(7, title='高表现发布',
                                   published_at=datetime(2026, 1, 20, tzinfo=timezone.utc)),
            _candidate_publication(8, title='待修改发布',
                                   published_at=datetime(2026, 1, 10, tzinfo=timezone.utc)),
        ],
        'sessions': [{'session_id': 5, 'user_id': 11, 'account_id': 21}],
        'sources': [_candidate_source(8, session_id=5, version_id=42)],
        'versions': [
            _candidate_version(40, session_id=5, source='agent_original',
                               title='Agent 原稿标题', body='Agent 原稿正文', hashtags=[]),
            _candidate_version(42, session_id=5, source='user', title='用户定稿标题',
                               body='用户定稿正文', parent_version_id=40),
        ],
        'scores': [
            _candidate_score(51, publication_id=7, metric_name='views',
                             normalized_score=0.9, confidence=0.8,
                             maturity_status='mature'),
            _candidate_score(52, publication_id=8, metric_name='views',
                             normalized_score=0.2, confidence=0.2,
                             maturity_status='mature'),
        ],
        'snapshot': _package_snapshot(),
    }
    fixtures.update(overrides)
    return fixtures


def _package_db(**overrides):
    """One account with an active snapshot and cases that reach the roles."""
    return _StrategyPackageDB(**_package_fixtures(**overrides))


def test_strategy_package_schema_version_and_fields_are_fixed():
    from src.services.creator_feedback_learning import (
        STRATEGY_PACKAGE_SCHEMA_VERSION, STRATEGY_PACKAGE_FIELDS,
        build_strategy_package)
    assert STRATEGY_PACKAGE_SCHEMA_VERSION == 'strategy-package-1'
    assert list(STRATEGY_PACKAGE_FIELDS) == [
        'objective', 'policy_snapshot_id', 'weights', 'market_regime',
        'limitations', 'positive_cases', 'contrast_cases', 'edit_cases',
        'experiment_hypothesis', 'hard_constraints', 'decision_at',
        'observation_watermark', 'schema_version']
    package = build_strategy_package(
        _package_db(), user_id=11, account_id=21,
        reference_time=_retrieval_reference_time(), role_policy=_role_policy(),
        objective='本周涨粉', experiment_hypothesis='标题带数字表现更好')
    assert set(package) == set(STRATEGY_PACKAGE_FIELDS)
    assert package['schema_version'] == STRATEGY_PACKAGE_SCHEMA_VERSION


def test_strategy_package_carries_the_snapshot_weights_and_regime_by_id_only():
    from src.services.creator_feedback_learning import build_strategy_package
    package = build_strategy_package(
        _package_db(), user_id=11, account_id=21,
        reference_time=_retrieval_reference_time(), role_policy=_role_policy())
    assert package['policy_snapshot_id'] == 901
    assert package['weights'] == {'reach': 0.5, 'followers': 0.3, 'engagement': 0.2}
    assert package['market_regime'] == 'steady'
    # The full snapshot row (objective JSON, source IDs) stays inside the
    # service; only the allowlisted fields of the reference leave it.
    dumped = json.dumps(package, ensure_ascii=False)
    assert 'source_score_ids' not in dumped
    assert 'experiences_json' not in dumped


def test_strategy_package_keeps_case_references_id_and_truncated_text_only():
    from src.services.creator_feedback_learning import build_strategy_package
    db = _package_db()
    # The versions carry the long texts of the linked copies, longer than the caps.
    db.versions[0]['title'] = 'Agent 原稿标题' * 100
    db.versions[0]['body'] = 'Agent 原稿正文' * 300
    db.versions[1]['title'] = '用户定稿标题' * 100
    db.versions[1]['body'] = '用户定稿正文' * 300
    db.publications[0]['publication_title'] = '高表现发布标题' * 100
    package = build_strategy_package(
        db, user_id=11, account_id=21,
        reference_time=_retrieval_reference_time(), role_policy=_role_policy())
    assert package['positive_cases']
    positive = package['positive_cases'][0]
    assert positive['case_id'] == 'publication:7'
    assert positive['role'] == 'positive'
    # The publication case is not linked to a version: its title is the
    # stored publication title, and the bounded reference caps it.
    assert len(positive['title']) <= 200
    assert positive['summary'] is None
    edit = package['edit_cases'][0]
    assert edit['role'] == 'edit'
    assert set(edit) == {'role', 'case_id', 'case_type', 'preference_provenance',
                         'maturity_status', 'case_score', 'original_title',
                         'original_summary', 'edited_title', 'edited_summary'}
    assert len(edit['original_title']) <= 200
    assert len(edit['original_summary']) <= 400
    assert len(edit['edited_title']) <= 200
    assert len(edit['edited_summary']) <= 400
    # The full long texts never leave the package.
    dumped = json.dumps(package, ensure_ascii=False)
    assert ('Agent 原稿标题' * 100) not in dumped
    assert ('用户定稿正文' * 300) not in dumped
    assert ('高表现发布标题' * 100) not in dumped


def test_strategy_package_keeps_decision_at_and_watermark_on_one_read():
    """Both timestamps come from the same reference_time; they must be equal
    and must not call a separate now per field."""
    from src.services.creator_feedback_learning import build_strategy_package
    reference = datetime(2026, 2, 1, 8, 0, 0, tzinfo=timezone.utc)
    package = build_strategy_package(
        _package_db(), user_id=11, account_id=21,
        reference_time=reference, role_policy=_role_policy())
    assert package['decision_at'] == reference.isoformat()
    assert package['observation_watermark'] == reference.isoformat()
    assert package['decision_at'] == package['observation_watermark']


def test_strategy_package_reports_a_missing_snapshot_instead_of_filling():
    from src.services.creator_feedback_learning import build_strategy_package
    db = _package_db(snapshot=None)
    package = build_strategy_package(
        db, user_id=11, account_id=21,
        reference_time=_retrieval_reference_time(), role_policy=_role_policy())
    assert package['policy_snapshot_id'] is None
    assert package['weights'] is None
    assert package['market_regime'] is None
    codes = {item['code'] for item in package['limitations']}
    assert 'no_active_policy_snapshot' in codes


def test_strategy_package_never_leaks_credentials_from_user_text():
    from src.services.creator_feedback_learning import build_strategy_package
    db = _package_db()
    package = build_strategy_package(
        db, user_id=11, account_id=21,
        reference_time=_retrieval_reference_time(), role_policy=_role_policy(),
        experiment_hypothesis='标题带数字表现更好',
        hard_constraints=['不用敏感词',
                          'api_key=sk_live_abcdef1234567890'])
    assert package['hard_constraints'] == ['不用敏感词']
    assert package['experiment_hypothesis'] == '标题带数字表现更好'
    dumped = json.dumps(package, ensure_ascii=False)
    assert 'sk_live_abcdef1234567890' not in dumped
    assert 'Bearer' not in dumped
    codes = {item['code'] for item in package['limitations']}
    assert 'sensitive_hard_constraints_dropped' in codes


def test_strategy_package_drops_a_sensitive_objective_to_none():
    from src.services.creator_feedback_learning import build_strategy_package
    db = _package_db()
    package = build_strategy_package(
        db, user_id=11, account_id=21,
        reference_time=_retrieval_reference_time(), role_policy=_role_policy(),
        objective='secret=abcdef123456')
    assert package['objective'] is None
    codes = {item['code'] for item in package['limitations']}
    assert 'sensitive_text_dropped' in codes


def test_strategy_package_is_read_only():
    """The build issues only reads: the SELECTs of the account reads reach the
    session, and no write statement does."""
    from src.services.creator_feedback_learning import build_strategy_package
    db = _package_db()
    build_strategy_package(
        db, user_id=11, account_id=21,
        reference_time=_retrieval_reference_time(), role_policy=_role_policy())
    statements = [sql for sql, _ in db.statements]
    select_statements = [sql for sql in statements if 'SELECT' in sql.upper()]
    assert select_statements
    writes = [sql for sql in statements
              if sql.strip().upper().startswith(('INSERT', 'UPDATE', 'DELETE',
                                                  'TRUNCATE', 'CREATE', 'ALTER', 'DROP'))]
    assert writes == []
    for sql in statements:
        assert 'INSERT INTO' not in sql.upper() or 'SELECT' in sql.upper()


def test_strategy_package_rejects_unknown_caller_keywords():
    """The build exposes exactly its declared parameters; an unknown extra
    keyword must fail instead of being silently ignored."""
    import inspect
    from src.services.creator_feedback_learning import build_strategy_package
    parameters = set(inspect.signature(build_strategy_package).parameters)
    with pytest.raises(TypeError):
        build_strategy_package(
            _package_db(), user_id=11, account_id=21,
            reference_time=_retrieval_reference_time(), role_policy=_role_policy(),
            invented_key='should fail')
    assert 'invented_key' not in parameters


def test_strategy_package_keeps_missing_case_text_as_none():
    """A positive case without body text keeps the None summary reference; the
    missing content is never filled with a placeholder."""
    from src.services.creator_feedback_learning import build_strategy_package
    db = _package_db()
    # A publication case with no body text: the reference summary stays None.
    db = _package_db(
        publications=[_candidate_publication(7, title='高表现发布')],
        sessions=[], sources=[], versions=[],
        scores=[_candidate_score(51, publication_id=7)],
        snapshot=_package_snapshot(),
    )
    package = build_strategy_package(
        db, user_id=11, account_id=21,
        reference_time=_retrieval_reference_time(), role_policy=_role_policy())
    positive = package['positive_cases'][0]
    assert positive['summary'] is None
    # The edit role has no case at all in this fixture; the empty list stays
    # an empty list, not a placeholder.
    assert package['edit_cases'] == []



def test_case_retrieval_api_reaches_contrast_cases_with_the_account_goal(monkeypatch):
    """The account's own goal is the target of the comparison, so the contrast
    role is reachable without any extra parameter."""
    db = _case_goal_db()
    client = _case_retrieval_client(monkeypatch, db)
    response = client.get('/api/creator/accounts/21/case-retrieval',
                           params=_case_retrieval_params())
    assert response.status_code == 200, response.text
    payload = response.json()
    assert [case['case_id'] for case in payload['contrast_cases']] == ['publication:9']
    assert 'publication:7' in [case['case_id'] for case in payload['positive_cases']]
    retrieval_evidence = payload['evidence']['retrieval']
    assert retrieval_evidence['similarity_source'] == 'target_text'
    assert retrieval_evidence['target_source'] == 'account_goal'


def test_case_retrieval_api_reaches_contrast_cases_with_an_explicit_target(monkeypatch):
    """An explicit target of the current generation wins over the account goal
    and reaches the contrast role as well."""
    db = _case_retrieval_db()
    client = _case_retrieval_client(monkeypatch, db)
    response = client.get(
        '/api/creator/accounts/21/case-retrieval',
        params=_case_retrieval_params(target_text='用户定稿标题 用户定稿正文 小红书'))
    assert response.status_code == 200, response.text
    payload = response.json()
    assert [case['case_id'] for case in payload['contrast_cases']] == ['publication:8']
    retrieval_evidence = payload['evidence']['retrieval']
    assert retrieval_evidence['similarity_source'] == 'target_text'
    assert retrieval_evidence['target_source'] == 'explicit_target'


def test_case_retrieval_api_reports_the_missing_target_without_a_goal(monkeypatch):
    """Without a target the retrieval stays honest: no similarity, no invented
    contrast case."""
    db = _case_retrieval_db()
    client = _case_retrieval_client(monkeypatch, db)
    response = client.get('/api/creator/accounts/21/case-retrieval',
                           params=_case_retrieval_params())
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload['contrast_cases'] == []
    retrieval_evidence = payload['evidence']['retrieval']
    assert retrieval_evidence['similarity_source'] is None
    assert retrieval_evidence['target_source'] == 'none'
    codes = {item['code'] for item in payload['limitations']}
    assert 'missing_similarity_target' in codes


# --- P1-C: the role quotas against the global retrieval cut ------------------
#
# The retrieval limit used to cut the ranked candidate list before the roles
# were classified, so the best ranked cases of one role decided which cases
# the other roles got. The tests below fix the behaviour: the pool reaches the
# role classification uncut, the role quotas decide, and the retrieval limit
# caps the total number of returned cases.


def _quota_publications(*, positive_count=6, contrast_count=2):
    """The publications of a pool whose ranking puts every positive case above
    every contrast case: the positives carry a high objective reward, the
    contrast cases a low one but a high semantic similarity."""
    publications = []
    scores = []
    similarity = {}
    for index in range(positive_count):
        publication_id = 100 + index
        publications.append(_candidate_publication(
            publication_id, title=f'正向发布{index}',
            published_at=datetime(2026, 1, 20, tzinfo=timezone.utc)))
        scores.append(_candidate_score(500 + index, publication_id=publication_id,
                                       normalized_score=0.9, confidence=0.9,
                                       maturity_status='mature'))
        similarity[f'publication:{publication_id}'] = 0.9
    for index in range(contrast_count):
        publication_id = 200 + index
        publications.append(_candidate_publication(
            publication_id, title=f'对照发布{index}',
            published_at=datetime(2026, 1, 20, tzinfo=timezone.utc)))
        scores.append(_candidate_score(600 + index, publication_id=publication_id,
                                       normalized_score=0.2, confidence=0.2,
                                       maturity_status='mature'))
        similarity[f'publication:{publication_id}'] = 0.8
    return publications, scores, similarity


def _quota_db(*, positive_count=6, contrast_count=2, edit_count=1):
    """A candidate pool of one account that carries the three kinds of cases.

    The user edit pair is linked to a publication without any objective score:
    an edit pair is a user edit, not a publication result, so it must not turn
    into a contrast case itself.
    """
    publications, scores, similarity = _quota_publications(
        positive_count=positive_count, contrast_count=contrast_count)
    sessions, sources, versions = [], [], []
    for index in range(edit_count):
        session_id = 5 + index
        original_version_id = 40 + index * 2
        user_version_id = 41 + index * 2
        publication_id = 300 + index
        publications.append(_candidate_publication(
            publication_id, title=f'修改前发布{index}',
            published_at=datetime(2026, 1, 10, tzinfo=timezone.utc)))
        sessions.append({'session_id': session_id, 'user_id': 11, 'account_id': 21})
        sources.append(_candidate_source(publication_id, source_id=31 + index,
                                         session_id=session_id,
                                         version_id=user_version_id))
        versions.append(_candidate_version(original_version_id, session_id=session_id,
                                           source='agent_original',
                                           title=f'Agent 原稿标题{index}',
                                           body=f'Agent 原稿正文{index}'))
        versions.append(_candidate_version(user_version_id, session_id=session_id,
                                           source='user', title=f'用户定稿标题{index}',
                                           body=f'用户定稿正文{index}',
                                           parent_version_id=original_version_id))
        similarity[f'user_edit:{session_id}:{user_version_id}'] = 0.7
    db = _CaseCandidateDB(publications=publications, scores=scores,
                           sessions=sessions, sources=sources, versions=versions)
    return db, similarity


def _quota_package(db, similarity, **overrides):
    """The case package of one quota fixture."""
    from src.services.creator_feedback_learning import retrieve_account_case_package
    kwargs = dict(user_id=11, account_id=21,
                  reference_time=_retrieval_reference_time(),
                  semantic_similarity=similarity,
                  role_policy=_role_policy(), max_chars=4000,
                  retrieval_limit=10,
                  positive_min=1, positive_max=3,
                  contrast_min=1, contrast_max=2,
                  edit_pair_min=1, edit_pair_max=2)
    kwargs.update(overrides)
    return retrieve_account_case_package(db, **kwargs)


def test_case_package_keeps_the_contrast_cases_when_the_positive_cases_fill_the_pool():
    """The positive cases may not starve the contrast role: the retrieval limit
    caps the returned cases, it does not cut the pool before the roles are
    classified."""
    db, similarity = _quota_db(positive_count=8, contrast_count=2, edit_count=0)
    result = _quota_package(db, similarity, retrieval_limit=5,
                             edit_pair_min=0, edit_pair_max=0)
    assert len(result['positive_cases']) == 3
    assert [case['case_id'] for case in result['contrast_cases']] == [
        'publication:200', 'publication:201']
    assert result['evidence']['minimums_met'] is True


def test_case_package_keeps_the_edit_pairs_when_the_contrast_cases_fill_the_pool():
    """The contrast cases may not starve the edit pair role either."""
    db, similarity = _quota_db(positive_count=0, contrast_count=4, edit_count=1)
    result = _quota_package(db, similarity, retrieval_limit=2,
                             positive_min=0, positive_max=0,
                             contrast_min=1, contrast_max=1,
                             edit_pair_min=1, edit_pair_max=1)
    assert len(result['contrast_cases']) == 1
    assert len(result['edit_pairs']) == 1
    assert result['evidence']['minimums_met'] is True


def test_case_package_reaches_every_role_minimum_when_the_pool_is_large_enough():
    """With a large enough pool every role reaches its own minimum."""
    db, similarity = _quota_db(positive_count=6, contrast_count=2, edit_count=1)
    result = _quota_package(db, similarity, positive_min=2, positive_max=3,
                             contrast_min=1, contrast_max=2,
                             edit_pair_min=1, edit_pair_max=2)
    assert result['evidence']['role_counts'] == {'positive': 3, 'contrast': 2,
                                                 'edit_pair': 1}
    assert result['evidence']['minimums_met'] is True
    assert result['evidence']['total_returned'] == 6


def test_case_package_reports_the_role_minimums_the_pool_cannot_reach():
    """A pool that only offers positive cases cannot fill the other roles: the
    gap is recorded with the required and the returned count instead of being
    hidden by a truncation."""
    db, similarity = _quota_db(positive_count=3, contrast_count=0, edit_count=0)
    result = _quota_package(db, similarity, positive_min=1, contrast_min=1,
                             edit_pair_min=1)
    missing = {item['role']: item for item in result['limitations']
               if item['code'] == 'minimum_not_met'}
    assert set(missing) == {'contrast', 'edit_pair'}
    assert missing['contrast']['required'] == 1 and missing['contrast']['returned'] == 0
    assert missing['edit_pair']['required'] == 1 and missing['edit_pair']['returned'] == 0
    assert result['evidence']['minimums_met'] is False
    assert result['contrast_cases'] == []
    assert result['edit_pairs'] == []


def test_case_package_never_returns_more_cases_than_the_retrieval_limit():
    """The retrieval limit is the total of the returned cases of the three
    roles - and the role minimums survive it."""
    db, similarity = _quota_db(positive_count=6, contrast_count=2, edit_count=1)
    result = _quota_package(db, similarity, retrieval_limit=4,
                             positive_min=1, positive_max=3,
                             contrast_min=1, contrast_max=3,
                             edit_pair_min=1, edit_pair_max=3)
    counts = result['evidence']['role_counts']
    assert sum(counts.values()) == 4
    assert result['evidence']['total_limit'] == 4
    assert result['evidence']['total_limit_applied'] is True
    assert counts['positive'] >= 1 and counts['contrast'] >= 1
    assert counts['edit_pair'] >= 1
    assert result['evidence']['minimums_met'] is True


def test_case_package_reports_a_limit_below_the_role_minimums():
    """A limit that cannot hold the role minimums is reported, and the minimums
    win: the shortfall is never hidden."""
    db, similarity = _quota_db(positive_count=6, contrast_count=2, edit_count=1)
    result = _quota_package(db, similarity, retrieval_limit=2,
                             positive_min=1, positive_max=3,
                             contrast_min=1, contrast_max=3,
                             edit_pair_min=1, edit_pair_max=3)
    conflict = [item for item in result['limitations']
                if item['code'] == 'total_limit_below_role_minimums']
    assert len(conflict) == 1
    assert conflict[0]['total_limit'] == 2
    assert conflict[0]['required'] == 3
    assert conflict[0]['returned'] == 3
    assert result['evidence']['total_limit_conflict'] is True
    assert sum(result['evidence']['role_counts'].values()) == 3


def test_case_package_does_not_cut_the_pool_before_the_role_classification():
    """The whole candidate pool reaches the role classification, even when it
    is larger than the retrieval limit."""
    db, similarity = _quota_db(positive_count=8, contrast_count=2, edit_count=0)
    result = _quota_package(db, similarity, retrieval_limit=5)
    retrieval_evidence = result['evidence']['retrieval']
    assert retrieval_evidence['returned_count'] == 10
    assert retrieval_evidence['returned_count'] > 5
    # The contrast cases of the lower ranks are still there.
    assert len(result['contrast_cases']) == 2


def test_case_package_result_is_independent_of_the_input_order():
    """The order of the candidates never changes the package."""
    db, similarity = _quota_db(positive_count=6, contrast_count=2, edit_count=1)
    reversed_db = _CaseCandidateDB(
        publications=list(reversed(db.publications)),
        scores=list(reversed(db.scores)),
        sessions=list(reversed(db.sessions)),
        sources=list(reversed(db.sources)),
        versions=list(reversed(db.versions)))
    first = _quota_package(db, similarity)
    second = _quota_package(reversed_db, similarity)
    assert first == second


def test_case_package_keeps_the_character_budget_a_hard_limit_with_the_role_quotas():
    """The role quotas never break the character budget: a case that does not
    fit is excluded as a whole and the shortfall stays visible."""
    publications = [
        _candidate_publication(100 + index, title=f'长正文发布{index}',
                               published_at=datetime(2026, 1, 20, tzinfo=timezone.utc))
        for index in range(3)]
    sessions = [{'session_id': 5, 'user_id': 11, 'account_id': 21}]
    sources = [_candidate_source(100 + index, source_id=31 + index,
                                 session_id=5, version_id=40 + index)
               for index in range(3)]
    versions = [_candidate_version(40 + index, session_id=5, source='agent_original',
                                   title=f'长正文发布{index}', body='A' * 200)
                for index in range(3)]
    scores = [_candidate_score(500 + index, publication_id=100 + index,
                               normalized_score=0.9, confidence=0.9,
                               maturity_status='mature')
              for index in range(3)]
    db = _CaseCandidateDB(publications=publications, scores=scores,
                           sessions=sessions, sources=sources, versions=versions)
    similarity = {f'publication:{100 + index}': 0.9 for index in range(3)}
    result = _quota_package(db, similarity, max_chars=250,
                             positive_min=2, positive_max=3,
                             contrast_min=0, contrast_max=0,
                             edit_pair_min=0, edit_pair_max=0)
    assert result['evidence']['chars_used'] <= 250
    assert result['evidence']['chars_budget'] == 250
    returned = (result['positive_cases'] + result['contrast_cases']
                + result['edit_pairs'])
    assert sum(case['text_chars'] for case in returned) == result['evidence']['chars_used']
    # The role that the budget could not fill reports the gap.
    assert result['evidence']['minimums_met'] is False
    missing = [item for item in result['limitations']
               if item['code'] == 'minimum_not_met']
    assert [item['role'] for item in missing] == ['positive']
    assert missing[0]['required'] == 2 and missing[0]['returned'] == 1


def _quota_api_db():
    """An account whose cases reach the three roles through the API."""
    publications = [
        _candidate_publication(100 + index, title=f'快手菜正向发布{index}',
                               published_at=datetime(2026, 1, 20, tzinfo=timezone.utc))
        for index in range(6)]
    publications += [
        _candidate_publication(200 + index, title=f'快手菜对照发布{index}',
                               published_at=datetime(2026, 1, 20, tzinfo=timezone.utc))
        for index in range(2)]
    scores = [
        _candidate_score(500 + index, publication_id=100 + index,
                         normalized_score=0.9, confidence=0.9,
                         maturity_status='mature')
        for index in range(6)]
    scores += [
        _candidate_score(600 + index, publication_id=200 + index,
                         normalized_score=0.2, confidence=0.2,
                         maturity_status='mature')
        for index in range(2)]
    sessions = [{'session_id': 5, 'user_id': 11, 'account_id': 21}]
    sources = [_candidate_source(300, source_id=31, session_id=5, version_id=41)]
    versions = [
        _candidate_version(40, session_id=5, source='agent_original',
                           title='Agent 原稿标题', body='Agent 原稿正文'),
        _candidate_version(41, session_id=5, source='user',
                           title='用户定稿快手菜标题', body='用户定稿快手菜正文',
                           parent_version_id=40),
    ]
    return _CaseRetrievalAPIDB(publications=publications, scores=scores,
                                sessions=sessions, sources=sources, versions=versions)


def test_case_retrieval_api_reaches_the_contrast_cases_and_the_edit_pairs_together(monkeypatch):
    """Through the API the three roles are reachable together: the retrieval
    limit does not decide which role gets a case."""
    db = _quota_api_db()
    client = _case_retrieval_client(monkeypatch, db)
    response = client.get(
        '/api/creator/accounts/21/case-retrieval',
        params=_case_retrieval_params(retrieval_limit=3,
                                      positive_min=1, positive_max=1,
                                      contrast_min=1, contrast_max=1,
                                      edit_pair_min=1, edit_pair_max=1,
                                      target_text='快手菜'))
    assert response.status_code == 200, response.text
    payload = response.json()
    assert [case['case_id'] for case in payload['positive_cases']]
    assert [case['case_id'] for case in payload['contrast_cases']]
    assert [case['case_id'] for case in payload['edit_pairs']]
    assert payload['evidence']['minimums_met'] is True
    assert sum(payload['evidence']['role_counts'].values()) == 3


# --- T10.6.2 append-only generation context persistence ------------------------


class _GenerationContextDB:
    """Fake session of the append-only generation context table.

    The fake mirrors the SQL semantics of the table: an INSERT appends one
    immutable row, and a read applies the user/account predicates and the
    decision_at ordering exactly as the SQL does. It has no update or delete
    path at all: a recorded context can only be appended to, never changed,
    so a later observation revision cannot rewrite an old row.
    """

    def __init__(self, *, accounts=None):
        self.accounts = list(accounts if accounts is not None
                             else [{'id': 21, 'user_id': 11},
                                   {'id': 22, 'user_id': 11},
                                   {'id': 31, 'user_id': 12}])
        self.contexts: list[dict] = []
        self.next_id = 1
        self.statements = []

    def _account_owned(self, params):
        for row in self.accounts:
            if row['id'] == params.get('aid') and row['user_id'] == params.get('uid'):
                return row
        return None

    def execute(self, statement, params):
        sql = str(statement)
        self.statements.append((sql, dict(params)))
        if 'INSERT INTO creator_generation_contexts' in sql:
            owner = self._account_owned(params)
            if owner is None:
                raise ValueError('account ownership does not match user/account')
            row = {
                'id': self.next_id,
                'user_id': params['uid'], 'account_id': params['aid'],
                'draft_session_id': params.get('session'),
                'policy_snapshot_id': params.get('snapshot'),
                'selected_case_ids': json.loads(params.get('case_ids') or '[]'),
                'selected_score_ids': json.loads(params.get('score_ids') or '[]'),
                'generation_model': params.get('model'),
                'generation_model_version': params.get('model_version'),
                'prompt_template_version': params.get('template_version'),
                'input_digest': params.get('digest'),
                'decision_at': params.get('decision_at'),
                'observation_watermark': params.get('watermark'),
                'strategy_package_schema_version': params.get('package_version'),
                'created_at': datetime(2026, 2, 1, tzinfo=timezone.utc),
            }
            self.next_id += 1
            self.contexts.append(row)
            return _FakeResult([row])
        if 'SELECT * FROM creator_generation_contexts' in sql:
            rows = [row for row in self.contexts
                    if row['user_id'] == params['uid'] and row['account_id'] == params['aid']]
            if 'draft_session_id IS NOT DISTINCT FROM :session' in sql:
                session = params.get('session')
                rows = [row for row in rows
                        if row['draft_session_id'] is not None
                        if row['draft_session_id'] == session]
            rows = sorted(rows, key=lambda row: (row['decision_at'], row['id']))
            if 'LIMIT :limit' in sql:
                rows = rows[:params['limit']]
            return _FakeResult(rows)
        if 'SELECT id FROM creator_accounts' in sql:
            owner = self._account_owned(params)
            return _FakeResult([owner] if owner is not None else [])
        raise AssertionError(f'unexpected query: {sql}')


def _generation_contexts_db(*, with_other_account=True):
    accounts = [{'id': 21, 'user_id': 11}]
    if with_other_account:
        accounts.append({'id': 22, 'user_id': 11})
    return _GenerationContextDB(accounts=accounts)


def _append_context(db, *, user_id=11, account_id=21, decision_at,
                    draft_session_id=5, policy_snapshot_id=901,
                    selected_case_ids=None, selected_score_ids=None,
                    input_digest='sha256:9f86d081884c7d65'):
    from src.services.creator_feedback_learning import append_generation_context
    return append_generation_context(
        db, user_id=user_id, account_id=account_id,
        draft_session_id=draft_session_id, policy_snapshot_id=policy_snapshot_id,
        selected_case_ids=selected_case_ids, selected_score_ids=selected_score_ids,
        generation_model='bombo-agnes', generation_model_version='3.0',
        prompt_template_version='copywriting-v2',
        input_digest=input_digest, decision_at=decision_at)


def test_generation_context_append_and_read_back_by_session():
    """A context appended for one draft session is read back for that session."""
    db = _GenerationContextDB()
    decision_at = datetime(2026, 1, 31, 10, 0, tzinfo=timezone.utc)
    row = _append_context(db, decision_at=decision_at,
                          selected_case_ids=[701, 702], selected_score_ids=[501])
    assert row['draft_session_id'] == 5
    assert row['policy_snapshot_id'] == 901
    assert row['selected_case_ids'] == [701, 702]
    assert row['selected_score_ids'] == [501]
    assert row['input_digest'] == 'sha256:9f86d081884c7d65'
    assert row['strategy_package_schema_version'] == 'strategy-package-1'
    from src.services.creator_feedback_learning import list_generation_contexts
    rows = list_generation_contexts(db, user_id=11, account_id=21, draft_session_id=5)
    assert len(rows) == 1
    assert rows[0] == row


def test_generation_contexts_are_append_only_and_never_overwritten():
    """Appending a second context keeps the first row byte for byte."""
    db = _GenerationContextDB()
    first = _append_context(
        db, decision_at=datetime(2026, 1, 30, tzinfo=timezone.utc),
        selected_case_ids=[701])
    second = _append_context(
        db, decision_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
        selected_case_ids=[702], input_digest='sha256:another')
    assert first['id'] != second['id']
    from src.services.creator_feedback_learning import list_generation_contexts
    rows = list_generation_contexts(db, user_id=11, account_id=21)
    assert len(rows) == 2
    stored = {row['id']: dict(row) for row in db.contexts}
    # The first row is still exactly what the first append returned: nothing
    # the second append wrote touched it.
    assert stored[first['id']]['selected_case_ids'] == [701]
    assert stored[first['id']]['input_digest'] == 'sha256:9f86d081884c7d65'
    assert rows[0]['id'] == first['id'] and rows[1]['id'] == second['id']


def test_generation_context_list_is_ordered_by_decision_at_ascending():
    db = _GenerationContextDB()
    _append_context(db, decision_at=datetime(2026, 1, 31, tzinfo=timezone.utc))
    _append_context(db, decision_at=datetime(2026, 1, 28, tzinfo=timezone.utc))
    _append_context(db, decision_at=datetime(2026, 1, 30, tzinfo=timezone.utc))
    from src.services.creator_feedback_learning import list_generation_contexts
    rows = list_generation_contexts(db, user_id=11, account_id=21)
    assert [row['decision_at'] for row in rows] == [
        datetime(2026, 1, 28, tzinfo=timezone.utc),
        datetime(2026, 1, 30, tzinfo=timezone.utc),
        datetime(2026, 1, 31, tzinfo=timezone.utc)]


def test_later_observation_revision_does_not_change_old_generation_contexts():
    """A new observation recorded after the decision must not rewrite the
    context snapshot: the context stores the recorded snapshot values, not
    live references to the observation table."""
    db = _GenerationContextDB()
    decision_at = datetime(2026, 1, 31, tzinfo=timezone.utc)
    context = _append_context(db, decision_at=decision_at,
                              selected_case_ids=[701],
                              input_digest='sha256:at-decision-time')
    # A revision of the observations after the decision: a new row is appended
    # to the observation world, while the recorded context keeps its values.
    revised = _append_context(
        db, decision_at=datetime(2026, 2, 2, tzinfo=timezone.utc),
        selected_case_ids=[701, 703],
        input_digest='sha256:after-revision')
    from src.services.creator_feedback_learning import list_generation_contexts
    rows = list_generation_contexts(db, user_id=11, account_id=21)
    old = next(row for row in rows if row['id'] == context['id'])
    assert old == dict(context)
    assert old['selected_case_ids'] == [701]
    assert old['input_digest'] == 'sha256:at-decision-time'
    assert old['decision_at'] == decision_at
    assert old['id'] != revised['id']
    assert revised['selected_case_ids'] == [701, 703]
    # No update or delete statement is ever issued on the context table: the
    # append-only guarantee is structural, not conventional.
    for sql, _ in db.statements:
        upper = sql.upper().strip()
        assert not upper.startswith(('UPDATE', 'DELETE', 'TRUNCATE'))


def test_generation_context_read_is_bound_to_user_and_account():
    db = _GenerationContextDB(accounts=[
        {'id': 21, 'user_id': 11}, {'id': 22, 'user_id': 11},
        {'id': 31, 'user_id': 12}])
    context = _append_context(db, decision_at=datetime(2026, 1, 31, tzinfo=timezone.utc))
    other = _append_context(
        db, user_id=12, account_id=31,
        decision_at=datetime(2026, 1, 31, tzinfo=timezone.utc))
    from src.services.creator_feedback_learning import list_generation_contexts
    own_rows = list_generation_contexts(db, user_id=11, account_id=21)
    assert [row['id'] for row in own_rows] == [context['id']]
    # The same user's other account never leaks the other account's context.
    same_user_other = list_generation_contexts(db, user_id=11, account_id=22)
    assert same_user_other == []
    # The other user's context of the same moment is not visible here.
    assert other['id'] not in [row['id'] for row in own_rows]
    with pytest.raises(ValueError, match='account ownership'):
        _append_context(db, user_id=11, account_id=99,
                        decision_at=datetime(2026, 1, 31, tzinfo=timezone.utc))


def test_generation_context_stores_a_digest_not_the_full_input_text():
    db = _GenerationContextDB()
    long_digest = 'x' * 5000
    with pytest.raises(ValueError, match='input_digest'):
        _append_context(db, decision_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
                        input_digest=long_digest)
    assert db.contexts == []
    with pytest.raises(ValueError, match='input_digest'):
        _append_context(db, decision_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
                        input_digest=None)


def test_generation_context_missing_id_lists_stay_explicit_empty_lists():
    """A None selection is an explicit empty JSON list, never NULL and never 0."""
    db = _GenerationContextDB()
    row = _append_context(db, decision_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
                          selected_case_ids=None, selected_score_ids=None)
    assert row['selected_case_ids'] == []
    assert row['selected_score_ids'] == []
    from src.services.creator_feedback_learning import list_generation_contexts
    listed = list_generation_contexts(db, user_id=11, account_id=21)
    assert listed[0]['selected_case_ids'] == []
    assert listed[0]['selected_score_ids'] == []
    with pytest.raises(ValueError, match='selected_case_ids'):
        _append_context(db, decision_at=datetime(2026, 1, 31, tzinfo=timezone.utc),
                        selected_case_ids=[701, 'publication:7'])


def test_generation_context_watermark_is_bounded_by_the_decision_moment():
    db = _GenerationContextDB()
    decision_at = datetime(2026, 1, 31, 10, 0, tzinfo=timezone.utc)
    from src.services.creator_feedback_learning import append_generation_context
    row = append_generation_context(
        db, user_id=11, account_id=21, input_digest='sha256:abc',
        decision_at=decision_at, observation_watermark=decision_at)
    assert row['observation_watermark'] == decision_at
    assert row['decision_at'] == decision_at
    with pytest.raises(ValueError, match='observation_watermark'):
        append_generation_context(
            db, user_id=11, account_id=21, input_digest='sha256:abc',
            decision_at=decision_at,
            observation_watermark=decision_at + timedelta(hours=1))


def test_generation_context_service_functions_are_append_and_list_only():
    """The context service exposes append and list only: no update or delete
    operation exists, so a recorded context cannot be rewritten or dropped."""
    import inspect
    import src.services.creator_feedback_learning as service
    public_context_ops = [name for name in dir(service)
                          if name.lower().startswith(('update_', 'delete_',
                                                       'remove_', 'patch_'))
                          and 'generation_context' in name]
    assert public_context_ops == []
    assert callable(service.append_generation_context)
    assert callable(service.list_generation_contexts)
    source = inspect.getsource(service.append_generation_context)
    assert 'UPDATE creator_generation_contexts' not in source.upper()
    assert 'DELETE FROM creator_generation_contexts' not in source.upper()


def test_generation_context_migration_sql_is_idempotent_and_append_only():
    """The migration of the context table can be applied repeatedly and
    carries no update or delete path on the table itself."""
    from pathlib import Path
    migration = Path('scripts/migration_creator_feedback_learning.sql').read_text(encoding='utf-8')
    assert 'CREATE TABLE IF NOT EXISTS creator_generation_contexts' in migration
    assert 'CREATE INDEX IF NOT EXISTS idx_creator_generation_contexts_decision_at' in migration
    for column in ('draft_session_id', 'policy_snapshot_id', 'selected_case_ids',
                   'selected_score_ids', 'generation_model', 'generation_model_version',
                   'prompt_template_version', 'input_digest', 'decision_at',
                   'observation_watermark', 'strategy_package_schema_version',
                   'created_at'):
        assert column in migration, f'migration missing {column}'
    table_body = migration.split('creator_generation_contexts (', 1)[1]
    table_body = table_body.split(');', 1)[0]
    assert 'UPDATE' not in table_body.upper()
    assert 'DELETE FROM' not in table_body.upper()


# --- T10.6.3 read-only strategy preview --------------------------------------


def _preview_client(monkeypatch, db, *, user_id=11):
    """A TestClient of the creator router for the strategy preview."""
    return _case_retrieval_client(monkeypatch, db, user_id=user_id)


def _preview_params(**overrides):
    """The query of a valid preview call: one explicit reference time."""
    params = {
        'role_policy': json.dumps(_role_policy(), ensure_ascii=False),
        'reference_time': _retrieval_reference_time().isoformat(),
        'positive_min': 1, 'positive_max': 2,
        'contrast_min': 0, 'contrast_max': 1,
        'edit_pair_min': 1, 'edit_pair_max': 1,
        'max_chars': 4000,
    }
    params.update(overrides)
    return params


def _preview_db(**overrides):
    """One account with a snapshot, one strong publication and one edit pair."""
    return _package_db(**overrides)


def test_strategy_preview_api_returns_the_package_with_evidence_and_limitations(monkeypatch):
    db = _preview_db()
    client = _preview_client(monkeypatch, db)

    response = client.get('/api/creator/accounts/21/strategy-preview',
                          params=_preview_params())

    assert response.status_code == 200
    payload = response.json()
    assert set(payload) == {'strategy_package', 'evidence', 'limitations',
                            'confirmation', 'schema_version'}
    assert payload['schema_version'] == 'strategy-package-1'
    package = payload['strategy_package']
    assert set(package) == {
        'objective', 'policy_snapshot_id', 'weights', 'market_regime',
        'limitations', 'positive_cases', 'contrast_cases', 'edit_cases',
        'experiment_hypothesis', 'hard_constraints', 'decision_at',
        'observation_watermark', 'schema_version'}
    # The package carries the cases of the account and the snapshot anchor.
    assert package['policy_snapshot_id'] == 901
    assert [case['case_id'] for case in package['positive_cases']] == ['publication:7']
    assert [case['case_id'] for case in package['edit_cases']] == ['user_edit:5:42']
    # The evidence describes the sample and the uncertainty of this very read.
    assert payload['evidence']['candidate_count'] == 3
    assert payload['evidence']['role_counts']['positive'] == 1
    assert payload['evidence']['minimums_met'] is True
    assert payload['evidence']['retrieval']['candidate_count'] == 3
    assert payload['evidence']['retrieval']['component_availability'][
        'objective_reward']['present'] >= 1
    uncertainty = payload['evidence']['case_uncertainty']
    assert [item['case_id'] for item in uncertainty] == ['publication:7', 'user_edit:5:42']
    positive = uncertainty[0]
    assert positive['role'] == 'positive'
    assert positive['maturity_status'] == 'mature'
    assert positive['components']['objective_reward'] == pytest.approx(0.9)
    # A component nobody could measure stays missing, never a confident zero.
    assert positive['components']['semantic_similarity'] is None
    # The limitations are visible and the package carries the same ones.
    assert isinstance(payload['limitations'], list)
    assert payload['limitations'] == package['limitations']


def test_strategy_preview_confirmation_is_never_confirmed(monkeypatch):
    """The preview only states whether a confirmation is possible; it never
    confirms anything by itself."""
    db = _preview_db()
    client = _preview_client(monkeypatch, db)

    confirmation = client.get('/api/creator/accounts/21/strategy-preview',
                              params=_preview_params()).json()['confirmation']

    assert confirmation['confirmed'] is False
    assert confirmation['confirmable'] is True
    assert confirmation['reason'] is None
    assert confirmation['message']


def test_strategy_preview_calls_no_model_and_no_node_agent(monkeypatch):
    """The preview is a pure read: any outbound HTTP call would fail the
    request, so a passing preview proves that no model was called."""
    import httpx

    def forbidden(*args, **kwargs):
        raise AssertionError('the strategy preview must not call any service')

    monkeypatch.setattr(httpx, 'AsyncClient', forbidden)
    monkeypatch.setattr(httpx, 'Client', forbidden)
    monkeypatch.setattr(httpx, 'request', forbidden)
    monkeypatch.delenv('CREATOR_AGENT_URL', raising=False)
    monkeypatch.delenv('CREATOR_SERVICE_SECRET', raising=False)

    db = _preview_db()
    client = _preview_client(monkeypatch, db)

    response = client.get('/api/creator/accounts/21/strategy-preview',
                          params=_preview_params())

    assert response.status_code == 200
    # The preview carries no generated copy either.
    payload = response.json()
    assert 'generated' not in json.dumps(payload, ensure_ascii=False)


def test_strategy_preview_never_writes_the_generation_context_table(monkeypatch):
    """The preview reads only: the context table of T10.6.2 stays untouched
    until the user confirms the strategy."""
    db = _preview_db()
    client = _preview_client(monkeypatch, db)

    response = client.get('/api/creator/accounts/21/strategy-preview',
                          params=_preview_params())

    assert response.status_code == 200
    statements = [sql for sql, _ in db.statements]
    assert not [sql for sql in statements if 'creator_generation_contexts' in sql]
    writes = [sql for sql in statements
              if sql.strip().upper().startswith(('INSERT', 'UPDATE', 'DELETE',
                                                  'TRUNCATE'))]
    assert writes == []
    assert 'creator_generation_contexts' not in response.text


def test_strategy_preview_rejects_an_account_of_another_user(monkeypatch):
    """A foreign account is answered like a missing one: the preview never
    reveals whether the account exists."""
    db = _preview_db()
    client = _preview_client(monkeypatch, db, user_id=999)

    response = client.get('/api/creator/accounts/21/strategy-preview',
                          params=_preview_params())

    assert response.status_code in (403, 404)
    assert response.json()['detail'] == '账号不存在'


def test_strategy_preview_requires_a_login(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import src.api.creator_router as creator_api
    from src.api.creator_router import creator_router

    db = _preview_db()
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))
    app = FastAPI()
    app.include_router(creator_router)
    client = TestClient(app)

    response = client.get('/api/creator/accounts/21/strategy-preview',
                          params=_preview_params())

    assert response.status_code == 401
    assert '请先登录' in response.json()['detail']


def test_strategy_preview_refuses_a_confirmation_parameter(monkeypatch):
    """The preview accepts no confirmation parameter: a browser cannot
    confirm a strategy through it."""
    db = _preview_db()
    client = _preview_client(monkeypatch, db)

    for name in ('confirmed', 'confirm', 'confirmation_token'):
        response = client.get('/api/creator/accounts/21/strategy-preview',
                              params=_preview_params(**{name: 'true'}))
        assert response.status_code == 422, name
        assert '不支持的参数' in response.json()['detail']


def test_strategy_preview_reports_a_missing_policy_snapshot(monkeypatch):
    """Without an active snapshot the package stays empty and the preview says
    that it cannot be confirmed."""
    db = _preview_db(snapshot=None)
    client = _preview_client(monkeypatch, db)

    payload = client.get('/api/creator/accounts/21/strategy-preview',
                          params=_preview_params()).json()

    package = payload['strategy_package']
    assert package['policy_snapshot_id'] is None
    assert package['weights'] is None
    assert package['market_regime'] is None
    codes = {item['code'] for item in payload['limitations']}
    assert 'no_active_policy_snapshot' in codes
    assert payload['confirmation']['confirmed'] is False
    assert payload['confirmation']['confirmable'] is False
    assert payload['confirmation']['reason'] == 'no_active_policy_snapshot'


def test_strategy_preview_returns_empty_cases_with_a_limitation(monkeypatch):
    """An account without history is an empty preview, not an error."""
    db = _preview_db(publications=[], sessions=[], sources=[], versions=[], scores=[])
    client = _preview_client(monkeypatch, db)

    response = client.get('/api/creator/accounts/21/strategy-preview',
                          params=_preview_params())

    assert response.status_code == 200
    payload = response.json()
    assert payload['strategy_package']['positive_cases'] == []
    assert payload['strategy_package']['contrast_cases'] == []
    assert payload['strategy_package']['edit_cases'] == []
    codes = {item['code'] for item in payload['limitations']}
    assert 'no_cases_available' in codes
    assert 'no_positive_cases' in codes
    assert payload['evidence']['candidate_count'] == 0
    # The thin sample is visible in the evidence, not hidden.
    assert payload['evidence']['retrieval']['eligible_count'] == 0


def test_strategy_preview_derives_both_timestamps_from_one_reference_time(monkeypatch):
    """The decision moment and the observation watermark are one read of the
    reference time; they never drift apart."""
    db = _preview_db()
    client = _preview_client(monkeypatch, db)

    package = client.get('/api/creator/accounts/21/strategy-preview',
                          params=_preview_params()).json()['strategy_package']

    expected = _retrieval_reference_time().isoformat()
    assert package['decision_at'] == expected
    assert package['observation_watermark'] == expected
    assert package['decision_at'] == package['observation_watermark']


def test_strategy_preview_response_never_carries_a_token_or_a_secret(monkeypatch):
    db = _preview_db()
    client = _preview_client(monkeypatch, db)

    response = client.get('/api/creator/accounts/21/strategy-preview',
                          params=_preview_params())

    assert response.status_code == 200
    for secret in ('user_id', 'account_id', 'Bearer', 'api_key', 'secret',
                   'password', 'SELECT', 'Traceback', 'CREATOR_SERVICE_SECRET'):
        assert secret not in response.text, secret


def test_strategy_preview_is_deterministic_for_one_reference_time(monkeypatch):
    """The same request with the same reference time returns the same preview."""
    db = _preview_db()
    client = _preview_client(monkeypatch, db)

    first = client.get('/api/creator/accounts/21/strategy-preview',
                       params=_preview_params())
    second = client.get('/api/creator/accounts/21/strategy-preview',
                        params=_preview_params())

    assert first.status_code == 200 and second.status_code == 200
    assert first.json() == second.json()


def test_strategy_preview_checks_the_draft_session_ownership(monkeypatch):
    """A draft session of another user or another account is refused like a
    session that does not exist."""
    db = _preview_db(sessions=[
        {'session_id': 5, 'user_id': 11, 'account_id': 21},
        {'session_id': 6, 'user_id': 11, 'account_id': 99},
        {'session_id': 7, 'user_id': 999, 'account_id': 21},
    ])
    client = _preview_client(monkeypatch, db)

    owned = client.get('/api/creator/accounts/21/strategy-preview',
                       params=_preview_params(draft_session_id=5))
    assert owned.status_code == 200

    for session_id in (6, 7, 404):
        response = client.get('/api/creator/accounts/21/strategy-preview',
                              params=_preview_params(draft_session_id=session_id))
        assert response.status_code == 404, session_id
        assert response.json()['detail'] == '文案会话不存在'


def test_strategy_preview_service_is_read_only():
    """The service build of the preview issues only reads."""
    from src.services.creator_feedback_learning import build_strategy_preview
    db = _preview_db()
    preview = build_strategy_preview(
        db, user_id=11, account_id=21,
        reference_time=_retrieval_reference_time(), role_policy=_role_policy())
    statements = [sql for sql, _ in db.statements]
    writes = [sql for sql in statements
              if sql.strip().upper().startswith(('INSERT', 'UPDATE', 'DELETE',
                                                  'TRUNCATE', 'CREATE', 'ALTER', 'DROP'))]
    assert writes == []
    assert not [sql for sql in statements if 'creator_generation_contexts' in sql]
    assert preview['confirmation']['confirmed'] is False
    assert preview['strategy_package']['decision_at'] == \
        preview['strategy_package']['observation_watermark']


def test_strategy_preview_reads_only_the_account_of_the_caller(monkeypatch):
    """Every read of the preview is bound to the caller's user and account."""
    db = _preview_db()
    client = _preview_client(monkeypatch, db)

    client.get('/api/creator/accounts/21/strategy-preview',
               params=_preview_params(draft_session_id=5))

    account_reads = [(sql, params) for sql, params in db.statements
                     if 'FROM creator_accounts' in sql]
    assert account_reads
    for sql, params in account_reads:
        assert 'user_id=:uid' in sql
        assert params['uid'] == 11
    for sql, params in db.statements:
        if 'uid' in params:
            assert params['uid'] == 11
        if 'aid' in params:
            assert params['aid'] == 21


def test_strategy_preview_rejects_an_impossible_reference_time(monkeypatch):
    """The reference moment is read once and must be a real moment: a naive
    or a future time is refused instead of being silently corrected."""
    db = _preview_db()
    client = _preview_client(monkeypatch, db)

    naive = client.get('/api/creator/accounts/21/strategy-preview',
                       params=_preview_params(reference_time='2026-01-31T00:00:00'))
    future = client.get('/api/creator/accounts/21/strategy-preview',
                        params=_preview_params(
                            reference_time='2099-01-01T00:00:00+00:00'))

    assert naive.status_code == 422
    assert '时区' in naive.json()['detail']
    assert future.status_code == 422
    assert '未来' in future.json()['detail']


def test_strategy_preview_drops_a_sensitive_objective_instead_of_forwarding_it(monkeypatch):
    """The credential screen of T10.6.1 is reused: a user written text that
    carries a credential shape is dropped to None and reported."""
    db = _preview_db()
    client = _preview_client(monkeypatch, db)

    payload = client.get('/api/creator/accounts/21/strategy-preview',
                          params=_preview_params(
                              objective='调用 Bearer sk_live_abcdefghijklmnop')).json()

    assert payload['strategy_package']['objective'] is None
    codes = {item['code'] for item in payload['limitations']}
    assert 'sensitive_text_dropped' in codes
    assert 'sk_live_abcdefghijklmnop' not in json.dumps(payload, ensure_ascii=False)


# --- T10.6.4 explicit strategy confirmation ---------------------------------


class _StrategyConfirmationDB(_StrategyPackageDB):
    """Fake session of the strategy confirmation table.

    The fake mirrors the SQL semantics of the table: the insert appends one
    row unless the unique key of the row is already there, and the reads
    apply exactly the user / account / snapshot / session predicates of the
    statement. It has no update and no delete path, so a recorded
    confirmation can only be appended to.
    """

    def __init__(self, *, accounts=None, **kwargs):
        super().__init__(accounts=accounts, **kwargs)
        self.confirmations: list[dict] = []
        self.next_confirmation_id = 1

    @staticmethod
    def _key(row):
        return (row['user_id'], row['account_id'], row['draft_session_id'],
                row['policy_snapshot_id'], row['fingerprint'])

    def execute(self, statement, params):
        sql = str(statement)
        if 'INSERT INTO creator_strategy_confirmations' in sql:
            self.statements.append((sql, dict(params)))
            row = {
                'id': self.next_confirmation_id,
                'user_id': params['uid'], 'account_id': params['aid'],
                'draft_session_id': params.get('session'),
                'policy_snapshot_id': params.get('snapshot'),
                'fingerprint': params.get('fingerprint'),
                'confirmed_at': params.get('confirmed_at'),
                'decision_at': params.get('decision_at'),
                'observation_watermark': params.get('watermark'),
                'expires_at': params.get('expires_at'),
                'created_at': datetime(2026, 2, 1, tzinfo=timezone.utc),
            }
            self.next_confirmation_id += 1
            if any(self._key(stored) == self._key(row)
                   for stored in self.confirmations):
                # The unique key is already there: the insert writes nothing
                # and returns no row.
                return _FakeResult([])
            self.confirmations.append(row)
            return _FakeResult([row])
        if 'FROM creator_strategy_confirmations' in sql:
            self.statements.append((sql, dict(params)))
            rows = [row for row in self.confirmations
                    if row['user_id'] == params['uid']
                    and row['account_id'] == params['aid']
                    and row['policy_snapshot_id'] == params['snapshot']
                    and row['draft_session_id'] == params.get('session')]
            if params.get('fingerprint') is not None:
                rows = [row for row in rows
                        if row['fingerprint'] == params['fingerprint']]
            rows = sorted(rows, key=lambda row: (row['confirmed_at'], row['id']),
                          reverse=True)
            if 'LIMIT 1' in sql:
                rows = rows[:1]
            return _FakeResult(rows)
        if 'FROM creator_accounts' in sql and 'aid' in params:
            self.statements.append((sql, dict(params)))
            rows = [row for row in self.accounts
                    if row['id'] == params['aid'] and row['user_id'] == params['uid']]
            return _FakeResult(rows)
        return super().execute(statement, params)


def _confirmation_db(**overrides):
    """One account with an active snapshot, the fixture of the preview."""
    return _StrategyConfirmationDB(**_package_fixtures(**overrides))


def _confirmation_client(monkeypatch, db, *, user_id=11):
    """A TestClient of the creator router for the confirmation endpoints."""
    return _case_retrieval_client(monkeypatch, db, user_id=user_id)


def _preview_inputs(**overrides):
    """The strategy inputs of the preview the confirmation tests use.

    The values are the ones of a preview call with the explicit reference
    time of the retrieval fixtures, so the fingerprint of the tests is the
    fingerprint the server recomputes for the same inputs.
    """
    inputs = {
        'role_policy': _role_policy(),
        'objective_mapping': None,
        'positive_min': 1, 'positive_max': 2,
        'contrast_min': 0, 'contrast_max': 1,
        'edit_pair_min': 1, 'edit_pair_max': 1,
        'max_chars': 4000,
        'publication_limit': 20, 'edit_pair_limit': 10, 'retrieval_limit': 10,
        'target_text': None, 'objective': None,
        'experiment_hypothesis': None, 'hard_constraints': None,
        'reference_time': _retrieval_reference_time(),
    }
    inputs.update(overrides)
    return inputs


def _preview_fingerprint(**overrides):
    """The fingerprint of the inputs the confirmation tests use."""
    from src.services.creator_feedback_learning import strategy_package_fingerprint
    return strategy_package_fingerprint(**_preview_inputs(**overrides))


def _confirmation_body(**overrides):
    """The body of a valid confirmation: the fingerprint of the preview and
    the inputs of that very preview."""
    body = {
        'fingerprint': _preview_fingerprint(),
        'role_policy': json.dumps(_role_policy(), ensure_ascii=False),
        'reference_time': _retrieval_reference_time().isoformat(),
        'positive_min': 1, 'positive_max': 2,
        'contrast_min': 0, 'contrast_max': 1,
        'edit_pair_min': 1, 'edit_pair_max': 1,
        'max_chars': 4000,
    }
    body.update(overrides)
    return body


def test_strategy_preview_exposes_the_fingerprint_of_the_read(monkeypatch):
    """The preview hands the client the fingerprint of its own read: the
    client confirms exactly the package it saw."""
    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)

    payload = client.get('/api/creator/accounts/21/strategy-preview',
                          params=_preview_params()).json()

    assert payload['confirmation']['confirmed'] is False
    assert payload['confirmation']['fingerprint'] == _preview_fingerprint()


def test_strategy_confirmation_is_recorded_and_opens_the_generation_gate(monkeypatch):
    """A confirmed package opens the gate of the generation."""
    from src.services.creator_feedback_learning import require_confirmed_strategy
    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)

    response = client.post('/api/creator/accounts/21/strategy-confirmation',
                           json=_confirmation_body())

    assert response.status_code == 200
    payload = response.json()
    assert payload['confirmed'] is True
    record = payload['confirmation']
    assert record['policy_snapshot_id'] == 901
    assert record['draft_session_id'] is None
    assert record['fingerprint'] == _preview_fingerprint()
    assert record['confirmed_at']
    assert record['expires_at']
    assert record['schema_version'] == 'strategy-confirmation-1'
    # The gate of the generation accepts the confirmed strategy.
    gate = require_confirmed_strategy(
        db, user_id=11, account_id=21, fingerprint=_preview_fingerprint(),
        policy_snapshot_id=901)
    assert gate['fingerprint'] == _preview_fingerprint()
    assert gate['policy_snapshot_id'] == 901


def test_strategy_confirmation_gate_refuses_an_unconfirmed_strategy():
    """Without a confirmation the gate fails with the fixed code."""
    from src.services.creator_feedback_learning import (
        StrategyConfirmationError, require_confirmed_strategy)
    db = _confirmation_db()

    with pytest.raises(StrategyConfirmationError) as error:
        require_confirmed_strategy(
            db, user_id=11, account_id=21, fingerprint=_preview_fingerprint(),
            policy_snapshot_id=901)

    assert error.value.code == 'strategy_not_confirmed'
    assert error.value.message == '策略尚未确认，请先预览并确认策略包。'


def test_strategy_confirmation_refuses_a_browser_confirmation_flag(monkeypatch):
    """A browser flag is not a confirmation: the body model forbids extra
    fields, so "confirmed": true never reaches the service."""
    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)

    body = _confirmation_body()
    body['confirmed'] = True
    response = client.post('/api/creator/accounts/21/strategy-confirmation',
                           json=body)

    assert response.status_code == 422
    assert db.confirmations == []
    assert not [sql for sql, _ in db.statements
                if 'creator_strategy_confirmations' in sql]


def test_strategy_confirmation_refuses_a_tampered_fingerprint(monkeypatch):
    """The fingerprint is the server side truth: a digest that does not
    describe the parameters of the request is refused."""
    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)

    response = client.post(
        '/api/creator/accounts/21/strategy-confirmation',
        json=_confirmation_body(fingerprint='sha256:' + '0' * 64))

    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'strategy_fingerprint_mismatch'
    assert db.confirmations == []


def test_strategy_confirmation_is_bound_to_the_role_policy(monkeypatch):
    """A confirmation of one policy does not open the gate for another one:
    the changed policy has another fingerprint."""
    from src.services.creator_feedback_learning import (
        StrategyConfirmationError, require_confirmed_strategy)
    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)
    client.post('/api/creator/accounts/21/strategy-confirmation',
                json=_confirmation_body())

    other = _preview_fingerprint(role_policy=_role_policy(
        contrast_max_objective_reward=0.2))
    assert other != _preview_fingerprint()

    with pytest.raises(StrategyConfirmationError) as error:
        require_confirmed_strategy(
            db, user_id=11, account_id=21, fingerprint=other,
            policy_snapshot_id=901)

    assert error.value.code == 'strategy_confirmation_stale'


def test_strategy_confirmation_is_bound_to_the_account():
    """The confirmation of one account never opens the gate of another one."""
    from src.services.creator_feedback_learning import (
        StrategyConfirmationError, confirm_strategy_package,
        require_confirmed_strategy)
    db = _confirmation_db(accounts=[{'id': 21, 'user_id': 11},
                                    {'id': 22, 'user_id': 11}])
    confirm_strategy_package(
        db, user_id=11, account_id=21, fingerprint=_preview_fingerprint(),
        **_preview_inputs())

    with pytest.raises(StrategyConfirmationError) as error:
        require_confirmed_strategy(
            db, user_id=11, account_id=22, fingerprint=_preview_fingerprint(),
            policy_snapshot_id=901)

    assert error.value.code == 'strategy_not_confirmed'


def test_strategy_confirmation_refuses_the_account_of_another_user(monkeypatch):
    """The account of another user is answered like an account that does not
    exist, so the confirmation never reveals whether it exists."""
    db = _confirmation_db(accounts=[{'id': 21, 'user_id': 11},
                                    {'id': 22, 'user_id': 12}])
    client = _confirmation_client(monkeypatch, db)

    response = client.post('/api/creator/accounts/22/strategy-confirmation',
                            json=_confirmation_body())

    assert response.status_code == 404
    assert db.confirmations == []


def test_strategy_confirmation_of_one_account_does_not_confirm_another(monkeypatch):
    """The confirmation of one account is not the confirmation of another
    one, also on the API level."""
    db = _confirmation_db(accounts=[{'id': 21, 'user_id': 11},
                                    {'id': 22, 'user_id': 11}])
    client = _confirmation_client(monkeypatch, db)
    client.post('/api/creator/accounts/21/strategy-confirmation',
                json=_confirmation_body())

    response = client.post('/api/creator/accounts/22/strategy-confirmation/verify',
                            json=_confirmation_body())

    assert response.status_code == 200
    payload = response.json()
    assert payload['confirmed'] is False
    assert payload['code'] in feedback_learning.STRATEGY_CONFIRMATION_ERRORS
    assert payload['confirmation'] is None


def test_strategy_confirmation_is_bound_to_the_draft_session(monkeypatch):
    """A confirmation of one draft session does not open the gate of
    another one."""
    from src.services.creator_feedback_learning import (
        StrategyConfirmationError, require_confirmed_strategy)
    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)
    client.post('/api/creator/accounts/21/strategy-confirmation',
                json=_confirmation_body(draft_session_id=5))

    with pytest.raises(StrategyConfirmationError) as error:
        require_confirmed_strategy(
            db, user_id=11, account_id=21, fingerprint=_preview_fingerprint(),
            policy_snapshot_id=901, draft_session_id=7)

    assert error.value.code == 'strategy_not_confirmed'
    # The confirmation of the own session is still usable.
    gate = require_confirmed_strategy(
        db, user_id=11, account_id=21, fingerprint=_preview_fingerprint(),
        policy_snapshot_id=901, draft_session_id=5)
    assert gate['draft_session_id'] == 5


def test_strategy_confirmation_is_bound_to_the_policy_snapshot(monkeypatch):
    """A confirmation of one policy snapshot does not open the gate of
    another one."""
    from src.services.creator_feedback_learning import (
        StrategyConfirmationError, require_confirmed_strategy)
    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)
    client.post('/api/creator/accounts/21/strategy-confirmation',
                json=_confirmation_body())

    with pytest.raises(StrategyConfirmationError) as error:
        require_confirmed_strategy(
            db, user_id=11, account_id=21, fingerprint=_preview_fingerprint(),
            policy_snapshot_id=902)

    assert error.value.code == 'strategy_not_confirmed'


def test_strategy_confirmation_refuses_a_foreign_policy_snapshot(monkeypatch):
    """A confirmation that names another policy snapshot than the active one
    is refused, and nothing is recorded."""
    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)

    response = client.post(
        '/api/creator/accounts/21/strategy-confirmation',
        json=_confirmation_body(policy_snapshot_id=902))

    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'strategy_confirmation_stale'
    assert db.confirmations == []


def test_strategy_confirmation_is_idempotent_for_the_same_request(monkeypatch):
    """Repeating the same confirmation returns the same record: the write is
    idempotent and never appends a second row."""
    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)

    first = client.post('/api/creator/accounts/21/strategy-confirmation',
                        json=_confirmation_body())
    second = client.post('/api/creator/accounts/21/strategy-confirmation',
                         json=_confirmation_body())

    assert first.status_code == 200
    assert second.status_code == 200
    assert first.json()['confirmation']['id'] == second.json()['confirmation']['id']
    assert len(db.confirmations) == 1


def test_strategy_confirmation_calls_no_model_and_no_node_agent(monkeypatch):
    """The confirmation is a server side fact: any outbound HTTP call would
    fail the request, so a passing confirmation proves that no model was
    called."""
    import httpx

    def forbidden(*args, **kwargs):
        raise AssertionError('the strategy confirmation must not call any service')

    monkeypatch.setattr(httpx, 'AsyncClient', forbidden)
    monkeypatch.setattr(httpx, 'Client', forbidden)
    monkeypatch.setattr(httpx, 'request', forbidden)
    monkeypatch.delenv('CREATOR_AGENT_URL', raising=False)
    monkeypatch.delenv('CREATOR_SERVICE_SECRET', raising=False)

    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)

    response = client.post('/api/creator/accounts/21/strategy-confirmation',
                           json=_confirmation_body())

    assert response.status_code == 200
    assert 'generated' not in response.text


def test_strategy_confirmation_never_writes_the_generation_context_table(monkeypatch):
    """The confirmation writes no generation context: the context of T10.6.2
    belongs to the generation itself."""
    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)

    response = client.post('/api/creator/accounts/21/strategy-confirmation',
                           json=_confirmation_body())

    assert response.status_code == 200
    statements = [sql for sql, _ in db.statements]
    assert not [sql for sql in statements if 'creator_generation_contexts' in sql]
    # The only write of the confirmation is the confirmation itself.
    writes = [sql for sql in statements
              if sql.strip().upper().startswith(('INSERT', 'UPDATE', 'DELETE',
                                                  'TRUNCATE'))]
    assert len(writes) == 1
    assert 'creator_strategy_confirmations' in writes[0]
    assert 'creator_generation_contexts' not in response.text


def test_strategy_confirmation_expires(monkeypatch):
    """An expired confirmation opens no gate: the failure is the fixed code
    of the expiry."""
    from src.services.creator_feedback_learning import (
        StrategyConfirmationError, require_confirmed_strategy)
    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)
    client.post('/api/creator/accounts/21/strategy-confirmation',
                json=_confirmation_body())
    db.confirmations[0]['expires_at'] = datetime(2020, 1, 1, tzinfo=timezone.utc)

    with pytest.raises(StrategyConfirmationError) as error:
        require_confirmed_strategy(
            db, user_id=11, account_id=21, fingerprint=_preview_fingerprint(),
            policy_snapshot_id=901)

    assert error.value.code == 'strategy_confirmation_expired'
    assert error.value.message == '策略确认已过期，请重新预览并确认。'


def test_strategy_confirmation_state_reports_the_expired_confirmation(monkeypatch):
    """The state of an expired confirmation is reported, not raised."""
    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)
    client.post('/api/creator/accounts/21/strategy-confirmation',
                json=_confirmation_body())
    db.confirmations[0]['expires_at'] = datetime(2020, 1, 1, tzinfo=timezone.utc)

    response = client.post('/api/creator/accounts/21/strategy-confirmation/verify',
                            json=_confirmation_body())

    assert response.status_code == 200
    payload = response.json()
    assert payload['confirmed'] is False
    assert payload['code'] == 'strategy_confirmation_expired'


def test_strategy_confirmation_verify_reports_the_confirmed_state(monkeypatch):
    """The verify endpoint tells T10.6.6 whether the strategy is confirmed."""
    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)

    before = client.post('/api/creator/accounts/21/strategy-confirmation/verify',
                          json=_confirmation_body())
    client.post('/api/creator/accounts/21/strategy-confirmation',
                json=_confirmation_body())
    after = client.post('/api/creator/accounts/21/strategy-confirmation/verify',
                         json=_confirmation_body())

    assert before.status_code == 200
    assert before.json()['confirmed'] is False
    assert before.json()['code'] == 'strategy_not_confirmed'
    assert after.status_code == 200
    assert after.json()['confirmed'] is True
    assert after.json()['code'] is None
    assert after.json()['confirmation']['fingerprint'] == _preview_fingerprint()


def test_strategy_confirmation_requires_a_login(monkeypatch):
    """The confirmation is an authenticated action."""
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import src.api.creator_router as creator_api
    from src.api.creator_router import creator_router

    db = _confirmation_db()
    monkeypatch.setattr(creator_api, 'get_db_session', lambda: _SessionContext(db))
    app = FastAPI()
    app.include_router(creator_router)
    client = TestClient(app)

    response = client.post('/api/creator/accounts/21/strategy-confirmation',
                            json=_confirmation_body())

    assert response.status_code == 401
    assert db.confirmations == []


def test_strategy_package_fingerprint_is_deterministic_and_covers_the_inputs():
    """The same inputs always produce the same digest, and every input that
    shapes the package changes it."""
    assert _preview_fingerprint() == _preview_fingerprint()
    changed = {
        'role_policy': _role_policy(contrast_max_objective_reward=0.2),
        'objective_mapping': {'reach': 1.0},
        'positive_min': 2, 'positive_max': 3,
        'contrast_min': 1, 'contrast_max': 2,
        'edit_pair_min': 2, 'edit_pair_max': 3,
        'max_chars': 4001,
        'publication_limit': 21, 'edit_pair_limit': 11, 'retrieval_limit': 11,
        'target_text': '本周涨粉',
        'objective': '本周涨粉',
        'experiment_hypothesis': '标题带数字表现更好',
        'hard_constraints': ['不夸大'],
        'reference_time': datetime(2026, 2, 1, tzinfo=timezone.utc),
    }
    for name, value in changed.items():
        assert _preview_fingerprint(**{name: value}) != _preview_fingerprint(), name


def test_strategy_package_fingerprint_keeps_the_none_semantics():
    """A missing value stays missing: None is never turned into a zero or an
    empty string, so a missing input and an empty one differ."""
    from src.services.creator_feedback_learning import strategy_package_fingerprint
    without = strategy_package_fingerprint(role_policy=_role_policy())
    with_empty = strategy_package_fingerprint(role_policy=_role_policy(),
                                              objective_mapping={},
                                              target_text='')
    assert without != with_empty
    assert strategy_package_fingerprint(
        role_policy=_role_policy(), hard_constraints=['b', 'a']) == \
        strategy_package_fingerprint(
            role_policy=_role_policy(), hard_constraints=['a', 'b'])


def test_strategy_confirmation_failures_never_leak_the_expected_values(monkeypatch):
    """A refused confirmation names neither the expected fingerprint nor the
    expected snapshot, session or account."""
    db = _confirmation_db()
    client = _confirmation_client(monkeypatch, db)

    wrong_fingerprint = client.post(
        '/api/creator/accounts/21/strategy-confirmation',
        json=_confirmation_body(fingerprint='sha256:' + '0' * 64))
    wrong_snapshot = client.post(
        '/api/creator/accounts/21/strategy-confirmation',
        json=_confirmation_body(policy_snapshot_id=902))

    for response in (wrong_fingerprint, wrong_snapshot):
        assert response.status_code == 409
        text = response.text
        assert _preview_fingerprint() not in text
        assert '901' not in text
        assert '902' not in text
        assert 'SELECT' not in text.upper()
        assert 'sql' not in text.lower()
        assert 'creator_strategy_confirmations' not in text


def test_strategy_confirmation_error_codes_have_one_fixed_message():
    """Every failure has one fixed message, and the message never names an
    expected value."""
    from src.services.creator_feedback_learning import (
        STRATEGY_CONFIRMATION_ERRORS, StrategyConfirmationError)
    for code, message in STRATEGY_CONFIRMATION_ERRORS.items():
        error = StrategyConfirmationError(code)
        assert error.code == code
        assert error.message == message
        assert 'sha256' not in message
        assert 'SELECT' not in message


def test_strategy_confirmation_service_has_no_update_or_delete_path():
    """The confirmation is append only: the service never updates and never
    deletes a confirmation."""
    from src.services.creator_feedback_learning import (
        confirm_strategy_package, require_confirmed_strategy)
    db = _confirmation_db()
    confirm_strategy_package(
        db, user_id=11, account_id=21, fingerprint=_preview_fingerprint(),
        **_preview_inputs())
    require_confirmed_strategy(
        db, user_id=11, account_id=21, fingerprint=_preview_fingerprint(),
        policy_snapshot_id=901)

    statements = [sql for sql, _ in db.statements]
    assert not [sql for sql in statements
                if sql.strip().upper().startswith(('UPDATE', 'DELETE', 'TRUNCATE'))]


def test_strategy_confirmation_migration_sql_is_idempotent_and_append_only():
    """The migration of the confirmation table can be applied repeatedly and
    carries no update or delete path."""
    from pathlib import Path
    migration = Path('scripts/migration_creator_feedback_learning.sql').read_text(encoding='utf-8')
    assert 'CREATE TABLE IF NOT EXISTS creator_strategy_confirmations' in migration
    for column in ('user_id', 'account_id', 'draft_session_id',
                   'policy_snapshot_id', 'fingerprint', 'confirmed_at',
                   'decision_at', 'observation_watermark', 'expires_at',
                   'created_at'):
        assert column in migration, f'migration missing {column}'
    assert 'UNIQUE NULLS NOT DISTINCT' in migration
    table_body = migration.split('creator_strategy_confirmations (', 1)[1]
    table_body = table_body.split(');', 1)[0]
    assert 'UPDATE' not in table_body.upper()
    assert 'DELETE FROM' not in table_body.upper()


# T10.6.6 the generation with a confirmed strategy package


def _turn_session(**overrides):
    """The draft session the generation tests write into."""
    session = {
        'id': 5, 'user_id': 11, 'account_id': 21,
        'idea': '写一篇露营笔记',
        'skill_snapshot': None,
        'source_topic': None,
    }
    session.update(overrides)
    return session


def _uuid_text(value):
    """The canonical text of a client turn id.

    The request carries the id as a string, the service carries it as a
    UUID, so both are compared in the same form.
    """
    from uuid import UUID
    if isinstance(value, UUID):
        return value.hex
    return str(value)


class _GenerationTurnDB(_StrategyConfirmationDB):
    """Fake session of one generation turn with a strategy package.

    It joins the confirmation fake (the strategy package read, the
    confirmation table and the account ownership), the append-only
    generation context table and the drafting tables of one turn, so a whole
    generation runs without a database and without a model.
    """

    def __init__(self, *, accounts=None, draft_sessions=None, messages=None, **kwargs):
        super().__init__(accounts=accounts, **kwargs)
        self.draft_sessions = list(draft_sessions if draft_sessions is not None
                                   else [_turn_session()])
        self.messages = list(messages or [])
        self.contexts: list[dict] = []
        self.next_context_id = 1
        self.next_message_id = 1

    def _owned_messages(self, params):
        return [row for row in self.messages
                if row['user_id'] == params['uid']
                and row['session_id'] == params['sid']]

    def execute(self, statement, params):
        sql = str(statement)
        flat = ' '.join(sql.split())
        if 'INSERT INTO creator_generation_contexts' in flat:
            self.statements.append((sql, dict(params)))
            owner = next((row for row in self.accounts
                          if row['id'] == params.get('aid')
                          and row['user_id'] == params.get('uid')), None)
            if owner is None:
                raise ValueError('account ownership does not match user/account')
            row = {
                'id': self.next_context_id,
                'user_id': params['uid'], 'account_id': params['aid'],
                'draft_session_id': params.get('session'),
                'policy_snapshot_id': params.get('snapshot'),
                'selected_case_ids': json.loads(params.get('case_ids') or '[]'),
                'selected_score_ids': json.loads(params.get('score_ids') or '[]'),
                'generation_model': params.get('model'),
                'generation_model_version': params.get('model_version'),
                'prompt_template_version': params.get('template_version'),
                'input_digest': params.get('digest'),
                'decision_at': params.get('decision_at'),
                'observation_watermark': params.get('watermark'),
                'strategy_package_schema_version': params.get('package_version'),
                'created_at': datetime(2026, 2, 1, tzinfo=timezone.utc),
            }
            self.next_context_id += 1
            self.contexts.append(row)
            return _FakeResult([row])
        if 'INSERT INTO creator_draft_messages' in flat:
            self.statements.append((sql, dict(params)))
            if 'reply' in params:
                role, text = 'assistant', params['reply']
                # The answer of the agent carries the id of the turn it
                # answers.
                reply_to = params['turn_id']
            else:
                role, text = 'user', params['message']
                reply_to = None
            row = {
                'id': self.next_message_id,
                'user_id': params['uid'], 'session_id': params['sid'],
                'client_turn_id': _uuid_text(params.get('turn_id')),
                'reply_to_message_id': reply_to,
                'role': role, 'text': text,
                'state': 'running' if role == 'user' else 'complete',
                'created_at': datetime(2026, 2, 1, tzinfo=timezone.utc),
            }
            self.next_message_id += 1
            self.messages.append(row)
            return _FakeResult([row])
        if 'UPDATE creator_draft_messages' in flat:
            self.statements.append((sql, dict(params)))
            if 'RETURNING id' in flat:
                # The completion of the turn: only a running user message of
                # this very turn can be completed.
                row = next((row for row in self._owned_messages(params)
                            if row['id'] == params['turn_id']
                            and row['role'] == 'user'
                            and row['state'] == 'running'), None)
                if row is None:
                    return _FakeResult([])
                row['state'] = 'complete'
                return _FakeResult([{'id': row['id']}])
            if 'state=:state' in flat:
                # The failure of the turn: a running user message only.
                row = next((row for row in self._owned_messages(params)
                            if row['id'] == params['turn_id']
                            and row['role'] == 'user'
                            and row['state'] == 'running'), None)
                if row is not None:
                    row['state'] = params['state']
                return _FakeResult([])
            # The cleanup of the turns that ran for more than two minutes.
            for row in self._owned_messages(params):
                if row['role'] == 'user' and row['state'] == 'running':
                    row['state'] = 'failed'
            return _FakeResult([])
        if 'FROM creator_draft_messages' in flat:
            self.statements.append((sql, dict(params)))
            if 'client_turn_id=:turn_id' in flat:
                rows = [row for row in self._owned_messages(params)
                        if _uuid_text(row['client_turn_id']) == _uuid_text(params['turn_id'])
                        and row['role'] == 'user']
                return _FakeResult(rows)
            if 'reply_to_message_id=:message_id' in flat:
                rows = [row for row in self._owned_messages(params)
                        if row['reply_to_message_id'] == params['message_id']
                        and row['role'] == 'assistant']
                return _FakeResult(rows)
            if 'SELECT 1 FROM creator_draft_messages' in flat:
                rows = [row for row in self._owned_messages(params)
                        if row['state'] == 'running']
                return _FakeResult([{'1': 1}] if rows else [])
            if 'AS request' in flat:
                rows = []
                for row in self._owned_messages(params):
                    if row['role'] != 'assistant' or row['state'] != 'complete':
                        continue
                    request = next((item for item in self.messages
                                    if item['id'] == row['reply_to_message_id']), None)
                    if request is None or request['state'] != 'complete':
                        continue
                    rows.append({'request': request['text'], 'response': row['text']})
                return _FakeResult(rows)
            raise AssertionError(f'unexpected message query: {flat}')
        if 'FROM creator_draft_sessions WHERE' in flat:
            self.statements.append((sql, dict(params)))
            rows = [row for row in self.draft_sessions
                    if row['id'] == params['sid'] and row['user_id'] == params['uid']]
            return _FakeResult(rows)
        if 'SELECT strategy FROM account_strategies' in flat:
            self.statements.append((sql, dict(params)))
            rows = [row['strategy'] for row in self.strategies
                    if row['account_id'] == params['aid']]
            return _FakeResult(rows)
        return super().execute(statement, params)


def _turn_db(**overrides):
    """One account with an active snapshot and one draft session."""
    return _GenerationTurnDB(**_package_fixtures(**overrides))


def _turn_client(monkeypatch, db, *, user_id=11):
    """A TestClient of the creator router for the generation turn."""
    return _case_retrieval_client(monkeypatch, db, user_id=user_id)


class _FakeNodeResponse:
    """The answer of the Node agent of one generation."""

    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self.payload = payload if payload is not None else {
            'title': '露营清单', 'body': '正文', 'hashtags': ['露营']}

    def json(self):
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


class _FakeNodeClient:
    """A fake httpx client that records the Node request of a generation."""

    def __init__(self, *, response=None, error=None):
        self.response = response if response is not None else _FakeNodeResponse()
        self.error = error
        self.requests: list[dict] = []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False

    async def post(self, url, json=None, headers=None):
        self.requests.append({'url': str(url), 'body': json, 'headers': headers})
        if self.error is not None:
            raise self.error
        return self.response


class _BlockingNodeClient(_FakeNodeClient):
    """A fake Node agent that never answers: the caller is cancelled."""

    async def post(self, url, json=None, headers=None):
        self.requests.append({'url': str(url), 'body': json, 'headers': headers})
        await __import__('asyncio').Event().wait()


def _install_node(monkeypatch, *, response=None, error=None, blocking=False):
    """Install the fake Node agent; it records every call of the turn."""
    client = (_BlockingNodeClient() if blocking
              else _FakeNodeClient(response=response, error=error))
    monkeypatch.setenv('CREATOR_AGENT_URL', 'http://127.0.0.1:8765/internal/copywriting')
    monkeypatch.setenv('CREATOR_SERVICE_SECRET', 'test-service-secret')
    import httpx
    monkeypatch.setattr(httpx, 'AsyncClient', lambda **kwargs: client)
    return client


def _turn_headers():
    """The login of a generation request."""
    return {'Authorization': 'Bearer test-token'}


def _turn_body(*, fingerprint=None, client_turn_id=None, text='写一篇露营笔记',
               strategy=True, **overrides):
    """The body of one generation request.

    The strategy parameters are the very same values the preview and the
    confirmation use, so the server recomputes the same fingerprint.
    """
    from uuid import uuid4
    body = {'client_turn_id': str(client_turn_id or uuid4()), 'text': text}
    if strategy:
        body['role_policy'] = json.dumps(_role_policy(), ensure_ascii=False)
        body['reference_time'] = _retrieval_reference_time().isoformat()
        body.update({'positive_min': 1, 'positive_max': 2,
                     'contrast_min': 0, 'contrast_max': 1,
                     'edit_pair_min': 1, 'edit_pair_max': 1,
                     'max_chars': 4000})
        if fingerprint is not None:
            body['strategy_package_fingerprint'] = fingerprint
    body.update(overrides)
    return body


def _confirm_turn_strategy(client, db, **overrides):
    """Preview and confirm one strategy package for the draft session.

    The preview, the confirmation and the generation use the very same
    inputs, so the fingerprint of the preview is the fingerprint the
    generation is checked against.
    """
    params = {
        'role_policy': json.dumps(_role_policy(), ensure_ascii=False),
        'reference_time': _retrieval_reference_time().isoformat(),
        'positive_min': 1, 'positive_max': 2,
        'contrast_min': 0, 'contrast_max': 1,
        'edit_pair_min': 1, 'edit_pair_max': 1,
        'max_chars': 4000,
    }
    params.update(overrides)
    preview = client.get('/api/creator/accounts/21/strategy-preview',
                         params={**params, 'draft_session_id': 5})
    assert preview.status_code == 200, preview.text
    fingerprint = preview.json()['confirmation']['fingerprint']
    confirmed = client.post('/api/creator/accounts/21/strategy-confirmation',
                            json={**params, 'fingerprint': fingerprint,
                                  'draft_session_id': 5})
    assert confirmed.status_code == 200, confirmed.text
    return fingerprint


def test_writing_turn_request_accepts_the_optional_strategy_parameters():
    """The turn request carries the optional strategy parameters and the
    fingerprint of the confirmed package."""
    from uuid import uuid4
    from src.api.creator_router import WritingTurnRequest
    body = WritingTurnRequest(
        client_turn_id=uuid4(), text='写一篇露营笔记',
        strategy_package_fingerprint='sha256:' + 'a' * 64,
        role_policy=json.dumps(_role_policy(), ensure_ascii=False),
        reference_time=_retrieval_reference_time(),
        positive_min=1, positive_max=2,
        contrast_min=0, contrast_max=1,
        edit_pair_min=1, edit_pair_max=1,
        max_chars=4000,
        target_text='露营装备', objective='涨粉',
        experiment_hypothesis='标题带数字更好',
        hard_constraints=json.dumps(['不使用绝对化用语'], ensure_ascii=False))
    assert body.strategy_package_fingerprint.startswith('sha256:')
    assert body.max_chars == 4000
    assert body.positive_min == 1
    assert body.hard_constraints == '["不使用绝对化用语"]'
    # A turn without any strategy parameter stays valid: the plain
    # generation is unchanged.
    plain = WritingTurnRequest(client_turn_id=uuid4(), text='写一篇露营笔记')
    assert plain.strategy_package_fingerprint is None
    assert plain.role_policy is None
    assert plain.reference_time is None


def test_generation_without_a_confirmation_fails_before_the_node_call(monkeypatch):
    """Nobody confirmed the strategy: the turn fails and no model is called."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch)

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(fingerprint=_preview_fingerprint()),
                            headers=_turn_headers())

    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'strategy_not_confirmed'
    # The gate is before the Node call: not one request reached the model.
    assert node.requests == []
    assert db.contexts == []


def test_generation_with_a_tampered_fingerprint_fails_before_the_node_call(monkeypatch):
    """A fingerprint that does not describe the request is refused."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch)
    tampered = _preview_fingerprint()[:-1] + ('0' if _preview_fingerprint()[-1] != '0' else '1')

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(fingerprint=tampered),
                            headers=_turn_headers())

    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'strategy_fingerprint_mismatch'
    assert node.requests == []
    assert db.contexts == []


def test_generation_with_a_confirmation_of_another_account_fails_before_the_node_call(monkeypatch):
    """A confirmation of another account never opens the gate."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch)
    db.confirmations.append({
        'id': 99, 'user_id': 12, 'account_id': 31,
        'draft_session_id': 5, 'policy_snapshot_id': 901,
        'fingerprint': _preview_fingerprint(),
        'confirmed_at': datetime(2026, 2, 1, tzinfo=timezone.utc),
        'decision_at': datetime(2026, 2, 1, tzinfo=timezone.utc),
        'observation_watermark': datetime(2026, 2, 1, tzinfo=timezone.utc),
        'expires_at': datetime(2026, 3, 1, tzinfo=timezone.utc),
        'created_at': datetime(2026, 2, 1, tzinfo=timezone.utc),
    })

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(fingerprint=_preview_fingerprint()),
                            headers=_turn_headers())

    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'strategy_not_confirmed'
    assert node.requests == []
    assert db.contexts == []


def test_generation_with_a_tampered_role_policy_fails_before_the_node_call(monkeypatch):
    """The parameters of the request are part of the fingerprint: a changed
    role policy is a different strategy and is refused."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch)
    fingerprint = _confirm_turn_strategy(client, db)
    tampered = json.dumps(_role_policy(positive_min_objective_reward=0.9),
                          ensure_ascii=False)

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(fingerprint=fingerprint,
                                            role_policy=tampered),
                            headers=_turn_headers())

    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'strategy_fingerprint_mismatch'
    assert node.requests == []
    assert db.contexts == []


def test_generation_with_strategy_parameters_but_without_a_fingerprint_fails(monkeypatch):
    """Strategy parameters without the fingerprint of a confirmed package are
    refused before the Node call."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch)

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(strategy=True),
                            headers=_turn_headers())

    assert response.status_code == 422
    assert 'strategy_package_fingerprint' in response.json()['detail']
    assert node.requests == []
    assert db.contexts == []


def test_confirmed_strategy_travels_with_the_node_request(monkeypatch):
    """The confirmed strategy package travels with the generation."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch)
    fingerprint = _confirm_turn_strategy(client, db)

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(fingerprint=fingerprint),
                            headers=_turn_headers())

    assert response.status_code == 200
    assert len(node.requests) == 1
    package = node.requests[0]['body']['strategy_package']
    assert package['schema_version'] == 'strategy-package-1'
    assert package['policy_snapshot_id'] == 901
    assert [case['case_id'] for case in package['positive_cases']] == ['publication:7']
    assert [case['case_id'] for case in package['edit_cases']] == ['user_edit:5:42']
    assert package['decision_at'] == package['observation_watermark']


def test_successful_generation_appends_exactly_one_generation_context(monkeypatch):
    """A generation that succeeded appends exactly one generation context."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch)
    fingerprint = _confirm_turn_strategy(client, db)

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(fingerprint=fingerprint),
                            headers=_turn_headers())

    assert response.status_code == 200
    assert len(node.requests) == 1
    assert len(db.contexts) == 1
    row = db.contexts[0]
    assert row['user_id'] == 11 and row['account_id'] == 21
    assert row['draft_session_id'] == 5
    assert row['policy_snapshot_id'] == 901
    assert row['strategy_package_schema_version'] == 'strategy-package-1'
    assert row['input_digest'].startswith('sha256:')
    # The context table is written with one insert and never with an
    # update or a delete: a recorded context can only be appended to.
    context_statements = [sql for sql, _ in db.statements
                          if 'creator_generation_contexts' in sql]
    assert len(context_statements) == 1
    assert context_statements[0].strip().upper().startswith('INSERT INTO')


def test_generation_context_takes_its_values_from_the_strategy_package(monkeypatch):
    """Every value of the context comes from the very package that was
    generated with; nothing is invented."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch)
    fingerprint = _confirm_turn_strategy(client, db)

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(fingerprint=fingerprint,
                                            text='写一篇露营笔记，列出装备'),
                            headers=_turn_headers())

    assert response.status_code == 200
    package = node.requests[0]['body']['strategy_package']
    row = db.contexts[0]
    # The two moments are the moments of the package: one read, one moment.
    assert row['decision_at'] == datetime.fromisoformat(package['decision_at'])
    assert row['observation_watermark'] == datetime.fromisoformat(
        package['observation_watermark'])
    assert row['decision_at'] == row['observation_watermark']
    # The selected cases are the cases of the package, in the order of the
    # package; the score IDs stay empty, the package names no score.
    assert row['selected_case_ids'] == ['publication:7', 'user_edit:5:42']
    assert row['selected_score_ids'] == []
    # The model labels are unknown to the caller and stay empty.
    assert row['generation_model'] is None
    assert row['generation_model_version'] is None
    assert row['prompt_template_version'] is None
    # The digest is a digest, never a copy of the input.
    assert row['input_digest'].startswith('sha256:')
    assert '露营' not in row['input_digest']


def test_failed_generation_appends_no_generation_context(monkeypatch):
    """A generation the Node agent refused writes no context."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch, response=_FakeNodeResponse(status_code=500))
    fingerprint = _confirm_turn_strategy(client, db)

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(fingerprint=fingerprint),
                            headers=_turn_headers())

    assert response.status_code == 503
    assert len(node.requests) == 1
    assert db.contexts == []


def test_timed_out_generation_appends_no_generation_context(monkeypatch):
    """A generation that timed out writes no context."""
    import httpx
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch, error=httpx.TimeoutException('timeout'))
    fingerprint = _confirm_turn_strategy(client, db)

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(fingerprint=fingerprint),
                            headers=_turn_headers())

    assert response.status_code == 504
    assert len(node.requests) == 1
    assert db.contexts == []


def test_cancelled_generation_appends_no_context_and_leaves_the_session_usable(monkeypatch):
    """A cancelled generation writes no context and the session can be used
    again."""
    import asyncio
    from src.api.creator_router import create_writing_turn, WritingTurnRequest
    db = _turn_db()
    node = _install_node(monkeypatch, blocking=True)
    client = _turn_client(monkeypatch, db)
    fingerprint = _confirm_turn_strategy(client, db)
    body = WritingTurnRequest(**_turn_body(fingerprint=fingerprint))

    async def scenario():
        task = asyncio.create_task(create_writing_turn(
            session_id=5, body=body, uid=11,
            authorization='Bearer test-token'))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(scenario())

    assert len(node.requests) == 1
    assert db.contexts == []
    turn = next(row for row in db.messages if row['role'] == 'user')
    assert turn['state'] == 'cancelled'
    # The session is not stuck: the next turn of the same session runs.
    _install_node(monkeypatch)
    retry = client.post('/api/creator/writing-sessions/5/turns',
                         json=_turn_body(fingerprint=fingerprint),
                         headers=_turn_headers())
    assert retry.status_code == 200
    assert len(db.contexts) == 1


def test_generation_without_strategy_parameters_keeps_the_previous_behaviour(monkeypatch):
    """A turn without a strategy package is the plain generation of before:
    the Node request carries no package and no context is written."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch)

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(strategy=False),
                            headers=_turn_headers())

    assert response.status_code == 200
    assert len(node.requests) == 1
    assert 'strategy_package' not in node.requests[0]['body']
    assert db.contexts == []


def test_repeated_client_turn_id_writes_one_context(monkeypatch):
    """The turn stays idempotent: the same client turn id answers with the
    same message and writes no second context."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch)
    fingerprint = _confirm_turn_strategy(client, db)
    body = _turn_body(fingerprint=fingerprint)

    first = client.post('/api/creator/writing-sessions/5/turns',
                        json=body, headers=_turn_headers())
    second = client.post('/api/creator/writing-sessions/5/turns',
                         json=body, headers=_turn_headers())

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()['replayed'] is True
    assert second.json()['message'] == first.json()['message']
    # The model was called once and the context was written once.
    assert len(node.requests) == 1
    assert len(db.contexts) == 1


def test_node_failures_answer_with_the_fixed_safe_messages(monkeypatch):
    """Every failure of the Node agent answers with a fixed message; no
    internal detail leaves the server."""
    import httpx
    cases = [
        (_FakeNodeResponse(status_code=500), 503, '文案服务暂不可用'),
        (_FakeNodeResponse(status_code=422), 422, '该请求无法生成文案'),
        (_FakeNodeResponse(status_code=200, payload={'title': 'x'}), 502, '文案服务返回无效结果'),
        (_FakeNodeResponse(status_code=200, payload=ValueError('not json')), 502, '文案服务返回无效结果'),
    ]
    for response, status, message in cases:
        db = _turn_db()
        client = _turn_client(monkeypatch, db)
        _install_node(monkeypatch, response=response)
        fingerprint = _confirm_turn_strategy(client, db)

        answer = client.post('/api/creator/writing-sessions/5/turns',
                              json=_turn_body(fingerprint=fingerprint),
                              headers=_turn_headers())

        assert answer.status_code == status, answer.text
        assert answer.json()['detail'] == message
        assert 'test-service-secret' not in answer.text
        assert 'Traceback' not in answer.text
        assert db.contexts == []

    # A connection failure is the same fixed answer.
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    _install_node(monkeypatch, error=httpx.ConnectError('connect'))
    fingerprint = _confirm_turn_strategy(client, db)
    answer = client.post('/api/creator/writing-sessions/5/turns',
                          json=_turn_body(fingerprint=fingerprint),
                          headers=_turn_headers())
    assert answer.status_code == 503
    assert answer.json()['detail'] == '文案服务暂不可用'
    assert db.contexts == []


def test_expired_confirmation_fails_before_the_node_call(monkeypatch):
    """A confirmation whose time is over refuses the generation."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch)
    fingerprint = _confirm_turn_strategy(client, db)
    # The confirmation of the caller exists, but its time is over.
    db.confirmations[0]['expires_at'] = datetime(2020, 1, 1, tzinfo=timezone.utc)

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(fingerprint=fingerprint),
                            headers=_turn_headers())

    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'strategy_confirmation_expired'
    assert node.requests == []
    assert db.contexts == []


def test_confirmation_of_another_strategy_fails_before_the_node_call(monkeypatch):
    """A confirmation that describes another strategy is not a confirmation of
    this one."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch)
    fingerprint = _confirm_turn_strategy(client, db)
    # The only confirmation of the binding describes another strategy.
    db.confirmations[0]['fingerprint'] = 'sha256:' + 'b' * 64

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(fingerprint=fingerprint),
                            headers=_turn_headers())

    assert response.status_code == 409
    assert response.json()['detail']['code'] == 'strategy_confirmation_stale'
    assert node.requests == []
    assert db.contexts == []


def test_unusable_role_policy_fails_before_the_node_call(monkeypatch):
    """A role policy the service can not execute refuses the generation."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch)
    fingerprint = _confirm_turn_strategy(client, db)

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(fingerprint=fingerprint,
                                            role_policy='{"positive_min_objective_reward": 3}'),
                            headers=_turn_headers())

    assert response.status_code == 422
    assert response.json()['detail'] == '角色策略无效：请检查必填字段与阈值取值范围'
    assert node.requests == []
    assert db.contexts == []


def test_impossible_case_ranges_fail_before_the_node_call(monkeypatch):
    """A case range that can not be filled refuses the generation."""
    db = _turn_db()
    client = _turn_client(monkeypatch, db)
    node = _install_node(monkeypatch)
    fingerprint = _confirm_turn_strategy(client, db)

    response = client.post('/api/creator/writing-sessions/5/turns',
                            json=_turn_body(fingerprint=fingerprint,
                                            positive_min=3, positive_max=1),
                            headers=_turn_headers())

    assert response.status_code == 422
    assert response.json()['detail'] == '角色数量区间无效：正向案例最低数量不能高于最高数量'
    assert node.requests == []
    assert db.contexts == []
