"""Confirmation and persistence helpers for positioning experiments.

All database sessions are owned by the caller. These functions never commit;
callers must run experiment creation in a transaction context and roll back at
that boundary on failure. Retrying after rollback requires a new session.
"""
import base64
import hashlib
import hmac
import json
import os
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import text


CONFIRMATION_TTL = timedelta(minutes=10)
RESULT_TTL = timedelta(minutes=10)


class ConfirmationError(ValueError):
    """A confirmation is invalid, expired, or already consumed."""


class ExperimentLinkError(ValueError):
    """An experiment cannot be linked to this publication."""


def _secret():
    key = os.getenv('CREATOR_CONFIRMATION_HMAC_KEY')
    if not key or not key.strip():
        raise ConfirmationError('confirmation_unavailable')
    return key.encode('utf-8')


def normalize_idea(idea):
    return ' '.join(idea.split())


def idea_digest(idea):
    return hashlib.sha256(normalize_idea(idea).encode('utf-8')).hexdigest()


def _b64(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode('ascii')


def _unb64(value):
    return base64.urlsafe_b64decode(value + '=' * (-len(value) % 4))


def assessment_digest(assessment):
    canonical = json.dumps(assessment, sort_keys=True, separators=(',', ':'), ensure_ascii=False)
    return hashlib.sha256(canonical.encode('utf-8')).hexdigest()


def issue_conflict_confirmation(db, user_id, account_id, strategy_version, idea, conflict_reason, assessment=None, expires_at=None, objective=None):
    if not isinstance(assessment, dict) or assessment.get('classification') != 'serious' or assessment.get('conflict_reason') != conflict_reason:
        raise ConfirmationError('confirmation_invalid')
    """Issue a signed confirmation only for an account owned by the user."""
    secret = _secret()
    account = db.execute(text('''
        SELECT 1 FROM creator_accounts WHERE id=:aid AND user_id=:uid
    '''), {'aid': int(account_id), 'uid': int(user_id)}).first()
    if account is None:
        raise ConfirmationError('confirmation_invalid')
    token_id = str(uuid.uuid4())
    expiry = expires_at or (datetime.now(timezone.utc) + CONFIRMATION_TTL)
    payload = {
        'token_id': token_id, 'user_id': int(user_id), 'account_id': int(account_id),
        'strategy_version': int(strategy_version), 'idea_hash': idea_digest(idea),
        'objective': objective, 'conflict_reason': conflict_reason, 'assessment': assessment,
        'assessment_hash': assessment_digest(assessment), 'expires_at': expiry.astimezone(timezone.utc).isoformat(),
    }
    body = _b64(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode('utf-8'))
    signature = _b64(hmac.new(secret, body.encode('ascii'), hashlib.sha256).digest())
    return body + '.' + signature


def _decode_token(token):
    try:
        body, supplied = token.split('.', 1)
        expected = _b64(hmac.new(_secret(), body.encode('ascii'), hashlib.sha256).digest())
        if not hmac.compare_digest(expected, supplied):
            raise ConfirmationError('confirmation_invalid')
        data = json.loads(_unb64(body))
        uuid.UUID(data['token_id'])
        return data
    except ConfirmationError:
        raise
    except Exception as exc:
        raise ConfirmationError('confirmation_invalid') from exc


def validate_conflict_confirmation(token, user_id, account_id, strategy_version, idea, assessment_hash=None, conflict_reason=None, objective=None):
    """Verify signed bindings and expiry without inserting or consuming a claim."""
    data = _decode_token(token)
    if (data.get('user_id') != int(user_id) or data.get('account_id') != int(account_id)
            or data.get('strategy_version') != int(strategy_version)
            or data.get('idea_hash') != idea_digest(idea)
            or (assessment_hash is not None and data.get('assessment_hash') != assessment_hash)
            or (conflict_reason is not None and data.get('conflict_reason') != conflict_reason)
            or (objective is not None and data.get('objective') != objective)
            or not isinstance(data.get('assessment'), dict)
            or data.get('assessment', {}).get('conflict_reason') != data.get('conflict_reason')
            or data.get('assessment_hash') != assessment_digest(data.get('assessment'))):
        raise ConfirmationError('confirmation_invalid')
    try:
        token_expiry = datetime.fromisoformat(data['expires_at'])
    except (KeyError, ValueError) as exc:
        raise ConfirmationError('confirmation_invalid') from exc
    if token_expiry.tzinfo is None or token_expiry <= datetime.now(timezone.utc):
        raise ConfirmationError('confirmation_expired')
    return data


def consume_conflict_confirmation(db, token, user_id, account_id, strategy_version, idea, assessment_hash=None, conflict_reason=None, objective=None):
    """Consume a token within the caller-owned transaction; never commits."""
    data = validate_conflict_confirmation(token, user_id, account_id, strategy_version, idea,
                                         assessment_hash, conflict_reason, objective)
    token_expiry = datetime.fromisoformat(data['expires_at'])
    row = db.execute(text('''
        INSERT INTO creator_experiment_confirmations(
            token_id,user_id,account_id,strategy_version,idea_hash,conflict_reason,assessment_hash,expires_at,consumed_at)
        VALUES (CAST(:token_id AS uuid),:uid,:aid,:version,:idea_hash,:reason,:assessment_hash,
            CAST(:expires_at AS timestamptz),CURRENT_TIMESTAMP)
        ON CONFLICT (token_id) DO NOTHING
        RETURNING token_id,user_id,account_id,strategy_version,idea_hash,conflict_reason,assessment_hash,expires_at,consumed_at
    '''), {'token_id': data['token_id'], 'uid': int(user_id), 'aid': int(account_id),
           'version': int(strategy_version), 'idea_hash': data['idea_hash'], 'reason': data['conflict_reason'],
           'expires_at': token_expiry, 'assessment_hash': data['assessment_hash']}).mappings().first()
    if not row:
        raise ConfirmationError('confirmation_invalid')
    return {**dict(row), 'assessment': data['assessment'], 'assessment_hash': data['assessment_hash']}


def store_generated_result(db, confirmation_id, user_id, account_id, idea_hash, result):
    """Stage a generated result in the caller-owned transaction."""
    try:
        token_id = uuid.UUID(str(confirmation_id))
        encoded = json.dumps(result, ensure_ascii=False, separators=(',', ':'))
        row = db.execute(text('''
            INSERT INTO creator_topic_result_staging(token_id,user_id,account_id,idea_hash,status,result,expires_at)
            SELECT token_id,:uid,:aid,:idea_hash,'stored',CAST(:result AS jsonb),
                LEAST(expires_at, CURRENT_TIMESTAMP + :ttl)
            FROM creator_experiment_confirmations
            WHERE token_id=:token_id AND user_id=:uid AND account_id=:aid
              AND idea_hash=:idea_hash AND consumed_at IS NOT NULL AND expires_at > CURRENT_TIMESTAMP
            RETURNING token_id
        '''), {'token_id': token_id, 'uid': int(user_id), 'aid': int(account_id), 'idea_hash': idea_hash,
               'result': encoded, 'ttl': RESULT_TTL}).first()
    except Exception:
        raise
    if not row:
        raise ConfirmationError('confirmation_invalid')


def load_generated_result(db, confirmation_id, user_id, account_id, idea_hash):
    try:
        token_id = uuid.UUID(str(confirmation_id))
    except (ValueError, TypeError, AttributeError):
        return None
    row = db.execute(text('''
        SELECT result FROM creator_topic_result_staging
        WHERE token_id=:token_id AND user_id=:uid AND account_id=:aid AND idea_hash=:idea_hash
          AND status='stored' AND expires_at > CURRENT_TIMESTAMP
    '''), {'token_id': token_id, 'uid': int(user_id), 'aid': int(account_id), 'idea_hash': idea_hash}).mappings().first()
    if row is None:
        return None
    value = row['result']
    return value if isinstance(value, dict) else json.loads(value)


def create_positioning_experiment(db, *, confirmation_id, user_id, account_id, strategy_version,
                                  objective, idea, conflict_reason, generated_topics):
    """Create and commit staging state only through the caller's transaction.

    On any exception the caller must roll back the outer session. Retry only
    explicitly, using a fresh session and the still-stored staged result.
    """
    token_id = uuid.UUID(str(confirmation_id))
    confirmation = db.execute(text('''
        SELECT token_id,assessment_hash FROM creator_experiment_confirmations
        WHERE token_id=:token_id AND user_id=:uid AND account_id=:aid
          AND strategy_version=:version AND idea_hash=:idea_hash AND conflict_reason=:reason
          AND consumed_at IS NOT NULL AND expires_at > CURRENT_TIMESTAMP
    '''), {'token_id': token_id, 'uid': int(user_id), 'aid': int(account_id),
           'version': int(strategy_version), 'idea_hash': idea_digest(idea), 'reason': conflict_reason}).mappings().first()
    if not confirmation:
        raise ConfirmationError('confirmation_invalid')
    staged = db.execute(text('''
        SELECT result FROM creator_topic_result_staging
        WHERE token_id=:token_id AND user_id=:uid AND account_id=:aid AND idea_hash=:idea_hash
          AND status='stored' AND expires_at > CURRENT_TIMESTAMP FOR UPDATE
    '''), {'token_id': token_id, 'uid': int(user_id), 'aid': int(account_id),
           'idea_hash': idea_digest(idea)}).mappings().first()
    if not staged:
        raise ConfirmationError('generated_result_unavailable')
    staged_result = staged['result'] if isinstance(staged['result'], dict) else json.loads(staged['result'])
    if staged_result != generated_topics:
        raise ConfirmationError('generated_result_mismatch')
    if staged_result.get('assessment') is None or assessment_digest(staged_result['assessment']) != confirmation['assessment_hash']:
        raise ConfirmationError('generated_assessment_mismatch')
    row = db.execute(text('''
        INSERT INTO creator_experiments(account_id,user_id,strategy_version,objective,original_idea,
            conflict_reason,conflict_assessment,user_confirmed_at,generated_topics)
        VALUES (:aid,:uid,:version,:objective,:idea,:reason,CAST(:assessment AS jsonb),CURRENT_TIMESTAMP,CAST(:topics AS jsonb))
        RETURNING *
    '''), {'aid': int(account_id), 'uid': int(user_id), 'version': int(strategy_version), 'objective': objective,
           'idea': normalize_idea(idea), 'reason': conflict_reason,
           'topics': json.dumps(generated_topics, ensure_ascii=False),
           'assessment': json.dumps(generated_topics.get('assessment'), ensure_ascii=False)}).mappings().one()
    db.execute(text('''
        UPDATE creator_topic_result_staging SET status='committed'
        WHERE token_id=:token_id AND user_id=:uid AND account_id=:aid AND idea_hash=:idea_hash
          AND status='stored' AND expires_at > CURRENT_TIMESTAMP
    '''), {'token_id': token_id, 'uid': int(user_id), 'aid': int(account_id), 'idea_hash': idea_digest(idea)})
    return dict(row)


def link_experiment_publication(db, *, experiment_id, publication_id, user_id, account_id):
    row = db.execute(text('''
        UPDATE content_publications p SET positioning_experiment_id=:experiment_id
        WHERE p.id=:publication_id AND p.user_id=:uid AND p.account_id=:aid
          AND p.positioning_experiment_id IS NULL
          AND EXISTS (SELECT 1 FROM creator_experiments e WHERE e.id=:experiment_id
            AND e.user_id=:uid AND e.account_id=:aid)
        RETURNING p.*
    '''), {'experiment_id': int(experiment_id), 'publication_id': int(publication_id),
           'uid': int(user_id), 'aid': int(account_id)}).mappings().first()
    if not row:
        raise ExperimentLinkError('experiment_link_conflict')
    return dict(row)
