"""Task 9A persistence/API checks; invoked only by the isolated creator verifier."""
import json
import os


def _isolated_database():
    if os.getenv('BOMBO_TEST_PGLITE') != '1' or not os.getenv('DATABASE_URL', '').startswith('postgresql://postgres@127.0.0.1:'):
        raise SystemExit('Use node bombo-friend/verify/creator.mjs')
    from src.utils.database import Database
    return Database.get_session_factory()


def check_copywriting_storage():
    from sqlalchemy import inspect, text
    from sqlalchemy.exc import IntegrityError
    from fastapi import HTTPException
    from src.services.creator_copywriting import (
        add_draft_message, create_draft_original, create_draft_session,
        get_owned_skill, get_private_skill, list_skills, save_draft_version,
    )
    from uuid import uuid4

    factory = _isolated_database()
    with factory() as db:
        required = {'creator_writing_skills', 'creator_draft_sessions', 'creator_draft_messages', 'creator_draft_versions'}
        missing = required - set(inspect(db.connection()).get_table_names())
        assert not missing, f'copywriting migration missing tables: {sorted(missing)}'
        users = db.execute(text("INSERT INTO users(username) VALUES (:a),(:b) RETURNING id"),
                           {"a": f"copy-a-{uuid4()}", "b": f"copy-b-{uuid4()}"}).scalars().all()
        owner, other = users
        accounts = db.execute(text("""
            INSERT INTO creator_accounts(user_id,platform,platform_account_id,display_name)
            VALUES (:owner,'xiaohongshu',:a,'Owner'),(:other,'xiaohongshu',:b,'Other') RETURNING id
        """), {"owner": owner, "other": other, "a": str(uuid4()), "b": str(uuid4())}).scalars().all()
        owner_account, other_account = accounts
        builtin = db.execute(text("""
            INSERT INTO creator_writing_skills(name,description,instruction)
            VALUES ('Built-in copy test','Shared','Shared safe writing constraints') RETURNING id
        """)).scalar_one()
        private = db.execute(text("""
            INSERT INTO creator_writing_skills(owner_user_id,owner_scope,name,description,instruction)
            VALUES (:uid,:uid,'Private copy test','Private','Use a four-part story arc') RETURNING id
        """), {"uid": owner}).scalar_one()
        owner_skills, other_skills = list_skills(db, owner), list_skills(db, other)
        assert {item['id'] for item in owner_skills} >= {builtin, private}
        assert private not in {item['id'] for item in other_skills}
        assert {item['id'] for item in other_skills} == {item['id'] for item in owner_skills if item['owner_user_id'] is None}
        for statement in ["UPDATE creator_writing_skills SET instruction='modified' WHERE id=:id"]:
            try:
                with db.begin_nested():
                    db.execute(text(statement), {"id": builtin})
            except Exception:
                pass
            else:
                raise AssertionError('built-in writing skills must be immutable')
        try:
            get_private_skill(db, other, private)
        except HTTPException as exc:
            assert exc.status_code == 404 and exc.detail == '写作 Skill 不存在'
        else:
            raise AssertionError('another user must not read a private skill')
        assert get_owned_skill(db, other, builtin)['owner_user_id'] is None
        session = create_draft_session(db, user_id=owner, account_id=owner_account,
                                       idea='A synthetic copywriting idea', skill_id=private)
        try:
            create_draft_session(db, user_id=other, account_id=other_account,
                                 idea='Cannot select the foreign private skill', skill_id=private)
        except HTTPException as exc:
            assert exc.status_code == 404
        else:
            raise AssertionError('another user must not attach a private skill')
        turn = uuid4()
        add_draft_message(db, user_id=owner, session_id=session['id'], client_turn_id=turn,
                          role='user', message='First isolated test message', state='complete')
        from sqlalchemy.exc import IntegrityError
        try:
            with db.begin_nested():
                add_draft_message(db, user_id=owner, session_id=session['id'], client_turn_id=turn,
                                  role='user', message='Duplicate request', state='complete')
        except IntegrityError:
            pass
        else:
            raise AssertionError('client turn id must be unique per user session')
        try:
            add_draft_message(db, user_id=owner, session_id=session['id'], client_turn_id=uuid4(),
                              role='user', message='x' * 4001, state='complete')
        except HTTPException as exc:
            assert exc.status_code == 422
        else:
            raise AssertionError('turn text longer than 4000 characters must be rejected')
        long_session = create_draft_session(db, user_id=owner, account_id=owner_account, idea='Long draft acceptance')
        long_agent_text = json.dumps({'title':'Long draft','body':'A' * 20000,'hashtags':['#story']})
        from src.services.creator_copywriting import accept_agent_message, create_turn_claim, complete_turn
        scope = dict(user_id=owner, session_id=long_session['id'])
        claim, _, _ = create_turn_claim(db, **scope, client_turn_id=uuid4(), message='Write long')
        assistant = complete_turn(db, **scope, turn_id=claim['id'], reply=long_agent_text)
        accepted = accept_agent_message(db, user_id=owner, session_id=long_session['id'], message_id=assistant['id'])
        assert accepted['original_version_id'] != accepted['version_id']
        imported = db.execute(text('SELECT body FROM creator_draft_versions WHERE id=:id'),
                              {'id': accepted['original_version_id']}).scalar_one()
        assert len(imported) == 20000
        original = create_draft_original(db, user_id=owner, session_id=session['id'],
                                         title='Agent title', body='Agent body', hashtags=['story'])
        first = save_draft_version(db, user_id=owner, session_id=session['id'],
                                   expected_parent_id=original['id'], title='User title 1',
                                   body='User body 1', hashtags=['edited'])
        second = save_draft_version(db, user_id=owner, session_id=session['id'],
                                    expected_parent_id=first['id'], title='User title 2',
                                    body='User body 2', hashtags=[])
        assert first['id'] != second['id'] != original['id']
        try:
            save_draft_version(db, user_id=owner, session_id=session['id'],
                               expected_parent_id=original['id'], title='Stale save', body='stale', hashtags=[])
        except HTTPException as exc:
            assert exc.status_code == 409
        else:
            raise AssertionError('stale parent versions must conflict')
        rows = db.execute(text("""
            SELECT source,title,body FROM creator_draft_versions
            WHERE user_id=:uid AND session_id=:sid ORDER BY id
        """), {"uid": owner, "sid": session['id']}).mappings().all()
        assert [(row['source'], row['title'], row['body']) for row in rows] == [
            ('agent_original', 'Agent title', 'Agent body'),
            ('user', 'User title 1', 'User body 1'),
            ('user', 'User title 2', 'User body 2'),
        ]
        try:
            with db.begin_nested():
                db.execute(text("UPDATE creator_draft_versions SET title='corrupted' WHERE id=:id"), {'id': original['id']})
        except Exception:
            pass
        else:
            raise AssertionError('agent original draft must be immutable')
        other_session = create_draft_session(db, user_id=other, account_id=other_account, idea='Another isolated session')
        foreign_ids = (other, other_account, other_session['id'], private)
        db.info['copywriting_test_users'] = (owner, other)
    with factory() as db:
        try:
            from src.api.creator_router import account_owned
            account_owned(db, owner_account, other)
        except HTTPException as exc:
            assert exc.status_code == 404
        else:
            raise AssertionError('another user must not access a creator account')
    print('Task 9 copywriting schema, owner isolation, idempotency and append-only versions OK')


