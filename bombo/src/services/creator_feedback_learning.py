"""Time-aware, append-only feedback observation helpers."""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict
from uuid import uuid4

from sqlalchemy import text

METRIC_FIELDS = (
    'impressions', 'views', 'likes', 'favorites', 'comments', 'shares',
    'followers_gained', 'profile_visits',
)
STANDARD_WINDOWS = (1, 24, 72, 168)
# Freshness half-life per metric, following design 7.2: platform traffic 45 days,
# favorites/comments/follower growth 60 days.
METRIC_HALF_LIFE_DAYS = {
    'impressions': 45.0,
    'views': 45.0,
    'likes': 45.0,
    'shares': 45.0,
    'profile_visits': 45.0,
    'favorites': 60.0,
    'comments': 60.0,
    'followers_gained': 60.0,
}
DEFAULT_HALF_LIFE_DAYS = 45.0


def freshness_weight(observed_at, now, half_life_days: float) -> float:
    """Exponential half-life weight; future observations are not rewarded."""
    import math
    age_days = max(0.0, (now - observed_at).total_seconds() / 86400)
    return 2 ** (-age_days / half_life_days)


def percentile_score(value, values) -> float | None:
    """Empirical percentile using the share of comparable values at or below value."""
    if value is None:
        return None
    comparable = sorted(item for item in values if item is not None)
    if not comparable:
        return None
    return sum(item <= value for item in comparable) / len(comparable)


def shrunk_rate(*, successes: float, trials: float, prior_rate: float, prior_strength: float) -> float | None:
    if trials < 0 or successes < 0 or successes > trials or prior_strength < 0:
        raise ValueError('invalid rate inputs')
    if trials == 0 and prior_strength == 0:
        return None
    return (successes + prior_strength * prior_rate) / (trials + prior_strength)


def confidence_from_sample(sample_size: int) -> float:
    if sample_size < 0:
        raise ValueError('sample_size must be non-negative')
    import math
    return 1 - math.exp(-sample_size / 100)


def aggregate_publication_windows(observations, *, window_hours: int):
    """Choose one requested window per publication; never count windows as works."""
    selected = {}
    for observation in observations:
        if observation.get('window_hours') == window_hours:
            selected[observation['publication_id']] = {
                'publication_id': observation['publication_id'],
                'score': observation.get('score'),
            }
    return list(selected.values())


def comparable_sample_size(value, comparable_values) -> int:
    """Number of comparable, non-NULL samples backing this metric's score.

    Design 7.3: confidence is based on the comparable sample size. A NULL value is
    missing data and never counts as a sample, while a recorded 0 is a valid
    observation and does count. A metric that is missing for the scored publication
    has no comparable sample of its own, so it carries no confidence.
    """
    if value is None:
        return 0
    return sum(1 for item in comparable_values if item is not None)


def score_observation(*, value, comparable_values, observed_at, calculated_at,
                      maturity_status: str,
                      half_life_days: float = 45.0, scoring_version: str = 'deterministic-1') -> dict:
    """Return an auditable scalar score without treating missing data as zero."""
    score = percentile_score(value, comparable_values)
    sample_size = comparable_sample_size(value, comparable_values)
    return {
        'raw_value': value,
        'normalized_score': score,
        'percentile': score,
        'confidence': confidence_from_sample(sample_size),
        'freshness_weight': freshness_weight(observed_at, calculated_at, half_life_days),
        'maturity_status': maturity_status,
        'sample_size': sample_size,
        'scoring_version': scoring_version,
    }


def observation_window(age_hours: float) -> int | None:
    """Use fixed observation windows and the account-baseline 10% tolerance."""
    for window in STANDARD_WINDOWS:
        if 0 <= age_hours <= window and age_hours >= window * 0.9:
            return window
    return None


def append_metric_observation(db, *, publication: Dict[str, Any], snapshot: Dict[str, Any]) -> Dict[str, Any]:
    """Record a metric snapshot, preserving corrections as new observation rows."""
    occurred_at = snapshot['snapshot_time']
    if occurred_at.tzinfo is None:
        raise ValueError('snapshot_time must be timezone-aware')
    occurred_at = occurred_at.astimezone(timezone.utc)
    if occurred_at > datetime.now(timezone.utc):
        raise ValueError('snapshot_time must not be in the future')
    age_hours = (occurred_at - publication['published_at'].astimezone(timezone.utc)).total_seconds() / 3600
    window_hours = observation_window(age_hours)
    if window_hours is None:
        # Retain a distinct age bucket, but do not falsely label it a standard mature window.
        window_hours = None
    metrics = {key: snapshot.get(key) for key in METRIC_FIELDS}
    latest = db.execute(text("""
        SELECT * FROM creator_feedback_observations
        WHERE user_id=:uid AND publication_id=:pid AND source='metric_snapshot'
          AND occurred_at=:occurred AND window_hours IS NOT DISTINCT FROM :window
        ORDER BY recorded_at DESC, id DESC LIMIT 1
    """), {'uid': publication['user_id'], 'pid': publication['id'],
           'occurred': occurred_at, 'window': window_hours}).mappings().first()
    if latest and latest['metrics'] == metrics:
        return dict(latest)
    base_hash = f"metric_snapshot:{publication['id']}:{occurred_at.isoformat()}"
    source_hash = base_hash if latest is None else f"{base_hash}:revision:{uuid4()}"
    row = db.execute(text("""
        INSERT INTO creator_feedback_observations(
            publication_id, user_id, account_id, occurred_at, window_hours,
            maturity_status, metrics, source, source_record_hash, revision_of_id, revision_reason)
        VALUES (:pid,:uid,:aid,:occurred,:window,'preliminary',CAST(:metrics AS jsonb),
                'metric_snapshot',:hash,:revision,:reason)
        RETURNING *
    """), {
        'pid': publication['id'], 'uid': publication['user_id'], 'aid': publication['account_id'],
        'occurred': occurred_at, 'window': window_hours,
        'metrics': json.dumps(metrics, ensure_ascii=False), 'hash': source_hash,
        'revision': latest['id'] if latest else None,
        'reason': '累计指标快照更正' if latest else None,
    }).mappings().one()
    return dict(row)


# T10.4.1 multi-objective weight and protection-rule pure functions
OBJECTIVE_KEYS = ('reach', 'followers', 'leads', 'revenue')
_UNMATURE_WEIGHT_DELTA_CAP = 0.05
_UNMATURE_STATUSES = ('observing', 'preliminary')
_MATURE_STATUSES = ('observing', 'preliminary', 'mature', 'final')


def default_objective_weights() -> Dict[str, float]:
    """Equal four-dimensional neutral prior; weights are a temporary prior, not a
    permanent rule (design 8)."""
    return {key: 0.25 for key in OBJECTIVE_KEYS}


def validate_objective_weights(weights: Dict[str, float]) -> Dict[str, float]:
    """Weights must contain exactly the four fixed keys, each finite, non-negative,
    and summing to 1 (within floating point tolerance)."""
    keys = set(weights)
    if keys != set(OBJECTIVE_KEYS):
        raise ValueError(f'objective weights must contain exactly {OBJECTIVE_KEYS}, got {sorted(keys)}')
    import math as _math
    for key, value in weights.items():
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f'objective weight {key!r} must be a finite number')
        if _math.isnan(value) or _math.isinf(value):
            raise ValueError(f'objective weight {key!r} must be finite')
        if value < 0:
            raise ValueError(f'objective weight {key!r} must be non-negative')
    if abs(sum(weights.values()) - 1.0) > 1e-6:
        raise ValueError(f'objective weights must sum to 1, got {sum(weights.values())}')
    return dict(weights)


def _normalize_weight_vector(weights: Dict[str, float]) -> Dict[str, float]:
    """Renormalize a validated weight vector to sum to exactly 1 in the floating-point
    sense, so downstream mass arithmetic never sees a slightly off sum.

    The input must already be validated: the fixed four keys, finite non-negative
    values, and a sum within 1e-6 of 1. When the input is all zeros, the
    validation-tolerated sum is exactly 0 and no legal target sum can be reached;
    return the equal four-dimension prior instead.
    """
    total = sum(weights.values())
    if total == 0.0:
        return {key: 0.25 for key in OBJECTIVE_KEYS}
    # Round the total to the nearest representable multiple of 1e-6 before
    # dividing: every sum within the 1e-6 validation tolerance then lands on
    # exactly 1.0 without leaving a small residual per key. The per-key
    # division still uses float64, so individual shares keep their correct
    # relative magnitude.
    total = round(total, 6)
    normalized = {key: value / total for key, value in weights.items()}
    # A deterministic residual correction keeps the float sum exactly 1
    # without ever creating a negative weight: a positive residual is added
    # to the first dimension in OBJECTIVE_KEYS order; a negative residual is
    # deducted from dimensions in OBJECTIVE_KEYS order, each losing at most
    # its own mass, so zero-weight dimensions are never driven negative and
    # the residual may span several dimensions if needed.
    residual = 1.0 - sum(normalized.values())
    if residual > 0.0:
        normalized[OBJECTIVE_KEYS[0]] += residual
    elif residual < 0.0:
        needed = -residual
        for key in OBJECTIVE_KEYS:
            if needed <= 0.0:
                break
            available = min(normalized[key], needed)
            normalized[key] -= available
            needed -= available
    return normalized


def multi_objective_reward(observations: Dict[str, float | None],
                           weights: Dict[str, float] | None = None) -> dict:
    """Aggregate only non-NULL finite observation values, renormalizing their weights.

    A recorded 0 is a valid observation; a NULL/missing value never participates.
    When every dimension is missing the reward is None. Weights are first
    normalized to exactly sum to 1 so the reward denominator is precise even for
    inputs at the edge of the 1e-6 validation tolerance.
    """
    weights = _normalize_weight_vector(
        validate_objective_weights(weights) if weights is not None else default_objective_weights())
    participating: list[str] = []
    contributions: Dict[str, float | None] = {}
    total_weight = 0.0
    for key in OBJECTIVE_KEYS:
        value = observations.get(key)
        if value is None:
            contributions[key] = None
            continue
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f'observation for {key!r} must be a finite number or None')
        import math as _math
        if _math.isnan(value) or _math.isinf(value):
            raise ValueError(f'observation for {key!r} must be finite')
        participating.append(key)
        contributions[key] = weights[key] * value
        total_weight += weights[key]
    reward: float | None = (sum(v for v in contributions.values() if v is not None) / total_weight) if total_weight else None
    return {
        'reward': reward,
        'weights': dict(weights),
        'raw_values': {key: observations.get(key) for key in OBJECTIVE_KEYS},
        'contributions': contributions,
        'participating_dimensions': participating,
    }


def evaluate_policy(*, observations: Dict[str, float | None],
                    weights: Dict[str, float] | None = None,
                    hard_constraints: list | None = None) -> dict:
    """Explainable multi-objective result: per-objective scores plus optional hard
    constraints that are preserved as-is and never offset by any positive reward.

    Only an active hard constraint blocks the policy: severity == 'hard' and
    active is not falsy; a constraint dict without an 'active' field is treated
    as active. Soft or inactive constraints are preserved but never block.
    """
    weights = _normalize_weight_vector(
        validate_objective_weights(weights) if weights is not None else default_objective_weights())
    reward_result = multi_objective_reward(observations, weights)
    hard_constraints = list(hard_constraints or [])
    blocked = any(
        isinstance(c, dict) and c.get('severity') == 'hard' and c.get('active', True)
        for c in hard_constraints
    )
    per_objective = {
        key: {'raw': observations.get(key), 'weight': reward_result['weights'][key],
              'contribution': reward_result['contributions'][key]}
        for key in OBJECTIVE_KEYS
    }
    return {
        'reward': reward_result['reward'],
        'weights': reward_result['weights'],
        'participating_dimensions': reward_result['participating_dimensions'],
        'per_objective': per_objective,
        'hard_constraints': hard_constraints,
        'blocked_by_constraint': blocked,
    }


def update_weights_from_sample(current_weights: Dict[str, float],
                              sample: dict) -> dict:
    """Produce a bounded candidate weight update from a single observation sample.

    Observations for missing dimensions do not receive an update. For a single
    'observing'/'preliminary' sample the L1 distance from the input weights is capped
    at 0.05; 'mature'/'final' samples are not subject to that cap. The result keeps
    the full four-dimensional weight vector plus explanatory maturity and sample
    impact fields - it must not be collapsed into a single persistent score.
    """
    current_weights = _normalize_weight_vector(validate_objective_weights(current_weights))
    import math as _math
    maturity_status = sample.get('maturity_status')
    if maturity_status not in _MATURE_STATUSES:
        raise ValueError(
            f"maturity_status must be one of {_MATURE_STATUSES}, got {maturity_status!r}")
    constraints = sample.get('constraints') or []
    observations = sample.get('observations') or {}

    # Every participating observation must be a finite number (bool rejected).
    for key, value in observations.items():
        if value is None:
            continue
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            raise ValueError(f'observation for {key!r} must be a finite number or None')
        if _math.isnan(value) or _math.isinf(value):
            raise ValueError(f'observation for {key!r} must be finite')

    participating = [key for key in OBJECTIVE_KEYS if observations.get(key) is not None]

    # Candidate: keep the missing dimensions' current weights, then distribute the
    # remaining weight mass across the participating dimensions in proportion to
    # their absolute observation values. If all participating values are zero the
    # candidate stays exactly the current weights (zero values must not move them).
    candidate = dict(current_weights)
    if participating:
        # Scale by the largest absolute value first so the proportional share never
        # overflows to inf even when the observations are near the float64 limit;
        # the scaled ratios stay finite and sum to a finite total.
        scale = max(abs(observations[key]) for key in participating)
        if scale > 0.0:
            scaled_values = {key: abs(observations[key]) / scale for key in participating}
            scaled_total = sum(scaled_values.values())
            remaining_mass = 1.0 - sum(
                current_weights[key] for key in OBJECTIVE_KEYS if key not in participating
            )
            for key in participating:
                candidate[key] = remaining_mass * scaled_values[key] / scaled_total
        # scale == 0: all participating values are zero, the candidate keeps the
        # current vector exactly (zero values must not move the weights).

    def _legal_probability_vector(vector: Dict[str, float]) -> Dict[str, float]:
        """Guarantee the returned vector is a legal probability vector: exactly the
        four fixed keys, finite, non-negative, summing to 1. A deterministic small
        correction goes to one participating dimension so missing dimensions keep
        their value; when no participating dimension is safe to adjust, fall back to
        the normalized current vector."""
        result = {key: float(vector[key]) for key in OBJECTIVE_KEYS}
        for key, value in result.items():
            if not _math.isfinite(value) or value < 0.0:
                # Only reachable through a finite-input edge case; clamp and
                # redistribute deterministically.
                result[key] = 0.0
        drift = 1.0 - sum(result.values())
        if abs(drift) <= 0.0:
            return result
        if not participating:
            # No participating dimension is safe to correct; the normalized current
            # vector is always legal, so fall back to it.
            return dict(current_weights)
        for key in participating:
            if drift > 0.0:
                result[key] += drift
                break
            if result[key] + drift >= 0.0:
                result[key] += drift
                break
        else:
            # Every participating dimension would go negative; fall back to the
            # normalized current vector.
            return dict(current_weights)
        return result

    l1_delta = sum(
        abs(candidate[key] - current_weights[key]) for key in OBJECTIVE_KEYS
    )
    capped = maturity_status in _UNMATURE_STATUSES
    explanation = {
        'bounded': capped,
        'maturity_status': maturity_status,
        'l1_delta': round(l1_delta, 10),
        'participating_dimensions': participating,
        'constraints': list(constraints),
    }

    if capped and l1_delta > _UNMATURE_WEIGHT_DELTA_CAP + 1e-12:
        # Interpolate between the current legal vector and the candidate so the L1
        # displacement is exactly the cap; both vectors sum to 1, so the result is
        # a legal probability vector as well. Keyed by OBJECTIVE_KEYS, never by
        # input mapping insertion order.
        scale = _UNMATURE_WEIGHT_DELTA_CAP / l1_delta
        candidate = {
            key: current_weights[key] + scale * (candidate[key] - current_weights[key])
            for key in OBJECTIVE_KEYS
        }
        explanation['l1_delta'] = _UNMATURE_WEIGHT_DELTA_CAP

    candidate = _legal_probability_vector(candidate)

    return {
        'weights': candidate,
        'explanation': explanation,
        'per_objective': {key: {'raw': observations.get(key), 'weight': candidate[key]}
                          for key in OBJECTIVE_KEYS},
    }


def _validate_policy_snapshot_payload(*, user_id: int, account_id: int,
                                      objective: Dict[str, Any],
                                      weights_json: Dict[str, float],
                                      preferences_json: Dict[str, Any],
                                      experiences_json: Dict[str, Any],
                                      exploration_ratio: float,
                                      source_score_ids: list[int],
                                      status: str) -> None:
    if user_id is None or account_id is None:
        raise ValueError('user_id and account_id are required')
    for name, value in (('objective', objective), ('weights_json', weights_json),
                        ('preferences_json', preferences_json),
                        ('experiences_json', experiences_json)):
        if not isinstance(value, dict):
            raise ValueError(f'{name} must be an object')
    validate_objective_weights(weights_json)
    if not isinstance(exploration_ratio, (int, float)) or isinstance(exploration_ratio, bool):
        raise ValueError('exploration_ratio must be a finite number')
    import math
    if not math.isfinite(exploration_ratio) or not 0 <= exploration_ratio <= 1:
        raise ValueError('exploration_ratio must be between 0 and 1')
    if not isinstance(source_score_ids, list) or any(
            not isinstance(score_id, int) or isinstance(score_id, bool)
            for score_id in source_score_ids):
        raise ValueError('source_score_ids must be a list of integer IDs')
    if status not in ('active', 'inactive'):
        raise ValueError('status must be active or inactive')


def _lock_policy_snapshot_account(db, *, user_id: int, account_id: int) -> None:
    """Serialize snapshot status changes on the owned account row.

    The caller owns the transaction; this row lock remains held until its commit
    or rollback and makes concurrent create/rollback operations per-account
    observe each other's committed active status before switching it.
    """
    row = db.execute(text("""
        SELECT id FROM creator_accounts
        WHERE user_id=:uid AND id=:aid
        FOR UPDATE
    """), {'uid': user_id, 'aid': account_id}).mappings().first()
    if row is None:
        raise ValueError('account ownership does not match user/account')


def _enforce_policy_snapshot_maturity(db, *, user_id: int, account_id: int,
                                      weights_json: Dict[str, float],
                                      source_score_ids: list[int]) -> None:
    """Prevent immature source scores from causing an unbounded active update.

    The pure update helper enforces the same L1 cap when given a sample. Snapshot
    creation must enforce it at the persistence boundary too, because callers can
    otherwise provide an arbitrary candidate weight vector directly.
    """
    if not source_score_ids:
        return
    score_ids = list(dict.fromkeys(source_score_ids))
    scores = db.execute(text("""
        SELECT id, maturity_status
        FROM creator_content_scores
        WHERE id = ANY(:score_ids) AND user_id=:uid AND account_id=:aid
    """), {'score_ids': score_ids, 'uid': user_id, 'aid': account_id}).mappings().all()
    if len(scores) != len(score_ids):
        raise ValueError('source score ownership does not match user/account')
    if any(row['maturity_status'] not in _MATURE_STATUSES for row in scores):
        raise ValueError('source score maturity status is unknown or missing')
    if not any(row['maturity_status'] in _UNMATURE_STATUSES for row in scores):
        return
    active = db.execute(text("""
        SELECT weights_json
        FROM creator_policy_snapshots
        WHERE user_id=:uid AND account_id=:aid AND status='active'
        ORDER BY created_at DESC, id DESC
        LIMIT 1
    """), {'uid': user_id, 'aid': account_id}).mappings().first()
    baseline = active['weights_json'] if active is not None else default_objective_weights()
    baseline = _normalize_weight_vector(validate_objective_weights(baseline))
    candidate = _normalize_weight_vector(validate_objective_weights(weights_json))
    l1_delta = sum(abs(candidate[key] - baseline[key]) for key in OBJECTIVE_KEYS)
    if l1_delta > _UNMATURE_WEIGHT_DELTA_CAP + 1e-12:
        raise ValueError(
            f'unmature source scores cannot change active policy weights by more than '
            f'{_UNMATURE_WEIGHT_DELTA_CAP} L1 (got {l1_delta})')


