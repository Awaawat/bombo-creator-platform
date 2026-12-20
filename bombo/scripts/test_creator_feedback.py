"""Run via node bombo-friend/verify/creator.mjs. Importing this module never opens a DB."""
import json
import os
import sys
from contextlib import ExitStack
from uuid import uuid4


def main():
    if os.getenv('BOMBO_TEST_PGLITE') != '1' or not os.getenv('DATABASE_URL', '').startswith('postgresql://postgres@127.0.0.1:'):
        raise SystemExit('Use node bombo-friend/verify/creator.mjs')
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from src.api.creator_router import creator_router, current_user
    import src.api.creator_router as creator_api
    from src.utils.database import Database

    app = FastAPI()
    app.include_router(creator_router)
    app.dependency_overrides[current_user] = lambda: 1
    with ExitStack() as resources:
        resources.callback(Database.dispose)
        if os.getenv('BOMBO_TEST_NODE_HTTP_E2E') == '1':
            from scripts.test_fastapi_lifecycle import start_local_server, stop_local_server
            listener, server, thread, app.state.node_e2e_base_url = start_local_server(app)
            resources.callback(stop_local_server, listener, server, thread)
            print(f'BOMBO_FASTAPI_READY {json.dumps({"url": app.state.node_e2e_base_url})}', flush=True)
            line = sys.stdin.readline().strip()
            if not line.startswith('BOMBO_NODE_READY '):
                raise RuntimeError('Node E2E readiness handshake missing')
            try:
                os.environ['CREATOR_AGENT_URL'] = json.loads(line.removeprefix('BOMBO_NODE_READY '))['url']
            except (KeyError, json.JSONDecodeError) as error:
                raise RuntimeError('Invalid Node E2E readiness handshake') from error
        with TestClient(app) as client:
            check_feedback(client)
            if os.getenv('BOMBO_TEST_NODE_HTTP_E2E') == '1':
                check_topics_node_http_e2e(client)
            from scripts.test_creator_copywriting import check_copywriting_api, check_copywriting_storage
            check_copywriting_storage()
            check_copywriting_api(client)
            check_copywriting_skills(client)
            check_experiment_services()
            check_experiment_retry(client)
            check_topics_api(client, creator_api)
            from scripts.test_creator_images import check_image_storage, check_image_api
            check_image_storage()
            check_image_api(client)


def check_topics_node_http_e2e(client):
    client.headers.update({'Authorization': 'Bearer isolated-e2e-user-token'})
    os.environ['CREATOR_SERVICE_SECRET'] = 'isolated-e2e-service-secret'
    os.environ['CREATOR_CONFIRMATION_HMAC_KEY'] = 'isolated-e2e-hmac-key'
    node_url = os.environ.get('CREATOR_AGENT_URL')
    if not node_url:
        raise AssertionError('Node HTTP e2e service URL must be configured by isolated verifier')
    app = client.app
    assert app.state.node_e2e_base_url.startswith('http://127.0.0.1:'), 'Node must use FastAPI loopback HTTP'
    account = client.post('/api/creator/accounts', json={'platform': 'bilibili', 'platform_account_id': 'node-http-e2e', 'display_name': 'HTTP integration'}).json()['account']
    account_id = account['id']
    strategy = client.put(f'/api/creator/accounts/{account_id}/strategy', json={'identity': 'coach', 'core_values': [{'name': '真实价值', 'locked': True}]})
    assert strategy.status_code == 200, strategy.text
    response = client.post(f'/api/creator/accounts/{account_id}/topics', json={'idea': '普通想法', 'objective': 'reach'})
    assert response.status_code == 200, response.text
    skill = client.post('/api/creator/writing-skills', json={'name':'HTTP', 'instruction':'自定义结构'}).json()['skill']
    source_id = response.json()['source_batch_id']
    payload = {'account_id':account_id, 'idea':'创作要求', 'skill_id':skill['id'], 'source_batch_id':source_id, 'source_topic_index':1}
    writing = client.post('/api/creator/writing-sessions', json=payload)
    assert writing.status_code == 200, writing.text
    session = writing.json()['session']
    assert session['source_topic'] == response.json()['topics'][1]
    path = f"/api/creator/writing-sessions/{session['id']}"
    for index in (1, 2):
        request = {'client_turn_id':str(uuid4()), 'text':f'改稿 {index}'}
        result = client.post(path+'/turns', json=request)
        assert result.status_code == 200, result.text[:200]
        msg = result.json()['message']
        assert json.loads(msg['text'])['title'] == f'候选 {index}'
        assert client.post(path+'/turns', json=request).json()['message']['id'] == msg['id']
    assert client.post(path+'/accept', json={'agent_message_id':msg['id']}).status_code == 200
    assert [v['body'] for v in client.get(path).json()['versions']] == ['修改后的故事'] * 2
    warning = client.post(f'/api/creator/accounts/{account_id}/topics', json={'idea': '跨界定位想法', 'objective': 'reach'})
    assert warning.status_code == 409 and warning.json()['status'] == 'idea_conflict'
    token = warning.json()['confirmation_token']
    from src.utils.database import Database
    with Database.get_session() as db:
        assert db.execute(__import__('sqlalchemy').text('SELECT count(*) FROM creator_experiments WHERE account_id=:aid'), {'aid': account_id}).scalar_one() == 0
    confirmed = client.post(f'/api/creator/accounts/{account_id}/topics', json={'idea': '跨界定位想法', 'objective': 'reach', 'confirmation_token': token})
    assert confirmed.status_code == 200, confirmed.text
    topics = confirmed.json()['topics']
    confirmed_session = client.post('/api/creator/writing-sessions', json={**payload, 'source_batch_id':confirmed.json()['source_batch_id']})
    assert confirmed_session.json()['session']['source_topic'] == topics[1]
    assert len(topics) == 3 and all(card['risk_level'] == 'high' and card['experiment_type'] == 'positioning_test' for card in topics)
    with Database.get_session() as db:
        experiment_id = db.execute(__import__('sqlalchemy').text('SELECT id FROM creator_experiments WHERE account_id=:aid'), {'aid': account_id}).scalar_one()
    publication = client.post('/api/creator/publications', json={'account_id': account_id, 'published_at': '2025-01-01T00:00:00Z', 'title': '发布验证', 'positioning_experiment_id': experiment_id})
    assert publication.status_code == 200 and publication.json()['publication']['positioning_experiment_id'] == experiment_id
    assert client.get(f'/api/creator/publications?account_id={account_id}').json()['publications'][0]['positioning_experiment_id'] == experiment_id


