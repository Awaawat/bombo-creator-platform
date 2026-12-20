"""Real PostgreSQL concurrency check. Never use BOMBO dev or production.

Use an already provisioned, dedicated disposable local database with a random
bombo_concurrency_test_ suffix. Verify the server, port and database yourself.
From bombo-friend/bombo in a clean Bash shell, manually prepare the empty DB
once (users is a prerequisite of the first migration). Use a dedicated role
and psql's password prompt. Stop on any error.

    set -e
    export PGHOST=127.0.0.1 PGPORT=YOUR_PORT PGUSER=YOUR_TEST_ROLE
    export PGDATABASE=bombo_concurrency_test_YOUR_RANDOM_SUFFIX
    psql -X -v ON_ERROR_STOP=1 -c 'CREATE TABLE users (id bigserial PRIMARY KEY, username text UNIQUE NOT NULL, password_hash text NOT NULL)'
    psql -X -v ON_ERROR_STOP=1 -f scripts/migration_creator_strategy_feedback.sql
    psql -X -v ON_ERROR_STOP=1 -f scripts/migration_creator_references.sql
    psql -X -v ON_ERROR_STOP=1 -f scripts/migration_creator_experiments.sql

Enter the matching SQLAlchemy PostgreSQL URL silently (postgresql+psycopg or
postgresql+psycopg2, explicit loopback host and port, no query parameters).
Never log the URL or password. The test does no DDL and skips without the URL.

    read -rs CREATOR_TEST_DATABASE_URL
    export CREATOR_TEST_DATABASE_URL
    python -m pytest scripts/test_creator_concurrency.py -q -s
    unset CREATOR_TEST_DATABASE_URL
"""
import os
import re
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ArgumentError, OperationalError
from sqlalchemy.orm import sessionmaker


_REQUIRED_TABLES = {
    "users", "creator_accounts", "account_strategies", "account_strategy_versions",
    "content_publications", "metric_snapshots", "business_events", "creator_references",
    "creator_experiments", "creator_experiment_confirmations", "creator_topic_result_staging",
}


def _test_engine_url():
    raw_url = os.environ.get("CREATOR_TEST_DATABASE_URL")
    if not raw_url:
        pytest.skip("CREATOR_TEST_DATABASE_URL is not set")
    try:
        url = make_url(raw_url)
    except (ArgumentError, ValueError, TypeError):
        # Discard parser exceptions before failing; they may contain the URL.
        url = None
    if (url is None or url.drivername not in {"postgresql", "postgresql+psycopg", "postgresql+psycopg2"}
            or url.host not in {"localhost", "127.0.0.1", "::1"} or url.query
            or not url.port or not 1 <= url.port <= 65535
            or not re.fullmatch(r"bombo_concurrency_test_[A-Za-z0-9_]+", url.database or "")
            or len(url.database) > 63):
        pytest.fail("Expected a loopback PostgreSQL URL with explicit port, no query and "
                    "a bombo_concurrency_test_ database", pytrace=False)
    # Resolve localhost without DNS and pin libpq's hostaddr separately below.
    return url.set(host="127.0.0.1") if url.host == "localhost" else url


def _check_migrations(db, database):
    if db.scalar(text("SELECT current_database()")) != database:
        pytest.fail("Unexpected database", pytrace=False)
    tables = set(db.scalars(text("""
        SELECT table_name FROM information_schema.tables
        WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
    """)))
    missing = sorted(_REQUIRED_TABLES - tables)
    assert not missing, "Missing migration tables: " + ", ".join(missing)

    # Check the actual keys and their targets, not PostgreSQL-generated names.
    constraints = set(db.execute(text("""
        SELECT conrelid::regclass::text, pg_get_constraintdef(oid)
        FROM pg_constraint
        WHERE connamespace = 'public'::regnamespace AND convalidated
          AND contype IN ('p', 'u', 'f')
    """)))
    claims = "creator_experiment_confirmations"
    staging = "creator_topic_result_staging"
    owner = "FOREIGN KEY (user_id, account_id) REFERENCES creator_accounts(user_id, id) ON DELETE CASCADE"
    required = {
        ("creator_accounts", "FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE"),
        ("creator_references", "UNIQUE (account_id, platform, source_id)"),
        ("creator_experiments", owner),
        ("content_publications", "FOREIGN KEY (positioning_experiment_id, account_id, user_id) "
                                 "REFERENCES creator_experiments(id, account_id, user_id) ON DELETE RESTRICT"),
        (claims, "PRIMARY KEY (token_id)"),
        (claims, "UNIQUE (token_id, user_id, account_id)"),
        (claims, owner),
        (staging, owner),
        (staging, "FOREIGN KEY (token_id, user_id, account_id) REFERENCES "
                  "creator_experiment_confirmations(token_id, user_id, account_id) ON DELETE CASCADE"),
    }
    assert not required - constraints, f"Missing migration constraints: {sorted(required - constraints)}"


