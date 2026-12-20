"""Task 9B image workstream isolated tests. Invoked only by the creator verifier."""
import json
import os
from uuid import uuid4


def _ensure_fernet_key():
    """Set a test Fernet key if none is configured."""
    if not os.getenv('CREATOR_IMAGE_FERNET_KEY'):
        from cryptography.fernet import Fernet
        os.environ['CREATOR_IMAGE_FERNET_KEY'] = Fernet.generate_key().decode('utf-8')
    # Reset the module-level cache so it picks up the new key
    import src.services.image_credentials as ic
    ic._fernet = None


def _isolated_database():
    if os.getenv('BOMBO_TEST_PGLITE') != '1' or not os.getenv('DATABASE_URL', '').startswith('postgresql://postgres@127.0.0.1:'):
        raise SystemExit('Use node bombo-friend/verify/creator.mjs')
    from src.utils.database import Database
    return Database.get_session_factory()


def check_image_storage():
    _ensure_fernet_key()
    from sqlalchemy import inspect, text
    from fastapi import HTTPException

    factory = _isolated_database()
    with factory() as db:
        required = {
            'user_api_credentials',
            'creator_image_sessions',
            'creator_image_tasks',
            'creator_image_assets',
            'publication_image_links',
        }
        missing = required - set(inspect(db.connection()).get_table_names())
        assert not missing, f'image migration missing tables: {sorted(missing)}'

        # Seed: two users, each with a creator account, a strategy, a draft version
        users = db.execute(text("INSERT INTO users(username) VALUES (:a),(:b) RETURNING id"),
                           {"a": f"img-a-{uuid4()}", "b": f"img-b-{uuid4()}"})
        user_a, user_b = users.scalars().all()
        accounts = db.execute(text("""
            INSERT INTO creator_accounts(user_id,platform,platform_account_id,display_name)
            VALUES (:a,'xiaohongshu',:pa,'A'),(:b,'xiaohongshu',:pb,'B') RETURNING id
        """), {"a": user_a, "b": user_b, "pa": str(uuid4()), "pb": str(uuid4())}).scalars().all()
        aid, bid = accounts
        for u, a in [(user_a, aid), (user_b, bid)]:
            db.execute(text("INSERT INTO account_strategies(account_id,strategy_version,strategy) VALUES (:aid,1,'{}'::jsonb)"), {"aid": a})
        session_a = db.execute(text("""
            INSERT INTO creator_draft_sessions(user_id,account_id,idea) VALUES (:u,:aid,'img idea') RETURNING id
        """), {"u": user_a, "aid": aid}).scalar_one()
        # Create an agent_original first (required parent for user versions)
        agent_version_a = db.execute(text("""
            INSERT INTO creator_draft_versions(user_id,session_id,source,title,body,hashtags)
            VALUES (:u,:sid,'agent_original','Agent T','Agent B','[]'::jsonb) RETURNING id
        """), {"u": user_a, "sid": session_a}).scalar_one()
        version_a = db.execute(text("""
            INSERT INTO creator_draft_versions(user_id,session_id,source,title,body,hashtags,parent_version_id)
            VALUES (:u,:sid,'user','T','B','[]'::jsonb,:parent) RETURNING id
        """), {"u": user_a, "sid": session_a, "parent": agent_version_a}).scalar_one()

        # --- user_api_credentials Fernet round-trip ---
        from src.services.image_credentials import save_credentials, get_credentials, list_providers
        save_credentials(db, user_id=user_a, provider='openai', api_key='sk-test-key', model_id='gpt-image-1')
        creds = get_credentials(db, user_id=user_a, provider='openai')
        assert creds['api_key'] == 'sk-test-key', 'Fernet round-trip must return original key'
        assert creds['model_id'] == 'gpt-image-1'
        # Cross-user: user_b must not read user_a's credentials
        try:
            get_credentials(db, user_id=user_b, provider='openai')
            raise AssertionError('cross-user credentials must not leak')
        except HTTPException as e:
            assert e.status_code == 404
        # List providers returns no key material
        provs = list_providers(db, user_id=user_a)
        assert {'provider': 'openai', 'model_id': 'gpt-image-1'} in provs
        assert all('api_key' not in p for p in provs)

        # --- creator_image_sessions ownership ---
        from src.services.creator_images import create_image_session, get_image_session, add_reference_image

        sess = create_image_session(db, user_id=user_a, draft_version_id=version_a,
                                    aspect_ratio='3:4', image_count=3, provider='openai')
        assert sess['id'] is not None
        # Cross-user read must 404
        try:
            get_image_session(db, user_id=user_b, session_id=sess['id'])
            raise AssertionError('cross-user image session must be hidden')
        except HTTPException as e:
            assert e.status_code == 404

        # --- creator_image_assets reference upload (fake storage key) ---
        add_reference_image(db, user_id=user_a, image_session_id=sess['id'],
                            storage_key=f'test/{uuid4()}', mime_type='image/jpeg',
                            byte_size=1024, ref_index=1)
        # Archived session blocks reference image deletion
        db.execute(text("UPDATE creator_draft_sessions SET state='archived' WHERE id=:id"), {"id": session_a})
        # (Archived check enforced in Task 2; here just verify asset was written)
        assets = db.execute(text("""
            SELECT id FROM creator_image_assets
            WHERE user_id=:u AND image_session_id=:sid AND asset_type='reference'
        """), {"u": user_a, "sid": sess['id']}).scalars().all()
        assert len(assets) == 1

        # --- creator_image_tasks unique client_task_id ---
        from src.services.creator_images import create_image_task, get_image_task
        task, just_created = create_image_task(db, user_id=user_a, image_session_id=sess['id'],
                                                client_task_id=uuid4(),
                                                prompt_set=[{"prompt": "p1", "ref_index": 1}])
        assert task['status'] == 'running' and just_created is True
        from src.services.creator_images import complete_image_task
        complete_image_task(db, task_id=task['id'], user_id=user_a, asset_ids=[11, 12])
        assert get_image_task(db, user_id=user_a, client_task_id=task['client_task_id'])['generated_asset_ids'] == [11, 12]
        # Replay same client_task_id: returns existing, just_created=False, no duplicate
        replayed, replay_created = create_image_task(db, user_id=user_a, image_session_id=sess['id'],
                                                     client_task_id=task['client_task_id'],
                                                     prompt_set=[{"prompt": "p1", "ref_index": 1}])
        assert replayed['id'] == task['id'] and replay_created is False
        # Multi-provider test (F1 fix: PK is now composite (user_id, provider))
        save_credentials(db, user_id=user_a, provider='stability', api_key='sk-stability', model_id='stable-fast')
        provs2 = list_providers(db, user_id=user_a)
        assert len(provs2) == 2, 'user must be able to save multiple provider credentials'

    print('Task 9B image schema, credentials, sessions, and task idempotency OK')