def check_topics_api(client, creator_api):
    import json
    from sqlalchemy import text
    from src.utils.database import Database
    os.environ['CREATOR_SERVICE_SECRET']='fake-service-secret'
    os.environ['CREATOR_CONFIRMATION_HMAC_KEY']='isolated-test-only-secret'
    with Database.get_session() as db:
        account=db.execute(text("SELECT id FROM creator_accounts WHERE platform_account_id='demo'")).scalar_one()
        other_account=db.execute(text("SELECT id FROM creator_accounts WHERE platform_account_id='other'")).scalar_one()
        db.execute(text("UPDATE account_strategies SET strategy_version=2,strategy=jsonb_set(strategy,'{core_values}',CAST(:values AS jsonb)) WHERE account_id=:aid"),{'aid':account,'values':'[{"name":"真实价值","locked":true}]'})
    calls=[]
    ordinary={'classification':'none','conflict':False,'expression_only_adjustment_possible':True,'preserved_intent':'保留原意','expression_adjustments':[],'required_changes':[],'conflict_reason':'无冲突','risks':['建议人工复核']}
    class FakeResponse:
        status_code=200
        def __init__(self,data): self.data=data
        def json(self): return self.data
    class FakeClient:
        def __init__(self,*args,**kwargs): pass
        async def __aenter__(self): return self
        async def __aexit__(self,*args): pass
        async def post(self,url,json,headers):
            calls.append(json)
            assessment={'classification':'serious','conflict':True,'expression_only_adjustment_possible':False,'preserved_intent':'探索新方向','expression_adjustments':[],'required_changes':['主题'],'conflict_reason':'必须改变主题','risks':['受众混淆风险']}
            if 'confirmedAssessment' in json:
                return FakeResponse({'assessment':assessment,'topics':{'account_id':json['accountId'],'platform':json['platform'],'objective':json['objective'],'strategy_version':2,'baseline':{'hours':72,'metric':'views','count':0,'median':None},'reference_status':'empty' if json['platform']=='bilibili' else 'unsupported','limitations':['测试'],'topics':[{'title':f't{i}','audience':'a','angle':'a','strategy_reason':'a','variable':'v','hypothesis':'h','risk':'r','risk_level':'high','experiment_type':'positioning_test','core_value':'真实价值','references':[]} for i in range(3)]},'strategy_version':2})
            if json['idea']=='普通想法':
                topics={'account_id':json['accountId'],'platform':json['platform'],'objective':json['objective'],'strategy_version':2,'baseline':{'hours':72,'metric':'views','count':0,'median':None},'reference_status':'empty' if json['platform']=='bilibili' else 'unsupported','limitations':['测试'],'topics':[{'title':f'n{i}','audience':'a','angle':'a','strategy_reason':'a','variable':'v','hypothesis':'h','risk':'r','risk_level':'normal','experiment_type':'content_test','core_value':'真实价值','references':[]} for i in range(3)]}
                return FakeResponse({'assessment':ordinary,'topics':topics,'strategy_version':2})
            if json['idea']=='拒绝':
                return type('RefusalResponse',(),{'status_code':422,'json':lambda self:{'error':'policy_refusal'}})()
            if json['idea']=='非对象响应':
                return FakeResponse([])
            if json['idea']=='旧策略评估':
                return FakeResponse({'assessment':assessment,'strategy_version':1,'warning':True})
            if json['idea']=='策略请求期间更新':
                with Database.get_session() as db:
                    db.execute(text('UPDATE account_strategies SET strategy_version=3 WHERE account_id=:aid'),{'aid':account})
            return FakeResponse({'assessment':assessment,'strategy_version':2,'warning':True})
    original=creator_api.httpx.AsyncClient
    creator_api.httpx.AsyncClient=FakeClient
    try:
        with Database.get_session() as db:
            claims_before=db.execute(text('SELECT count(*) FROM creator_experiment_confirmations')).scalar_one()
            staging_before=db.execute(text('SELECT count(*) FROM creator_topic_result_staging')).scalar_one()
        assert client.post(f'/api/creator/accounts/{account}/topics',json={'idea':'x','objective':'reach','confirmedPositioningConflict':True}).status_code==422
        ordinary_response=client.post(f'/api/creator/accounts/{account}/topics',json={'idea':'普通想法','objective':'reach'})
        assert ordinary_response.status_code==200 and ordinary_response.json()['assessment']==ordinary
        with Database.get_session() as db:
            assert db.execute(text('SELECT count(*) FROM creator_experiment_confirmations')).scalar_one()==claims_before
            assert db.execute(text('SELECT count(*) FROM creator_topic_result_staging')).scalar_one()==staging_before
        claims_before_refuse=claims_before
        staging_before_refuse=staging_before
        refused=client.post(f'/api/creator/accounts/{account}/topics',json={'idea':'拒绝','objective':'reach'})
        assert refused.status_code==422 and 'model' not in refused.text.lower()
        with Database.get_session() as db:
            assert db.execute(text('SELECT count(*) FROM creator_experiment_confirmations')).scalar_one() == claims_before_refuse
            assert db.execute(text('SELECT count(*) FROM creator_topic_result_staging')).scalar_one() == staging_before_refuse
        before_stale = len(calls)
        stale=client.post(f'/api/creator/accounts/{account}/topics',json={'idea':'旧策略评估','objective':'reach'})
        assert stale.status_code==409
        with Database.get_session() as db:
            assert db.execute(text('SELECT count(*) FROM creator_experiment_confirmations')).scalar_one()==claims_before
        assert len(calls)==before_stale+1
        during_request=client.post(f'/api/creator/accounts/{account}/topics',json={'idea':'策略请求期间更新','objective':'reach'})
        assert during_request.status_code==409 and during_request.json()=={'detail':'账号策略已更新，请重新评估想法'}
        with Database.get_session() as db:
            assert db.execute(text('SELECT count(*) FROM creator_experiment_confirmations')).scalar_one()==claims_before
            db.execute(text('UPDATE account_strategies SET strategy_version=2 WHERE account_id=:aid'),{'aid':account})
        malformed=client.post(f'/api/creator/accounts/{account}/topics',json={'idea':'非对象响应','objective':'reach'})
        assert malformed.status_code==502 and malformed.json()=={'detail':'选题服务返回无效结果'}
        first=client.post(f'/api/creator/accounts/{account}/topics',json={'idea':'跨界','objective':'reach'})
        assert first.status_code==409 and first.json()['status']=='idea_conflict'
        assert 'confirmedPositioningConflict' not in calls[0]
        confirmation_token=first.json()['confirmation_token']
        def fail_experiment_insert(conn, cursor, statement, parameters, context, many):
            if statement.lstrip().startswith('INSERT INTO creator_experiments('):
                parameters=dict(parameters, objective='x'*33)
            return statement,parameters
        from sqlalchemy import event
        engine=Database.get_engine()
        event.listen(engine,'before_cursor_execute',fail_experiment_insert,retval=True)
        try:
            failed=client.post(f'/api/creator/accounts/{account}/topics',json={'idea':'跨界','objective':'reach','confirmation_token':confirmation_token})
        finally:
            event.remove(engine,'before_cursor_execute',fail_experiment_insert)
        assert failed.status_code==503 and failed.json()=={'detail':'实验保存失败，请显式重试保存'}
        calls_after_generation=len(calls)
        def retry_payload(**overrides):
            payload={'idea':'跨界','objective':'reach','confirmation_token':confirmation_token}
            payload.update(overrides)
            return payload
        wrong_idea=client.post(f'/api/creator/accounts/{account}/positioning-experiments/retry',json=retry_payload(idea='别的想法'))
        wrong_objective=client.post(f'/api/creator/accounts/{account}/positioning-experiments/retry',json=retry_payload(objective='leads'))
        wrong_account=client.post(f'/api/creator/accounts/{other_account}/positioning-experiments/retry',json=retry_payload())
        assert [wrong_idea.status_code,wrong_objective.status_code,wrong_account.status_code]==[409,409,409]
        client.app.dependency_overrides[creator_api.current_user]=lambda:2
        try:
            wrong_owner=client.post(f'/api/creator/accounts/{account}/positioning-experiments/retry',json=retry_payload())
        finally:
            client.app.dependency_overrides[creator_api.current_user]=lambda:1
        assert wrong_owner.status_code==409 and wrong_owner.json()=={'detail':'选题结果不可用或已过期'}
        from src.services import creator_experiments as experiments
        claims=experiments._decode_token(confirmation_token)
        with Database.get_session() as db:
            previous_expiry=db.execute(text('SELECT expires_at FROM creator_experiment_confirmations WHERE token_id=:token_id'),{'token_id':claims['token_id']}).scalar_one()
            db.execute(text('UPDATE creator_experiment_confirmations SET expires_at=CURRENT_TIMESTAMP WHERE token_id=:token_id'),{'token_id':claims['token_id']})
        expired=client.post(f'/api/creator/accounts/{account}/positioning-experiments/retry',json=retry_payload())
        assert expired.status_code==409 and expired.json()=={'detail':'选题结果不可用或已过期'}
        with Database.get_session() as db:
            db.execute(text('UPDATE creator_experiment_confirmations SET expires_at=:expiry WHERE token_id=:token_id'),{'expiry':previous_expiry,'token_id':claims['token_id']})
        assert len(calls)==calls_after_generation
        confirmed=client.post(f'/api/creator/accounts/{account}/positioning-experiments/retry',json=retry_payload())
        assert confirmed.status_code==200,confirmed.text
        assert len(calls)==calls_after_generation
        assert calls[-1]['confirmedAssessment']==first.json()['assessment']
        with Database.get_session() as db:
            assert db.execute(text('SELECT count(*) FROM creator_experiments WHERE account_id=:aid'),{'aid':account}).scalar_one()==3
        replay=client.post(f'/api/creator/accounts/{account}/positioning-experiments/retry',json={'idea':'跨界','objective':'reach','confirmation_token':confirmation_token})
        assert replay.status_code==409
        assert client.get(f'/api/creator/accounts/{account}/positioning-experiments').status_code==200
        other_list=client.get(f'/api/creator/accounts/{other_account}/positioning-experiments')
        assert other_list.status_code==200 and other_list.json()['experiments']==[]
    finally: creator_api.httpx.AsyncClient=original