def check_copywriting_api(client):
    from fastapi import HTTPException
    from sqlalchemy import text
    from src.api.creator_router import current_user
    from src.utils.database import Database
    from uuid import uuid4

    owner_aid = client.post('/api/creator/accounts', json={'platform': 'xiaohongshu', 'platform_account_id': str(uuid4()), 'display_name': 'Copy A'}).json()['account']['id']
    owner_skill = client.post('/api/creator/writing-skills', json={'name': 'API Private A', 'description': '', 'instruction': 'Story skill'}).json()['skill']['id']
    with Database.get_session() as db:
        user_b = db.execute(text("INSERT INTO users(username) VALUES (:name) RETURNING id"), {'name': 'copy-api-b-' + str(uuid4())}).scalar_one()
        account_b = db.execute(text("INSERT INTO creator_accounts(user_id,platform,platform_account_id,display_name) VALUES (:uid,'xiaohongshu',:pid,'Copy B') RETURNING id"), {'uid': user_b, 'pid': str(uuid4())}).scalar_one()
    override = client.app.dependency_overrides[current_user]
    previous_auth = client.headers.pop('Authorization', None)
    calls = {'count': 0, 'contexts': []}
    fail_next = {'value': False}
    async def fake_agent(**kwargs):
        calls['count'] += 1
        calls['contexts'].append(kwargs['conversation'])
        if fail_next['value']:
            fail_next['value'] = False
            raise RuntimeError('synthetic model failure')
        return {'title': f"Fake title {calls['count']}", 'body': 'Fake body', 'hashtags': ['#fake']}
    import src.api.creator_router as router
    old_agent, old_url, old_secret = getattr(router, 'generate_copywriting_turn', None), os.getenv('CREATOR_AGENT_URL'), os.getenv('CREATOR_SERVICE_SECRET')
    try:
        client.app.dependency_overrides[current_user] = lambda: user_b
        foreign = client.get(f'/api/creator/accounts/{owner_aid}/strategy')
        assert foreign.status_code == 404
        foreign_skill = client.get('/api/creator/writing-skills').json()['skills']
        assert owner_skill not in {skill['id'] for skill in foreign_skill}
        assert client.post('/api/creator/writing-sessions', json={'account_id': account_b, 'idea': 'x', 'skill_id': owner_skill}).status_code == 404
        assert calls['count'] == 0
        client.app.dependency_overrides[current_user] = override
        router.generate_copywriting_turn = fake_agent
        with Database.get_session() as db:
            batch_id = db.execute(text('''
                INSERT INTO creator_topic_batches(user_id,account_id,strategy_version,idea,objective,assessment,topics)
                VALUES (1,:aid,1,'原始策划想法','reach','{}'::jsonb,CAST(:topics AS jsonb)) RETURNING id
            '''), {'aid': owner_aid, 'topics': json.dumps([{'title':'题卡一'},{'title':'题卡二'},{'title':'题卡三'}], ensure_ascii=False)}).scalar_one()
        batch = client.get(f'/api/creator/topic-batches/{batch_id}?index=1')
        assert batch.status_code == 200 and batch.json() == {'idea':'原始策划想法','topic':{'title':'题卡二'}}
        assert client.get(f'/api/creator/topic-batches/{batch_id}?index=3').status_code == 422
        response = client.post('/api/creator/writing-sessions', json={'account_id': owner_aid, 'idea': 'A synthetic direct writing idea'})
        assert response.status_code == 200, (response.status_code, response.text)
        session_id = response.json()['session']['id']
        sourced = client.post('/api/creator/writing-sessions', json={'account_id': owner_aid, 'idea': '改写后的想法', 'source_batch_id':batch_id, 'source_topic_index':1})
        assert sourced.status_code == 200 and sourced.json()['session']['source_topic'] == {'title':'题卡二'}
        assert response.json()['session']['skill_id'] is None
        assert client.get(f'/api/creator/writing-sessions/{session_id}').status_code == 200
        assert client.post(f'/api/creator/writing-sessions/{session_id}/turns', json={'client_turn_id':str(uuid4()),'text':'no auth'}).status_code == 401
        client.headers['Authorization'] = 'Bearer isolated-user'
        turn_id = str(uuid4())
        turn = client.post(f'/api/creator/writing-sessions/{session_id}/turns', json={'client_turn_id': turn_id, 'text': 'Write a vivid story'} )
        assert turn.status_code == 200, (turn.status_code, turn.text)
        first_reply = turn.json()['message']
        assert first_reply['role'] == 'assistant' and first_reply['id'] != turn_id
        with Database.get_session() as db:
            user_turn = db.execute(text("SELECT state FROM creator_draft_messages WHERE client_turn_id=CAST(:id AS uuid)"), {'id':turn_id}).scalar_one()
            assert user_turn == 'complete'
        repeated = client.post(f'/api/creator/writing-sessions/{session_id}/turns', json={'client_turn_id': turn_id, 'text': 'Write a vivid story'})
        assert repeated.status_code == 200 and repeated.json()['message']['id'] == first_reply['id']
        assert repeated.json()['replayed'] is True and calls['count'] == 1
        next_turn = client.post(f'/api/creator/writing-sessions/{session_id}/turns', json={'client_turn_id': str(uuid4()), 'text': 'Make the opening stronger'})
        assert next_turn.status_code == 200 and calls['count'] == 2
        assert calls['contexts'][1][-1] == {'role': 'assistant', 'text': first_reply['text']}
        fail_next['value'] = True
        failed_id = str(uuid4())
        failed = client.post(f'/api/creator/writing-sessions/{session_id}/turns', json={'client_turn_id':failed_id,'text':'synthetic failure'})
        assert failed.status_code == 502 and 'synthetic model failure' not in failed.text
        assert client.post(f'/api/creator/writing-sessions/{session_id}/turns', json={'client_turn_id':failed_id,'text':'synthetic failure'}).status_code == 409
        assert calls['count'] == 3
        retry_id = str(uuid4())
        retried = client.post(f'/api/creator/writing-sessions/{session_id}/turns', json={'client_turn_id':retry_id,'text':'synthetic failure'})
        assert retried.status_code == 200 and calls['count'] == 4
        details = client.get(f'/api/creator/writing-sessions/{session_id}').json()
        assert [item['role'] for item in details['messages']] == ['user','assistant','user','assistant','user','user','assistant']
        states = {m['client_turn_id']: m['state'] for m in details['messages'] if m['role'] == 'user'}
        assert states[failed_id] == 'failed' and states[retry_id] == 'complete'
        assert retried.json()['message']['reply_to_message_id'] == details['messages'][-2]['id']
        assert len(calls['contexts'][3]) == 4
        assert details['versions'] == []
        accepted = client.post(f'/api/creator/writing-sessions/{session_id}/accept', json={'agent_message_id': next_turn.json()['message']['id']})
        assert accepted.status_code == 200, accepted.text
        foreign_claim = str(uuid4())
        assert client.post(f'/api/creator/writing-sessions/{session_id}/turns', json={'client_turn_id':foreign_claim,'text':'x'}, headers={'Authorization':'Bearer '}).status_code == 401
        assert client.post(f'/api/creator/writing-sessions/{session_id}/accept', json={'agent_message_id': first_reply['id']}).status_code == 409
        duplicate_accept = client.post(f'/api/creator/writing-sessions/{session_id}/accept', json={'agent_message_id': next_turn.json()['message']['id']})
        assert duplicate_accept.status_code == 200 and duplicate_accept.json() == accepted.json()
        details = client.get(f'/api/creator/writing-sessions/{session_id}').json()
        assert [item['source'] for item in details['versions']] == ['agent_original','user']
        versions_path = f'/api/creator/writing-sessions/{session_id}/versions'
        original, working = details['versions']
        assert original['title'] == 'Fake title 2'
        assert original['source_message_id'] == next_turn.json()['message']['id']
        original_path = f"{versions_path}/{original['id']}"
        assert client.get(original_path).status_code == 200
        draft = dict(expected_parent_version_id=working['id'], title='修改', body='第一段\n第二段', hashtags=['人物'])
        edit = client.post(versions_path, json=draft)
        assert edit.status_code == 200, edit.text
        assert client.post(versions_path, json=draft).status_code == 409
        restored = client.post(versions_path, json={**draft, 'expected_parent_version_id':edit.json()['version']['id'],
                                                   'body':working['body']})
        assert restored.status_code == 200, restored.text
        history = client.get(versions_path).json()['versions']
        assert history[:2] == details['versions'] and len(history) == 4
        assert history[2]['body'] == draft['body'] and history[-1]['body'] == working['body']
        assert client.get(original_path).json()['version'] == original
        assert client.post(versions_path, json={**draft, 'hashtags':['x'*65]}).status_code == 422
        assert client.post(versions_path, json={**draft, 'source':'agent_original'}).status_code == 422
        assert client.get(f'/api/creator/writing-sessions/{session_id}').status_code == 200
        client.app.dependency_overrides[current_user] = lambda: user_b
        assert client.get(f'/api/creator/writing-sessions/{session_id}').status_code == 404
        assert client.post(f'/api/creator/writing-sessions/{session_id}/turns', json={'client_turn_id':str(uuid4()),'text':'x'}).status_code == 404
        assert client.post(f'/api/creator/writing-sessions/{session_id}/accept', json={'agent_message_id':first_reply['id']}).status_code == 404
        assert client.get(versions_path).status_code == client.get(original_path).status_code == 404
        assert client.post(versions_path, json=draft).status_code == 404
        assert calls['count'] == 4
    finally:
        client.headers.pop('Authorization', None)
        if previous_auth: client.headers['Authorization'] = previous_auth
        if old_agent is not None: router.generate_copywriting_turn = old_agent
        elif hasattr(router, 'generate_copywriting_turn'): delattr(router, 'generate_copywriting_turn')
        if old_url is None: os.environ.pop('CREATOR_AGENT_URL', None)
        else: os.environ['CREATOR_AGENT_URL'] = old_url
        if old_secret is None: os.environ.pop('CREATOR_SERVICE_SECRET', None)
        else: os.environ['CREATOR_SERVICE_SECRET'] = old_secret
        client.app.dependency_overrides[current_user] = override
        with Database.get_session() as db:
            db.execute(text('DELETE FROM users WHERE id=:uid'), {'uid': user_b})
    print('Task 9 writing session API auth boundary tests OK')