def check_image_api(client):
    from unittest.mock import patch
    import importlib
    router = importlib.import_module('src.api.creator_router')
    objects = {}
    class Store:
        fail_after = None
        puts = 0
        def put(self, key, data, mime):
            self.puts += 1
            if self.fail_after is not None and self.puts > self.fail_after:
                raise OSError('synthetic outage')
            objects[key] = data
        def get(self, key):
            return objects[key]
        def delete(self, key):
            objects.pop(key, None)
        def presigned_get_url(self, key, expiry_seconds=300):
            return f'https://minio.invalid/{key}?ttl={expiry_seconds}'
    store = Store()
    with patch.object(router, 'image_store', return_value=store, create=True):
        _check_image_api(client, store, objects)


def _check_image_api(client, store, objects):
    """API-level checks for image sessions and credentials routes."""
    _ensure_fernet_key()
    from sqlalchemy import text
    from src.api.creator_router import current_user
    import src.api.creator_router as router
    from src.utils.database import Database
    from uuid import uuid4

    # Create account + draft version for the test user
    acct = client.post('/api/creator/accounts', json={'platform': 'xiaohongshu',
                                                        'platform_account_id': str(uuid4()),
                                                        'display_name': 'Img API'}).json()['account']
    aid = acct['id']
    with Database.get_session() as db:
        db.execute(text("INSERT INTO account_strategies(account_id,strategy_version,strategy) VALUES (:aid,1,'{}'::jsonb)"), {"aid": aid})
        dsid = db.execute(text("""
            INSERT INTO creator_draft_sessions(user_id,account_id,idea)
            VALUES (1,:aid,'img api idea') RETURNING id
        """), {"aid": aid}).scalar_one()
        agent_vid = db.execute(text("""
            INSERT INTO creator_draft_versions(user_id,session_id,source,title,body,hashtags)
            VALUES (1,:sid,'agent_original','AT','AB','[]'::jsonb) RETURNING id
        """), {"sid": dsid}).scalar_one()
        version_id = db.execute(text("""
            INSERT INTO creator_draft_versions(user_id,session_id,source,title,body,hashtags,parent_version_id)
            VALUES (1,:sid,'user','T','B','[]'::jsonb,:parent) RETURNING id
        """), {"sid": dsid, "parent": agent_vid}).scalar_one()

    # --- API credentials routes ---
    put = client.put('/api/creator/settings/api-credentials',
                      json={'provider': 'openai', 'api_key': 'sk-api-test', 'model_id': 'gpt-image-1'})
    assert put.status_code == 200, put.text
    got = client.get('/api/creator/settings/api-credentials').json()
    assert any(p['provider'] == 'openai' and p['model_id'] == 'gpt-image-1' for p in got.get('credentials', []))
    assert all('api_key' not in p for p in got.get('credentials', []))

    # --- Image session creation + cross-user 404 ---
    too_many = client.post('/api/creator/image-sessions', json={
        'draft_version_id': version_id, 'aspect_ratio': '1:1', 'image_count': 5, 'provider': 'openai'})
    assert too_many.status_code == 422
    sess_resp = client.post('/api/creator/image-sessions', json={
        'draft_version_id': version_id, 'aspect_ratio': '1:1', 'image_count': 2, 'provider': 'openai'})
    assert sess_resp.status_code == 200, sess_resp.text
    sid = sess_resp.json()['session']['id']
    detail = client.get(f'/api/creator/image-sessions/{sid}')
    assert detail.status_code == 200 and detail.json()['session']['aspect_ratio'] == '1:1'

    # Switch to user B: their request for user A's session must 404
    override = client.app.dependency_overrides[current_user]
    with Database.get_session() as db:
        user_b = db.execute(text("INSERT INTO users(username) VALUES (:n) RETURNING id"),
                            {"n": f"img-api-b-{uuid4()}"})
        b_id = user_b.scalar_one()
    client.app.dependency_overrides[current_user] = lambda: b_id
    assert client.get(f'/api/creator/image-sessions/{sid}').status_code == 404
    client.app.dependency_overrides[current_user] = override

    # --- Reference image upload (MIME signature check) ---
    import io
    # Valid JPEG header
    jpeg_bytes = b'\xff\xd8\xff\xe0' + b'\x00' * 100
    resp = client.post(f'/api/creator/image-sessions/{sid}/reference-images',
                       files={'files': ('ref1.jpg', io.BytesIO(jpeg_bytes), 'image/jpeg')})
    assert resp.status_code == 200, resp.text
    assets = resp.json()
    assert len(assets['assets']) == 1 and assets['assets'][0]['asset_type'] == 'reference'
    asset_id = assets['assets'][0]['id']

    path = f'/api/creator/image-assets/{asset_id}/content'
    assert list(objects.values()) == [jpeg_bytes], 'upload must store the original bytes'
    assert client.get(path).content == jpeg_bytes
    assert 'storage_key' not in client.get(f'/api/creator/image-sessions/{sid}').text
    client.app.dependency_overrides[current_user] = lambda: b_id
    assert client.get(path).status_code == 404
    client.app.dependency_overrides[current_user] = override
    # Non-image MIME rejected
    bad_bytes = b'not-an-image-at-all'
    resp2 = client.post(f'/api/creator/image-sessions/{sid}/reference-images',
                        files={'files': ('bad.txt', io.BytesIO(bad_bytes), 'image/jpeg')})
    assert resp2.status_code == 422

    # Delete a reference image (allowed in active session)
    del_resp = client.delete(f'/api/creator/image-assets/{asset_id}')
    assert del_resp.status_code == 200, del_resp.text
    assert not objects and client.get(path).status_code == 404
    upload = f'/api/creator/image-sessions/{sid}/reference-images'
    pair = [('files', ('img.jpg', jpeg_bytes, 'image/jpeg'))] * 2
    store.fail_after = store.puts + 1
    assert client.post(upload, files=pair).status_code == 503
    store.fail_after = None
    assert not objects and not client.get(f'/api/creator/image-sessions/{sid}').json()['assets']
    assert client.post(upload, files=pair * 2).status_code == 422
    assert client.post(upload, files={'files': ('big.jpg', jpeg_bytes + bytes(10*1024*1024))}).status_code == 422
    assert not objects
    # After delete, only generated assets remain (none yet), session still readable
    assert client.get(f'/api/creator/image-sessions/{sid}').status_code == 200

    # Generation passes an authenticated request and short-lived reference URLs; replays do not dispatch twice.
    ref_again = client.post(upload, files=[
        ('files', ('ref-1.jpg', io.BytesIO(jpeg_bytes), 'image/jpeg')),
        ('files', ('ref-2.jpg', io.BytesIO(jpeg_bytes), 'image/jpeg')),
    ])
    assert ref_again.status_code == 200
    import asyncio
    import base64
    import time
    from unittest.mock import patch
    from threading import Event
    entered, release = Event(), Event()
    sent = []
    class Response:
        status_code = 200
        def json(self): return {'images': [base64.b64encode(b'generated-jpeg-1').decode('ascii'), base64.b64encode(b'generated-jpeg-2').decode('ascii')]}
    class AsyncClient:
        def __init__(self, **kwargs): sent.append(('client', kwargs))
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def post(self, url, json, headers):
            sent.append({'url': str(url), 'has_bearer': headers.get('Authorization') == 'Bearer isolated-image-user-token', 'reference_count': len(json.get('referenceImageUrls', [])), 'provider': json.get('provider')})
            entered.set()
            assert await asyncio.to_thread(release.wait, 5), 'test provider was not released'
            return Response()
    client.headers.update({'Authorization': 'Bearer isolated-image-user-token'})
    old_node_url = os.environ.pop('CREATOR_AGENT_URL', None)
    os.environ['CREATOR_SERVICE_SECRET'] = 'isolated-image-service-secret'
    with patch.object(router.httpx, 'AsyncClient', AsyncClient):
        task_id = str(uuid4())
        second_task_id = str(uuid4())
        first = client.post(f'/api/creator/image-sessions/{sid}/generate', json={
            'client_task_id': task_id, 'prompts': ['第一张描述', '第二张描述']})
        assert first.status_code == 200, first.text
        active_task = client.get(f'/api/creator/image-sessions/{sid}/tasks/active')
        assert active_task.status_code == 200 and active_task.json()['task']['client_task_id'] == task_id
        client.app.dependency_overrides[current_user] = lambda: b_id
        assert client.get(f'/api/creator/image-sessions/{sid}/tasks/active').json() == {'task': None}
        client.app.dependency_overrides[current_user] = override
        endpoint = f'/api/creator/image-sessions/{sid}/generate'
        try:
            assert entered.wait(3), 'generation did not reach the isolated provider'
            concurrent = client.post(endpoint, json={
                'client_task_id': second_task_id, 'prompts': ['第一张描述', '第二张描述']})
            assert concurrent.status_code == 200
            assert concurrent.json()['task_id'] == task_id
            conflict = client.post(endpoint, json={'client_task_id': str(uuid4()), 'prompts': ['不同描述', '第二张描述']})
            assert conflict.status_code == 409, 'must not attach different prompts to a running task'
        finally:
            release.set()
        for _ in range(100):
            status = client.get(f'/api/creator/image-sessions/{sid}/tasks/{task_id}').json()['status']
            if status != 'running': break
            time.sleep(.01)
        assert status == 'complete', (client.get(f'/api/creator/image-sessions/{sid}/tasks/{task_id}').text, sent)
        sent_requests = [x for x in sent if isinstance(x, dict)]
        assert len(sent_requests) == 1
        assert sent_requests[0]['has_bearer']
        assert sent_requests[0]['url'] == 'http://127.0.0.1:8765/internal/generate-images'
        assert sent_requests[0]['reference_count'] == 2
        assert sent_requests[0]['provider'] == 'openai'
        generated_assets = [data for key, data in objects.items() if '/generated/' in key]
        assert generated_assets == [b'generated-jpeg-1', b'generated-jpeg-2'], 'generated image bytes must be saved to private object storage'
        before_failed_regeneration = {key: value for key, value in objects.items() if '/generated/' in key}
        store.fail_after = store.puts
        failed_regeneration = client.post(endpoint, json={'client_task_id': str(uuid4()), 'prompts': ['第一张描述', '第二张描述']})
        assert failed_regeneration.status_code == 200
        failed_id = failed_regeneration.json()['task_id']
        for _ in range(100):
            failed_state = client.get(f'/api/creator/image-sessions/{sid}/tasks/{failed_id}').json()
            if failed_state['status'] != 'running': break
            time.sleep(.01)
        assert failed_state['status'] == 'failed'
        assert {key: value for key, value in objects.items() if '/generated/' in key} == before_failed_regeneration
        store.fail_after = None
        # A prior final asset may already be published; regenerating the base images must not delete it.
        preserved_final_key = f'1/{sid}/final/published-before-regeneration.jpg'
        objects[preserved_final_key] = b'published-final'
        with Database.get_session() as db:
            db.execute(text("""
                INSERT INTO creator_image_assets(user_id, image_session_id, asset_type, storage_key, mime_type, byte_size, ref_index)
                VALUES (:uid, :sid, 'final', :key, 'image/jpeg', :size, 1)
            """), {'uid': 1, 'sid': sid, 'key': preserved_final_key, 'size': len(objects[preserved_final_key])})
        replay = client.post(f'/api/creator/image-sessions/{sid}/generate', json={
            'client_task_id': task_id, 'prompts': ['第一张描述', '第二张描述']})
        assert replay.status_code == 200
        changed = client.post(endpoint, json={'client_task_id': task_id, 'prompts': ['另一张', '第二张描述']})
        assert changed.status_code == 409
        refreshed = client.post(endpoint, json={'client_task_id': str(uuid4()), 'prompts': ['第一张描述', '第二张描述']})
        assert refreshed.status_code == 200, refreshed.text
        assert refreshed.json()['task_id'] != task_id, refreshed.text
        refreshed_id = refreshed.json()['task_id']
        for _ in range(100):
            if client.get(f'/api/creator/image-sessions/{sid}/tasks/{refreshed_id}').json()['status'] != 'running': break
            time.sleep(.01)
        refreshed_state = client.get(f'/api/creator/image-sessions/{sid}/tasks/{refreshed_id}').json()
        assert refreshed_state['status'] == 'complete', refreshed_state
        new_task = client.post(endpoint, json={'client_task_id': str(uuid4()), 'prompts': ['另一张', '第二张描述']})
        assert new_task.status_code == 200
        new_id = new_task.json()['task_id']
        for _ in range(100):
            if client.get(f'/api/creator/image-sessions/{sid}/tasks/{new_id}').json()['status'] != 'running': break
            time.sleep(.01)
        new_state = client.get(f'/api/creator/image-sessions/{sid}/tasks/{new_id}').json()
        assert new_state['status'] == 'complete', new_state
        assert objects[preserved_final_key] == b'published-final'
        assert len([x for x in sent if isinstance(x, dict)]) == 4
        with Database.get_session() as db:
            db.execute(text("DELETE FROM creator_image_assets WHERE user_id=1 AND image_session_id=:sid AND asset_type='final'"), {'sid': sid})
        objects.pop(preserved_final_key, None)
    # Final upload is stored as final assets; export contains final assets only and is ordered by ref_index.
    final_a = b'\xff\xd8\xff\xe0final-a'
    final_b = b'\xff\xd8\xff\xe0final-b'
    upload_final = f'/api/creator/image-sessions/{sid}/upload-final'
    before_final = client.get(f'/api/creator/image-sessions/{sid}')
    assert any(a['asset_type'] == 'generated' for a in before_final.json()['assets']), before_final.text
    final_resp = client.post(upload_final, files=[
        ('files', ('image-2.jpg', final_b, 'image/jpeg')),
        ('files', ('image-1.jpg', final_a, 'image/jpeg')),
    ])
    assert final_resp.status_code == 200, final_resp.text
    assert [a['asset_type'] for a in final_resp.json()['assets']] == ['final', 'final']
    assert [a['ref_index'] for a in final_resp.json()['assets']] == [2, 1], final_resp.text
    exported = client.get(f'/api/creator/image-sessions/{sid}/export')
    assert exported.status_code == 200 and exported.headers['content-type'].startswith('application/zip')
    import zipfile
    from io import BytesIO
    with zipfile.ZipFile(BytesIO(exported.content)) as archive:
        assert archive.namelist() == ['image-1.jpg', 'image-2.jpg']
        assert archive.read('image-1.jpg') == final_a and archive.read('image-2.jpg') == final_b, [archive.read(name) for name in archive.namelist()]
    # Cross-user delete must 404
    client.app.dependency_overrides[current_user] = lambda: b_id
    # Re-upload for user B would need B's own session; instead test 404 on A's asset
    with Database.get_session() as db:
        pass  # asset already deleted; re-upload one for delete-by-wrong-user test
    client.app.dependency_overrides[current_user] = override
    existing_asset = client.get(f'/api/creator/image-sessions/{sid}').json()['assets']
    asset2_id = next(a['id'] for a in existing_asset if a['asset_type'] == 'reference')
    client.app.dependency_overrides[current_user] = lambda: b_id
    assert client.delete(f'/api/creator/image-assets/{asset2_id}').status_code == 404
    client.app.dependency_overrides[current_user] = override

    # Publication image links are owner scoped, idempotent, and visible in publication summaries.
    publication = client.post('/api/creator/publications', json={
        'account_id': aid, 'published_at': '2026-01-01T00:00:00Z', 'title': '图文发布'})
    assert publication.status_code == 200, publication.text
    publication_id = publication.json()['publication']['id']
    observation_url = f'/api/creator/publications/{publication_id}/feedback-observations'
    observation_body = {'occurred_at': '2026-01-01T01:00:00Z', 'window_hours': 24, 'metrics': {'views': 100, 'favorites': None}, 'source': 'manual', 'source_record_hash': str(uuid4())}
    first_observation = client.post(observation_url, json=observation_body)
    assert first_observation.status_code == 200, first_observation.text
    first_observation_id = first_observation.json()['observation']['id']
    replay_observation = client.post(observation_url, json=observation_body)
    assert replay_observation.status_code == 200 and replay_observation.json()['observation']['id'] == first_observation_id
    collision = client.post(observation_url, json={**observation_body, 'metrics': {'views': 999}})
    assert collision.status_code == 409
    revision_body = {**observation_body, 'occurred_at': '2026-01-02T01:00:00Z', 'metrics': {'views': 130}, 'source_record_hash': str(uuid4()), 'revision_of_id': first_observation_id, 'revision_reason': '平台更正'}
    revision = client.post(observation_url, json=revision_body)
    assert revision.status_code == 200, revision.text
    assert revision.json()['observation']['revision_of_id'] == first_observation_id
    listed_observations = client.get(observation_url).json()['observations']
    assert len(listed_observations) == 2
    as_of = client.get(observation_url, params={'as_of': first_observation.json()['observation']['recorded_at']})
    assert [row['id'] for row in as_of.json()['observations']] == [first_observation_id]
    source_url = f'/api/creator/publications/{publication_id}/source'
    good_source = {'draft_version_id': version_id, 'image_session_id': sid}
    source_link = client.put(source_url, json=good_source)
    assert source_link.status_code == 200, source_link.text
    assert source_link.json()['source']['draft_version_id'] == version_id
    assert source_link.json()['source']['image_session_id'] == sid
    replay_source = client.put(source_url, json=good_source)
    assert replay_source.status_code == 200 and replay_source.json()['source']['id'] == source_link.json()['source']['id']
    assert client.get(source_url).json()['source']['draft_version_id'] == version_id
    # Agent originals and user drafts from other sessions/accounts cannot be linked.
    with Database.get_session() as db:
        agent_original_id = db.execute(text("SELECT id FROM creator_draft_versions WHERE session_id=:sid AND source='agent_original'"), {'sid': dsid}).scalar_one()
    assert client.put(source_url, json={'draft_version_id': agent_original_id}).status_code in (404, 422)
    assert client.put(source_url, json={'draft_version_id': version_id, 'image_session_id': sid + 999999}).status_code == 404
    with Database.get_session() as db:
        later_version_id = db.execute(text("""
            INSERT INTO creator_draft_versions(user_id,session_id,source,title,body,hashtags,parent_version_id)
            VALUES (1,:sid,'user','后续编辑','后续修改不应改变发布来源','[]'::jsonb,:parent) RETURNING id
        """), {'sid': dsid, 'parent': version_id}).scalar_one()
    assert client.put(source_url, json={'draft_version_id': later_version_id}).status_code == 409
    other_account_publication = client.post('/api/creator/publications', json={
        'account_id': aid, 'published_at': '2026-01-02T00:00:00Z', 'title': '无来源发布'})
    assert other_account_publication.status_code == 200
    other_pub_id = other_account_publication.json()['publication']['id']
    other_url = f'/api/creator/publications/{other_pub_id}/source'
    assert client.get(other_url).json()['source'] is None
    mismatch = client.put(other_url, json={'draft_version_id': later_version_id, 'image_session_id': sid})
    assert mismatch.status_code == 422, mismatch.text
    assert client.get(other_url).json()['source'] is None
    assert client.get(source_url).json()['source']['draft_version_id'] == version_id
    # A writing version belonging to a different account is rejected.
    foreign_account = client.post('/api/creator/accounts', json={'platform': 'xiaohongshu',
        'platform_account_id': str(uuid4()), 'display_name': 'Other account'}).json()['account']['id']
    with Database.get_session() as db:
        db.execute(text("INSERT INTO account_strategies(account_id,strategy_version,strategy) VALUES (:aid,1,'{}'::jsonb)"), {'aid': foreign_account})
        foreign_session = db.execute(text("INSERT INTO creator_draft_sessions(user_id,account_id,idea) VALUES (1,:aid,'foreign') RETURNING id"), {'aid': foreign_account}).scalar_one()
        foreign_original = db.execute(text("INSERT INTO creator_draft_versions(user_id,session_id,source,title,body,hashtags) VALUES (1,:sid,'agent_original','T','B','[]'::jsonb) RETURNING id"), {'sid': foreign_session}).scalar_one()
        foreign_version = db.execute(text("INSERT INTO creator_draft_versions(user_id,session_id,source,title,body,hashtags,parent_version_id) VALUES (1,:sid,'user','T','B','[]'::jsonb,:parent) RETURNING id"), {'sid': foreign_session, 'parent': foreign_original}).scalar_one()
    assert client.put(other_url, json={'draft_version_id': foreign_version}).status_code == 404
    first_source = client.put(other_url, json=good_source).json()['source']
    correction = {'draft_version_id': later_version_id, 'supersedes_id': first_source['id'], 'correction_reason': '实际使用后续稿件'}
    assert client.put(other_url, json=dict(correction, correction_reason='  ')).status_code == 422
    corrected = client.put(other_url, json=correction).json()['source']
    assert corrected['supersedes_id'] == first_source['id']
    assert client.put(other_url, json=correction).json()['source']['id'] == corrected['id']
    assert client.put(other_url, json={'draft_version_id': version_id, 'image_session_id': sid}).status_code == 409
    assert client.get(other_url).json()['source']['draft_version_id'] == later_version_id
    assert client.get(other_url, params={'decision_at': first_source['recorded_at']}).json()['source']['id'] == first_source['id']
    client.app.dependency_overrides[current_user] = lambda: b_id
    assert client.get(source_url).status_code == 404
    assert client.put(source_url, json=good_source).status_code == 404
    client.app.dependency_overrides[current_user] = override
    link_url = f'/api/creator/publications/{publication_id}/image-links'
    linked = client.post(link_url, json={'image_session_id': sid})
    assert linked.status_code == 200, linked.text
    assert client.post(link_url, json={'image_session_id': sid}).status_code == 200
    listed = next(p for p in client.get(f'/api/creator/publications?account_id={aid}').json()['publications']
                  if p['id'] == publication_id)
    assert listed['image_sessions'] == [{'image_session_id': sid, 'aspect_ratio': '1:1', 'image_count': 2}]
    client.app.dependency_overrides[current_user] = lambda: b_id
    assert client.post(link_url, json={'image_session_id': sid}).status_code == 404
    client.app.dependency_overrides[current_user] = override

    print('Task 9B image API auth boundary tests OK')