def test_two_independent_sessions_only_one_consumes_same_confirmation(monkeypatch):
    url = _test_engine_url()
    from src.services import creator_experiments

    monkeypatch.delenv("PGSERVICE", raising=False)
    monkeypatch.setenv("CREATOR_CONFIRMATION_HMAC_KEY", uuid4().hex + uuid4().hex)
    engine = create_engine(url, pool_size=2, max_overflow=0, hide_parameters=True, connect_args={
        "hostaddr": url.host, "connect_timeout": 5,
        "options": "-c search_path=public -c statement_timeout=15000",
    })
    uid = None
    try:
        sessions = sessionmaker(bind=engine)
        suffix = uuid4().hex
        username = "cc_test_" + suffix
        idea = "concurrent confirmation " + suffix
        with sessions.begin() as db:
            _check_migrations(db, url.database)
            uid = db.execute(text("""
                INSERT INTO users(username, password_hash)
                VALUES (:username, 'test-only') RETURNING id
            """), {"username": username}).scalar_one()
            account_id = db.execute(text("""
                INSERT INTO creator_accounts(user_id, platform, platform_account_id, display_name)
                VALUES (:uid, 'bilibili', :platform_id, 'Concurrency test') RETURNING id
            """), {"uid": uid, "platform_id": "test-" + suffix}).scalar_one()
            token = creator_experiments.issue_conflict_confirmation(
                db, uid, account_id, 1, idea, "isolated concurrency test"
            )

        barrier = Barrier(2)

        def consume_once():
            with sessions.begin() as db:
                pid = db.execute(text("SELECT pg_backend_pid()")).scalar_one()
                barrier.wait(timeout=15)
                try:
                    result = creator_experiments.consume_conflict_confirmation(
                        db, token, uid, account_id, 1, idea
                    )
                except creator_experiments.ConfirmationError:
                    return pid, "ConfirmationError", None
                return pid, "success", result["token_id"]

        with ThreadPoolExecutor(max_workers=2) as executor:
            futures = [executor.submit(consume_once) for _ in range(2)]
            outcomes = [future.result() for future in futures]

        pids = [pid for pid, _, _ in outcomes]
        assert pids[0] != pids[1], "Expected two independent PostgreSQL backends"
        statuses = sorted(status for _, status, _ in outcomes)
        assert statuses == ["ConfirmationError", "success"]
        token_id = next(value for _, status, value in outcomes if status == "success")
        with sessions() as db:
            rows = db.execute(text("""
                SELECT user_id, account_id, consumed_at IS NOT NULL
                FROM creator_experiment_confirmations WHERE token_id = :token_id
            """), {"token_id": token_id}).all()
            assert rows == [(uid, account_id, True)]
        print(f"backend PIDs={pids}, outcomes={statuses}, persisted claims={len(rows)}")
    except OperationalError:
        pytest.fail("PostgreSQL operation failed on the disposable database", pytrace=False)
    finally:
        try:
            if uid is not None:
                with sessions.begin() as db:
                    db.execute(text("DELETE FROM users WHERE id=:uid AND username=:username"),
                               {"uid": uid, "username": username})
        finally:
            engine.dispose()