def create_policy_snapshot(db, *, user_id: int, account_id: int,
                           objective: Dict[str, Any], weights_json: Dict[str, float],
                           preferences_json: Dict[str, Any], experiences_json: Dict[str, Any],
                           market_regime: str | None = None,
                           exploration_ratio: float = 0.0,
                           source_score_ids: list[int] | None = None,
                           status: str = 'active',
                           policy_schema_version: str = 'policy-1') -> dict:
    """Append a policy snapshot without committing the caller's transaction.

    Active snapshots are switched by status only; the rows themselves and their
    source IDs remain historical and immutable to this service operation.
    """
    source_score_ids = [] if source_score_ids is None else source_score_ids
    _validate_policy_snapshot_payload(
        user_id=user_id, account_id=account_id, objective=objective,
        weights_json=weights_json, preferences_json=preferences_json,
        experiences_json=experiences_json, exploration_ratio=exploration_ratio,
        source_score_ids=source_score_ids, status=status)
    _lock_policy_snapshot_account(db, user_id=user_id, account_id=account_id)
    if status == 'active':
        _enforce_policy_snapshot_maturity(
            db, user_id=user_id, account_id=account_id,
            weights_json=weights_json, source_score_ids=source_score_ids)
    if status == 'active':
        db.execute(text("""
            UPDATE creator_policy_snapshots
            SET status='inactive'
            WHERE user_id=:uid AND account_id=:aid AND status='active'
        """), {'uid': user_id, 'aid': account_id})
    row = db.execute(text("""
        INSERT INTO creator_policy_snapshots(
            user_id, account_id, objective, weights_json, preferences_json,
            experiences_json, market_regime, exploration_ratio, source_score_ids,
            status, policy_schema_version)
        VALUES (:uid, :aid, CAST(:objective AS jsonb), CAST(:weights AS jsonb),
                CAST(:preferences AS jsonb), CAST(:experiences AS jsonb),
                :market_regime, :exploration_ratio, CAST(:source_score_ids AS jsonb),
                :status, :schema_version)
        RETURNING *
    """), {
        'uid': user_id, 'aid': account_id,
        'objective': json.dumps(objective, ensure_ascii=False),
        'weights': json.dumps(weights_json, ensure_ascii=False),
        'preferences': json.dumps(preferences_json, ensure_ascii=False),
        'experiences': json.dumps(experiences_json, ensure_ascii=False),
        'market_regime': market_regime, 'exploration_ratio': exploration_ratio,
        'source_score_ids': json.dumps(source_score_ids), 'status': status,
        'schema_version': policy_schema_version,
    }).mappings().one()
    return dict(row)


def get_active_policy_snapshot(db, *, user_id: int, account_id: int) -> dict | None:
    """Read only the caller's active snapshot; do not fall back across accounts."""
    if user_id is None or account_id is None:
        raise ValueError('user_id and account_id are required')
    row = db.execute(text("""
        SELECT * FROM creator_policy_snapshots
        WHERE user_id=:uid AND account_id=:aid AND status = 'active'
        ORDER BY created_at DESC, id DESC
        LIMIT 1
    """), {'uid': user_id, 'aid': account_id}).mappings().first()
    return dict(row) if row is not None else None


def rollback_policy_snapshot(db, *, user_id: int, account_id: int,
                             snapshot_id: int) -> dict:
    """Make one owned historical snapshot active, changing status only."""
    if user_id is None or account_id is None or snapshot_id is None:
        raise ValueError('user_id, account_id and snapshot_id are required')
    _lock_policy_snapshot_account(db, user_id=user_id, account_id=account_id)
    target = db.execute(text("""
        SELECT * FROM creator_policy_snapshots
        WHERE id=:snapshot_id AND user_id=:uid AND account_id=:aid
    """), {'snapshot_id': snapshot_id, 'uid': user_id, 'aid': account_id}).mappings().first()
    if target is None:
        raise ValueError('snapshot ownership does not match user/account')
    _enforce_policy_snapshot_maturity(
        db, user_id=user_id, account_id=account_id,
        weights_json=target['weights_json'],
        source_score_ids=target['source_score_ids'])
    db.execute(text("""
        UPDATE creator_policy_snapshots
        SET status='inactive'
        WHERE user_id=:uid AND account_id=:aid AND status='active'
    """), {'uid': user_id, 'aid': account_id})
    db.execute(text("""
        UPDATE creator_policy_snapshots
        SET status='active'
        WHERE id=:snapshot_id AND user_id=:uid AND account_id=:aid
    """), {'snapshot_id': snapshot_id, 'uid': user_id, 'aid': account_id})
    result = dict(target)
    result['status'] = 'active'
    return result


def calculate_publication_scores(db, *, publication: Dict[str, Any], window_hours: int | None,
                                 scoring_version: str, calculated_at) -> list[dict]:
    ownership = db.execute(text("""
        SELECT id FROM content_publications
        WHERE id=:pid AND user_id=:uid AND account_id=:aid
    """), {'pid': publication['id'], 'uid': publication['user_id'],
           'aid': publication['account_id']}).mappings().first()
    if ownership is None:
        raise ValueError('publication ownership does not match user/account')
    observations = db.execute(text("""
        SELECT DISTINCT ON (o.publication_id) o.*
        FROM creator_feedback_observations o
        WHERE o.user_id=:uid AND o.account_id=:aid
          AND o.window_hours IS NOT DISTINCT FROM :window
          AND o.source='metric_snapshot' AND o.recorded_at <= :calculated
          AND o.occurred_at <= :calculated
        ORDER BY o.publication_id, o.recorded_at DESC, o.id DESC
    """), {'uid': publication['user_id'], 'aid': publication['account_id'],
           'window': window_hours, 'calculated': calculated_at}).mappings().all()
    target = next((row for row in observations if row['publication_id'] == publication['id']), None)
    if target is None:
        return []
    window_label = 'unknown-window' if window_hours is None else f'{window_hours}h'
    comparison_cohort = f'account:{publication["account_id"]}:{window_label}'
    output = []
    for metric in METRIC_FIELDS:
        value = target['metrics'].get(metric)
        values = [row['metrics'].get(metric) for row in observations]
        result = score_observation(value=value, comparable_values=values,
                                   observed_at=target['occurred_at'], calculated_at=calculated_at,
                                   maturity_status=target['maturity_status'],
                                   half_life_days=METRIC_HALF_LIFE_DAYS.get(metric, DEFAULT_HALF_LIFE_DAYS),
                                   scoring_version=scoring_version)
        row = db.execute(text("""
            INSERT INTO creator_content_scores(
                publication_id,user_id,account_id,metric_name,window_hours,raw_value,denominator,
                normalized_score,baseline_value,percentile,confidence,freshness_weight,maturity_status,
                comparison_cohort,scoring_version,calculated_at)
            VALUES (:pid,:uid,:aid,:metric,:window,:raw,:denominator,:score,:baseline,:percentile,
                    :confidence,:freshness,:maturity,:cohort,:version,:calculated)
            ON CONFLICT(user_id,publication_id,metric_name,window_hours,scoring_version)
            DO UPDATE SET raw_value=EXCLUDED.raw_value, denominator=EXCLUDED.denominator,
                normalized_score=EXCLUDED.normalized_score, baseline_value=EXCLUDED.baseline_value,
                percentile=EXCLUDED.percentile, confidence=EXCLUDED.confidence,
                freshness_weight=EXCLUDED.freshness_weight, maturity_status=EXCLUDED.maturity_status,
                comparison_cohort=EXCLUDED.comparison_cohort, calculated_at=EXCLUDED.calculated_at
            RETURNING *
        """), {'pid': publication['id'], 'uid': publication['user_id'], 'aid': publication['account_id'],
               'metric': metric, 'window': window_hours, 'raw': value, 'denominator': None,
               'score': result['normalized_score'], 'baseline': None, 'percentile': result['percentile'],
               'confidence': result['confidence'], 'freshness': result['freshness_weight'],
               'maturity': result['maturity_status'], 'cohort': comparison_cohort,
               'version': scoring_version, 'calculated': calculated_at}).mappings().one()
        output.append(dict(row))
    return output


# T10.5.1 account-scoped candidate cases
CASE_TYPE_PUBLICATION = 'published_content'
CASE_TYPE_USER_EDIT = 'user_edit'

PROVENANCE_USER_EDIT = 'user_edited_version'
PROVENANCE_PUBLISHED_USER_VERSION = 'published_with_user_version'
PROVENANCE_PUBLISHED_AGENT_VERSION = 'published_with_agent_version'
PROVENANCE_HISTORICAL_PUBLICATION = 'historical_publication_without_version'

# Maturity order used to report the weakest maturity a candidate carries.
MATURITY_RANK = {'observing': 0, 'preliminary': 1, 'mature': 2, 'final': 3}


def _case_timestamp(value):
    """Return an ISO-8601 UTC string so candidate records stay JSON-like."""
    if value is None:
        return None
    if isinstance(value, str):
        return value
    if getattr(value, 'tzinfo', None) is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat()


def _case_number(value):
    if value is None:
        return None
    return float(value)


def _weakest_maturity(statuses):
    """The least mature known status among the given rows; None when unknown."""
    ranked = [status for status in statuses if status in MATURITY_RANK]
    if not ranked:
        return None
    return min(ranked, key=lambda status: MATURITY_RANK[status])


def _case_scores(rows) -> list[dict]:
    """Audit-friendly score rows; a missing component stays None, never zero."""
    return [{
        'score_id': row['score_id'],
        'metric_name': row['metric_name'],
        'window_hours': row['window_hours'],
        'raw_value': _case_number(row['raw_value']),
        'normalized_score': _case_number(row['normalized_score']),
        'percentile': _case_number(row['percentile']),
        'confidence': _case_number(row['confidence']),
        'freshness_weight': _case_number(row['freshness_weight']),
        'maturity_status': row['maturity_status'],
        'scoring_version': row['scoring_version'],
        'calculated_at': _case_timestamp(row['calculated_at']),
    } for row in rows]


def _case_cutoff(value):
    """Return the single UTC cutoff of one candidate read.

    The cutoff is established once per read and applied to every temporal
    predicate, so the outer source row and its superseding child are judged
    against the same moment. A naive value is read as UTC.
    """
    if value is None:
        return datetime.now(timezone.utc)
    if getattr(value, 'tzinfo', None) is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _case_any_filter(column: str, param: str, values, params: Dict[str, Any]):
    """Bind an ANY() predicate for a non-empty ID list.

    An empty list binds nothing at all: the returned predicate is None and the
    parameter is absent, so no empty array is ever sent to the database.
    """
    if not values:
        return None
    params[param] = list(values)
    return f'{column} = ANY(CAST(:{param} AS BIGINT[]))'


def list_account_case_candidates(db, *, user_id: int, account_id: int,
                                 publication_limit: int = 20,
                                 edit_pair_limit: int = 10,
                                 cutoff=None) -> list[dict]:
    """Read candidate cases for one owned account: published content and user edits.

    Every statement is a read-only SELECT bound to the caller's user_id and
    account_id, so content of other accounts can never appear. Missing copy,
    hashtags or images stay None/empty - nothing is fabricated. The current
    publication source is the leaf of the correction chain read as of one UTC
    cutoff, and only a source that names a draft version states which copy was
    published. A publication without a linked user version stays a baseline
    case and is never marked as a user preference sample; a published Agent
    original keeps its provenance but is not a user preference either.

    The source table only guarantees user ownership of a draft/image session,
    not account ownership: a session or image session of another account of the
    same user is treated as missing, so neither its ID nor its copy is exposed.

    Every time-sensitive read uses the same cutoff: the publication source, the
    draft version and the content score are all read as of that moment, so a
    historical read never sees a correction, a version or a score that did not
    exist yet at the reference time.
    """
    if user_id is None or account_id is None:
        raise ValueError('user_id and account_id are required')
    if publication_limit < 0 or edit_pair_limit < 0:
        raise ValueError('limits must be non-negative')
    cutoff = _case_cutoff(cutoff)

    sessions = db.execute(text("""
        SELECT s.id AS session_id, s.user_id, s.account_id
        FROM creator_draft_sessions s
        WHERE s.user_id=:uid AND s.account_id=:aid
        ORDER BY s.updated_at DESC, s.id DESC
        LIMIT :lim
    """), {'uid': user_id, 'aid': account_id, 'lim': edit_pair_limit}).mappings().all()

    publications = db.execute(text("""
        SELECT p.id AS publication_id, p.user_id, p.account_id, p.platform,
               p.title AS publication_title, p.published_at, p.objective
        FROM content_publications p
        WHERE p.user_id=:uid AND p.account_id=:aid
        ORDER BY p.published_at DESC, p.id DESC
        LIMIT :lim
    """), {'uid': user_id, 'aid': account_id, 'lim': publication_limit}).mappings().all()

    publication_ids = [row['publication_id'] for row in publications]
    session_ids = [row['session_id'] for row in sessions]

    sources = []
    source_params: Dict[str, Any] = {'uid': user_id, 'aid': account_id, 'cutoff': cutoff}
    source_filters = [
        _case_any_filter('s.publication_id', 'pids', publication_ids, source_params),
        _case_any_filter('s.draft_session_id', 'sids', session_ids, source_params),
    ]
    source_filters = [item for item in source_filters if item]
    if source_filters:
        # The current source is the leaf of the correction chain: a row without
        # a recorded successor. Selecting the root (``supersedes_id IS NULL``)
        # would read the version that was already corrected. Both the outer row
        # and the superseding child are read as of the same cutoff, so a
        # correction that has not happened yet cannot retire the current root.
        sources = db.execute(text(f"""
            SELECT s.id AS publication_source_id, s.publication_id, s.draft_session_id,
                   s.draft_version_id, s.image_session_id, s.source_type
            FROM creator_publication_sources s
            WHERE s.user_id=:uid AND s.account_id=:aid
              AND s.recorded_at <= :cutoff
              AND ({' OR '.join(source_filters)})
              AND NOT EXISTS (
                  SELECT 1 FROM creator_publication_sources newer
                  WHERE newer.supersedes_id=s.id
                    AND newer.user_id=:uid AND newer.account_id=:aid
                    AND newer.recorded_at <= :cutoff)
            ORDER BY s.publication_id, s.recorded_at DESC, s.id DESC
        """), source_params).mappings().all()

    # The source rows only guarantee user ownership of the referenced session,
    # so the account ownership of every referenced session is checked here. A
    # reference that does not belong to this account is treated as missing.
    source_session_ids = sorted({row['draft_session_id'] for row in sources
                                 if row['draft_session_id'] is not None})
    owned_source_sessions = set()
    if source_session_ids:
        owned_source_sessions = {
            row['session_id'] for row in db.execute(text("""
                SELECT s.id AS session_id
                FROM creator_draft_sessions s
                WHERE s.user_id=:uid AND s.account_id=:aid
                  AND s.id = ANY(CAST(:sids AS BIGINT[]))
            """), {'uid': user_id, 'aid': account_id,
                   'sids': source_session_ids}).mappings().all()}

    source_image_session_ids = sorted({row['image_session_id'] for row in sources
                                        if row['image_session_id'] is not None})
    owned_source_image_sessions = set()
    if source_image_session_ids:
        owned_source_image_sessions = {
            row['image_session_id'] for row in db.execute(text("""
                SELECT s.id AS image_session_id
                FROM creator_image_sessions s
                JOIN creator_draft_versions v ON v.id=s.draft_version_id AND v.user_id=s.user_id
                JOIN creator_draft_sessions ds ON ds.id=v.session_id AND ds.user_id=v.user_id
                     AND ds.account_id=:aid
                WHERE s.user_id=:uid AND s.id = ANY(CAST(:sids AS BIGINT[]))
            """), {'uid': user_id, 'aid': account_id,
                   'sids': source_image_session_ids}).mappings().all()}

    version_ids = sorted({row['draft_version_id'] for row in sources
                          if row['draft_version_id'] is not None})
    # Sessions linked by a publication source are read as well, so a publication
    # linked to a session only is not mistaken for a version-less baseline.
    version_session_ids = sorted(set(session_ids) | {
        row['draft_session_id'] for row in sources if row['draft_session_id'] is not None})
    versions = []
    version_params: Dict[str, Any] = {'uid': user_id, 'aid': account_id, 'cutoff': cutoff}
    version_filters = [
        _case_any_filter('v.id', 'vids', version_ids, version_params),
        _case_any_filter('v.session_id', 'sids', version_session_ids, version_params),
    ]
    version_filters = [item for item in version_filters if item]
    if version_filters:
        # A draft version belongs to the account through its draft session, so
        # the session join binds the version to this user and this account.
        # The version is also read as of the same cutoff: a version that did
        # not exist yet at the reference moment must not enter a historical
        # read, and a session stays readable through the versions it already
        # had. A NULL created_at cannot be proven to exist before the cutoff
        # and is excluded with it.
        versions = db.execute(text(f"""
            SELECT v.id AS version_id, v.user_id, v.session_id, v.source, v.title, v.body,
                   v.hashtags, v.parent_version_id, v.created_at
            FROM creator_draft_versions v
            JOIN creator_draft_sessions ds ON ds.id=v.session_id AND ds.user_id=v.user_id
            WHERE v.user_id=:uid AND ds.user_id=:uid AND ds.account_id=:aid
              AND v.created_at <= :cutoff
              AND ({' OR '.join(version_filters)})
            ORDER BY v.session_id, v.id
        """), version_params).mappings().all()

    score_publication_ids = sorted(set(publication_ids) | {row['publication_id'] for row in sources})
    scores = []
    if score_publication_ids:
        scores = db.execute(text("""
            SELECT s.id AS score_id, s.publication_id, s.metric_name, s.window_hours,
                   s.raw_value, s.normalized_score, s.percentile, s.confidence,
                   s.freshness_weight, s.maturity_status, s.scoring_version, s.calculated_at
            FROM creator_content_scores s
            WHERE s.user_id=:uid AND s.account_id=:aid
              AND s.publication_id = ANY(CAST(:pids AS BIGINT[]))
              AND s.calculated_at <= :cutoff
            ORDER BY s.publication_id, s.metric_name, s.window_hours, s.calculated_at DESC, s.id DESC
        """), {'uid': user_id, 'aid': account_id, 'pids': score_publication_ids,
               'cutoff': cutoff}).mappings().all()

    # Image sessions carry no account column, so ownership is validated through
    # the draft version and its draft session of the account; only session
    # references are read.
    images = []
    if score_publication_ids:
        images = db.execute(text("""
            SELECT l.publication_id, s.id AS image_session_id, s.aspect_ratio, s.image_count
            FROM publication_image_links l
            JOIN creator_image_sessions s ON s.id=l.image_session_id AND s.user_id=:uid
            JOIN creator_draft_versions v ON v.id=s.draft_version_id AND v.user_id=s.user_id
            JOIN creator_draft_sessions ds ON ds.id=v.session_id AND ds.user_id=v.user_id
                 AND ds.account_id=:aid
            WHERE l.publication_id = ANY(CAST(:pids AS BIGINT[]))
            ORDER BY l.publication_id, l.link_order, l.id
        """), {'uid': user_id, 'aid': account_id, 'pids': score_publication_ids}).mappings().all()

    source_by_publication: Dict[int, Dict[str, Any]] = {}
    source_by_session: Dict[int, Dict[str, Any]] = {}
    for row in sources:
        source_by_publication.setdefault(row['publication_id'], row)
        # Only an owned session may be linked back to an edit candidate.
        if row['draft_session_id'] in owned_source_sessions:
            source_by_session.setdefault(row['draft_session_id'], row)
    version_by_id = {row['version_id']: row for row in versions}
    versions_by_session: Dict[int, list] = {}
    for row in versions:
        versions_by_session.setdefault(row['session_id'], []).append(row)
    scores_by_publication: Dict[int, list] = {}
    for row in scores:
        scores_by_publication.setdefault(row['publication_id'], []).append(row)
    images_by_publication: Dict[int, list] = {}
    for row in images:
        images_by_publication.setdefault(row['publication_id'], []).append(row)
    publication_by_id = {row['publication_id']: row for row in publications}

    candidates: list[dict] = []
    for publication in publications:
        source = source_by_publication.get(publication['publication_id'])
        # A session or image session that does not belong to this account is
        # missing, so its ID is never exposed and nothing is linked to it.
        source_session_id = None
        source_image_session_id = None
        if source is not None:
            if source['draft_session_id'] in owned_source_sessions:
                source_session_id = source['draft_session_id']
            if source['image_session_id'] in owned_source_image_sessions:
                source_image_session_id = source['image_session_id']
        # Only a source that names a version states which copy was published; a
        # session-only source says nothing about the used copy.
        linked_version = None
        if source is not None and source['draft_version_id'] is not None:
            candidate_version = version_by_id.get(source['draft_version_id'])
            # A source that names a session of another account carries no
            # version either: its session is missing, so nothing is linked.
            if candidate_version is not None and (
                    source['draft_session_id'] is None
                    or candidate_version['session_id'] == source_session_id):
                linked_version = candidate_version
        publication_scores = scores_by_publication.get(publication['publication_id'], [])
        image_rows = images_by_publication.get(publication['publication_id'], [])
        image_session_ids: list[int] = []
        for row in image_rows:
            if row['image_session_id'] not in image_session_ids:
                image_session_ids.append(row['image_session_id'])
        if source_image_session_id is not None \
                and source_image_session_id not in image_session_ids:
            image_session_ids.append(source_image_session_id)
        if linked_version is None:
            provenance = PROVENANCE_HISTORICAL_PUBLICATION
            is_user_preference = False
        elif linked_version['source'] == 'user':
            provenance = PROVENANCE_PUBLISHED_USER_VERSION
            is_user_preference = True
        else:
            # A published Agent original is a publishing result, not a user
            # preference label; the provenance keeps that distinction visible.
            provenance = PROVENANCE_PUBLISHED_AGENT_VERSION
            is_user_preference = False
        candidates.append({
            'case_id': f"publication:{publication['publication_id']}",
            'case_type': CASE_TYPE_PUBLICATION,
            'user_id': user_id,
            'account_id': account_id,
            'publication_id': publication['publication_id'],
            'title': (linked_version['title'] if linked_version is not None
                      else publication['publication_title']),
            'body': linked_version['body'] if linked_version is not None else None,
            'hashtags': (list(linked_version['hashtags'])
                         if linked_version is not None and linked_version['hashtags'] is not None
                         else None),
            'copy_source': 'draft_version' if linked_version is not None else 'publication_title',
            'publication_title': publication['publication_title'],
            'published_at': _case_timestamp(publication['published_at']),
            'objective': publication['objective'],
            'maturity_status': _weakest_maturity([row['maturity_status'] for row in publication_scores]),
            'scores': _case_scores(publication_scores),
            'images': [{
                'image_session_id': row['image_session_id'],
                'aspect_ratio': row['aspect_ratio'],
                'image_count': row['image_count'],
            } for row in image_rows],
            'image_session_ids': image_session_ids,
            'source_ids': {
                'publication_id': publication['publication_id'],
                'publication_source_id': source['publication_source_id'] if source else None,
                'draft_session_id': source_session_id,
                'draft_version_id': linked_version['version_id'] if linked_version else None,
                'image_session_id': image_session_ids[0] if image_session_ids else None,
                'score_ids': [row['score_id'] for row in publication_scores],
            },
            'is_user_preference': is_user_preference,
            'preference_provenance': provenance,
        })

    edit_candidates: list[dict] = []
    for session in sessions:
        session_versions = versions_by_session.get(session['session_id'], [])
        originals = {row['version_id']: row for row in session_versions
                     if row['source'] == 'agent_original'}
        source = source_by_session.get(session['session_id'])
        linked_publication_id = source['publication_id'] if source else None
        linked_publication = publication_by_id.get(linked_publication_id)
        publication_scores = (scores_by_publication.get(linked_publication_id, [])
                              if linked_publication_id is not None else [])
        for version in session_versions:
            if version['source'] != 'user':
                continue
            original = originals.get(version['parent_version_id'])
            if original is None:
                continue
            edit_candidates.append({
                'case_id': f"user_edit:{session['session_id']}:{version['version_id']}",
                'case_type': CASE_TYPE_USER_EDIT,
                'user_id': user_id,
                'account_id': account_id,
                'publication_id': linked_publication_id,
                'title': version['title'],
                'body': version['body'],
                'hashtags': list(version['hashtags']) if version['hashtags'] is not None else None,
                'copy_source': 'user_edited_version',
                'original_title': original['title'],
                'original_body': original['body'],
                'original_hashtags': (list(original['hashtags'])
                                       if original['hashtags'] is not None else None),
                'publication_title': linked_publication['publication_title'] if linked_publication else None,
                'published_at': (_case_timestamp(linked_publication['published_at'])
                                 if linked_publication else None),
                # The time of this edit version is the case's own time basis
                # when it has no linked publication, so the freshness of an
                # edit without a published result is a real number and not a
                # missing one. A version without a timestamp keeps None.
                'draft_version_created_at': _case_timestamp(version['created_at']),
                'objective': linked_publication['objective'] if linked_publication else None,
                'maturity_status': _weakest_maturity([row['maturity_status'] for row in publication_scores]),
                'scores': _case_scores(publication_scores),
                'images': [],
                'image_session_ids': [],
                'source_ids': {
                    'publication_id': linked_publication_id,
                    'publication_source_id': source['publication_source_id'] if source else None,
                    'draft_session_id': session['session_id'],
                    'draft_version_id': version['version_id'],
                    'original_version_id': original['version_id'],
                    'image_session_id': None,
                    'score_ids': [row['score_id'] for row in publication_scores],
                },
                'is_user_preference': True,
                'preference_provenance': PROVENANCE_USER_EDIT,
            })
    candidates.extend(edit_candidates[:edit_pair_limit])
    return candidates