def assessment(reason):
    return {'classification':'serious','conflict':True,'expression_only_adjustment_possible':False,'preserved_intent':'test','expression_adjustments':[],'required_changes':['topic'],'conflict_reason':reason,'risks':['risk']}


def check_experiment_services():
    import hashlib
    import os
    from datetime import datetime, timedelta, timezone
    from sqlalchemy import text
    from src.services import creator_experiments as experiments
    from src.utils.database import Database

    os.environ['CREATOR_CONFIRMATION_HMAC_KEY'] = 'isolated-test-only-secret'
    with Database.get_session() as db:
        owner = db.execute(text("""
            SELECT u.id AS uid, a.id AS aid FROM users u JOIN creator_accounts a ON a.user_id=u.id
            WHERE a.platform_account_id='demo'
        """)).mappings().one()
        uid, aid = owner['uid'], owner['aid']
        other = db.execute(text("""
            SELECT u.id AS uid, a.id AS aid FROM users u JOIN creator_accounts a ON a.user_id=u.id
            WHERE a.platform_account_id='other'
        """)).mappings().one()
        other_uid, other_aid = other['uid'], other['aid']
        if other_uid == uid:
            other_uid = db.execute(text("INSERT INTO users(username) VALUES ('experiment-other-owner') RETURNING id")).scalar_one()
            other_aid = db.execute(text("INSERT INTO creator_accounts(user_id,platform,platform_account_id,display_name) VALUES (:uid,'bilibili','experiment-other','Other') RETURNING id"), {'uid': other_uid}).scalar_one()

    idea = '普通定位冲突的选题'
    reason = '与核心价值存在冲突'
    try:
        with Database.get_session() as db:
            experiments.issue_conflict_confirmation(db, uid, other_aid, 1, idea, reason, assessment( reason))
        raise AssertionError('issued confirmation for another user account')
    except experiments.ConfirmationError:
        pass
    with Database.get_session() as db:
        token = experiments.issue_conflict_confirmation(db, uid, aid, 1, idea, reason, assessment(reason))
    consumed = experiments.consume_conflict_confirmation
    for args in [(uid + 1000000, aid, 1, idea), (uid, other_aid, 1, idea),
                 (uid, aid, 2, idea), (uid, aid, 1, idea + '改')]:
        try:
            with Database.get_session() as db:
                consumed(db, token, *args)
            raise AssertionError('confirmation accepted mismatched binding')
        except experiments.ConfirmationError:
            pass
    try:
        with Database.get_session() as db:
            consumed(db, token + 'tampered', uid, aid, 1, idea)
        raise AssertionError('confirmation accepted a tampered signature')
    except experiments.ConfirmationError:
        pass
    with Database.get_session() as db:
        expired = experiments.issue_conflict_confirmation(db, uid, aid, 1, idea, reason, assessment(reason), expires_at=datetime.now(timezone.utc) - timedelta(seconds=1))
    try:
        with Database.get_session() as db:
            consumed(db, expired, uid, aid, 1, idea)
        raise AssertionError('confirmation accepted expiration')
    except experiments.ConfirmationError:
        pass

    # Distinct sessions verify duplicate claims are rejected; concurrent session dispatch
    # is exercised in the Node/PGlite stage because its socket server drops parallel clients.
    with Database.get_session() as db:
        race = experiments.issue_conflict_confirmation(db, uid, aid, 1, idea + '并发', reason, assessment(reason))
    with Database.get_session() as first:
        consumed(first, race, uid, aid, 1, idea + '并发')
    try:
        with Database.get_session() as second:
            consumed(second, race, uid, aid, 1, idea + '并发')
        raise AssertionError('second connection consumed an already claimed token')
    except experiments.ConfirmationError:
        pass

    no_key = os.environ.pop('CREATOR_CONFIRMATION_HMAC_KEY')
    try:
        try:
            with Database.get_session() as db:
                experiments.issue_conflict_confirmation(db, uid, aid, 1, idea, reason)
            raise AssertionError('issued confirmation without dedicated key')
        except experiments.ConfirmationError:
            pass
    finally:
        os.environ['CREATOR_CONFIRMATION_HMAC_KEY'] = no_key

    idea_hash = experiments.idea_digest(idea)
    # Use the still-unconsumed token for result staging/experiment atomicity.
    confirmation = experiments.consume_conflict_confirmation
    with Database.get_session() as db:
        confirmation_row = confirmation(db, token, uid, aid, 1, idea)
    confirmation_id = confirmation_row['token_id']
    result = {'topics': [{'title': '测试主题'}], 'assessment': assessment(reason)}
    with Database.get_session() as db:
        experiments.store_generated_result(db, confirmation_id, uid, aid, idea_hash, result)
        expiry_check = db.execute(text('''
            SELECT s.expires_at AS staging_expiry, c.expires_at AS confirmation_expiry
            FROM creator_topic_result_staging s JOIN creator_experiment_confirmations c USING (token_id)
            WHERE s.token_id=:id
        '''), {'id': confirmation_id}).mappings().one()
        assert expiry_check['staging_expiry'] <= expiry_check['confirmation_expiry']
    with Database.get_session() as db:
        assert experiments.load_generated_result(db, confirmation_id, uid, aid, idea_hash) == result
        assert experiments.load_generated_result(db, confirmation_id, other_uid, other_aid, idea_hash) is None
        assert experiments.load_generated_result(db, confirmation_id, uid, aid, '0' * 64) is None
        db.execute(text("UPDATE creator_topic_result_staging SET expires_at=CURRENT_TIMESTAMP - INTERVAL '1 second' WHERE token_id=:id"), {'id': confirmation_id})
        assert experiments.load_generated_result(db, confirmation_id, uid, aid, idea_hash) is None
        db.execute(text("UPDATE creator_topic_result_staging SET expires_at=CURRENT_TIMESTAMP + INTERVAL '5 minutes' WHERE token_id=:id"), {'id': confirmation_id})

    # An expired confirmation cannot create an experiment even if staging remains live.
    with Database.get_session() as db:
        db.execute(text("UPDATE creator_experiment_confirmations SET expires_at=CURRENT_TIMESTAMP - INTERVAL '1 second' WHERE token_id=:id"), {'id': confirmation_id})
        db.execute(text("UPDATE creator_topic_result_staging SET expires_at=CURRENT_TIMESTAMP + INTERVAL '5 minutes' WHERE token_id=:id"), {'id': confirmation_id})
        try:
            experiments.create_positioning_experiment(db, confirmation_id=confirmation_id,
                user_id=uid, account_id=aid, strategy_version=1, objective='reach', idea=idea,
                conflict_reason=reason, generated_topics=result)
            raise AssertionError('expired confirmation created experiment despite live staging')
        except experiments.ConfirmationError:
            pass
        db.execute(text("UPDATE creator_experiment_confirmations SET expires_at=CURRENT_TIMESTAMP + INTERVAL '5 minutes' WHERE token_id=:id"), {'id': confirmation_id})

    # A failed experiment insert leaves staging stored; explicit retry commits it.
    from sqlalchemy.exc import DataError
    try:
        with Database.get_session() as db:
            experiments.create_positioning_experiment(db, confirmation_id=confirmation_id,
                user_id=uid, account_id=aid, strategy_version=1, objective='x' * 100, idea=idea,
                conflict_reason=reason, generated_topics=result)
        raise AssertionError('oversized objective unexpectedly succeeded')
    except DataError as exc:
        assert getattr(exc.orig, 'sqlstate', None) == '22001' or getattr(exc.orig, 'pgcode', None) == '22001'
    with Database.get_session() as db:
        staged = experiments.load_generated_result(db, confirmation_id, uid, aid, idea_hash)
        assert staged == result
        assert db.execute(text('SELECT count(*) FROM creator_experiments WHERE user_id=:uid AND account_id=:aid'), {'uid': uid, 'aid': aid}).scalar_one() == 0
        experiment = experiments.create_positioning_experiment(db, confirmation_id=confirmation_id,
            user_id=uid, account_id=aid, strategy_version=1, objective='reach', idea=idea,
            conflict_reason=reason, generated_topics=staged)
        assert experiment['id']
        assert db.execute(text('SELECT count(*) FROM creator_experiments WHERE user_id=:uid AND account_id=:aid'), {'uid': uid, 'aid': aid}).scalar_one() == 1
        assert db.execute(text("SELECT status FROM creator_topic_result_staging WHERE token_id=:id"), {'id': confirmation_id}).scalar_one() == 'committed'
        assert experiments.load_generated_result(db, confirmation_id, uid, aid, idea_hash) is None
        try:
            experiments.create_positioning_experiment(db, confirmation_id=confirmation_id,
                user_id=uid, account_id=aid, strategy_version=1, objective='reach', idea=idea,
                conflict_reason=reason, generated_topics=result)
            raise AssertionError('duplicate retry created a second experiment')
        except experiments.ConfirmationError:
            pass
        assert db.execute(text('SELECT count(*) FROM creator_experiments WHERE user_id=:uid AND account_id=:aid'), {'uid': uid, 'aid': aid}).scalar_one() == 1

    # Linkage is same-owner/same-account, and a publication's existing link cannot be replaced.
    with Database.get_session() as db:
        exp_id = experiment['id']
        pub = db.execute(text("""INSERT INTO content_publications(user_id,account_id,platform,title,published_at)
          VALUES (:uid,:aid,'bilibili','实验发布',CURRENT_TIMESTAMP) RETURNING id"""), {'uid': uid, 'aid': aid}).scalar_one()
        db.execute(text("""INSERT INTO creator_experiments(account_id,user_id,strategy_version,objective,original_idea,
          conflict_reason,conflict_assessment,user_confirmed_at,generated_topics) VALUES (:aid,:uid,1,'reach','other','reason','null',CURRENT_TIMESTAMP,'[]')"""), {'aid': other_aid, 'uid': other_uid})
        other_exp = db.execute(text('SELECT max(id) FROM creator_experiments WHERE account_id=:aid'), {'aid': other_aid}).scalar_one()
        try:
            experiments.link_experiment_publication(db, experiment_id=other_exp, publication_id=pub, user_id=uid, account_id=aid)
            raise AssertionError('cross-owner experiment linkage accepted')
        except experiments.ExperimentLinkError:
            pass
        experiments.link_experiment_publication(db, experiment_id=exp_id, publication_id=pub, user_id=uid, account_id=aid)
        try:
            experiments.link_experiment_publication(db, experiment_id=other_exp, publication_id=pub, user_id=uid, account_id=aid)
            raise AssertionError('existing publication link silently replaced')
        except experiments.ExperimentLinkError:
            pass
    print('Confirmation signing, atomic consumption, result staging and experiment linkage OK')


