"""Route concurrency tests. Only run against a disposable, guarded local PostgreSQL DB."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker

from scripts.test_creator_concurrency import _check_migrations, _test_engine_url


@pytest.mark.parametrize('same_experiment', [True, False])
def test_concurrent_publication_links(monkeypatch, same_experiment):
    url = _test_engine_url()
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api import creator_router as router
    from src.utils.database import Database

    engine = create_engine(url, pool_size=4, max_overflow=0, hide_parameters=True,
                           connect_args={'hostaddr': url.host, 'connect_timeout': 5,
                                         'options': '-c statement_timeout=15000'})
    sessions = sessionmaker(bind=engine)
    monkeypatch.setattr(Database, '_engine', engine)
    monkeypatch.setattr(Database, '_session_factory', sessions)
    uid = None
    try:
        with sessions.begin() as db:
            _check_migrations(db, url.database)
            uid = db.execute(text("INSERT INTO users(username,password_hash) VALUES (:name,'test-only') RETURNING id"),
                             {'name': 'link_' + uuid4().hex}).scalar_one()
            aid = db.execute(text("""INSERT INTO creator_accounts(user_id,platform,platform_account_id,display_name)
                VALUES (:uid,'bilibili',:platform_id,'Link concurrency') RETURNING id"""),
                {'uid': uid, 'platform_id': uuid4().hex}).scalar_one()
            experiment_ids = [db.execute(text("""INSERT INTO creator_experiments
                (account_id,user_id,strategy_version,objective,original_idea,conflict_reason,
                 conflict_assessment,user_confirmed_at,generated_topics)
                VALUES (:aid,:uid,1,'reach','test idea','test conflict',
                        '{"classification":"serious"}',CURRENT_TIMESTAMP,'{}') RETURNING id"""),
                {'aid': aid, 'uid': uid}).scalar_one() for _ in range(2)]
            publication_id = db.execute(text("""INSERT INTO content_publications
                (account_id,user_id,platform,title,published_at,objective,content_features)
                VALUES (:aid,:uid,'bilibili','concurrent publication',CURRENT_TIMESTAMP,'reach','{}') RETURNING id"""),
                {'aid': aid, 'uid': uid}).scalar_one()

        app = FastAPI()
        app.include_router(router.creator_router)
        app.dependency_overrides[router.current_user] = lambda: uid
        original = router.experiments.link_experiment_publication
        barrier = Barrier(2)
        backend_pids = []

        def synchronized_link(db, **kwargs):
            backend_pids.append(db.scalar(text('SELECT pg_backend_pid()')))
            barrier.wait(timeout=10)
            return original(db, **kwargs)

        monkeypatch.setattr(router.experiments, 'link_experiment_publication', synchronized_link)

        def link(index):
            eid = experiment_ids[0 if same_experiment else index]
            with TestClient(app) as client:
                response = client.post(f'/api/creator/publications/{publication_id}/positioning-experiment',
                                       json={'experiment_id': eid})
            return eid, response

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(link, range(2)))
        assert len(set(backend_pids)) == 2, backend_pids
        statuses = sorted(response.status_code for _, response in results)
        assert statuses == ([200, 200] if same_experiment else [200, 409])
        winner = next(eid for eid, response in results if response.status_code == 200)
        assert all(response.json()['publication']['positioning_experiment_id'] == winner
                   for _, response in results if response.status_code == 200)
        with sessions() as db:
            assert db.scalar(text('SELECT positioning_experiment_id FROM content_publications WHERE id=:id'),
                             {'id': publication_id}) == winner
        print(f'same_experiment={same_experiment}, independent backends={backend_pids}, statuses={statuses}')
    finally:
        try:
            if uid is not None:
                with sessions.begin() as db:
                    db.execute(text('DELETE FROM content_publications WHERE user_id=:uid'), {'uid': uid})
                    db.execute(text('DELETE FROM users WHERE id=:uid'), {'uid': uid})
        finally:
            engine.dispose()