# T10.5.2 deterministic candidate-case ranking pure function
CASE_RANKING_VERSION = 'case-ranking-1'

# Fixed formula from design 10 (the case ranking initial formula); the weights
# must not be adjusted: 0.35 semantic similarity, 0.25 objective reward, 0.15
# freshness, 0.15 confidence, 0.10 diversity.
CASE_RANKING_WEIGHTS = {
    'semantic_similarity': 0.35,
    'objective_reward': 0.25,
    'freshness': 0.15,
    'confidence': 0.15,
    'diversity': 0.10,
}

# Design 7.2 half-lives reused for case freshness: publication cases age the
# 45-day traffic half-life, user edit cases the 120-day user-edit half-life.
CASE_FRESHNESS_HALF_LIFE_DAYS = {CASE_TYPE_PUBLICATION: 45.0, CASE_TYPE_USER_EDIT: 120.0}
# A user edit without a linked publication has no published_at of its own; the
# newest user edit version timestamp of the case is its reference time.
CASE_FRESHNESS_REFERENCE_TIME_KEYS = ('published_at', 'draft_version_created_at')

# An objective score contributes to the reward only when it carries a real
# objective signal: a normalized score that is not None and a maturity status
# inside the known four. The user preference provenance never substitutes for
# it - user preference and publication outcome labels are not one class.
_OBJECTIVE_MATURITY_STATUSES = _MATURE_STATUSES


def _rank_case_reference_time(case):
    """Return (reference timestamp or None, basis label) of one case.

    The basis label states which stored time drove the freshness, so a missing
    publication time can never be mistaken for a zero age. The function accepts
    the T10.5.1 output (published_at is an ISO-8601 string or None); the
    caller may additionally carry 'draft_version_created_at' so a user edit
    without a linked publication still has a deterministic reference time.
    """
    published_at = case.get('published_at')
    if published_at is not None:
        return published_at, 'published_at'
    if CASE_TYPE_USER_EDIT == case.get('case_type'):
        created_at = case.get('draft_version_created_at')
        if created_at is not None:
            return created_at, 'draft_version_created_at'
    return None, None


def _rank_parse_reference_time(value):
    """Parse one reference time as tz-aware UTC; naive datetimes read as UTC."""
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if getattr(value, 'tzinfo', None) is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def case_freshness(candidate, *, reference_time=None, half_life_days: float | None = None) -> tuple[float | None, str | None]:
    """Deterministic half-life freshness of one candidate against an explicit
    reference time (design 7.2): age_days = max(0, (reference_time - basis)/day).

    The reference time is the candidate's published_at, or - for a user edit
    case without a linked publication - the caller-supplied
    'draft_version_created_at' field (the newest user edit version time of the
    case). A newer basis is rewarded; a basis later than the reference time is
    not rewarded (age clamps to 0 instead of producing a weight above 1). A
    candidate with no reference time keeps an explicit None - it is not
    scored 1.0 and not dropped. Long-lived baselines still rank: old cases
    merely get a smaller freshness value.

    reference_time is tz-aware/datetime or an ISO-8601 string; naive values
    are read as UTC. Without a reference_time the component stays None.
    """
    basis_value, basis_label = _rank_case_reference_time(candidate)
    if basis_value is None:
        return None, None
    if reference_time is None:
        return None, None
    if half_life_days is None:
        half_life_days = CASE_FRESHNESS_HALF_LIFE_DAYS.get(candidate.get('case_type'), DEFAULT_HALF_LIFE_DAYS)
    observed_at = _rank_parse_reference_time(basis_value)
    calculated_at = _rank_parse_reference_time(reference_time)
    return freshness_weight(observed_at, calculated_at, half_life_days), basis_label


def case_objective_reward(candidate, objective_mapping: dict | None = None) -> tuple[float | None, list[str]]:
    """Objective reward from the candidate's existing real scores only.

    Only a score row with a non-None normalized_score and a known maturity
    status participates. A recorded 0.0 is a real observation; None is
    missing and never becomes 0. The case's user preference provenance never
    substitutes for an objective score - user preference and publication
    outcome labels are not one class. By default the reward is the mean of
    the participating normalized scores; an explicit objective_mapping
    ({metric_name: non-negative weight}) renormalizes the weighted mean over
    the metrics the candidate actually carries, so metrics the case has no
    data for stay out of the mean instead of dragging it down. When nothing
    objective is known the reward is None, never a fake success score.

    Returns (reward or None, labels of the participating metric names in
    candidate order).
    """
    import math as _math
    participating: list[tuple[float, str]] = []
    for score in candidate.get('scores') or []:
        if not isinstance(score, dict):
            continue
        normalized = score.get('normalized_score')
        if normalized is None:
            continue
        if score.get('maturity_status') not in _OBJECTIVE_MATURITY_STATUSES:
            continue
        metric = score.get('metric_name') or 'unknown_metric'
        participating.append((_rank_check_unit('objective_reward', normalized), str(metric)))
    if not participating:
        return None, []
    if objective_mapping is None:
        return (sum(value for value, _ in participating) / len(participating),
                [metric for _, metric in participating])
    for metric, weight in objective_mapping.items():
        if not isinstance(weight, (int, float)) or isinstance(weight, bool):
            raise ValueError('objective mapping weight must be a finite number')
        if _math.isnan(weight) or _math.isinf(weight) or weight < 0:
            raise ValueError('objective mapping weight must be finite and non-negative')
    weighted = 0.0
    weight_sum = 0.0
    for value, metric in participating:
        weight = objective_mapping.get(metric, 0.0)
        if weight > 0.0:
            weighted += weight * value
            weight_sum += weight
    if weight_sum == 0.0:
        # No participating metric carries an explicit weight: keep the
        # equal-weight mean instead of inventing weights or returning None.
        return (sum(value for value, _ in participating) / len(participating),
                [metric for _, metric in participating])
    return weighted / weight_sum, [metric for _, metric in participating]


def rank_candidate_cases(candidates, *, semantic_similarity=None, reference_time=None,
                          objective_mapping: dict | None = None,
                          diversity_groups: dict | None = None,
                          ranking_version: str = CASE_RANKING_VERSION) -> list[dict]:
    """Deterministically rank T10.5.1 account case candidates; pure, no I/O.

    Each candidate is a T10.5.1 record (publication or user_edit case). The
    formula and its fixed weights are:

        case_score = 0.35*semantic_similarity + 0.25*objective_reward
                   + 0.15*freshness + 0.15*confidence + 0.10*diversity

    Component rules (missing stays None explicitly, never 0):
    - semantic_similarity: caller-provided mapping case_id -> value in [0, 1]
      only (no embedding or model); absent or None value keeps None.
    - objective_reward: mean of the candidate's known-maturity normalized
      scores, or the caller's explicit objective_mapping weighted mean;
      None when no objective score is known.
    - freshness: half-life decay of the case reference time (published_at,
      or the user edit's created_at) against the explicit reference_time;
      None when the case has no reference time.
    - confidence: max of the candidate's stored score confidence values;
      None when no score carries one.
    - diversity: 1.0 for the first member of each diversity group, then
      halved per additional member (1, 1/2, 1/4, ...). The group key is the
      caller's explicit mapping case_id -> group value when provided,
      otherwise the case_type. Group order is deterministic: candidates are
      processed in ascending case_id order, never in input list order, so
      the result does not depend on the input order. With no groups all
      candidates of one case_type form one group.

    The total is the weighted sum of every component present (missing
    components contribute nothing - they do not count as 0 or success). A
    candidate with no known component at all has an explicit None
    case_score and ranks after every candidate that carries evidence. The
    result lists every candidate with its five components, the total
    case_score, the ranking_version and a stable order:
    total descending (None last), then freshness/confidence/
    semantic_similarity descending each when present, then case_id
    ascending.
    """
    similarity_map = dict(semantic_similarity or {})
    group_map = dict(diversity_groups or {})
    for value in similarity_map.values():
        if value is not None:
            _rank_check_unit('semantic_similarity', value)

    seen_case_ids = set()
    group_counts: dict = {}
    group_index: dict = {}
    ordered = []
    for case in sorted(candidates, key=lambda item: str(item.get('case_id') or '')):
        case_id = case.get('case_id')
        if not case_id:
            raise ValueError('every candidate must carry a case_id')
        if case_id in seen_case_ids:
            raise ValueError(f'duplicate case_id in candidates: {case_id!r}')
        seen_case_ids.add(case_id)
        group_key = f"{case.get('case_type')}|{group_map.get(case_id, case.get('case_type'))}"
        group_index[case_id] = group_key
        group_counts[group_key] = group_counts.get(group_key, 0) + 1
        ordered.append(case)

    # Second pass, in the same ascending case_id order, records each group
    # member's position (first, second, ...). The n-th member of a group
    # carries diversity 1/2**(n-1), so the order of de-duplication never
    # depends on the input list order.
    group_positions: dict = {}
    case_positions: dict = {}
    for case in ordered:
        group_key = group_index[case['case_id']]
        position = group_positions.get(group_key, 0)
        group_positions[group_key] = position + 1
        case_positions[case['case_id']] = position

    ranked: list[dict] = []
    for case in ordered:
        case_id = case['case_id']
        similarity = similarity_map.get(case_id)
        if similarity is not None:
            _rank_check_unit('semantic_similarity', similarity)
        reward, _ = case_objective_reward(case, objective_mapping)
        freshness, freshness_basis = case_freshness(case, reference_time=reference_time)
        if freshness is not None:
            _rank_check_unit('freshness', freshness)
        confidence = _rank_case_confidence(case)
        if confidence is not None:
            _rank_check_unit('confidence', confidence)
        # Deterministic same-class de-duplication: the n-th member of a group
        # (in ascending case_id order) carries 1/2**(n-1), so repeated near-
        # duplicates lose ranking mass without dropping out of the result.
        # Positions are 0-based, hence the exponent as-is.
        diversity = 1.0 / (2 ** case_positions[case_id])
        total = _rank_case_total(similarity, reward, freshness, confidence, diversity)
        ranked.append({
            'case_id': case_id,
            'case_type': case.get('case_type'),
            'user_id': case.get('user_id'),
            'account_id': case.get('account_id'),
            'publication_id': case.get('publication_id'),
            'source_ids': case.get('source_ids'),
            'maturity_status': case.get('maturity_status'),
            'preference_provenance': case.get('preference_provenance'),
            'components': {
                'semantic_similarity': similarity,
                'objective_reward': reward,
                'freshness': freshness,
                'confidence': confidence,
                'diversity': diversity,
            },
            'freshness_basis': freshness_basis,
            'case_score': total,
            'ranking_version': ranking_version,
        })

    # One composite key from the coarsest to the finest level: total score
    # descending with None last, then the three tie-break levels each
    # descending when present (absent values keep their earlier relative
    # order), and finally case_id ascending. Python's stable sort plus the
    # case_id tail make fully identical inputs yield a fully identical
    # order, independent of the input list order.
    def _desc_key(value):
        # Present values sort descending; None values sort after any value.
        return (value is None, -(value or 0.0))

    ranked.sort(key=lambda entry: (
        _desc_key(entry['case_score']),
        _desc_key(entry['components']['freshness']),
        _desc_key(entry['components']['confidence']),
        _desc_key(entry['components']['semantic_similarity']),
        str(entry['case_id']),
    ))
    return ranked


def _rank_check_unit(name: str, value) -> float:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        raise ValueError(f'{name} must be a finite number')
    import math as _math
    if _math.isnan(value) or _math.isinf(value):
        raise ValueError(f'{name} must be finite')
    if not 0.0 <= value <= 1.0:
        raise ValueError(f'{name} must stay in the [0, 1] score domain')
    return float(value)


def _rank_case_confidence(case) -> float | None:
    """Aggregate the candidate's stored score confidences; None when absent.

    A recorded 0.0 is a real (weak) confidence and participates; only the
    absence of any stored confidence keeps the component None. The maximum is
    deterministic and does not depend on the input row order.
    """
    values = []
    for score in case.get('scores') or []:
        if not isinstance(score, dict):
            continue
        value = score.get('confidence')
        if value is None:
            continue
        values.append(_rank_check_unit('confidence', value))
    if not values:
        return None
    return max(values)


def _rank_case_total(similarity, reward, freshness, confidence, diversity) -> float | None:
    """Weighted sum over the components present; None when nothing is known.

    A missing component contributes nothing: it never counts as 0 (which would
    be evidence of a failed objective) nor as a success score.
    """
    total = 0.0
    present = False
    for name, weight in CASE_RANKING_WEIGHTS.items():
        value = {'semantic_similarity': similarity, 'objective_reward': reward,
                 'freshness': freshness, 'confidence': confidence,
                 'diversity': diversity}[name]
        if value is None:
            continue
        _rank_check_unit(name, value)
        total += weight * value
        present = True
    return total if present else None


# The deterministic keyword similarity source of the case retrieval.
#
# The similarity answers one question: how close is a stored case to the goal
# of the current generation? It compares the text that really exists - the
# target text of the caller (or the goal of the account) on one side, the
# title, the body and the hashtags of the case on the other side. The source
# is deterministic, explainable and dependency free: no vector, no embedding,
# no model call and no schema change.
#
# A similarity that cannot be computed stays missing (None). It is never faked
# as 0 and never faked as 1.

CASE_SIMILARITY_VERSION = 'case-similarity-1'

# The weights of the four comparable components. They are a service
# configuration, not a hidden constant of the algorithm: they sum to 1.0 and a
# component that cannot be computed drops out and the rest is renormalized.
CASE_SIMILARITY_WEIGHTS = {
    'title': 0.35,
    'body': 0.30,
    'hashtag': 0.20,
    'objective': 0.15,
}

# A similarity below this floor carries no information: the case keeps a
# missing similarity instead of being reported as an unrelated case.
CASE_SIMILARITY_MIN_SCORE = 0.05

# The number of decimals of a reported similarity.
CASE_SIMILARITY_ROUNDING = 6

# The strategy fields that describe what the account writes about. The style
# fields (tone, visual style, forbidden patterns) are not part of the goal of
# the comparison and stay out of the target text.
CASE_SIMILARITY_TARGET_FIELDS = (
    'target_audience', 'identity', 'core_values', 'value_carriers',
    'content_directions', 'business_objectives',
)

# The words of the four business objectives. They detect the goal of the
# target text and compare it with the objective of a case.
CASE_SIMILARITY_OBJECTIVE_WORDS = {
    'reach': ('曝光', '流量', '播放', '浏览', '点击', '阅读'),
    'followers': ('涨粉', '粉丝', '关注', '订阅'),
    'leads': ('线索', '咨询', '留资', '私信', '表单', '获客'),
    'revenue': ('成交', '订单', '营收', '收入', '付费', '转化', '变现'),
}