def check_experiment_retry(client):
    from fastapi import Depends
    from sqlalchemy import event, text
    from src.api import creator_router as router
    from src.services import creator_experiments as experiments
    from src.utils.database import Database

    uid = 1
    accounts = client.get('/api/creator/accounts').json()['accounts']
    ids = {row['platform_account_id']: row['id'] for row in accounts}
    aid, other_aid = ids['demo'], ids['other']
    idea, reason = '显式补写测试想法', '定位实验确认'
    result = {'objective': 'reach', 'topics': [{'title': f'暂存选题{i}'} for i in range(3)], 'assessment': assessment(reason)}
    with Database.get_session() as db:
        token = experiments.issue_conflict_confirmation(db, uid, aid, 2, idea, reason, assessment(reason))
        confirmation = experiments.consume_conflict_confirmation(db, token, uid, aid, 2, idea)
    token_id = confirmation['token_id']
    calls = 0

    async def fake_node():
        nonlocal calls
        calls += 1
        return result

    class SaveRequest(router.Input):
        idea: str

    # Only this TestClient app knows the pre-consumed confirmation and fake Node.
    @client.app.post('/__test__/positioning/{account_id}/{action}')
    async def save(account_id: int, action: str, body: SaveRequest, user: int = Depends(router.current_user)):
        return await router._persist_positioning_result(
            uid=user, account_id=account_id, idea=body.idea, confirmation_id=token_id,
            strategy_version=confirmation['strategy_version'], conflict_reason=confirmation['conflict_reason'],
            generate=fake_node if action == 'generate' else None,
        )

    def retry(account=aid, request_idea=idea):
        return client.post(f'/__test__/positioning/{account}/retry', json={'idea': request_idea})

    def unavailable(response):
        assert response.status_code == 409 and response.json() == {'detail': '选题结果不可用或已过期'}

    def rows(db):
        return db.execute(text('''
            SELECT user_id, account_id, objective, generated_topics FROM creator_experiments
            WHERE original_idea=:idea
        '''), {'idea': idea}).all()

    engine = Database.get_engine()
    sqlstates = []

    def record_error(context):
        exc = context.original_exception
        sqlstates.append(getattr(exc, 'sqlstate', None) or getattr(exc, 'pgcode', None))

    # A separate first attempt proves staging failure is distinct from a recoverable
    # experiment INSERT failure: there is no stored result for an explicit retry.
    stage_idea = '结果暂存失败测试想法'
    with Database.get_session() as db:
        stage_token = experiments.issue_conflict_confirmation(db, uid, aid, 2, stage_idea, reason, assessment(reason))
        stage_confirmation = experiments.consume_conflict_confirmation(db, stage_token, uid, aid, 2, stage_idea)
    stage_calls = 0

    async def fake_stage_node():
        nonlocal stage_calls
        stage_calls += 1
        return result

    @client.app.post('/__test__/positioning-stage-failure/{account_id}/{action}')
    async def save_with_staging_failure(account_id: int, action: str, body: SaveRequest,
                                        user: int = Depends(router.current_user)):
        return await router._persist_positioning_result(
            uid=user, account_id=account_id, idea=body.idea, confirmation_id=stage_confirmation['token_id'],
            strategy_version=stage_confirmation['strategy_version'],
            conflict_reason=stage_confirmation['conflict_reason'],
            generate=fake_stage_node if action == 'generate' else None,
        )

    @client.app.post('/__test__/positioning-stage-retry/{account_id}')
    async def retry_after_staging_failure(account_id: int, body: SaveRequest,
                                          user: int = Depends(router.current_user)):
        return await router._persist_positioning_result(
            uid=user, account_id=account_id, idea=body.idea, confirmation_id=stage_confirmation['token_id'],
            strategy_version=stage_confirmation['strategy_version'],
            conflict_reason=stage_confirmation['conflict_reason'],
        )

    def fail_staging_insert(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().startswith('INSERT INTO creator_topic_result_staging('):
            parameters = dict(parameters, result='not-json')  # Force the real INSERT's JSONB cast to fail.
        return statement, parameters

    stage_sqlstates = []
    sqlstates.clear()
    event.listen(engine, 'before_cursor_execute', fail_staging_insert, retval=True)
    event.listen(engine, 'handle_error', record_error)
    try:
        staged_failed = client.post(f'/__test__/positioning-stage-failure/{aid}/generate', json={'idea': stage_idea})
        stage_sqlstates.extend(sqlstates)
        sqlstates.clear()
    finally:
        event.remove(engine, 'before_cursor_execute', fail_staging_insert)
        event.remove(engine, 'handle_error', record_error)
    assert stage_sqlstates == ['22P02'] and stage_calls == 1, (stage_sqlstates, stage_calls, staged_failed.status_code, staged_failed.text)
    assert staged_failed.status_code == 503
    assert staged_failed.json() == {'detail': '生成结果暂存失败，无法恢复，请重新发起选题'}
    with Database.get_session() as db:
        assert experiments.load_generated_result(db, stage_confirmation['token_id'], uid, aid,
                                                 experiments.idea_digest(stage_idea)) is None
        assert db.execute(text('SELECT count(*) FROM creator_experiments WHERE original_idea=:idea'),
                          {'idea': stage_idea}).scalar_one() == 0
    unavailable(client.post(f'/__test__/positioning-stage-retry/{aid}', json={'idea': stage_idea}))
    assert stage_calls == 1

    unavailable(retry())  # No staging yet. A retry must never start generation.
    assert calls == 0
    sqlstates.clear()

    def fail_insert(conn, cursor, statement, parameters, context, many):
        if statement.lstrip().startswith('INSERT INTO creator_experiments('):
            parameters = dict(parameters, objective='x' * 33)  # VARCHAR(32), only on the real INSERT.
        return statement, parameters

    def record_error(context):
        exc = context.original_exception
        sqlstates.append(getattr(exc, 'sqlstate', None) or getattr(exc, 'pgcode', None))

    event.listen(engine, 'before_cursor_execute', fail_insert, retval=True)
    event.listen(engine, 'handle_error', record_error)
    try:
        failed = client.post(f'/__test__/positioning/{aid}/generate', json={'idea': idea})
    finally:
        event.remove(engine, 'before_cursor_execute', fail_insert)
        event.remove(engine, 'handle_error', record_error)
    assert sqlstates == ['22001'] and calls == 1
    assert failed.status_code == 503 and failed.json() == {'detail': '实验保存失败，请显式重试保存'}
    with Database.get_session() as db:
        assert rows(db) == []
        assert experiments.load_generated_result(db, token_id, uid, aid, experiments.idea_digest(idea)) == result

    # Bindings must reject access while a valid, uncommitted result is present.
    client.app.dependency_overrides[router.current_user] = lambda: 2
    try:
        unavailable(retry())
    finally:
        client.app.dependency_overrides[router.current_user] = lambda: uid
    unavailable(retry(other_aid))
    unavailable(retry(request_idea=idea + '改'))
    assert calls == 1
    with Database.get_session() as db:
        expiry = db.execute(text('SELECT expires_at FROM creator_topic_result_staging WHERE token_id=:id'),
                            {'id': token_id}).scalar_one()
        db.execute(text('UPDATE creator_topic_result_staging SET expires_at=CURRENT_TIMESTAMP WHERE token_id=:id'),
                   {'id': token_id})
    unavailable(retry())
    assert calls == 1
    with Database.get_session() as db:
        assert rows(db) == []
        db.execute(text('UPDATE creator_topic_result_staging SET expires_at=:expiry WHERE token_id=:id'),
                   {'id': token_id, 'expiry': expiry})

    saved = retry()
    assert saved.status_code == 200 and saved.json() == result
    unavailable(retry())  # Already committed.
    assert calls == 1
    with Database.get_session() as db:
        assert rows(db) == [(uid, aid, 'reach', result)]
        assert db.execute(text('SELECT status FROM creator_topic_result_staging WHERE token_id=:id'),
                          {'id': token_id}).scalar_one() == 'committed'
    print('FastAPI SQLSTATE 22001 rollback, isolated explicit retry, one Node call and one experiment OK')


def check_copywriting_skills(client):
    from sqlalchemy import text
    from src.api.creator_router import current_user
    from src.utils.database import Database

    def request(method, path, body=None, expected=200):
        response = client.request(method, '/api/creator' + path, json=body)
        assert response.status_code == expected, (path, response.status_code, response.text)
        return response.json() if response.content else None

    owner_skill = request('POST', '/writing-skills', {
        'name': '隔离故事 Skill', 'description': '用户自己的规则',
        'instruction': '先钩子，再冲突，再故事，再收束。',
    })['skill']
    listed = request('GET', '/writing-skills')['skills']
    assert any(item['id'] == owner_skill['id'] and item['owner_user_id'] == 1 for item in listed)
    builtins = [item for item in listed if item['owner_user_id'] is None]
    assert builtins and all(item['status'] == 'active' for item in builtins)
    builtin_id = builtins[0]['id']

    with Database.get_session() as db:
        other_uid = db.execute(text("INSERT INTO users(username) VALUES (:name) RETURNING id"),
                                {'name': 'copywriting-api-other'}).scalar_one()
    app = client.app
    original_override = app.dependency_overrides[current_user]
    try:
        app.dependency_overrides[current_user] = lambda: other_uid
        other_list = request('GET', '/writing-skills')['skills']
        assert [item['id'] for item in other_list] == [builtin_id]
        request('PUT', f'/writing-skills/{owner_skill["id"]}', {
            'name': '越权修改', 'description': '', 'instruction': '不能改', 'expected_version': 1,
        }, 404)
        request('POST', f'/writing-skills/{owner_skill["id"]}/archive', {}, 404)
        request('PUT', '/writing-skills/999999', {
            'name': '未知', 'description': '', 'instruction': '未知', 'expected_version': 1,
        }, 404)
        request('POST', '/writing-skills/999999/archive', {}, 404)
        request('PUT', f'/writing-skills/{builtin_id}', {
            'name': '内置改名', 'description': '', 'instruction': '不能改', 'expected_version': 1,
        }, 404)
        request('POST', f'/writing-skills/{builtin_id}/archive', {}, 404)
    finally:
        app.dependency_overrides[current_user] = original_override

    request('POST', '/writing-skills', {'name': '', 'description': '', 'instruction': 'x'}, 422)
    request('POST', '/writing-skills', {'name': '超长指令', 'description': '', 'instruction': 'x' * 8001}, 422)
    request('POST', '/writing-skills', {
        'name': '非法字段', 'description': '', 'instruction': 'x', 'owner_user_id': 1,
    }, 422)
    updated = request('PUT', f'/writing-skills/{owner_skill["id"]}', {
        'name': '隔离故事 Skill 2', 'description': '更新',
        'instruction': '更新后的规则', 'expected_version': 1,
    })['skill']
    assert updated['version'] == 2 and updated['name'] == '隔离故事 Skill 2'
    request('PUT', f'/writing-skills/{owner_skill["id"]}', {
        'name': '过期更新', 'description': '', 'instruction': '过期', 'expected_version': 1,
    }, 409)
    archived = request('POST', f'/writing-skills/{owner_skill["id"]}/archive', {})['skill']
    assert archived['status'] == 'archived'
    assert all(item['id'] != owner_skill['id'] for item in request('GET', '/writing-skills')['skills'])
    with Database.get_session() as db:
        db.execute(text('DELETE FROM users WHERE id=:uid'), {'uid': other_uid})
    print('Task 9 writing Skill API owner isolation, built-in read-only and optimistic versioning OK')


def check_feedback(client):
    def request(method, path, body=None, expected=200):
        response = client.request(method, '/api/creator' + path, json=body)
        assert response.status_code == expected, (path, response.status_code, response.text)
        return response.json()

    account = {'platform_account_id': 'demo', 'display_name': '健身教程'}
    aid = request('POST', '/accounts', account)['account']['id']
    request('POST', '/accounts', account, 409)
    strategy = f'/accounts/{aid}/strategy'
    assert request('GET', strategy)['strategy']['strategy_version'] == 0
    request('PUT', strategy, {'identity': '健身教练'})
    request('PUT', strategy, {'identity': '过期写入'}, 409)
    # The reference API snapshots the source card and keeps it account-scoped.
    from src.utils.database import Database
    import src.api.creator_router as creator_api
    with Database.get_session() as db:
        db.execute(__import__('sqlalchemy').text("""
            INSERT INTO monitor_pool(bvid,title,author,channel,view_today,like_count,favorite_count,reply_count)
            VALUES ('BV-test','三天减脂午餐','作者A','健身',5000,400,80,20)
        """))
        db.execute(__import__('sqlalchemy').text("""
            INSERT INTO ai_cache(bvid,analysis_type,result_data) VALUES
            ('BV-test','content_analysis',CAST(:data AS jsonb)),
            ('BV-test','cover_analysis',CAST(:cover AS jsonb))
        """), {'data': '{"shortTopic":"低成本减脂","summaryInsight":"具体清单和结果前置"}', 'cover': '{"style":{"overall":"干净明亮"}}'})
    ref_aid = request('POST', '/accounts', {'platform': 'bilibili', 'platform_account_id': 'creator-bili', 'display_name': 'B站创作号'})['account']['id']
    reference = {'account_id': ref_aid, 'source_id': 'BV-test', 'preferences': {
        'intent': 'inspiration', 'positive': ['topic', 'structure', 'topic'], 'negative': [], 'note': '可迁移清单结构'}}
    request('POST', '/references', {'account_id': ref_aid, 'source_id': 'BV-test',
        'preferences': {'intent': 'avoid', 'positive': [], 'negative': [], 'note': ''}}, 422)
    saved = request('POST', '/references', reference)['reference']
    assert saved['card']['topic'] == '低成本减脂' and saved['card']['visual_style'] == '干净明亮'
    assert saved['preferences']['positive'] == ['topic', 'structure']
    saved_again = request('POST', '/references', dict(reference, preferences={**reference['preferences'], 'intent': 'research'}))['reference']
    assert saved_again['id'] == saved['id'] and saved_again['preferences']['intent'] == 'research'
    refs = request('GET', f'/references?account_id={ref_aid}')['references']
    assert len(refs) == 1 and refs[0]['source_id'] == 'BV-test'
    individual = request('GET', '/references/BV-test?account_id=' + str(ref_aid))['reference']
    assert individual['id'] == saved['id'] and individual['card']['metrics']['views'] == 5000
    assert request('GET', '/references/missing?account_id=' + str(ref_aid))['reference'] is None
    search = request('GET', f'/references/search?account_id={ref_aid}&q=低成本&intent=research')
    assert [item['id'] for item in search['references']] == [saved['id']]
    assert request('GET', f'/references/search?account_id={ref_aid}&intent=inspiration')['references'] == []
    request('GET', f'/references/search?account_id={aid}', expected=422)
    request('POST', '/references', {'account_id': ref_aid, 'source_id': 'not-found', 'preferences': reference['preferences']}, 404)
    request('POST', '/references', {'account_id': aid, 'source_id': 'BV-test', 'preferences': reference['preferences']}, 422)
    other = request('POST', '/accounts', {'platform': 'bilibili', 'platform_account_id': 'other', 'display_name': '另一个账号'})['account']['id']
    assert request('GET', f'/references?account_id={other}')['references'] == []
    request('GET', f'/references?account_id={aid}', expected=422)
    request('GET', '/references/BV-test?account_id=' + str(aid), expected=422)
    with Database.get_session() as db:
        db.execute(__import__('sqlalchemy').text("""
            INSERT INTO user_monitor_pool(bvid,title,author,channel,view_today,like_count,favorite_count,reply_count)
            VALUES ('BV-user','用户池灵感','作者B','AI',9000,600,120,30)
        """))
    user_reference = request('POST', '/references', dict(reference, source_id='BV-user'))['reference']
    assert user_reference['card']['title'] == '用户池灵感' and user_reference['card']['metrics']['views'] == 9000
    from src.api.creator_router import current_user
    client.app.dependency_overrides[current_user] = lambda: 2
    request('DELETE', f"/references/{saved['id']}", expected=404)
    client.app.dependency_overrides[current_user] = lambda: 1
    with Database.get_session() as db:
        db.execute(__import__('sqlalchemy').text("DELETE FROM monitor_pool WHERE bvid='BV-test'"))
    assert request('GET', '/references/BV-test?account_id=' + str(ref_aid))['reference']['card']['title'] == '三天减脂午餐'
    request('POST', '/references', reference)
    request('DELETE', f"/references/{saved['id']}")
    request('DELETE', f"/references/{user_reference['id']}")
    assert request('GET', f'/references?account_id={ref_aid}')['references'] == []

    pub = {'account_id': aid, 'published_at': '2025-01-01T00:00:00Z', 'title': '午餐', 'platform_content_id': 'a'}
    pid = request('POST', '/publications', pub)['publication']['id']
    initial_listed = request('GET', f'/publications?account_id={aid}')['publications'][0]
    assert initial_listed['positioning_experiment_id'] is None
    assert initial_listed['leads'] is None and initial_listed['revenue'] is None
    request('POST', '/publications', pub, 409)
    from src.utils.database import Database
    with Database.get_session() as db:
        exp_id = db.execute(__import__('sqlalchemy').text("""INSERT INTO creator_experiments(account_id,user_id,strategy_version,objective,original_idea,conflict_reason,conflict_assessment,user_confirmed_at,generated_topics) VALUES (:aid,1,1,'reach','实验想法','测试','{"classification":"serious"}',CURRENT_TIMESTAMP,'{}') RETURNING id"""), {'aid': aid}).scalar_one()
        second_exp = db.execute(__import__('sqlalchemy').text("""INSERT INTO creator_experiments(account_id,user_id,strategy_version,objective,original_idea,conflict_reason,conflict_assessment,user_confirmed_at,generated_topics) VALUES (:aid,1,1,'reach','另一个想法','测试','{"classification":"serious"}',CURRENT_TIMESTAMP,'{}') RETURNING id"""), {'aid': aid}).scalar_one()
        other_account_exp = db.execute(__import__('sqlalchemy').text("""INSERT INTO creator_experiments(account_id,user_id,strategy_version,objective,original_idea,conflict_reason,conflict_assessment,user_confirmed_at,generated_topics) VALUES (:aid,1,1,'reach','另一个账号想法','测试','{"classification":"serious"}',CURRENT_TIMESTAMP,'{}') RETURNING id"""), {'aid': other}).scalar_one()
    linked = request('POST', f'/publications/{pid}/positioning-experiment', {'experiment_id': exp_id})['publication']
    assert linked['positioning_experiment_id'] == exp_id
    assert request('POST', f'/publications/{pid}/positioning-experiment', {'experiment_id': exp_id})['publication']['positioning_experiment_id'] == exp_id
    race_pub = request('POST', '/publications', dict(pub, platform_content_id='race'))['publication']
    original_link = creator_api.experiments.link_experiment_publication
    def simulate_same_link_race(db, **kwargs):
        db.execute(__import__('sqlalchemy').text('UPDATE content_publications SET positioning_experiment_id=:eid WHERE id=:pid'), {'eid': kwargs['experiment_id'], 'pid': kwargs['publication_id']})
        raise creator_api.experiments.ExperimentLinkError('race')
    creator_api.experiments.link_experiment_publication = simulate_same_link_race
    try:
        raced = request('POST', f'/publications/{race_pub["id"]}/positioning-experiment', {'experiment_id': exp_id})['publication']
        assert raced['positioning_experiment_id'] == exp_id
    finally:
        creator_api.experiments.link_experiment_publication = original_link
    request('POST', f'/publications/{pid}/positioning-experiment', {'experiment_id': second_exp}, 409)
    request('POST', f'/publications/{pid}/positioning-experiment', {'experiment_id': other_account_exp}, 404)
    client.app.dependency_overrides[creator_api.current_user] = lambda: 2
    try:
        request('POST', f'/publications/{pid}/positioning-experiment', {'experiment_id': exp_id}, 404)
        foreign_aid = request('POST', '/accounts', {'platform_account_id': 'foreign-link', 'display_name': 'Other user'})['account']['id']
    finally:
        client.app.dependency_overrides[creator_api.current_user] = lambda: 1
    with Database.get_session() as db:
        foreign_exp = db.execute(__import__('sqlalchemy').text("""INSERT INTO creator_experiments(account_id,user_id,strategy_version,objective,original_idea,conflict_reason,conflict_assessment,user_confirmed_at,generated_topics) VALUES (:aid,2,1,'reach','private idea','private reason','{"classification":"serious"}',CURRENT_TIMESTAMP,'{}') RETURNING id"""), {'aid': foreign_aid}).scalar_one()
    request('POST', f'/publications/{pid}/positioning-experiment', {'experiment_id': foreign_exp}, 404)
    request('POST', '/publications', dict(pub, platform_content_id='foreign-experiment', positioning_experiment_id=foreign_exp), 404)
    with Database.get_session() as db:
        db.execute(__import__('sqlalchemy').text('DELETE FROM creator_experiments WHERE id=:id'), {'id': foreign_exp})
        db.execute(__import__('sqlalchemy').text('DELETE FROM creator_accounts WHERE id=:id'), {'id': foreign_aid})
    request('POST', f'/publications/{pid}/positioning-experiment', {'experiment_id': 999999}, 404)
    request('POST', '/publications/999999/positioning-experiment', {'experiment_id': exp_id}, 404)
    candidate = request('POST', '/publications', dict(pub, platform_content_id='with-experiment', positioning_experiment_id=exp_id))['publication']
    assert candidate['positioning_experiment_id'] == exp_id
    before = len(request('GET', f'/publications?account_id={aid}')['publications'])
    request('POST', '/publications', dict(pub, platform_content_id='invalid-experiment', positioning_experiment_id=other_account_exp), 404)
    assert len(request('GET', f'/publications?account_id={aid}')['publications']) == before
    assert [e['id'] for e in request('GET', f'/accounts/{aid}/positioning-experiments')['experiments']] == [second_exp, exp_id]
    assert [e['id'] for e in request('GET', f'/accounts/{other}/positioning-experiments')['experiments']] == [other_account_exp]
    with Database.get_session() as db:
        non_serious = db.execute(__import__('sqlalchemy').text("""INSERT INTO creator_experiments(account_id,user_id,strategy_version,objective,original_idea,conflict_reason,conflict_assessment,user_confirmed_at,generated_topics) VALUES (:aid,1,1,'reach','普通实验','测试','{"classification":"none"}',CURRENT_TIMESTAMP,'{}') RETURNING id"""), {'aid': aid}).scalar_one()
    assert non_serious not in [e['id'] for e in request('GET', f'/accounts/{aid}/positioning-experiments')['experiments']]
    with Database.get_session() as db:
        db.execute(__import__('sqlalchemy').text("DELETE FROM creator_experiments WHERE id=:id"), {'id': non_serious})
    with Database.get_session() as db:
        db.execute(__import__('sqlalchemy').text("UPDATE content_publications SET positioning_experiment_id=NULL WHERE id IN (:pid,:candidate,:race)"), {'pid': pid, 'candidate': candidate['id'], 'race': race_pub['id']})
        db.execute(__import__('sqlalchemy').text("DELETE FROM creator_experiments WHERE id IN (:first,:second,:other)"), {'first': exp_id, 'second': second_exp, 'other': other_account_exp})
    request('PUT', strategy, {'identity': '教练', 'expected_version': 1})
    versions = request('GET', strategy + '-history')['versions']
    assert [row['strategy_version'] for row in versions] == [2, 1]
    assert versions[1]['strategy']['identity'] == '健身教练'
    print('Account, strategy history and conflict handling OK')

    snap = {'publication_id': pid, 'snapshot_time': '2025-01-02T00:00:00Z'}
    request('POST', '/metrics', snap, 422)
    request('POST', '/metrics', dict(snap, views=10, snapshot_time='2024-12-31T00:00:00Z'), 422)
    request('POST', '/metrics', dict(snap, views=100, favorites=10))
    observation_url = f'/publications/{pid}/feedback-observations'
    first_observations = [o for o in request('GET', observation_url)['observations'] if o['source'] == 'metric_snapshot']
    assert first_observations[0]['window_hours'] == 24
    second = dict(snap, snapshot_time='2025-01-03T00:00:00Z', views=200, favorites=18, followers_gained=4)
    request('POST', '/metrics', second)
    request('POST', '/metrics', dict(second, favorites=20))
    observations = request('GET', observation_url)['observations']
    metric_observations = [row for row in observations if row['source'] == 'metric_snapshot']
    second_window = [row for row in metric_observations if row['window_hours'] is None]
    assert len(second_window) == 2, second_window
    original, revision = second_window
    assert original['metrics']['favorites'] == 18 and original['revision_of_id'] is None
    assert revision['metrics']['favorites'] == 20 and revision['revision_of_id'] == original['id']
    request('POST', '/metrics', dict(second, favorites=20))
    assert request('GET', observation_url)['observations'] == observations
    past = client.get('/api/creator' + observation_url, params={'as_of': original['recorded_at']})
    past_metrics = [o for o in past.json()['observations'] if o['source'] == 'metric_snapshot']
    assert [o['metrics']['favorites'] for o in past_metrics] == [10, 18]
    listed_with_snapshot = next(item for item in request('GET', f'/publications?account_id={aid}')['publications'] if item['id'] == pid)
    assert listed_with_snapshot['leads'] == 0 and listed_with_snapshot['revenue'] == 0
    history = request('GET', f'/publications/{pid}/metrics')['snapshots']
    assert [s['favorites'] for s in history] == [20, 10]
    score_url = f'/api/creator/publications/{pid}/feedback-scores'
    assert client.get(score_url).status_code == 200
    score_response = client.post(score_url, json={'window_hours': 72, 'scoring_version': 'deterministic-1'})
    assert score_response.status_code == 200, score_response.text
    scores = score_response.json()['scores']
    assert any(row['metric_name'] == 'views' and row['scoring_version'] == 'deterministic-1' for row in scores)
    assert all(row['freshness_weight'] is not None and row['confidence'] is not None for row in scores)
    assert client.post(score_url, json={'window_hours': 72, 'scoring_version': 'deterministic-1'}).status_code == 200
    print('Cumulative snapshots, update and validation OK')

    def event(kind, amount=0, publication_id=pid):
        body = {'account_id': aid, 'publication_id': publication_id, 'event_type': kind,
                'event_key': str(uuid4()), 'event_time': second['snapshot_time'], 'amount': amount}
        saved = request('POST', '/business-events', body)['event']
        assert request('POST', '/business-events', body)['event']['id'] == saved['id']
        return body

    event('consultation')
    event('valid_lead')
    event('valid_lead', publication_id=None)
    order = event('order', '99.90')
    request('POST', '/business-events', dict(order, amount=5), 409)
    before_refund = request('GET', observation_url)['observations']
    cutoff = max(o['recorded_at'] for o in before_refund)
    event('refund', '10.40')
    event('order', 20, None)
    assert client.get('/api/creator' + observation_url, params={'as_of': cutoff}).json()['observations'] == before_refund
    items = [o['metrics'] for o in request('GET', observation_url)['observations'] if o['source'] == 'business_event']
    assert sorted(e['event_type'] for e in items) == ['consultation', 'order', 'refund', 'valid_lead']
    assert sorted(float(e['amount']) for e in items) == [0, 0, 10.40, 99.90]
    summary_url = f'/feedback-summary?account_id={aid}'
    summary = request('GET', summary_url)['summary']
    assert summary['consultations'] == 1 and summary['leads'] == 2 and summary['unattributed_leads'] == 1
    assert summary['orders'] == 2 and float(summary['revenue']) == 109.50
    assert summary['views'] == 200 and summary['favorite_rate'] == 10
    assert summary['lead_rate'] == 0.5 and summary['follow_rate'] == 2
    row = next(row for row in request('GET', f'/publications?account_id={aid}')['publications'] if row['id'] == pid)
    assert row['strategy_version'] == 1 and row['views'] == 200
    assert (row['consultations'], row['leads'], row['orders']) == (1, 1, 1)
    assert float(row['revenue']) == 89.50 and float(summary['unattributed_revenue']) == 20
    print('Business event retries, attribution, refunds and summary OK')

    url = f'/accounts/{aid}/baseline'
    compare = f'{url}?publication_id={pid}'
    request('GET', compare + '&hours=48', expected=422)
    first = request('GET', compare)
    assert first['prior_count'] == 0 and first['current']['views'] == 100
    assert first['current']['leads'] == 0 and first['current']['interaction_rate'] is None
    assert first['metrics']['views'] == {'count': 0, 'median': None}
    later = request('GET', compare + '&hours=72')['current']
    assert later['views'] is None and later['leads'] is None and later['revenue'] is None
    assert request('GET', compare + '&hours=168')['current']['views'] is None
    request('GET', f'/accounts/{other}/baseline?publication_id={pid}', expected=404)
    assert request('GET', f'/accounts/{other}/baseline')['prior_count'] == 0
    for day, views in enumerate([0, 80, 200, 400, 1000, 9000], start=1):
        previous = dict(pub, platform_content_id=str(day), published_at=f'2024-12-0{day}T00:00:00Z')
        previous_id = request('POST', '/publications', previous)['publication']['id']
        hour = 20 if day == 6 else 23  # Too early to count toward the 24-hour baseline.
        sample = dict(publication_id=previous_id, views=views, favorites=8, likes=4, shares=2,
                      comments=2, snapshot_time=f'2024-12-0{day}T{hour}:00:00Z')
        request('POST', '/metrics', sample)
        if day == 3:
            partial = request('GET', compare)['metrics']
            assert partial['views'] == {'count': 3, 'median': 80}
            assert partial['favorite_rate'] == {'count': 2, 'median': None}
    unsampled = request('POST', '/publications', dict(pub, platform_content_id='unsampled', published_at='2024-12-07T00:00:00Z'))['publication']['id']
    request('POST', '/business-events', {'account_id': aid, 'publication_id': unsampled, 'event_key': str(uuid4()), 'event_type': 'valid_lead', 'event_time': '2024-12-07T12:00:00Z', 'amount': 0})
    baseline = request('GET', compare)
    assert baseline['prior_count'] == 7
    assert baseline['metrics']['leads']['count'] == 5
    assert baseline['metrics']['views'] == {'count': 5, 'median': 200}
    # Nonzero denominators give 20%, 8%, 4%, 1.6%. The middle pair averages to 6%.
    assert baseline['metrics']['interaction_rate'] == {'count': 4, 'median': 6}
    assert request('GET', url)['metrics']['views']['count'] == 6
    print('Baseline windows, missing values, zero views, sample size and account separation OK')


if __name__ == '__main__':
    main()