# The word forms of the two languages: a latin word is a word, a chinese run
# is cut into overlapping two character words.
_SIM_LATIN_RUN = re.compile(r'[a-z0-9]+')
_SIM_CJK_RUN = re.compile(r'[\u4e00-\u9fff]+')
_SIM_HASHTAG = re.compile(r'#([^\s#]+)')
_SIM_KEEP = re.compile(r'[^0-9a-z\u4e00-\u9fff#]+')

# The function words carry no topic information and are dropped.
_SIM_STOP_TOKENS = frozenset({
    'the', 'and', 'for', 'with', 'this', 'that', 'from', 'you', 'your', 'our',
    '我们', '你们', '他们', '这个', '那个', '这些', '那些', '可以', '就是',
    '因为', '所以', '但是', '如果', '这样', '那样', '什么', '怎么', '已经',
    '还有', '以及', '不是',
})


def _sim_normalize_text(value) -> str:
    """The comparable form of one text: lower case, no punctuation, no emoji."""
    if value is None:
        return ''
    if not isinstance(value, str):
        value = str(value)
    value = value.casefold()
    value = _SIM_KEEP.sub(' ', value)
    return ' '.join(value.split())


def _sim_text_tokens(value) -> frozenset:
    """The topic words of one text.

    A latin word is one word, a chinese run is cut into overlapping two
    character words, so that a word order does not change the result. The
    result never depends on the order of the words.
    """
    tokens: set = set()
    for word in _sim_normalize_text(value).split():
        for run in _SIM_LATIN_RUN.findall(word):
            tokens.add(run)
        for run in _SIM_CJK_RUN.findall(word):
            if len(run) == 1:
                tokens.add(run)
            else:
                for index in range(len(run) - 1):
                    tokens.add(run[index:index + 2])
    return frozenset(token for token in tokens if token not in _SIM_STOP_TOKENS)


def _sim_hashtag_words(value) -> list:
    """The raw tag words of a text or of a hashtag list."""
    if value is None:
        return []
    if isinstance(value, str):
        return [word for word in _SIM_HASHTAG.findall(value) if word]
    if isinstance(value, (list, tuple)):
        words = []
        for item in value:
            if not isinstance(item, str):
                continue
            item = item.strip()
            if item.startswith('#'):
                item = item[1:]
            if item:
                words.append(item)
        return words
    return []


def _sim_hashtag_tokens(value) -> frozenset:
    """The topic words of the tags of a text or of a hashtag list."""
    tokens: set = set()
    for word in _sim_hashtag_words(value):
        tokens |= _sim_text_tokens(word)
    return frozenset(tokens)


def _sim_objective_metric(text: str) -> str | None:
    """The business objective the text is about, or None when it names none."""
    normalized = _sim_normalize_text(text)
    for metric in OBJECTIVE_KEYS:
        for word in CASE_SIMILARITY_OBJECTIVE_WORDS.get(metric, ()):
            if word in normalized:
                return metric
    return None


def case_similarity_target(target_text: str | None = None) -> dict | None:
    """The comparison target of one retrieval.

    The target is the token set of the goal of the current generation. A
    target without readable words has no token set at all and is reported as
    missing: there is nothing to compare with.
    """
    if target_text is None:
        return None
    if not isinstance(target_text, str):
        target_text = str(target_text)
    text = target_text.strip()
    if not text:
        return None
    tokens = _sim_text_tokens(text)
    if not tokens:
        return None
    hashtag_words = _sim_hashtag_words(text)
    hashtag_tokens: frozenset = frozenset()
    for word in hashtag_words:
        hashtag_tokens |= _sim_text_tokens(word)
    return {
        'version': CASE_SIMILARITY_VERSION,
        'text': text,
        'tokens': tokens,
        'hashtag_tokens': hashtag_tokens,
        'objective': _sim_objective_metric(text),
    }


def _sim_objective_component(candidate: dict, target: dict) -> float | None:
    """How well the objective of the case matches the goal of the target.

    The component is missing when the target names no business objective. It
    is 1.0 when the case carries that objective, and 0.0 when the case was
    measured for another objective. A case without an objective of its own is
    compared by its own text.
    """
    target_metric = target.get('objective')
    if not target_metric:
        return None
    candidate_metric = candidate.get('objective')
    if isinstance(candidate_metric, str):
        candidate_metric = candidate_metric.strip().lower()
        if candidate_metric in CASE_SIMILARITY_OBJECTIVE_WORDS:
            # The case was measured for a known objective, so that objective is
            # the goal of the case.
            return 1.0 if candidate_metric == target_metric else 0.0
    text = ' '.join(part for part in (candidate.get('title'), candidate.get('body'))
                    if isinstance(part, str))
    normalized = _sim_normalize_text(text)
    for word in CASE_SIMILARITY_OBJECTIVE_WORDS.get(target_metric, ()):
        if word in normalized:
            return 1.0
    return 0.0


def case_semantic_similarity(candidate: dict, target: dict | None) -> float | None:
    """The similarity of one case to the target, in [0, 1], or None.

    The score is the weighted mean of the four comparable components: the
    title, the body, the tags and the business objective. A component that
    cannot be computed drops out and the rest is renormalized, so the score
    never depends on a component that nobody could provide. A score below
    CASE_SIMILARITY_MIN_SCORE carries no information and stays missing.
    """
    if not isinstance(target, dict):
        return None
    target_tokens = target.get('tokens')
    if not target_tokens:
        return None
    title_tokens = _sim_text_tokens(candidate.get('title'))
    body_tokens = _sim_text_tokens(candidate.get('body'))
    hashtag_tokens = _sim_hashtag_tokens(candidate.get('hashtags'))
    if not (title_tokens or body_tokens or hashtag_tokens):
        return None
    total = len(target_tokens)
    components = {
        'title': len(target_tokens & title_tokens) / total,
        'body': len(target_tokens & body_tokens) / total,
        'hashtag': None,
        'objective': _sim_objective_component(candidate, target),
    }
    target_hashtags = target.get('hashtag_tokens') or frozenset()
    if target_hashtags:
        components['hashtag'] = len(target_hashtags & hashtag_tokens) / len(target_hashtags)
    value = 0.0
    weight = 0.0
    for name, part in CASE_SIMILARITY_WEIGHTS.items():
        component = components.get(name)
        if component is None:
            continue
        value += part * component
        weight += part
    if weight <= 0.0:
        return None
    score = value / weight
    if score < CASE_SIMILARITY_MIN_SCORE:
        return None
    return round(min(1.0, max(0.0, score)), CASE_SIMILARITY_ROUNDING)


def case_semantic_similarities(candidates, target: dict | None) -> dict:
    """The similarity of every candidate to the target, keyed by case id.

    Only a candidate with a computed similarity is in the result; a candidate
    without one stays missing for the ranking.
    """
    if not isinstance(target, dict):
        return {}
    similarities: dict = {}
    for candidate in candidates or []:
        if not isinstance(candidate, dict):
            continue
        case_id = candidate.get('case_id')
        if not case_id:
            continue
        value = case_semantic_similarity(candidate, target)
        if value is not None:
            similarities[case_id] = value
    return similarities


def account_goal_target_text(db, *, user_id: int, account_id: int) -> str | None:
    """The goal text of the account: the strategy of the account, flattened.

    The read is account scoped and read-only. Only the fields that describe
    what the account writes about are part of the goal; the style fields are
    left out. An account without a strategy has no goal text.
    """
    row = db.execute(text("""
        SELECT s.strategy
        FROM account_strategies s
        JOIN creator_accounts a ON a.id = s.account_id
        WHERE s.account_id = :aid AND a.user_id = :uid
    """), {'uid': user_id, 'aid': account_id}).mappings().first()
    if row is None:
        return None
    strategy = row['strategy'] if 'strategy' in row.keys() else None
    if isinstance(strategy, str):
        try:
            strategy = json.loads(strategy)
        except ValueError:
            return None
    if not isinstance(strategy, dict):
        return None
    parts: list = []
    for field in CASE_SIMILARITY_TARGET_FIELDS:
        value = strategy.get(field)
        if isinstance(value, str):
            if value.strip():
                parts.append(value.strip())
        elif isinstance(value, (list, tuple)):
            for item in value:
                if isinstance(item, dict):
                    name = item.get('name')
                    if isinstance(name, str) and name.strip():
                        parts.append(name.strip())
                elif isinstance(item, str) and item.strip():
                    parts.append(item.strip())
    if not parts:
        return None
    return ' '.join(parts)


# T10.5.3 account case retrieval service entry
CASE_RETRIEVAL_VERSION = 'case-retrieval-1'

# Hard upper bounds of the retrieval read: an authenticated retrieval is a
# bounded read, never a bulk export of the account history.
MAX_PUBLICATION_LIMIT = 50
MAX_EDIT_PAIR_LIMIT = 20
MAX_RETRIEVAL_LIMIT = 20

# Fewer eligible cases than this mean the account history is too thin to
# represent the account; the limitation is reported instead of being hidden.
RETRIEVAL_MIN_SAMPLE_CASES = 3

# Maturity statuses that are not final yet; a case carrying one of them is
# reported as immature evidence.
_RETRIEVAL_IMMATURE_STATUSES = ('observing', 'preliminary')

# The ranking component names, reused for the component availability report.
_RETRIEVAL_COMPONENTS = tuple(CASE_RANKING_WEIGHTS)


def _retrieval_check_limit(name: str, value, maximum: int, *, minimum: int) -> int:
    """Validate one read limit: an integer inside [minimum, maximum]."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f'{name} must be an integer')
    if value < minimum or value > maximum:
        raise ValueError(f'{name} must be between {minimum} and {maximum}')
    return value


def _retrieval_case_time(case):
    """Return (time value, basis label) of one candidate case.

    The basis is the published time of the case, or - for a user edit case
    without a linked publication - the explicit draft version time the caller
    attached to the record. A case without any time basis keeps None.
    """
    published_at = case.get('published_at')
    if published_at is not None:
        return published_at, 'published_at'
    created_at = case.get('draft_version_created_at')
    if created_at is not None:
        return created_at, 'draft_version_created_at'
    return None, None


def _retrieval_case_payload(record) -> dict:
    """The content fields of one candidate; a missing field stays None."""
    return {
        'title': record.get('title'),
        'body': record.get('body'),
        'hashtags': record.get('hashtags'),
        'copy_source': record.get('copy_source'),
        'original_title': record.get('original_title'),
        'original_body': record.get('original_body'),
        'original_hashtags': record.get('original_hashtags'),
        'published_at': record.get('published_at'),
        'objective': record.get('objective'),
        'is_user_preference': record.get('is_user_preference'),
    }


def _retrieval_evidence(cases, *, candidate_count: int, eligible_count: int,
                        future_count: int, foreign_count: int, cutoff,
                        similarity_source: str | None = None) -> dict:
    """Report the real state of the returned sample.

    The sample counts, the maturity distribution, the time range and the
    component availability describe the cases that were actually returned; a
    component nobody could provide is counted as missing, never as 0.
    """
    sample_counts = {CASE_TYPE_PUBLICATION: 0, CASE_TYPE_USER_EDIT: 0}
    maturity = {status: 0 for status in MATURITY_RANK}
    maturity['unknown'] = 0
    present = {name: 0 for name in _RETRIEVAL_COMPONENTS}
    missing = {name: 0 for name in _RETRIEVAL_COMPONENTS}
    with_objective = 0
    published_times = []
    for case in cases:
        case_type = case.get('case_type')
        if case_type in sample_counts:
            sample_counts[case_type] += 1
        status = case.get('maturity_status')
        maturity[status if status in MATURITY_RANK else 'unknown'] += 1
        components = case.get('components') or {}
        for name in _RETRIEVAL_COMPONENTS:
            if components.get(name) is None:
                missing[name] += 1
            else:
                present[name] += 1
        if components.get('objective_reward') is not None:
            with_objective += 1
        published_at = case.get('published_at')
        if published_at is not None:
            published_times.append(_rank_parse_reference_time(published_at))
    earliest = min(published_times).isoformat() if published_times else None
    latest = max(published_times).isoformat() if published_times else None
    return {
        'candidate_count': candidate_count,
        'eligible_count': eligible_count,
        'returned_count': len(cases),
        'sample_counts': sample_counts,
        'cases_with_objective_scores': with_objective,
        'cases_without_objective_scores': len(cases) - with_objective,
        'maturity_distribution': maturity,
        'time_range': {'earliest_published_at': earliest, 'latest_published_at': latest},
        'component_availability': {
            name: {'present': present[name], 'missing': missing[name]}
            for name in _RETRIEVAL_COMPONENTS},
        'filtered': {'future_cases': future_count, 'foreign_account_cases': foreign_count},
        'reference_time': cutoff.isoformat(),
        # Where the semantic similarity of the ranking came from: the caller's
        # own mapping, the computed keyword similarity of a target text, or
        # nothing at all when no target was available.
        'similarity_source': similarity_source,
    }


def _retrieval_limitations(cases, evidence: dict) -> list[dict]:
    """Build the explicit limitation list of one retrieval.

    Every entry states what the sample cannot support: a missing component is
    reported as missing (never as a success value), a thin account is reported
    as insufficient, and filtered future data stays visible.
    """
    limitations: list[dict] = []
    availability = evidence['component_availability']
    if not cases:
        limitations.append({
            'code': 'no_cases_available',
            'message': '账号内暂无可用历史案例，本次检索没有返回任何案例。'})
    if evidence['eligible_count'] < RETRIEVAL_MIN_SAMPLE_CASES:
        limitations.append({
            'code': 'insufficient_sample',
            'message': (f'可用历史案例仅 {evidence["eligible_count"]} 条，'
                        f'少于 {RETRIEVAL_MIN_SAMPLE_CASES} 条，'
                        '样本不足以代表账号整体表现。')})
    missing_similarity = availability['semantic_similarity']['missing']
    if missing_similarity:
        limitations.append({
            'code': 'missing_semantic_similarity',
            'message': (f'{missing_similarity} 条返回案例缺少语义相似度，'
                        '相关性分量未参与排序。')})
    if evidence.get('similarity_source') is None:
        limitations.append({
            'code': 'missing_similarity_target',
            'message': ('本次检索没有可比对的目标描述，'
                        '语义相似度分量未参与排序。')})
    missing_objective = availability['objective_reward']['missing']
    if missing_objective:
        limitations.append({
            'code': 'missing_objective_reward',
            'message': (f'{missing_objective} 条返回案例缺少真实目标反馈，'
                        '目标奖励分量未参与排序。')})
    missing_freshness = availability['freshness']['missing']
    if missing_freshness:
        limitations.append({
            'code': 'missing_freshness',
            'message': (f'{missing_freshness} 条返回案例缺少时间基准，'
                        '新鲜度分量未参与排序。')})
    missing_confidence = availability['confidence']['missing']
    if missing_confidence:
        limitations.append({
            'code': 'missing_confidence',
            'message': (f'{missing_confidence} 条返回案例缺少可信度评分，'
                        '可信度分量未参与排序。')})
    immature = sum(1 for case in cases
                   if case.get('maturity_status') in _RETRIEVAL_IMMATURE_STATUSES)
    if immature:
        limitations.append({
            'code': 'immature_cases',
            'message': f'{immature} 条返回案例的反馈尚未成熟，结论仅供参考。'})
    future_count = evidence['filtered']['future_cases']
    if future_count:
        limitations.append({
            'code': 'future_data_filtered',
            'message': (f'{future_count} 条时间晚于参考时刻的案例已过滤，'
                        '未参与本次检索。')})
    foreign_count = evidence['filtered']['foreign_account_cases']
    if foreign_count:
        limitations.append({
            'code': 'foreign_account_filtered',
            'message': f'{foreign_count} 条不属于本账号的案例已过滤。'})
    return limitations


def _retrieve_case_pool(db, *, user_id: int, account_id: int,
                        objective_mapping=None,
                        publication_limit: int = 20,
                        edit_pair_limit: int = 10,
                        reference_time=None,
                        semantic_similarity=None,
                        diversity_groups=None,
                        target_text: str | None = None) -> dict:
    """Read and rank the account's own cases: the candidate pool of the roles.

    The pool holds every eligible case of the account, ranked, and it is NOT
    cut here. A cut before the role classification would let the best ranked
    cases of one role push the cases of the other roles out of the pool, so
    the role quotas would be decided by the ranking instead of by the role
    policy. The cut is the caller's decision and is applied after the roles
    are chosen.

    Everything is bound to the caller's user_id and account_id, so content of
    another account or user can never appear in the result. The read is
    read-only and never calls an external model: the semantic similarity is
    either the caller's own deterministic seam or the deterministic keyword
    similarity of the target text, and a case without one keeps that component
    explicitly missing.

    Returns a dict with:
    - cases: the ranked cases of the pool, in rank order.
    - counts: the candidate, eligible and filtered counters of the read.
    - cutoff / similarity_source: the reference moment and the source of the
      semantic similarity.
    """
    if user_id is None or account_id is None:
        raise ValueError('user_id and account_id are required')
    publication_limit = _retrieval_check_limit(
        'publication_limit', publication_limit, MAX_PUBLICATION_LIMIT, minimum=0)
    edit_pair_limit = _retrieval_check_limit(
        'edit_pair_limit', edit_pair_limit, MAX_EDIT_PAIR_LIMIT, minimum=0)
    cutoff = _case_cutoff(reference_time)

    candidates = list_account_case_candidates(
        db, user_id=user_id, account_id=account_id,
        publication_limit=publication_limit, edit_pair_limit=edit_pair_limit,
        cutoff=cutoff)

    eligible: list[dict] = []
    future_count = 0
    foreign_count = 0
    for case in candidates:
        # The candidate read is already account scoped; the guard keeps a
        # foreign record out of the result even if that read ever changes.
        if case.get('user_id') != user_id or case.get('account_id') != account_id:
            foreign_count += 1
            continue
        basis, _ = _retrieval_case_time(case)
        if basis is not None and _rank_parse_reference_time(basis) > cutoff:
            future_count += 1
            continue
        eligible.append(case)

    similarity_map = dict(semantic_similarity or {})
    similarity_source = 'caller_mapping' if similarity_map else None
    if not similarity_map:
        target = case_similarity_target(target_text)
        if target is not None:
            similarity_source = 'target_text'
            similarity_map = case_semantic_similarities(eligible, target)
    for case in eligible:
        # The similarity of a case that could not be compared stays explicitly
        # missing; it is never faked as 0 and never faked as 1.
        case['semantic_similarity'] = similarity_map.get(case['case_id'])

    ranked = rank_candidate_cases(
        eligible, semantic_similarity=similarity_map, reference_time=cutoff,
        objective_mapping=objective_mapping, diversity_groups=diversity_groups)

    by_case_id = {case['case_id']: case for case in eligible}
    cases = []
    for entry in ranked:
        record = by_case_id.get(entry['case_id']) or {}
        cases.append({**entry, **_retrieval_case_payload(record)})

    return {
        'cases': cases,
        'counts': {'candidate_count': len(candidates),
                   'eligible_count': len(eligible),
                   'future_count': future_count,
                   'foreign_count': foreign_count},
        'cutoff': cutoff,
        'similarity_source': similarity_source,
        'reference_time': cutoff.isoformat(),
        'retrieval_version': CASE_RETRIEVAL_VERSION,
        'ranking_version': CASE_RANKING_VERSION,
    }


def _retrieval_result(pool: dict, cases: list[dict]) -> dict:
    """The evidence and the limitations of one retrieval over a case list.

    The counters of the read (candidates, eligible, filtered) always describe
    the whole read; the sample counts, the maturity distribution and the
    component availability describe the cases the caller actually looks at.
    """
    evidence = _retrieval_evidence(
        cases, candidate_count=pool['counts']['candidate_count'],
        eligible_count=pool['counts']['eligible_count'],
        future_count=pool['counts']['future_count'],
        foreign_count=pool['counts']['foreign_count'],
        cutoff=pool['cutoff'], similarity_source=pool['similarity_source'])
    limitations = _retrieval_limitations(cases, evidence)
    return {'cases': cases, 'evidence': evidence, 'limitations': limitations}


def retrieve_account_cases(db, *, user_id: int, account_id: int,
                            objective_mapping=None,
                            publication_limit: int = 20,
                            edit_pair_limit: int = 10,
                            retrieval_limit: int = 10,
                            reference_time=None,
                            semantic_similarity=None,
                            diversity_groups=None,
                            target_text: str | None = None) -> dict:
    """Retrieve the account's own case sample: candidates -> ranking -> cut.

    The entry composes the two existing layers: the account-scoped candidate
    read (T10.5.1) and the deterministic ranking (T10.5.2). The order is
    fixed - read the candidates, drop the ones that do not belong to the
    account or that are dated after the reference moment, rank the rest, and
    only then cut the result to retrieval_limit. The cut never happens before
    the ranking.

    The cut of this entry is the cut of the ranked list itself: retrieval_limit
    is the number of cases this entry returns. The role selection does not work
    on this cut - it works on the uncut candidate pool (see
    retrieve_account_case_package), so the role quotas of the three roles can
    never be starved by the ranking of another role.

    Everything is bound to the caller's user_id and account_id, so content of
    another account or user can never appear in the result. The read is
    read-only and never calls an external model: the semantic similarity is
    either the caller's own deterministic seam or the deterministic keyword
    similarity of the target text, and a case without one keeps that component
    explicitly missing.

    target_text is the goal of the current generation. It is the text the
    deterministic keyword similarity compares every candidate with; a target
    without readable words produces no similarity at all.

    reference_time is the as-of moment of the read: it is the cutoff of the
    candidate read and the reference of the freshness component. A case whose
    own time basis is later than the reference time is a future observation and
    is filtered out; the count stays visible in the evidence and limitations.

    Returns a dict with:
    - cases: the ranked cases, at most retrieval_limit of them.
    - evidence: sample counts, maturity distribution, time range, the
      component availability of the returned sample and the source of the
      semantic similarity.
    - limitations: what the sample cannot support (missing components,
      insufficient sample, filtered future data).
    - retrieval_version: the version label of this retrieval entry.
    """
    if user_id is None or account_id is None:
        raise ValueError('user_id and account_id are required')
    retrieval_limit = _retrieval_check_limit(
        'retrieval_limit', retrieval_limit, MAX_RETRIEVAL_LIMIT, minimum=1)
    pool = _retrieve_case_pool(
        db, user_id=user_id, account_id=account_id,
        objective_mapping=objective_mapping,
        publication_limit=publication_limit, edit_pair_limit=edit_pair_limit,
        reference_time=reference_time, semantic_similarity=semantic_similarity,
        diversity_groups=diversity_groups, target_text=target_text)
    result = _retrieval_result(pool, pool['cases'][:retrieval_limit])
    return {
        **result,
        'retrieval_version': pool['retrieval_version'],
        'ranking_version': pool['ranking_version'],
        'user_id': user_id,
        'account_id': account_id,
        'reference_time': pool['reference_time'],
    }


# T10.5.3.FIX role classification and character budget of the case package
CASE_SELECTION_VERSION = 'case-role-selection-1'

# The character budget of one role classified case package. The value is a
# service configuration, not a hidden constant of the selection algorithm.
MAX_CASE_CONTEXT_CHARS = 12000

ROLE_POSITIVE = 'positive'
ROLE_CONTRAST = 'contrast'
ROLE_EDIT_PAIR = 'edit_pair'
CASE_ROLES = (ROLE_POSITIVE, ROLE_CONTRAST, ROLE_EDIT_PAIR)

# The role policy fields the caller has to provide. The thresholds are product
# decisions, so the service never assumes them and never falls back to one.
_ROLE_POLICY_REQUIRED = ('positive_min_objective_reward',
                         'contrast_max_objective_reward',
                         'contrast_min_similarity')
_ROLE_POLICY_OPTIONAL = ('positive_min_similarity',)

# The source id fields that identify one case inside the account.
_ROLE_SOURCE_ID_FIELDS = ('publication_id', 'publication_source_id',
                          'draft_session_id', 'draft_version_id',
                          'original_version_id', 'image_session_id', 'score_ids')


def _role_check_unit(name: str, value) -> float:
    """Validate one threshold or component: a finite number in [0, 1]."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f'{name} must be a finite number')
    import math as _math
    if _math.isnan(value) or _math.isinf(value):
        raise ValueError(f'{name} must be finite')
    if not 0.0 <= value <= 1.0:
        raise ValueError(f'{name} must stay in the [0, 1] score domain')
    return float(value)


def _role_check_count(name: str, value) -> int:
    """Validate one role count target: a non-negative integer."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f'{name} must be an integer')
    if value < 0:
        raise ValueError(f'{name} must not be negative')
    return value


def _role_policy_values(role_policy) -> dict:
    """Validate the explicit role policy of the caller.

    The positive and contrast thresholds are product decisions: the service
    never assumes them. A missing or invalid threshold raises instead of
    silently falling back to a default that would classify cases without
    evidence.
    """
    if not isinstance(role_policy, dict) or not role_policy:
        raise ValueError('role_policy is required: it carries the positive and '
                         'contrast thresholds of the caller')
    values: dict = {}
    for field in _ROLE_POLICY_REQUIRED:
        if field not in role_policy:
            raise ValueError(f'role_policy is missing {field}')
        values[field] = _role_check_unit(f'role_policy[{field}]', role_policy[field])
    for field in _ROLE_POLICY_OPTIONAL:
        raw = role_policy.get(field, 0.0)
        values[field] = _role_check_unit(f'role_policy[{field}]', raw)
    return values


def _role_text_len(value) -> int:
    """The character length of one text field; a missing field counts as zero."""
    if not isinstance(value, str):
        return 0
    return len(value)


def _role_hashtags_len(value) -> int:
    """The character length of the hashtags of one copy."""
    if value is None:
        return 0
    if isinstance(value, str):
        return len(value)
    try:
        items = list(value)
    except TypeError:
        return 0
    return sum(len(item) for item in items if isinstance(item, str))


def _role_normalize_text(value) -> str:
    """Normalize one text field for the fingerprint: trimmed, blank collapsed."""
    if value is None:
        return ''
    if not isinstance(value, str):
        value = str(value)
    return ' '.join(value.split())


def _role_normalize_hashtags(value) -> list:
    """Normalize the hashtags for the fingerprint: a stable, sorted string list."""
    if value is None:
        return []
    if isinstance(value, str):
        value = [value]
    try:
        items = list(value)
    except TypeError:
        return []
    return sorted(_role_normalize_text(item) for item in items)


def _role_hashtags(value):
    """The hashtag list of one copy; a missing list stays None."""
    if value is None:
        return None
    if isinstance(value, str):
        return [value]
    try:
        return list(value)
    except TypeError:
        return None


def _case_text_chars(case, role: str) -> int:
    """The character budget cost of one case in one role.

    Only the text that is really handed to the model is counted: title, body
    and hashtags. A missing field counts as zero and is never filled with a
    placeholder, and an edit pair counts the original copy plus the edited
    copy as one atomic unit - the body is never cut in half.
    """
    total = 0
    if role == ROLE_EDIT_PAIR:
        total += _role_text_len(case.get('original_title'))
        total += _role_text_len(case.get('original_body'))
        total += _role_hashtags_len(case.get('original_hashtags'))
    total += _role_text_len(case.get('title'))
    total += _role_text_len(case.get('body'))
    total += _role_hashtags_len(case.get('hashtags'))
    return total


def _role_dedup_key(case) -> tuple:
    """The source id de-duplication key of one case.

    The stable source ids of the case point at the same underlying content;
    a case without any source id falls back to its own case_id. The case type
    is part of the key, so a publication and a user edit of the same draft
    version are never collapsed into one candidate.
    """
    source_ids = case.get('source_ids')
    source_ids = source_ids if isinstance(source_ids, dict) else {}
    parts = tuple(source_ids.get(field) for field in
                  ('publication_source_id', 'draft_session_id', 'draft_version_id',
                   'original_version_id', 'image_session_id'))
    if all(part is None for part in parts):
        return (case.get('case_type'), 'case_id', case.get('case_id'))
    return (case.get('case_type'),) + parts


def _role_text_fingerprint(case, role: str) -> str:
    """The text fingerprint of one case in one role.

    The fingerprint is built from the text the role may return: the title,
    the body and the hashtags of the copy - plus the original copy for an edit
    pair. A case without any text has no fingerprint, so it is never collapsed
    with another empty case.
    """
    fields: list = []
    if role == ROLE_EDIT_PAIR:
        fields.append(_role_normalize_text(case.get('original_title')))
        fields.append(_role_normalize_text(case.get('original_body')))
        fields.extend(_role_normalize_hashtags(case.get('original_hashtags')))
    fields.append(_role_normalize_text(case.get('title')))
    fields.append(_role_normalize_text(case.get('body')))
    fields.extend(_role_normalize_hashtags(case.get('hashtags')))
    if not any(fields):
        return ''
    payload = '\x1e'.join(fields)
    return hashlib.sha256(payload.encode('utf-8')).hexdigest()


def _role_sort_key(case, role: str) -> tuple:
    """The deterministic order inside one role.

    The order never depends on the input list order: the positive role sorts
    by objective reward first, the contrast role by semantic similarity first
    and the edit pairs by their case score, each with the same tie-breaks and
    the case id as the last, stable level.
    """
    components = case.get('components') or {}
    similarity = components.get('semantic_similarity')
    reward = components.get('objective_reward')
    score = case.get('case_score')

    def _desc(value):
        # Present values sort descending; a missing value sorts after them.
        return (value is None, -(value or 0.0))

    if role == ROLE_CONTRAST:
        return (
            _desc(similarity),
            # The weaker objective result sorts first inside the contrast role.
            (reward is None, reward if reward is not None else 0.0),
            _desc(score),
            str(case.get('case_id')),
        )
    if role == ROLE_POSITIVE:
        return (_desc(reward), _desc(similarity), _desc(score), str(case.get('case_id')))
    return (_desc(score), _desc(similarity), str(case.get('case_id')))


def _role_has_edit_copy(case) -> bool:
    """True when the case really carries an original copy and an edited copy."""
    original = (_role_text_len(case.get('original_title'))
                + _role_text_len(case.get('original_body')))
    edited = (_role_text_len(case.get('title')) + _role_text_len(case.get('body')))
    return original > 0 and edited > 0


def _role_source_ids(case) -> dict:
    """The source ids of one case; only the known id fields are exposed."""
    source_ids = case.get('source_ids')
    if not isinstance(source_ids, dict):
        return {}
    return {field: source_ids.get(field) for field in _ROLE_SOURCE_ID_FIELDS
            if source_ids.get(field) is not None}


def _role_components(case) -> dict:
    """The five ranking components of one case; a missing one stays None."""
    components = case.get('components') or {}
    return {name: components.get(name) for name in CASE_RANKING_WEIGHTS}


def _role_content(case) -> dict:
    """The copy of one publication case."""
    return {
        'title': case.get('title'),
        'body': case.get('body'),
        'hashtags': _role_hashtags(case.get('hashtags')),
    }


def _role_case_payload(case, role: str, text_chars: int) -> dict:
    """The allowlisted output of one selected case.

    Only the fields of the allowlist are returned: the role, the case id and
    type, the source ids, the maturity and the preference provenance, the
    ranking components and the score, the copy and the character cost. The
    user id, the account id and every other internal field stay inside the
    service.
    """
    payload = {
        'role': role,
        'case_id': case.get('case_id'),
        'case_type': case.get('case_type'),
        'source_ids': _role_source_ids(case),
        'maturity_status': case.get('maturity_status'),
        'preference_provenance': case.get('preference_provenance'),
        'components': _role_components(case),
        'case_score': case.get('case_score'),
        'text_chars': text_chars,
    }
    if role == ROLE_EDIT_PAIR:
        payload['content'] = {
            'original': {
                'title': case.get('original_title'),
                'body': case.get('original_body'),
                'hashtags': _role_hashtags(case.get('original_hashtags')),
            },
            'edited': _role_content(case),
        }
    else:
        payload['content'] = _role_content(case)
    return payload


def select_case_roles(ranked_cases, *, role_policy: dict, max_chars: int,
                      positive_min: int = 2, positive_max: int = 3,
                      contrast_min: int = 1, contrast_max: int = 2,
                      edit_pair_min: int = 1, edit_pair_max: int = 2,
                      total_limit: int | None = None) -> dict:
    """Classify the ranked account cases into the three model roles.

    Pure function: no database, no model, no clock. The input is the ranked
    case list of the retrieval layer (the output of retrieve_account_cases).

    The roles and their strict sources:
    - positive: only published content with a real objective_reward at or
      above role_policy['positive_min_objective_reward'];
    - contrast: only published content with a real semantic_similarity at or
      above role_policy['contrast_min_similarity'] and an objective_reward at
      or below role_policy['contrast_max_objective_reward'];
    - edit_pair: only user edits that really carry an original copy and an
      edited copy.

    The classification never reads the user preference label: a user
    preference is not a publication outcome, a published user version is not a
    good result, and a missing objective reward is missing data - never a low
    score. A case that satisfies the positive and the contrast thresholds at
    the same time becomes a positive case only, so the roles stay mutually
    exclusive.

    Two de-duplication layers run per role: the stable source ids of the case
    and the fingerprint of the text it would return. The candidate with the
    best rank inside the role wins, never the one that came first in the
    input list.

    The character budget is an atomic unit: a case is either taken as a whole
    or not taken at all, the body is never cut and the text is never silently
    truncated. A case that does not fit is reported as a budget exclusion, and
    a role that stays below its minimum count is reported as a missing
    minimum. Phase one reaches the minimum count of every role, phase two
    fills the roles up to their maximum within the remaining budget.

    total_limit is the maximum number of cases the three roles return
    together. It is applied after the role classification, never before it:
    a case that lost the ranking to the cases of another role still reaches
    its own role. The limit only trims the cases above the role minimums; the
    role that gives a case back is the one with the most cases above its
    minimum, so no role can starve another one. When the sum of the role
    minimums is larger than the limit, the minimums win and the conflict is
    reported as a limitation instead of being hidden.

    Returns a dict with:
    - positive_cases / contrast_cases / edit_pairs: the allowlisted cases of
      every role.
    - evidence: the candidate counts, the role counts and targets, the
      character budget and its use, and whether the minimums are met.
    - limitations: every case that was excluded and why.
    - selection_version: the version label of this selection.
    """
    if isinstance(max_chars, bool) or not isinstance(max_chars, int):
        raise ValueError('max_chars must be an integer')
    if max_chars <= 0 or max_chars > MAX_CASE_CONTEXT_CHARS:
        raise ValueError(f'max_chars must be between 1 and {MAX_CASE_CONTEXT_CHARS}')
    if total_limit is not None:
        if isinstance(total_limit, bool) or not isinstance(total_limit, int):
            raise ValueError('total_limit must be an integer')
        if total_limit < 1:
            raise ValueError('total_limit must be at least 1')
    policy = _role_policy_values(role_policy)

    minima = {
        ROLE_POSITIVE: _role_check_count('positive_min', positive_min),
        ROLE_CONTRAST: _role_check_count('contrast_min', contrast_min),
        ROLE_EDIT_PAIR: _role_check_count('edit_pair_min', edit_pair_min),
    }
    maxima = {
        ROLE_POSITIVE: _role_check_count('positive_max', positive_max),
        ROLE_CONTRAST: _role_check_count('contrast_max', contrast_max),
        ROLE_EDIT_PAIR: _role_check_count('edit_pair_max', edit_pair_max),
    }
    for role in CASE_ROLES:
        if minima[role] > maxima[role]:
            raise ValueError(f'{role} minimum must not exceed its maximum')

    candidates = list(ranked_cases or [])
    limitations: list[dict] = []
    classified: dict[str, list] = {role: [] for role in CASE_ROLES}

    for case in candidates:
        case_id = case.get('case_id')
        if not case_id:
            raise ValueError('every ranked case must carry a case_id')
        case_type = case.get('case_type')
        if case_type == CASE_TYPE_USER_EDIT:
            if not _role_has_edit_copy(case):
                limitations.append({
                    'code': 'edit_pair_missing_copy',
                    'case_id': case_id,
                    'role': ROLE_EDIT_PAIR,
                    'message': '该用户修改缺少修改前或修改后的完整文案，未被伪造成修改对。'})
                continue
            classified[ROLE_EDIT_PAIR].append(case)
        elif case_type == CASE_TYPE_PUBLICATION:
            components = case.get('components') or {}
            reward = components.get('objective_reward')
            similarity = components.get('semantic_similarity')
            if reward is None:
                limitations.append({
                    'code': 'missing_objective_reward',
                    'case_id': case_id,
                    'message': '该发布案例没有真实目标反馈，未进入正向或对照案例。'})
                continue
            positive_ok = reward >= policy['positive_min_objective_reward']
            if policy['positive_min_similarity'] > 0:
                if similarity is None:
                    positive_ok = False
                else:
                    positive_ok = positive_ok and similarity >= policy['positive_min_similarity']
            contrast_ok = (similarity is not None
                           and similarity >= policy['contrast_min_similarity']
                           and reward <= policy['contrast_max_objective_reward'])
            if positive_ok:
                classified[ROLE_POSITIVE].append(case)
                continue
            if contrast_ok:
                classified[ROLE_CONTRAST].append(case)
                continue
            if similarity is None:
                limitations.append({
                    'code': 'missing_semantic_similarity',
                    'case_id': case_id,
                    'message': '该发布案例缺少语义相似度，无法作为相似对照案例。'})
            limitations.append({
                'code': 'no_role_match',
                'case_id': case_id,
                'objective_reward': reward,
                'semantic_similarity': similarity,
                'message': '该发布案例既不满足正向阈值也不满足对照阈值，未被选用。'})
        else:
            limitations.append({
                'code': 'unsupported_case_type',
                'case_id': case_id,
                'case_type': case_type,
                'message': '未知的案例类型，未参与角色化选择。'})

    # De-duplication per role: the stable source ids first, the text
    # fingerprint second. The best ranked candidate of a group wins.
    deduplicated: dict[str, list] = {}
    duplicate_count = 0
    for role in CASE_ROLES:
        ordered = sorted(classified[role], key=lambda case: _role_sort_key(case, role))
        seen_source: set = set()
        seen_text: set = set()
        kept: list = []
        for case in ordered:
            source_key = _role_dedup_key(case)
            fingerprint = _role_text_fingerprint(case, role)
            if source_key in seen_source or (fingerprint and fingerprint in seen_text):
                duplicate_count += 1
                limitations.append({
                    'code': 'duplicate_case_removed',
                    'case_id': case.get('case_id'),
                    'role': role,
                    'message': '同一来源或同一文本的重复案例已去重，只保留排序最靠前的一条。'})
                continue
            seen_source.add(source_key)
            if fingerprint:
                seen_text.add(fingerprint)
            kept.append(case)
        deduplicated[role] = kept

    # The character budget: a case is taken as a whole or not at all.
    selected: dict[str, list] = {role: [] for role in CASE_ROLES}
    selected_ids: set = set()
    budget_excluded: list[dict] = []
    budget_excluded_ids: set = set()
    chars_used = 0

    def _take(role: str, case) -> None:
        nonlocal chars_used
        case_id = case.get('case_id')
        if case_id in selected_ids:
            return
        required = _case_text_chars(case, role)
        if chars_used + required > max_chars:
            if case_id not in budget_excluded_ids:
                budget_excluded_ids.add(case_id)
                budget_excluded.append({
                    'code': 'budget_excluded',
                    'case_id': case_id,
                    'role': role,
                    'required_chars': required,
                    'message': '该案例完整文本无法放入剩余字符预算，未截断文本。'})
            return
        selected[role].append(case)
        selected_ids.add(case_id)
        chars_used += required

    # Phase one: reach the minimum count of every role.
    for role in CASE_ROLES:
        for case in deduplicated[role]:
            if len(selected[role]) >= minima[role]:
                break
            _take(role, case)
    # Phase two: fill the roles up to their maximum within the remaining budget.
    for role in CASE_ROLES:
        for case in deduplicated[role]:
            if len(selected[role]) >= maxima[role]:
                break
            _take(role, case)

    # The total limit: it caps the number of returned cases across the three
    # roles and is applied here, after the roles were classified and chosen.
    total_limit_applied = False
    total_limit_conflict = False
    total_returned = sum(len(selected[role]) for role in CASE_ROLES)
    if total_limit is not None:
        while total_returned > total_limit:
            # The role with the most cases above its minimum gives one back
            # first; the tie is broken by the fixed role order, so the result
            # stays deterministic.
            donor = None
            donor_extra = 0
            for role in CASE_ROLES:
                extra = len(selected[role]) - minima[role]
                if extra > donor_extra:
                    donor = role
                    donor_extra = extra
            if donor is None:
                # Only the minimums are left: they win, and the conflict is
                # reported instead of being silently ignored.
                total_limit_conflict = True
                break
            # The last case of the role is its worst ranked one.
            selected[donor].pop()
            total_returned -= 1
            total_limit_applied = True
        if total_returned > total_limit:
            limitations.append({
                'code': 'total_limit_below_role_minimums',
                'total_limit': total_limit,
                'required': sum(minima[role] for role in CASE_ROLES),
                'returned': total_returned,
                'message': (f'返回总量上限 {total_limit} 小于三个角色最低数量之和 '
                            f'{sum(minima[role] for role in CASE_ROLES)}，'
                            '角色最低数量优先。')})
        # The trimmed cases leave the budget: the character use is recounted.
        chars_used = sum(_case_text_chars(case, role)
                         for role in CASE_ROLES for case in selected[role])

    minimums_met = True
    for role in CASE_ROLES:
        if len(selected[role]) < minima[role]:
            minimums_met = False
            limitations.append({
                'code': 'minimum_not_met',
                'role': role,
                'required': minima[role],
                'returned': len(selected[role]),
                'message': f'{role} 角色的最低数量 {minima[role]} 未满足。'})
        if len(deduplicated[role]) < minima[role]:
            limitations.append({
                'code': f'{role}_candidates_insufficient',
                'role': role,
                'required': minima[role],
                'available': len(deduplicated[role]),
                'message': f'{role} 角色的可用候选不足 {minima[role]} 条。'})

    limitations.extend(budget_excluded)

    positive_cases = [_role_case_payload(case, ROLE_POSITIVE,
                                         _case_text_chars(case, ROLE_POSITIVE))
                      for case in selected[ROLE_POSITIVE]]
    contrast_cases = [_role_case_payload(case, ROLE_CONTRAST,
                                         _case_text_chars(case, ROLE_CONTRAST))
                      for case in selected[ROLE_CONTRAST]]
    edit_pairs = [_role_case_payload(case, ROLE_EDIT_PAIR,
                                     _case_text_chars(case, ROLE_EDIT_PAIR))
                  for case in selected[ROLE_EDIT_PAIR]]

    evidence = {
        'candidate_count': len(candidates),
        'deduplicated_count': sum(len(deduplicated[role]) for role in CASE_ROLES),
        'duplicate_removed_count': duplicate_count,
        'role_counts': {role: len(selected[role]) for role in CASE_ROLES},
        'role_candidate_counts': {role: len(deduplicated[role]) for role in CASE_ROLES},
        'role_targets': {role: {'min': minima[role], 'max': maxima[role]}
                         for role in CASE_ROLES},
        'chars_budget': max_chars,
        'chars_used': chars_used,
        'chars_remaining': max_chars - chars_used,
        'minimums_met': minimums_met,
        'budget_excluded_count': len(budget_excluded),
        'total_limit': total_limit,
        'total_returned': total_returned,
        'total_limit_applied': total_limit_applied,
        'total_limit_conflict': total_limit_conflict,
    }
    return {
        'positive_cases': positive_cases,
        'contrast_cases': contrast_cases,
        'edit_pairs': edit_pairs,
        'evidence': evidence,
        'limitations': limitations,
        'selection_version': CASE_SELECTION_VERSION,
    }


def retrieve_account_case_package(db, *, user_id: int, account_id: int,
                                  objective_mapping=None,
                                  publication_limit: int = 20,
                                  edit_pair_limit: int = 10,
                                  reference_time=None,
                                  semantic_similarity=None,
                                  diversity_groups=None,
                                  target_text: str | None = None,
                                  role_policy: dict,
                                  max_chars: int,
                                  retrieval_limit: int = MAX_RETRIEVAL_LIMIT,
                                  positive_min: int = 2, positive_max: int = 3,
                                  contrast_min: int = 1, contrast_max: int = 2,
                                  edit_pair_min: int = 1, edit_pair_max: int = 2) -> dict:
    """Retrieve the account's own cases and classify them into the model roles.

    The entry composes the two layers: the account scoped retrieval
    (retrieve_account_cases, read-only and bound to the caller's user and
    account) and the role selection with its character budget
    (select_case_roles).

    The retrieval limit is the total number of cases the three roles return
    together, and it is applied AFTER the role classification: the candidate
    pool that the roles are chosen from is not cut by it. A cut before the
    classification would let the best ranked positive cases push the contrast
    cases and the edit pairs out of the pool, so the role quotas would be
    decided by the ranking instead of by the role policy. The role minimums
    win when they do not fit into the limit; the conflict is reported as a
    limitation instead of being hidden.

    The result carries the role cases, the evidence and the explicit
    limitations only. The user id, the account id, a token and any database
    error text never leave the service.

    target_text is the goal of the current generation; it is the text the
    deterministic keyword similarity compares every candidate with.

    Returns a dict with:
    - positive_cases / contrast_cases / edit_pairs: the allowlisted cases of
      every role.
    - evidence: the selection evidence plus the retrieval evidence. The
      retrieval evidence describes the whole candidate pool that was ranked
      and offered to the role selection.
    - limitations: the retrieval limitations and the selection limitations.
    - selection_version / retrieval_version / ranking_version: the version
      labels of the three layers.
    """
    retrieval_limit = _retrieval_check_limit(
        'retrieval_limit', retrieval_limit, MAX_RETRIEVAL_LIMIT, minimum=1)
    pool = _retrieve_case_pool(
        db, user_id=user_id, account_id=account_id,
        objective_mapping=objective_mapping,
        publication_limit=publication_limit, edit_pair_limit=edit_pair_limit,
        reference_time=reference_time, semantic_similarity=semantic_similarity,
        diversity_groups=diversity_groups, target_text=target_text)
    retrieval = _retrieval_result(pool, pool['cases'])
    selection = select_case_roles(
        pool['cases'], role_policy=role_policy, max_chars=max_chars,
        positive_min=positive_min, positive_max=positive_max,
        contrast_min=contrast_min, contrast_max=contrast_max,
        edit_pair_min=edit_pair_min, edit_pair_max=edit_pair_max,
        total_limit=retrieval_limit)
    evidence = dict(selection['evidence'])
    evidence['retrieval'] = retrieval['evidence']
    return {
        'positive_cases': selection['positive_cases'],
        'contrast_cases': selection['contrast_cases'],
        'edit_pairs': selection['edit_pairs'],
        'evidence': evidence,
        'limitations': list(retrieval['limitations']) + list(selection['limitations']),
        'selection_version': selection['selection_version'],
        'retrieval_version': pool['retrieval_version'],
        'ranking_version': pool['ranking_version'],
        'reference_time': pool['reference_time'],
    }


# T10.6.1 read-only strategy package schema

# The version label of the strategy package schema. A context table (T10.6.2)
# records this label so the package of a generation run stays traceable to
# the exact field set that produced it.
STRATEGY_PACKAGE_SCHEMA_VERSION = 'strategy-package-1'

# The exact field set of one read-only strategy package. The build function
# only ever returns these keys, and a Node consumer must fail on a payload
# that does not carry them all; it must not accept a key outside this set.
STRATEGY_PACKAGE_FIELDS = (
    'objective',
    'policy_snapshot_id',
    'weights',
    'market_regime',
    'limitations',
    'positive_cases',
    'contrast_cases',
    'edit_cases',
    'experiment_hypothesis',
    'hard_constraints',
    'decision_at',
    'observation_watermark',
    'schema_version',
)

# A case is referenced by its ID plus bounded text only: the full body of a
# publication and the internal user / account IDs stay inside the service.
STRATEGY_PACKAGE_CASE_TITLE_MAX = 200
STRATEGY_PACKAGE_CASE_SUMMARY_MAX = 400

# Free text of the strategy package is screened before it leaves the
# service: a user written constraint or hypothesis that carries a credential
# shape is dropped with a limitation entry instead of being forwarded.
_SENSITIVE_CREDENTIAL_PATTERNS = (
    re.compile(r'Bearer\s+[A-Za-z0-9\-._~+/]+', re.IGNORECASE),
    re.compile(r'(api[_-]?key|apikey|secret|password|passwd|credential)\s*[:=]', re.IGNORECASE),
    re.compile(r'-----BEGIN [A-Z ]*PRIVATE KEY-----'),
    re.compile(r'\b(sk|ak|rk|pk)_(live|test)_[A-Za-z0-9]{16,}\b'),
)


def _strategy_package_truncate_text(value, limit: int) -> str | None:
    """The bounded form of one case text; a missing value stays None.

    The truncation is a hard length cap of the reference: the case ID is the
    pointer to the full text, and the cap keeps one package a bounded read.
    """
    if not isinstance(value, str):
        return None
    return value[:limit]


def _strategy_package_check_sensitive(value) -> bool:
    """True when one piece of strategy text carries a credential shape.

    Only fixed, high-signal patterns are treated as secrets; ordinary words
    such as a plain key in a constraint sentence must not trigger a drop, so
    the check requires the key to be attached to an assignment or a known
    token shape.
    """
    if not isinstance(value, str):
        return False
    return any(pattern.search(value) for pattern in _SENSITIVE_CREDENTIAL_PATTERNS)


def _strategy_package_safe_text(value, *, field_name: str, limitations: list) -> str | None:
    """Pass one free text field through the credential screen; a hit is
    dropped to None and the drop is reported as a limitation entry."""
    if not isinstance(value, str):
        return value if value is None else None
    text = value
    if _strategy_package_check_sensitive(text):
        limitations.append({
            'code': 'sensitive_text_dropped',
            'field': field_name,
            'message': f'{field_name} 含疑似凭据或密钥类文本，已置空。'})
        return None
    return text


def _strategy_package_case(case: dict, role: str) -> dict:
    """The allowlisted reference of one role case.

    Only the case ID, the case type and the role, the provenance, the
    maturity, the ranking evidence and the bounded text leave the service. A
    publication case carries its title and a summary; an edit case carries
    the original and the edited copy, each bounded. A missing text stays
    None and is never filled with a placeholder.

    The case dict is the role payload produced by select_case_roles, whose
    text fields live under the ``content`` key: publication/contrast cases
    carry ``content.title`` / ``content.body``; edit cases carry
    ``content.original.title`` / ``content.original.body`` (the agent copy) and
    ``content.edited.title`` / ``content.edited.body`` (the user copy).
    """
    content = case.get('content') if isinstance(case.get('content'), dict) else {}
    reference = {
        'role': role,
        'case_id': case.get('case_id'),
        'case_type': case.get('case_type'),
        'preference_provenance': case.get('preference_provenance'),
        'maturity_status': case.get('maturity_status'),
        'case_score': case.get('case_score'),
    }
    if role == 'edit':
        original = content.get('original') if isinstance(content.get('original'), dict) else {}
        edited = content.get('edited') if isinstance(content.get('edited'), dict) else {}
        reference['original_title'] = _strategy_package_truncate_text(
            original.get('title'), STRATEGY_PACKAGE_CASE_TITLE_MAX)
        reference['original_summary'] = _strategy_package_truncate_text(
            original.get('body'), STRATEGY_PACKAGE_CASE_SUMMARY_MAX)
        reference['edited_title'] = _strategy_package_truncate_text(
            edited.get('title'), STRATEGY_PACKAGE_CASE_TITLE_MAX)
        reference['edited_summary'] = _strategy_package_truncate_text(
            edited.get('body'), STRATEGY_PACKAGE_CASE_SUMMARY_MAX)
    else:
        reference['title'] = _strategy_package_truncate_text(
            content.get('title'), STRATEGY_PACKAGE_CASE_TITLE_MAX)
        reference['summary'] = _strategy_package_truncate_text(
            content.get('body'), STRATEGY_PACKAGE_CASE_SUMMARY_MAX)
    return reference


def _strategy_package_read(db, *, user_id: int, account_id: int, reference_time,
                           role_policy: dict,
                           positive_min: int = 1, positive_max: int = 3,
                           contrast_min: int = 1, contrast_max: int = 2,
                           edit_pair_min: int = 1, edit_pair_max: int = 2,
                           max_chars: int = MAX_CASE_CONTEXT_CHARS,
                           retrieval_limit: int = MAX_RETRIEVAL_LIMIT,
                           semantic_similarity=None,
                           target_text: str | None = None,
                           objective: str | None = None,
                           experiment_hypothesis: str | None = None,
                           hard_constraints: list | None = None,
                           objective_mapping=None,
                           publication_limit: int = 20,
                           edit_pair_limit: int = 10) -> dict:
    """The one read behind the strategy package and its evidence.

    The read is split from the public package builder so that a caller that
    needs the evidence of the very same read (the strategy preview of
    T10.6.3) does not have to read the account a second time: one read, one
    decision moment, one set of numbers.

    Returns a dict with:
    - package: the fixed field set of STRATEGY_PACKAGE_FIELDS.
    - evidence: the retrieval and selection evidence of this read plus the
      per-case uncertainty of the selected cases.
    """
    if user_id is None or account_id is None:
        raise ValueError('user_id and account_id are required')
    cutoff = _case_cutoff(reference_time)
    limitations: list[dict] = []

    # The decision moment and the observation watermark are one read: both
    # derive from the same reference_time cutoff, so they can never diverge
    # across a wall clock call.
    decision_at = cutoff.isoformat()
    observation_watermark = cutoff.isoformat()

    snapshot = get_active_policy_snapshot(db, user_id=user_id, account_id=account_id)
    if snapshot is None:
        policy_snapshot_id = None
        weights = None
        market_regime = None
        limitations.append({
            'code': 'no_active_policy_snapshot',
            'message': '账号没有可用的激活策略快照，policy_snapshot_id / weights / market_regime 保持缺失。'})
    else:
        policy_snapshot_id = snapshot['id']
        raw_weights = snapshot.get('weights_json')
        weights = dict(raw_weights) if isinstance(raw_weights, dict) else None
        if weights is None:
            limitations.append({
                'code': 'missing_snapshot_weights',
                'message': '激活策略快照缺少 weights_json，weights 保持缺失。'})
        market_regime = snapshot.get('market_regime')
        if market_regime is None:
            limitations.append({
                'code': 'missing_market_regime',
                'message': '激活策略快照没有 market_regime，保持缺失。'})

    # The role case package: the same read-only retrieval and selection as
    # the authenticated entry; here it only feeds the case references.
    case_package = retrieve_account_case_package(
        db, user_id=user_id, account_id=account_id,
        reference_time=cutoff,
        semantic_similarity=semantic_similarity,
        target_text=target_text,
        objective_mapping=objective_mapping,
        publication_limit=publication_limit, edit_pair_limit=edit_pair_limit,
        role_policy=role_policy, max_chars=max_chars,
        retrieval_limit=retrieval_limit,
        positive_min=positive_min, positive_max=positive_max,
        contrast_min=contrast_min, contrast_max=contrast_max,
        edit_pair_min=edit_pair_min, edit_pair_max=edit_pair_max)

    positive_cases = [_strategy_package_case(case, 'positive')
                      for case in case_package['positive_cases']]
    contrast_cases = [_strategy_package_case(case, 'contrast')
                      for case in case_package['contrast_cases']]
    edit_cases = [_strategy_package_case(case, 'edit')
                  for case in case_package['edit_pairs']]
    if not positive_cases:
        limitations.append({
            'code': 'no_positive_cases',
            'message': '本次检索没有可用的正向案例。'})
    if not contrast_cases:
        limitations.append({
            'code': 'no_contrast_cases',
            'message': '本次检索没有可用的对照案例。'})
    if not edit_cases:
        limitations.append({
            'code': 'no_edit_cases',
            'message': '本次检索没有可用的用户修改对。'})

    # The user written strategy text: constraints and hypothesis are screened
    # against the credential shapes; a hit is dropped to None, never forwarded.
    safe_hard_constraints: list | None
    if hard_constraints is None:
        safe_hard_constraints = None
    else:
        if not isinstance(hard_constraints, (list, tuple)):
            raise ValueError('hard_constraints must be a list')
        screened: list = []
        dropped = 0
        for item in hard_constraints:
            if _strategy_package_check_sensitive(item):
                dropped += 1
                continue
            screened.append(item)
        safe_hard_constraints = screened
        if dropped:
            limitations.append({
                'code': 'sensitive_hard_constraints_dropped',
                'count': dropped,
                'message': f'{dropped} 条硬约束含疑似凭据类文本，已被置空。'})

    safe_objective = _strategy_package_safe_text(
        objective, field_name='objective', limitations=limitations)
    safe_hypothesis = _strategy_package_safe_text(
        experiment_hypothesis, field_name='experiment_hypothesis', limitations=limitations)

    # The limitations of the case package (missing components, insufficient
    # samples, filtered future data) belong to the package limitations too.
    for limitation in case_package['limitations']:
        limitations.append(dict(limitation))

    # The evidence of this very read: the retrieval and the selection counts,
    # the sample state and the per-case uncertainty of the chosen cases.
    evidence = dict(case_package['evidence'])
    evidence['case_uncertainty'] = _strategy_package_uncertainty(case_package)

    # The output whitelist: only the fixed schema fields exist in the result.
    package = {
        'objective': safe_objective,
        'policy_snapshot_id': policy_snapshot_id,
        'weights': weights,
        'market_regime': market_regime,
        'limitations': limitations,
        'positive_cases': positive_cases,
        'contrast_cases': contrast_cases,
        'edit_cases': edit_cases,
        'experiment_hypothesis': safe_hypothesis,
        'hard_constraints': safe_hard_constraints,
        'decision_at': decision_at,
        'observation_watermark': observation_watermark,
        'schema_version': STRATEGY_PACKAGE_SCHEMA_VERSION,
    }
    return {'package': package, 'evidence': evidence}


def _strategy_package_uncertainty(case_package: dict) -> list[dict]:
    """The per-case uncertainty of the selected cases.

    Every number is the one the ranking itself used. A component nobody could
    measure stays None, so a thin or an unmeasured case is visible as
    unmeasured and never as a confident zero. The list keeps the case ID, the
    role, the maturity and the provenance, so the reader can tell a measured
    case from an inherited one.
    """
    uncertainty: list[dict] = []
    for role, cases in (('positive', case_package['positive_cases']),
                        ('contrast', case_package['contrast_cases']),
                        ('edit', case_package['edit_pairs'])):
        for case in cases:
            uncertainty.append({
                'case_id': case.get('case_id'),
                'role': role,
                'case_score': case.get('case_score'),
                'maturity_status': case.get('maturity_status'),
                'components': _role_components(case),
            })
    return uncertainty


def build_strategy_package(db, *, user_id: int, account_id: int, reference_time,
                           role_policy: dict,
                           positive_min: int = 1, positive_max: int = 3,
                           contrast_min: int = 1, contrast_max: int = 2,
                           edit_pair_min: int = 1, edit_pair_max: int = 2,
                           max_chars: int = MAX_CASE_CONTEXT_CHARS,
                           semantic_similarity=None,
                           target_text: str | None = None,
                           objective: str | None = None,
                           experiment_hypothesis: str | None = None,
                           hard_constraints: list | None = None,
                           objective_mapping=None,
                           publication_limit: int = 20,
                           edit_pair_limit: int = 10,
                           retrieval_limit: int = MAX_RETRIEVAL_LIMIT) -> dict:
    """Build the read-only strategy package of one generation decision.

    The package is the fixed field set of STRATEGY_PACKAGE_FIELDS: the
    objective, the ID of the active policy snapshot without its full content,
    the snapshot weights, the market regime, the role cases referenced by ID
    and bounded text only, the experiment hypothesis, the hard constraints,
    the decision moment and the observation watermark derived from the very
    same reference_time, and the schema version label.

    The build is read-only and deterministic: it reads the active policy
    snapshot and the role case package and composes the fields; it writes
    nothing. Missing values keep None or an empty list and are explained in
    the limitations instead of being filled with a current time or a zero.

    Only the fixed fields of the schema exist in the result; the caller can
    never add an arbitrary key, and a consumer must fail on a payload that
    carries a key outside STRATEGY_PACKAGE_FIELDS.
    """
    return _strategy_package_read(
        db, user_id=user_id, account_id=account_id, reference_time=reference_time,
        role_policy=role_policy,
        positive_min=positive_min, positive_max=positive_max,
        contrast_min=contrast_min, contrast_max=contrast_max,
        edit_pair_min=edit_pair_min, edit_pair_max=edit_pair_max,
        max_chars=max_chars, semantic_similarity=semantic_similarity,
        target_text=target_text, objective=objective,
        experiment_hypothesis=experiment_hypothesis,
        hard_constraints=hard_constraints, objective_mapping=objective_mapping,
        publication_limit=publication_limit, edit_pair_limit=edit_pair_limit,
        retrieval_limit=retrieval_limit)['package']


# T10.6.2 append-only generation context persistence

# The default context schema version of the generation context table. A row
# records the inputs of one copy generation decision at one decision moment;
# it is a snapshot of that moment and is never updated by later observation
# revisions or policy changes.
GENERATION_CONTEXT_SCHEMA_VERSION = 'generation-context-1'


def _generation_context_id_list(name: str, value, *, allow_empty: bool = True):
    """Validate one ID list of a generation context: a list of integers.

    A None input becomes the empty list so a missing selection stays an
    explicit empty list and is never conflated with a stored 0 or dropped
    silently. A list is returned; an empty list is rejected when the caller
    says the field is required.
    """
    if value is None:
        if not allow_empty:
            raise ValueError(f'{name} must not be empty')
        return []
    if not isinstance(value, (list, tuple)) or any(
            not isinstance(item, int) or isinstance(item, bool)
            for item in value):
        raise ValueError(f'{name} must be a list of integer IDs')
    items = list(value)
    if not allow_empty and not items:
        raise ValueError(f'{name} must not be empty')
    return items


def _generation_context_timestamp(name: str, value, *, required: bool = True):
    """One timezone-aware timestamp of a generation context.

    The decision_at and observation_watermark of a context are the two
    timestamps of one decision read: they carry the moment the strategy
    package was built (decision_at) and the observation watermark that bounded
    the read (observation_watermark), so the replay of a generation input is
    possible. A naive value is read as UTC; a value in the future of the
    decision moment raises instead of being silently accepted, because a
    context that already records observations that did not happen yet would
    poison every replay. A missing timestamp is allowed only when the caller
    marks the field optional.
    """
    if value is None:
        if required:
            raise ValueError(f'{name} is required')
        return None
    if getattr(value, 'tzinfo', None) is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _generation_context_owner(db, *, user_id: int, account_id: int) -> None:
    """The caller owns the account the context belongs to."""
    if user_id is None or account_id is None:
        raise ValueError('user_id and account_id are required')
    row = db.execute(text("""
        SELECT id FROM creator_accounts
        WHERE user_id=:uid AND id=:aid
    """), {'uid': user_id, 'aid': account_id}).mappings().first()
    if row is None:
        raise ValueError('account ownership does not match user/account')


def append_generation_context(db, *, user_id: int, account_id: int,
                              draft_session_id: int | None = None,
                              policy_snapshot_id: int | None = None,
                              selected_case_ids: list[int] | None = None,
                              selected_score_ids: list[int] | None = None,
                              generation_model: str | None = None,
                              generation_model_version: str | None = None,
                              prompt_template_version: str | None = None,
                              input_digest: str,
                              decision_at, observation_watermark=None,
                              strategy_package_schema_version: str = STRATEGY_PACKAGE_SCHEMA_VERSION,
                              context_schema_version: str = GENERATION_CONTEXT_SCHEMA_VERSION) -> dict:
    """Append one immutable generation context row; the caller owns the transaction.

    The row is a snapshot of one generation decision: the selected case and
    score IDs, the model and prompt template identifiers, the input digest
    (never the full input text), the decision moment and the observation
    watermark. Rows of creator_generation_contexts are append-only: this
    service has no update or delete operation on them, and a later
    observation revision or policy snapshot never touches a recorded row.

    input_digest is a digest of the generation input (for example the
    strategy package of T10.6.1): it must be a short, bounded string, so the
    row stays a replay and de-duplication key, not a copy of the input text.
    A digest that still looks like full text (longer than 4096 characters)
    raises instead of being stored.

    selected_case_ids / selected_score_ids that arrive as None are stored as
    an explicit empty JSON list, never as NULL and never as 0; a context with
    no selected cases is a real, readable record of "nothing was selected".
    """
    _generation_context_owner(db, user_id=user_id, account_id=account_id)
    selected_case_ids = _generation_context_id_list(
        'selected_case_ids', selected_case_ids)
    selected_score_ids = _generation_context_id_list(
        'selected_score_ids', selected_score_ids)
    if input_digest is None:
        raise ValueError('input_digest is required')
    if not isinstance(input_digest, str) or not input_digest.strip():
        raise ValueError('input_digest must be a non-empty string digest')
    if len(input_digest) > 4096:
        raise ValueError(
            'input_digest must be a bounded digest, not the full input text')
    decision_at = _generation_context_timestamp('decision_at', decision_at, required=True)
    if observation_watermark is None:
        # The watermark is the moment the observations of the decision were
        # read up to; when the caller does not name it the read is bounded by
        # the decision moment itself, keeping both timestamps one read.
        observation_watermark = decision_at
    observation_watermark = _generation_context_timestamp(
        'observation_watermark', observation_watermark, required=True)
    if observation_watermark > decision_at:
        raise ValueError('observation_watermark must not be later than decision_at')
    for name, value in (('strategy_package_schema_version', strategy_package_schema_version),
                        ('context_schema_version', context_schema_version)):
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f'{name} must be a non-empty string')
    for name, value in (('draft_session_id', draft_session_id),
                        ('policy_snapshot_id', policy_snapshot_id)):
        if value is not None and (
                not isinstance(value, int) or isinstance(value, bool)):
            raise ValueError(f'{name} must be an integer ID or None')
    # The model and template identifiers are the labels of the generation
    # that produced the context: a context recorded before a model label
    # existed keeps None, so they are optional but, when present, must be a
    # non-empty, bounded string.
    for name, value in (('generation_model', generation_model),
                        ('generation_model_version', generation_model_version),
                        ('prompt_template_version', prompt_template_version)):
        if value is not None:
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f'{name} must be a non-empty string or None')
            if len(value) > 256:
                raise ValueError(f'{name} must be a bounded identifier')
    return _insert_generation_context_row(
        db, user_id=user_id, account_id=account_id,
        draft_session_id=draft_session_id,
        policy_snapshot_id=policy_snapshot_id,
        selected_case_ids=selected_case_ids,
        selected_score_ids=selected_score_ids,
        generation_model=generation_model,
        generation_model_version=generation_model_version,
        prompt_template_version=prompt_template_version,
        input_digest=input_digest,
        decision_at=decision_at,
        observation_watermark=observation_watermark,
        strategy_package_schema_version=strategy_package_schema_version)


def _insert_generation_context_row(db, *, user_id, account_id, draft_session_id,
                                   policy_snapshot_id, selected_case_ids,
                                   selected_score_ids, generation_model,
                                   generation_model_version, prompt_template_version,
                                   input_digest, decision_at, observation_watermark,
                                   strategy_package_schema_version) -> dict:
    """Write one generation context row; the caller owns the transaction.

    The write is the one append path of the table: it has no update and no
    delete statement, so a recorded context can only be appended to. The
    values are already validated by the caller of this helper.
    """
    _generation_context_owner(db, user_id=user_id, account_id=account_id)
    row = db.execute(text("""
        INSERT INTO creator_generation_contexts(
            user_id, account_id, draft_session_id, policy_snapshot_id,
            selected_case_ids, selected_score_ids, generation_model,
            generation_model_version, prompt_template_version, input_digest,
            decision_at, observation_watermark, strategy_package_schema_version)
        VALUES (:uid, :aid, :session, :snapshot, CAST(:case_ids AS jsonb),
                CAST(:score_ids AS jsonb), :model, :model_version, :template_version,
                :digest, :decision_at, :watermark, :package_version)
        RETURNING *
    """), {
        'uid': user_id, 'aid': account_id,
        'session': draft_session_id, 'snapshot': policy_snapshot_id,
        'case_ids': json.dumps(selected_case_ids),
        'score_ids': json.dumps(selected_score_ids),
        'model': generation_model, 'model_version': generation_model_version,
        'template_version': prompt_template_version,
        'digest': input_digest,
        'decision_at': decision_at, 'watermark': observation_watermark,
        'package_version': strategy_package_schema_version,
    }).mappings().one()
    return dict(row)


def list_generation_contexts(db, *, user_id: int, account_id: int,
                              draft_session_id: int | None = None,
                              limit: int | None = None) -> list[dict]:
    """Read the owner's generation contexts ordered by the decision moment.

    The read is bound to the caller's user_id and account_id, so a context of
    another user or account can never appear. The rows are the historical
    snapshots of generation decisions: they are returned ordered by
    decision_at ascending and by the row id as a stable tie-break, so the
    replay of a session's history is deterministic. An explicit empty list of
    selected case or score IDs is returned as [] exactly as it was recorded; a
    revision of a later observation never rewrites the recorded row.
    """
    if user_id is None or account_id is None:
        raise ValueError('user_id and account_id are required')
    if limit is not None:
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError('limit must be a positive integer')
    owner = db.execute(text("""
        SELECT id FROM creator_accounts
        WHERE user_id=:uid AND id=:aid
    """), {'uid': user_id, 'aid': account_id}).mappings().first()
    if owner is None:
        raise ValueError('account ownership does not match user/account')
    if draft_session_id is not None:
        if not isinstance(draft_session_id, int) or isinstance(draft_session_id, bool):
            raise ValueError('draft_session_id must be an integer ID')
    parameters = {'uid': user_id, 'aid': account_id, 'session': draft_session_id}
    session_predicate = 'AND draft_session_id IS NOT DISTINCT FROM :session' if draft_session_id is not None else ''
    limit_clause = 'LIMIT :limit' if limit is not None else ''
    if limit is not None:
        parameters['limit'] = limit
    rows = db.execute(text(f"""
        SELECT * FROM creator_generation_contexts
        WHERE user_id=:uid AND account_id=:aid {session_predicate}
        ORDER BY decision_at ASC, id ASC
        {limit_clause}
    """), parameters).mappings().all()
    return [dict(row) for row in rows]


# T10.6.3 read-only strategy preview

# The confirmation state of a preview. The preview is never a confirmation:
# the confirmed flag stays False and the state machine that records a
# confirmed strategy is a later step (T10.6.4).
STRATEGY_PREVIEW_CONFIRMED = False


def draft_session_owned(db, *, user_id: int, account_id: int,
                         draft_session_id: int) -> bool:
    """True when the draft session belongs to the caller's user and account.

    The read is bound to the user and the account, so a session of another
    account of the same user is not owned either. A session that does not
    exist and a session of another user are the same answer: False.
    """
    if user_id is None or account_id is None or draft_session_id is None:
        return False
    if isinstance(draft_session_id, bool) or not isinstance(draft_session_id, int):
        return False
    row = db.execute(text("""
        SELECT s.id AS session_id
        FROM creator_draft_sessions s
        WHERE s.user_id=:uid AND s.account_id=:aid
          AND s.id = ANY(CAST(:sids AS BIGINT[]))
        LIMIT 1
    """), {'uid': user_id, 'aid': account_id,
          'sids': [int(draft_session_id)]}).mappings().first()
    return row is not None


def _strategy_preview_confirmation(package: dict) -> dict:
    """The confirmation state of a preview: never confirmed, only confirmable.

    A preview can be confirmed when it carries the prerequisite of a
    reproducible generation: an active policy snapshot, so the confirmed
    strategy can be anchored to a stored and replayable policy version. A
    preview without that anchor is not confirmable and states why.

    The missing history is not a blocker: an account without cases gets the
    empty case lists and the explicit limitations of the read, and the user
    can still confirm a strategy that has no case evidence yet.
    """
    if package.get('policy_snapshot_id') is None:
        return {
            'confirmed': STRATEGY_PREVIEW_CONFIRMED,
            'confirmable': False,
            'reason': 'no_active_policy_snapshot',
            'message': '账号没有激活的策略快照，策略包缺少可回放的策略锚点，暂不可确认。',
        }
    return {
        'confirmed': STRATEGY_PREVIEW_CONFIRMED,
        'confirmable': True,
        'reason': None,
        'message': '策略包已具备确认前提；确认前不会调用模型，也不会保存生成结果。',
    }


def build_strategy_preview(db, *, user_id: int, account_id: int, reference_time,
                           role_policy: dict,
                           positive_min: int = 1, positive_max: int = 3,
                           contrast_min: int = 1, contrast_max: int = 2,
                           edit_pair_min: int = 1, edit_pair_max: int = 2,
                           max_chars: int = MAX_CASE_CONTEXT_CHARS,
                           retrieval_limit: int = MAX_RETRIEVAL_LIMIT,
                           semantic_similarity=None,
                           target_text: str | None = None,
                           objective: str | None = None,
                           experiment_hypothesis: str | None = None,
                           hard_constraints: list | None = None,
                           objective_mapping=None,
                           publication_limit: int = 20,
                           edit_pair_limit: int = 10) -> dict:
    """Build the preview of one strategy decision: package, evidence, limits.

    The preview is the read-only view the user confirms before a generation
    starts. It carries four parts:
    - strategy_package: the fixed 13 field package of T10.6.1.
    - evidence: the retrieval and selection evidence of this very read plus
      the per-case uncertainty of the chosen cases.
    - limitations: every explicit reason why this package cannot support a
      confident conclusion (missing snapshot, thin sample, missing
      component, filtered data, dropped sensitive text).
    - confirmation: the confirmation state. It is never confirmed here; it
      only states whether the package has the prerequisite of a confirmation.

    The preview calls no model, it calls no Node agent and it writes nothing:
    it never stores a generation result and it never appends a generation
    context. The decision moment and the observation watermark of the package
    come from one reference_time cutoff, so they can never diverge.

    Missing values keep None or an empty list and are explained in the
    limitations: a None is never turned into a zero and a missing time is
    never filled with the current time.
    """
    if user_id is None or account_id is None:
        raise ValueError('user_id and account_id are required')
    # The read happens at one cutoff: the decision moment, the observation
    # watermark and the fingerprint of the package all name that same moment,
    # so the client can confirm exactly this read by sending the moment back.
    cutoff = _case_cutoff(reference_time)
    read = _strategy_package_read(
        db, user_id=user_id, account_id=account_id, reference_time=cutoff,
        role_policy=role_policy,
        positive_min=positive_min, positive_max=positive_max,
        contrast_min=contrast_min, contrast_max=contrast_max,
        edit_pair_min=edit_pair_min, edit_pair_max=edit_pair_max,
        max_chars=max_chars, retrieval_limit=retrieval_limit,
        semantic_similarity=semantic_similarity, target_text=target_text,
        objective=objective, experiment_hypothesis=experiment_hypothesis,
        hard_constraints=hard_constraints, objective_mapping=objective_mapping,
        publication_limit=publication_limit, edit_pair_limit=edit_pair_limit)
    package = read['package']
    confirmation = _strategy_preview_confirmation(package)
    # The fingerprint of the very inputs of this read: it is what the client
    # sends back to confirm, and the server recomputes it before it records
    # the confirmation (T10.6.4).
    confirmation['fingerprint'] = strategy_package_fingerprint(
        role_policy=role_policy, objective_mapping=objective_mapping,
        positive_min=positive_min, positive_max=positive_max,
        contrast_min=contrast_min, contrast_max=contrast_max,
        edit_pair_min=edit_pair_min, edit_pair_max=edit_pair_max,
        max_chars=max_chars, publication_limit=publication_limit,
        edit_pair_limit=edit_pair_limit, retrieval_limit=retrieval_limit,
        target_text=target_text, objective=objective,
        experiment_hypothesis=experiment_hypothesis,
        hard_constraints=hard_constraints, reference_time=cutoff)
    return {
        'strategy_package': package,
        'evidence': read['evidence'],
        'limitations': list(package['limitations']),
        'confirmation': confirmation,
        'schema_version': STRATEGY_PACKAGE_SCHEMA_VERSION,
    }


# T10.6.4 explicit strategy confirmation

# The version label of the confirmation record. A confirmation is a server
# side fact with its own schema, never a flag of the browser.
STRATEGY_CONFIRMATION_SCHEMA_VERSION = 'strategy-confirmation-1'

# The version label of the fingerprint: the digest of the strategy inputs.
STRATEGY_FINGERPRINT_VERSION = 'strategy-fingerprint-1'

# How long one confirmation stays usable. The expiry is the time bound of
# the confirmation itself; the fingerprint is the content bound of it.
STRATEGY_CONFIRMATION_TTL_SECONDS = 24 * 60 * 60

# The fixed failures of the confirmation state machine. Every code has one
# fixed message, and no message ever names the expected value: the right
# fingerprint, the right snapshot and the right session stay inside the
# service, so a failed confirmation never tells a caller what to send.
STRATEGY_CONFIRMATION_ERRORS = {
    'strategy_not_confirmed':
        '策略尚未确认，请先预览并确认策略包。',
    'strategy_confirmation_stale':
        '策略确认与当前策略包不一致，请重新预览并确认。',
    'strategy_confirmation_expired':
        '策略确认已过期，请重新预览并确认。',
    'strategy_fingerprint_mismatch':
        '策略指纹与服务端读取的策略参数不一致，请重新预览策略包。',
    'strategy_confirmation_unavailable':
        '账号没有激活的策略快照，无法确认策略。',
}

# The inputs the fingerprint covers. Every input that can change the content
# of a strategy package is in this list, so two reads with the same list
# produce the same fingerprint and a read with a changed input produces
# another one.
STRATEGY_FINGERPRINT_FIELDS = (
    'role_policy',
    'objective_mapping',
    'positive_min',
    'positive_max',
    'contrast_min',
    'contrast_max',
    'edit_pair_min',
    'edit_pair_max',
    'max_chars',
    'publication_limit',
    'edit_pair_limit',
    'retrieval_limit',
    'target_text',
    'objective',
    'experiment_hypothesis',
    'hard_constraints',
    'reference_time',
)


class StrategyConfirmationError(Exception):
    """One fixed failure of the strategy confirmation.

    The code is the machine readable reason and the message is the fixed
    text of that code. The message never carries the expected fingerprint,
    the expected snapshot, the expected session, SQL or any other internal
    detail: a caller that fails learns that it has to preview again, not
    what to send.
    """

    def __init__(self, code: str):
        if code not in STRATEGY_CONFIRMATION_ERRORS:
            raise ValueError('unknown strategy confirmation code')
        self.code = code
        self.message = STRATEGY_CONFIRMATION_ERRORS[code]
        super().__init__(self.message)


def _fingerprint_value(value):
    """The canonical form of one fingerprint input.

    A missing value stays None and is never turned into a zero or an empty
    string. A mapping is canonical by its sorted keys, a list keeps its
    order, and a moment is canonical as its UTC ISO form, so the same
    instant always produces the same digest.
    """
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, datetime):
        return _case_cutoff(value).isoformat()
    if isinstance(value, dict):
        return {str(key): _fingerprint_value(value[key])
                for key in sorted(value, key=str)}
    if isinstance(value, (list, tuple)):
        return [_fingerprint_value(item) for item in value]
    return str(value)


def strategy_package_fingerprint(*, role_policy=None, objective_mapping=None,
                                 positive_min=1, positive_max=3,
                                 contrast_min=1, contrast_max=2,
                                 edit_pair_min=1, edit_pair_max=2,
                                 max_chars=MAX_CASE_CONTEXT_CHARS,
                                 publication_limit=20, edit_pair_limit=10,
                                 retrieval_limit=MAX_RETRIEVAL_LIMIT,
                                 target_text=None, objective=None,
                                 experiment_hypothesis=None,
                                 hard_constraints=None, reference_time=None) -> str:
    """The deterministic fingerprint of one set of strategy package inputs.

    The fingerprint is a digest, never the text: it says whether two reads
    described the same strategy, and it can be compared without leaking what
    the strategy said. The same inputs always produce the same digest, and
    any change of an input changes the digest, so a confirmation of one read
    cannot be reused for a read with different parameters.

    The covered inputs are exactly the ones that shape the content of a
    strategy package: the role policy, the objective mapping, the role count
    and size limits, the target text, the objective, the experiment
    hypothesis, the hard constraints and the reference moment. The hard
    constraints are canonical by their sorted content, because their order
    does not change the package.

    Every caller must pass the same values it used for the read it
    confirms: the defaults of this function are the defaults of the
    strategy read, and a caller that passes other values must pass them
    here as well.
    """
    if isinstance(hard_constraints, (list, tuple)):
        constraints = sorted(hard_constraints, key=str)
    else:
        constraints = hard_constraints
    payload = {
        'version': STRATEGY_FINGERPRINT_VERSION,
        'role_policy': _fingerprint_value(role_policy),
        'objective_mapping': _fingerprint_value(objective_mapping),
        'positive_min': _fingerprint_value(positive_min),
        'positive_max': _fingerprint_value(positive_max),
        'contrast_min': _fingerprint_value(contrast_min),
        'contrast_max': _fingerprint_value(contrast_max),
        'edit_pair_min': _fingerprint_value(edit_pair_min),
        'edit_pair_max': _fingerprint_value(edit_pair_max),
        'max_chars': _fingerprint_value(max_chars),
        'publication_limit': _fingerprint_value(publication_limit),
        'edit_pair_limit': _fingerprint_value(edit_pair_limit),
        'retrieval_limit': _fingerprint_value(retrieval_limit),
        'target_text': _fingerprint_value(target_text),
        'objective': _fingerprint_value(objective),
        'experiment_hypothesis': _fingerprint_value(experiment_hypothesis),
        'hard_constraints': _fingerprint_value(constraints),
        'reference_time': _fingerprint_value(reference_time),
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                           separators=(',', ':'))
    return 'sha256:' + hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def _confirmation_moment(now=None) -> datetime:
    """The one moment of one confirmation.

    confirmed_at, decision_at and observation_watermark are the same moment:
    the clock is read once and never per field, so a confirmation can never
    carry three different timestamps.
    """
    if now is None:
        now = datetime.now(timezone.utc)
    if getattr(now, 'tzinfo', None) is None:
        now = now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _confirmation_owner(db, *, user_id: int, account_id: int) -> None:
    """The caller owns the account the confirmation belongs to."""
    row = db.execute(text("""
        SELECT id FROM creator_accounts
        WHERE user_id=:uid AND id=:aid
    """), {'uid': user_id, 'aid': account_id}).mappings().first()
    if row is None:
        raise StrategyConfirmationError('strategy_not_confirmed')


def confirm_strategy_package(db, *, user_id: int, account_id: int,
                              fingerprint: str, role_policy: dict,
                              draft_session_id: int | None = None,
                              policy_snapshot_id: int | None = None,
                              objective_mapping: dict | None = None,
                              positive_min: int = 1, positive_max: int = 3,
                              contrast_min: int = 1, contrast_max: int = 2,
                              edit_pair_min: int = 1, edit_pair_max: int = 2,
                              max_chars: int = MAX_CASE_CONTEXT_CHARS,
                              publication_limit: int = 20,
                              edit_pair_limit: int = 10,
                              retrieval_limit: int = MAX_RETRIEVAL_LIMIT,
                              target_text: str | None = None,
                              objective: str | None = None,
                              experiment_hypothesis: str | None = None,
                              hard_constraints: list | None = None,
                              reference_time=None, now=None) -> dict:
    """Record that the user explicitly confirmed one strategy package.

    The confirmation is a server side fact, never a browser flag: the caller
    sends the fingerprint of the package it confirmed, and the service
    recomputes the fingerprint from the inputs of the request. A fingerprint
    that does not match the recomputed one is refused, so a caller can not
    confirm a package it never described.

    The record binds the confirmation to the user, the account, the draft
    session (when there is one) and the active policy snapshot, and it stores
    the fingerprint of the confirmed inputs. The unique key of the table
    makes the write idempotent: repeating the same confirmation returns the
    same record instead of a second row.

    The service calls no model, it calls no Node agent and it writes no
    generation context: it only records that the user confirmed. The
    generation context of T10.6.2 belongs to the generation itself.
    """
    if user_id is None or account_id is None:
        raise ValueError('user_id and account_id are required')
    if not isinstance(fingerprint, str) or not fingerprint.strip():
        raise ValueError('fingerprint must be a non-empty string')
    expected = strategy_package_fingerprint(
        role_policy=role_policy, objective_mapping=objective_mapping,
        positive_min=positive_min, positive_max=positive_max,
        contrast_min=contrast_min, contrast_max=contrast_max,
        edit_pair_min=edit_pair_min, edit_pair_max=edit_pair_max,
        max_chars=max_chars, publication_limit=publication_limit,
        edit_pair_limit=edit_pair_limit, retrieval_limit=retrieval_limit,
        target_text=target_text, objective=objective,
        experiment_hypothesis=experiment_hypothesis,
        hard_constraints=hard_constraints, reference_time=reference_time)
    if fingerprint.strip() != expected:
        # The fingerprint does not describe the parameters of this request.
        raise StrategyConfirmationError('strategy_fingerprint_mismatch')
    # The role policy has to be an executable one: a confirmation of a
    # policy the service would refuse later is not a confirmation.
    _role_policy_values(role_policy)
    _confirmation_owner(db, user_id=user_id, account_id=account_id)
    snapshot = get_active_policy_snapshot(db, user_id=user_id, account_id=account_id)
    if snapshot is None:
        raise StrategyConfirmationError('strategy_confirmation_unavailable')
    active_snapshot_id = snapshot['id']
    if policy_snapshot_id is not None and policy_snapshot_id != active_snapshot_id:
        # The caller confirmed another policy version than the active one.
        raise StrategyConfirmationError('strategy_confirmation_stale')
    if draft_session_id is not None and not draft_session_owned(
            db, user_id=user_id, account_id=account_id,
            draft_session_id=draft_session_id):
        raise StrategyConfirmationError('strategy_not_confirmed')
    moment = _confirmation_moment(now)
    expires_at = moment + timedelta(seconds=STRATEGY_CONFIRMATION_TTL_SECONDS)
    parameters = {
        'uid': user_id, 'aid': account_id, 'session': draft_session_id,
        'snapshot': active_snapshot_id, 'fingerprint': expected,
        'confirmed_at': moment, 'decision_at': moment,
        'watermark': moment, 'expires_at': expires_at,
    }
    row = db.execute(text("""
        INSERT INTO creator_strategy_confirmations(
            user_id, account_id, draft_session_id, policy_snapshot_id,
            fingerprint, confirmed_at, decision_at, observation_watermark,
            expires_at)
        VALUES (:uid, :aid, :session, :snapshot, :fingerprint,
                :confirmed_at, :decision_at, :watermark, :expires_at)
        ON CONFLICT (user_id, account_id, draft_session_id, policy_snapshot_id,
                     fingerprint)
        DO NOTHING
        RETURNING *
    """), parameters).mappings().first()
    if row is None:
        # The same confirmation was recorded before: the existing row is the
        # answer, so repeating the request changes nothing.
        row = db.execute(text("""
            SELECT * FROM creator_strategy_confirmations
            WHERE user_id=:uid AND account_id=:aid
              AND policy_snapshot_id=:snapshot
              AND draft_session_id IS NOT DISTINCT FROM :session
              AND fingerprint=:fingerprint
            ORDER BY confirmed_at DESC, id DESC
            LIMIT 1
        """), parameters).mappings().first()
    if row is None:
        raise StrategyConfirmationError('strategy_not_confirmed')
    return dict(row)


def _confirmation_rows(db, *, user_id: int, account_id: int,
                       policy_snapshot_id: int | None,
                       draft_session_id: int | None) -> list[dict]:
    """The confirmations of one binding, newest first.

    The read is bound to the user and the account, so a confirmation of
    another account can never appear here.
    """
    rows = db.execute(text("""
        SELECT * FROM creator_strategy_confirmations
        WHERE user_id=:uid AND account_id=:aid
          AND policy_snapshot_id=:snapshot
          AND draft_session_id IS NOT DISTINCT FROM :session
        ORDER BY confirmed_at DESC, id DESC
    """), {'uid': user_id, 'aid': account_id, 'snapshot': policy_snapshot_id,
          'session': draft_session_id}).mappings().all()
    return [dict(row) for row in rows]


def require_confirmed_strategy(db, *, user_id: int, account_id: int,
                               fingerprint: str, policy_snapshot_id: int,
                               draft_session_id: int | None = None,
                               now=None) -> dict:
    """The gate of every generation: the confirmation of the caller.

    The gate never trusts a browser flag. It looks the confirmation of the
    caller up in the server side table and compares the fingerprint of the
    record with the fingerprint of the strategy that is about to be
    generated. A missing record, a record of another account, a record of
    another draft session and a record of another policy snapshot are all
    the same answer, and a record whose fingerprint differs from the current
    strategy is refused as well.

    Raises StrategyConfirmationError with a fixed code and a fixed message.
    """
    if user_id is None or account_id is None:
        raise ValueError('user_id and account_id are required')
    if policy_snapshot_id is None:
        raise StrategyConfirmationError('strategy_not_confirmed')
    rows = _confirmation_rows(
        db, user_id=user_id, account_id=account_id,
        policy_snapshot_id=policy_snapshot_id,
        draft_session_id=draft_session_id)
    if not rows:
        raise StrategyConfirmationError('strategy_not_confirmed')
    matched = [row for row in rows if row.get('fingerprint') == fingerprint]
    if not matched:
        # The confirmation exists, but it describes another strategy.
        raise StrategyConfirmationError('strategy_confirmation_stale')
    moment = _confirmation_moment(now)
    for row in matched:
        expires_at = row.get('expires_at')
        if expires_at is None or expires_at > moment:
            return row
    raise StrategyConfirmationError('strategy_confirmation_expired')


def strategy_confirmation_state(db, *, user_id: int, account_id: int,
                                 fingerprint: str | None = None,
                                 policy_snapshot_id: int | None = None,
                                 draft_session_id: int | None = None,
                                 now=None) -> dict:
    """The confirmation state of one binding, without raising.

    The state answers one question: is there a usable confirmation of this
    user, this account, this draft session, this policy snapshot and this
    fingerprint? The answer carries the fixed code of the failure, so the
    caller can tell "never confirmed" from "expired" without the service
    raising.
    """
    if user_id is None or account_id is None:
        raise ValueError('user_id and account_id are required')
    if policy_snapshot_id is None:
        return {'confirmed': False,
                'code': 'strategy_not_confirmed',
                'message': STRATEGY_CONFIRMATION_ERRORS['strategy_not_confirmed'],
                'confirmation': None}
    rows = _confirmation_rows(
        db, user_id=user_id, account_id=account_id,
        policy_snapshot_id=policy_snapshot_id,
        draft_session_id=draft_session_id)
    if not rows:
        return {'confirmed': False,
                'code': 'strategy_not_confirmed',
                'message': STRATEGY_CONFIRMATION_ERRORS['strategy_not_confirmed'],
                'confirmation': None}
    matched = rows if fingerprint is None else [
        row for row in rows if row.get('fingerprint') == fingerprint]
    if not matched:
        return {'confirmed': False,
                'code': 'strategy_confirmation_stale',
                'message': STRATEGY_CONFIRMATION_ERRORS['strategy_confirmation_stale'],
                'confirmation': None}
    moment = _confirmation_moment(now)
    for row in matched:
        expires_at = row.get('expires_at')
        if expires_at is None or expires_at > moment:
            return {'confirmed': True, 'code': None,
                    'message': '策略已确认，可以开始生成。',
                    'confirmation': row}
    return {'confirmed': False,
            'code': 'strategy_confirmation_expired',
            'message': STRATEGY_CONFIRMATION_ERRORS['strategy_confirmation_expired'],
            'confirmation': None}


# T10.6.6 the confirmed strategy of one generation

# The version label of the input digest of a generation. The digest is a
# replay key of one generation input, never a copy of the input text.
GENERATION_INPUT_DIGEST_VERSION = 'generation-input-digest-1'

# The longest case reference the generation context accepts. The reference is
# the composite case id of the strategy package ("publication:7"), so it stays
# a short pointer and never a copy of a case body.
GENERATION_CONTEXT_CASE_REFERENCE_MAX = 128


def resolve_confirmed_strategy(db, *, user_id: int, account_id: int, fingerprint: str,
                               role_policy: dict, draft_session_id: int | None = None,
                               objective_mapping: dict | None = None,
                               positive_min: int = 1, positive_max: int = 3,
                               contrast_min: int = 1, contrast_max: int = 2,
                               edit_pair_min: int = 1, edit_pair_max: int = 2,
                               max_chars: int = MAX_CASE_CONTEXT_CHARS,
                               publication_limit: int = 20, edit_pair_limit: int = 10,
                               retrieval_limit: int = MAX_RETRIEVAL_LIMIT,
                               target_text: str | None = None,
                               objective: str | None = None,
                               experiment_hypothesis: str | None = None,
                               hard_constraints: list | None = None,
                               reference_time=None) -> dict:
    """Rebuild the strategy package of a generation and open the gate.

    This is the generation side of the confirmation of T10.6.4. The caller
    sends the very inputs of the package it confirmed and the fingerprint of
    that package; the service recomputes the fingerprint from those inputs,
    refuses a fingerprint that does not describe them, rebuilds the package
    with the same inputs and finally opens the confirmation gate.

    The order matters: the gate is opened before the caller may call the
    Node agent, so an unconfirmed, a tampered and a foreign strategy never
    reaches a model.

    Returns a dict with:
    - package: the rebuilt strategy package (the fixed field set).
    - fingerprint: the recomputed fingerprint of the inputs.
    - confirmation: the confirmation row that opened the gate.

    Raises StrategyConfirmationError with a fixed code and a fixed message
    for a tampered fingerprint, an unconfirmed, a stale and an expired
    confirmation; a ValueError for an unusable role policy.
    """
    if user_id is None or account_id is None:
        raise ValueError('user_id and account_id are required')
    if not isinstance(fingerprint, str) or not fingerprint.strip():
        raise StrategyConfirmationError('strategy_not_confirmed')
    # The role policy has to be an executable one: a confirmation of a
    # policy the service would refuse later is not a confirmation.
    _role_policy_values(role_policy)
    expected = strategy_package_fingerprint(
        role_policy=role_policy, objective_mapping=objective_mapping,
        positive_min=positive_min, positive_max=positive_max,
        contrast_min=contrast_min, contrast_max=contrast_max,
        edit_pair_min=edit_pair_min, edit_pair_max=edit_pair_max,
        max_chars=max_chars, publication_limit=publication_limit,
        edit_pair_limit=edit_pair_limit, retrieval_limit=retrieval_limit,
        target_text=target_text, objective=objective,
        experiment_hypothesis=experiment_hypothesis,
        hard_constraints=hard_constraints, reference_time=reference_time)
    if fingerprint.strip() != expected:
        # The fingerprint does not describe the parameters of this request:
        # the client either tampered with the digest or with a parameter.
        raise StrategyConfirmationError('strategy_fingerprint_mismatch')
    package = build_strategy_package(
        db, user_id=user_id, account_id=account_id, reference_time=reference_time,
        role_policy=role_policy,
        positive_min=positive_min, positive_max=positive_max,
        contrast_min=contrast_min, contrast_max=contrast_max,
        edit_pair_min=edit_pair_min, edit_pair_max=edit_pair_max,
        max_chars=max_chars, target_text=target_text, objective=objective,
        experiment_hypothesis=experiment_hypothesis, hard_constraints=hard_constraints,
        objective_mapping=objective_mapping, publication_limit=publication_limit,
        edit_pair_limit=edit_pair_limit, retrieval_limit=retrieval_limit)
    confirmation = require_confirmed_strategy(
        db, user_id=user_id, account_id=account_id, fingerprint=expected,
        policy_snapshot_id=package['policy_snapshot_id'],
        draft_session_id=draft_session_id)
    return {'package': package, 'fingerprint': expected, 'confirmation': confirmation}


def generation_input_digest(*, fingerprint: str | None = None,
                             draft_session_id: int | None = None,
                             turn_id: int | None = None,
                             idea: str | None = None,
                             user_text: str | None = None) -> str:
    """The bounded digest of the input of one generation.

    The digest is a replay and de-duplication key, never a copy of the
    input: the idea and the user text are hashed, never stored. A missing
    value stays missing inside the hashed payload, so a generation without a
    strategy and a generation with one never share a digest.
    """
    payload = {
        'version': GENERATION_INPUT_DIGEST_VERSION,
        'fingerprint': fingerprint,
        'draft_session_id': draft_session_id,
        'turn_id': turn_id,
        'idea': idea,
        'user_text': user_text,
    }
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False,
                           separators=(',', ':'))
    return 'sha256:' + hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def _generation_context_case_references(package: dict) -> list[str]:
    """The case references of one strategy package, in a deterministic order.

    The references are the composite case ids of the package ("publication:7",
    "user_edit:5:42"): they are the pointers the retrieval, the ranking and
    the de-duplication of the service use, so a context can be replayed
    against the very same cases. The order is the order of the package
    (positive, contrast, edit) and a repeated reference is written once.
    """
    references: list[str] = []
    for role in ('positive_cases', 'contrast_cases', 'edit_cases'):
        cases = package.get(role)
        if not isinstance(cases, list):
            continue
        for case in cases:
            if not isinstance(case, dict):
                continue
            reference = case.get('case_id')
            if not isinstance(reference, str) or not reference.strip():
                continue
            if len(reference) > GENERATION_CONTEXT_CASE_REFERENCE_MAX:
                raise ValueError('case reference must be a bounded pointer')
            if reference not in references:
                references.append(reference)
    return references


def _generation_context_moment(name: str, value):
    """One timestamp of the strategy package of a generation context.

    The package carries the decision moment and the observation watermark as
    ISO strings of one read. A missing moment raises instead of being filled
    with the current time: a context that claims a decision moment it never
    had would poison every replay.
    """
    if value is None:
        raise ValueError(f'{name} is required')
    if isinstance(value, datetime):
        return value
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f'{name} is required')
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f'{name} must be an ISO timestamp') from None
    if getattr(moment, 'tzinfo', None) is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def append_strategy_generation_context(db, *, user_id: int, account_id: int,
                                       package: dict, input_digest: str,
                                       draft_session_id: int | None = None,
                                       generation_model: str | None = None,
                                       generation_model_version: str | None = None,
                                       prompt_template_version: str | None = None) -> dict:
    """Append the generation context of one confirmed strategy generation.

    The row is the snapshot of one generation decision: the strategy package
    that was confirmed, the cases it referenced, the digest of the input and
    the two moments of the read that produced it. It is append-only like
    every other row of creator_generation_contexts: a later observation
    revision, a later policy snapshot or a later confirmation never rewrites
    it.

    The selected case IDs are the composite case references of the package
    ("publication:7"), because that is how the retrieval, the ranking and the
    de-duplication of the service name a case; the score IDs stay an empty
    list, because the fixed schema of the strategy package carries no score
    ID and an invented one would be a lie. The model and prompt template
    identifiers stay None when the caller cannot name the ones it used.

    The caller owns the transaction: the row is written in the transaction of
    the caller, so a failed generation writes nothing.
    """
    if user_id is None or account_id is None:
        raise ValueError('user_id and account_id are required')
    if not isinstance(package, dict):
        raise ValueError('package must be a strategy package')
    if set(package) != set(STRATEGY_PACKAGE_FIELDS):
        raise ValueError('package must carry exactly the strategy package fields')
    if package.get('schema_version') != STRATEGY_PACKAGE_SCHEMA_VERSION:
        raise ValueError('package must carry the strategy package schema version')
    selected_case_ids = _generation_context_case_references(package)
    selected_score_ids: list[int] = []
    decision_at = _generation_context_moment('decision_at', package.get('decision_at'))
    observation_watermark = _generation_context_moment(
        'observation_watermark', package.get('observation_watermark'))
    return _insert_generation_context_row(
        db, user_id=user_id, account_id=account_id,
        draft_session_id=draft_session_id,
        policy_snapshot_id=package.get('policy_snapshot_id'),
        selected_case_ids=selected_case_ids,
        selected_score_ids=selected_score_ids,
        generation_model=generation_model,
        generation_model_version=generation_model_version,
        prompt_template_version=prompt_template_version,
        input_digest=input_digest,
        decision_at=decision_at,
        observation_watermark=observation_watermark,
        strategy_package_schema_version=package['schema_version'])
