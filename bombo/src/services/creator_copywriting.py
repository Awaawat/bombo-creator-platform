"""Persistence helpers for authenticated creator copywriting resources."""
from __future__ import annotations

import json
from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session


def list_skills(db: Session, user_id: int) -> list[dict[str, Any]]:
    rows = db.execute(text("""
        SELECT id, owner_user_id, name, description, instruction, status, version, created_at, updated_at
        FROM creator_writing_skills
        WHERE status = 'active' AND (owner_user_id IS NULL OR owner_user_id = :uid)
        ORDER BY (owner_user_id IS NOT NULL), name, id
    """), {"uid": user_id}).mappings().all()
    return [dict(row) for row in rows]


def create_private_skill(db: Session, user_id: int, *, name: str, description: str, instruction: str) -> dict[str, Any]:
    row = db.execute(text("""
        INSERT INTO creator_writing_skills(owner_user_id, owner_scope, name, description, instruction)
        VALUES (:uid, :uid, :name, :description, :instruction)
        RETURNING id, owner_user_id, owner_scope, name, description, instruction, status, version, created_at, updated_at
    """), {"uid": user_id, "name": name, "description": description,
          "instruction": instruction}).mappings().one()
    return dict(row)


def update_private_skill(
    db: Session, user_id: int, skill_id: int, *, expected_version: int,
    name: str, description: str, instruction: str,
) -> dict[str, Any]:
    row = db.execute(text("""
        UPDATE creator_writing_skills SET name=:name, description=:description,
            instruction=:instruction, version=version+1, updated_at=CURRENT_TIMESTAMP
        WHERE id=:sid AND owner_user_id=:uid AND status='active' AND version=:version
        RETURNING id, owner_user_id, owner_scope, name, description, instruction, status, version, created_at, updated_at
    """), {"sid": skill_id, "uid": user_id, "version": expected_version,
          "name": name, "description": description, "instruction": instruction}).mappings().first()
    if row is not None:
        return dict(row)
    current = db.execute(text("SELECT version FROM creator_writing_skills WHERE id=:sid AND owner_user_id=:uid AND status='active'"),
                         {"sid": skill_id, "uid": user_id}).scalar_one_or_none()
    if current is None:
        raise HTTPException(status_code=404, detail="写作 Skill 不存在")
    raise HTTPException(status_code=409, detail="Skill 已在其他页面更新，请刷新后再保存")


def archive_private_skill(db: Session, user_id: int, skill_id: int) -> dict[str, Any]:
    row = db.execute(text("""
        UPDATE creator_writing_skills SET status='archived', version=version+1, updated_at=CURRENT_TIMESTAMP
        WHERE id=:sid AND owner_user_id=:uid AND status='active'
        RETURNING id, owner_user_id, owner_scope, name, description, instruction, status, version, created_at, updated_at
    """), {"sid": skill_id, "uid": user_id}).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="写作 Skill 不存在")
    return dict(row)


def get_owned_skill(db: Session, user_id: int, skill_id: int, *, lock: bool = False) -> dict[str, Any]:
    suffix = " FOR UPDATE" if lock else ""
    row = db.execute(text(f"""
        SELECT id, owner_user_id, owner_scope, name, description, instruction, status, version, created_at, updated_at
        FROM creator_writing_skills
        WHERE id = :sid AND status = 'active'
          AND (owner_user_id IS NULL OR owner_user_id = :uid){suffix}
    """), {"sid": skill_id, "uid": user_id}).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="写作 Skill 不存在")
    return dict(row)


def get_private_skill(db: Session, user_id: int, skill_id: int, *, lock: bool = False) -> dict[str, Any]:
    suffix = " FOR UPDATE" if lock else ""
    row = db.execute(text(f"""
        SELECT id, owner_user_id, owner_scope, name, description, instruction, status, version, created_at, updated_at
        FROM creator_writing_skills
        WHERE id = :sid AND owner_user_id = :uid AND status = 'active'{suffix}
    """), {"sid": skill_id, "uid": user_id}).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="写作 Skill 不存在")
    return dict(row)


def create_draft_session(
    db: Session,
    *,
    user_id: int,
    account_id: int,
    idea: str,
    skill_id: int | None = None,
    source_batch_id: int | None = None,
    source_experiment_id: int | None = None,
    source_topic_index: int | None = None,
    source_topic: dict[str, Any] | None = None,
) -> dict[str, Any]:
    source_values = (source_batch_id is not None or source_experiment_id is not None, source_topic_index is not None, source_topic is not None)
    if (source_batch_id is not None and source_experiment_id is not None) or (any(source_values) and not all(source_values)):
        raise ValueError("verified topic source and snapshot must be supplied together")
    skill = get_owned_skill(db, user_id, skill_id) if skill_id is not None else None
    row = db.execute(text("""
        INSERT INTO creator_draft_sessions(
            user_id, account_id, source_batch_id, source_experiment_id, source_topic_index, source_topic, idea,
            skill_id, skill_owner_scope, skill_version, skill_snapshot
        )
        VALUES (:uid, :aid, :batch_id, :experiment_id, :topic_index, CAST(:topic AS jsonb), :idea,
                :skill_id, :skill_scope, :skill_version, CAST(:skill AS jsonb))
        RETURNING id, user_id, account_id, source_batch_id, source_experiment_id, source_topic_index, source_topic, idea,
                  skill_id, skill_owner_scope, skill_version, skill_snapshot, state,
                  head_version_id, created_at, updated_at
    """), {
        "uid": user_id,
        "aid": account_id,
        "batch_id": source_batch_id,
        "experiment_id": source_experiment_id,
        "topic_index": source_topic_index,
        "topic": json.dumps(source_topic, ensure_ascii=False) if source_topic is not None else None,
        "idea": idea,
        "skill_id": skill["id"] if skill else None,
        "skill_scope": skill["owner_scope"] if skill else None,
        "skill_version": skill["version"] if skill else None,
        "skill": json.dumps(skill, ensure_ascii=False, default=str) if skill else None,
    }).mappings().one()
    return dict(row)


def create_turn_claim(db: Session, *, user_id: int, session_id: int, client_turn_id: UUID, message: str) -> tuple[dict[str, Any], bool, dict[str, Any] | None]:
    session = db.execute(text("SELECT id FROM creator_draft_sessions WHERE id=:sid AND user_id=:uid FOR UPDATE"),
                         {"sid": session_id, "uid": user_id}).mappings().first()
    if session is None:
        raise HTTPException(status_code=404, detail="文案会话不存在")
    db.execute(text("""
        UPDATE creator_draft_messages SET state='failed' WHERE user_id=:uid AND session_id=:sid
          AND state='running' AND created_at < CURRENT_TIMESTAMP - INTERVAL '2 minutes'
    """), {'uid': user_id, 'sid': session_id})
    existing = db.execute(text("""
        SELECT * FROM creator_draft_messages WHERE user_id=:uid AND session_id=:sid
          AND client_turn_id=:turn_id AND role='user'
    """), {"uid": user_id, "sid": session_id, "turn_id": client_turn_id}).mappings().first()
    if existing:
        reply = db.execute(text("""
            SELECT * FROM creator_draft_messages WHERE user_id=:uid AND session_id=:sid
              AND reply_to_message_id=:message_id AND role='assistant'
        """), {"uid": user_id, "sid": session_id, "message_id": existing["id"]}).mappings().first()
        return dict(existing), False, dict(reply) if reply else None
    if db.execute(text("""
        SELECT 1 FROM creator_draft_messages WHERE user_id=:uid AND session_id=:sid AND state='running'
    """), {'uid': user_id, 'sid': session_id}).first():
        raise HTTPException(409, '上一轮仍在处理中，请稍后再发送')
    row = db.execute(text("""
        INSERT INTO creator_draft_messages(user_id,session_id,client_turn_id,role,text,state)
        VALUES (:uid,:sid,:turn_id,'user',:message,'running')
        RETURNING id,user_id,session_id,client_turn_id,role,text,state,created_at
    """), {"uid": user_id, "sid": session_id, "turn_id": client_turn_id, "message": message}).mappings().one()
    return dict(row), True, None


def valid_draft(content: Any) -> bool:
    def bounded(value, limit):
        return isinstance(value, str) and bool(value.strip()) and len(value) <= limit and '\x00' not in value
    return (isinstance(content, dict) and set(content) == {'title', 'body', 'hashtags'}
            and bounded(content['title'], 200) and bounded(content['body'], 20000)
            and isinstance(content['hashtags'], list) and len(content['hashtags']) <= 20
            and all(bounded(tag, 64) for tag in content['hashtags']))


def conversation_window(db: Session, user_id: int, session_id: int):
    rows = db.execute(text("""
        SELECT u.text AS request, a.text AS response FROM creator_draft_messages a
        JOIN creator_draft_messages u ON (u.user_id,u.session_id,u.id) = (a.user_id,a.session_id,a.reply_to_message_id)
        WHERE a.user_id=:uid AND a.session_id=:sid AND a.role='assistant'
          AND a.state='complete' AND u.state='complete' ORDER BY a.id DESC LIMIT 20
    """), {'uid': user_id, 'sid': session_id}).mappings()
    remaining = 96000
    history = []
    for row in rows:
        pair = [{'role':'user', 'text':row['request']}, {'role':'assistant', 'text':row['response']}]
        remaining -= len(json.dumps(pair, ensure_ascii=False).encode('utf-8'))
        if remaining < 0:
            break
        history[:0] = pair
    return history


def complete_turn(db: Session, *, user_id: int, session_id: int, turn_id: int, reply: str) -> dict[str, Any]:
    if not 1 <= len(reply) <= 132000:
        raise HTTPException(status_code=502, detail="文案服务返回无效结果")
    turn = db.execute(text("""
        UPDATE creator_draft_messages SET state='complete' WHERE user_id=:uid AND session_id=:sid
          AND id=:turn_id AND role='user' AND state='running'
        RETURNING id
    """), {"uid": user_id, "sid": session_id, "turn_id": turn_id}).mappings().first()
    if turn is None:
        raise HTTPException(status_code=409, detail="该轮创作已结束")
    return dict(db.execute(text("""
        INSERT INTO creator_draft_messages(user_id,session_id,reply_to_message_id,role,text,state)
        VALUES (:uid,:sid,:turn_id,'assistant',:reply,'complete')
        RETURNING id,user_id,session_id,reply_to_message_id,role,text,state,created_at
    """), {"uid": user_id, "sid": session_id, "turn_id": turn_id, "reply": reply}).mappings().one())


def fail_turn(db: Session, *, user_id: int, session_id: int, turn_id: int, cancelled: bool = False) -> None:
    db.execute(text("""
        UPDATE creator_draft_messages SET state=:state WHERE user_id=:uid AND session_id=:sid
          AND id=:turn_id AND role='user' AND state='running'
    """), {"uid": user_id, "sid": session_id, "turn_id": turn_id,
          "state": 'cancelled' if cancelled else 'failed'})


def list_draft_sessions(db: Session, *, user_id: int, account_id: int | None = None) -> list[dict[str, Any]]:
    rows = db.execute(text("""
        SELECT s.id,s.user_id,s.account_id,s.source_batch_id,s.source_experiment_id,s.source_topic_index,s.source_topic,s.idea,s.skill_id,
               s.skill_version,s.skill_snapshot,s.state,s.head_version_id,s.created_at,s.updated_at,
               COALESCE((SELECT max(m.created_at) FROM creator_draft_messages m WHERE m.user_id=s.user_id AND m.session_id=s.id),s.created_at) AS last_activity
        FROM creator_draft_sessions s WHERE s.user_id=:uid AND (:aid IS NULL OR s.account_id=:aid)
        ORDER BY last_activity DESC,s.id DESC
    """), {"uid": user_id, "aid": account_id}).mappings().all()
    return [dict(row) for row in rows]


def get_draft_session(db: Session, *, user_id: int, session_id: int) -> dict[str, Any]:
    session = db.execute(text("""
        SELECT s.id,s.user_id,s.account_id,s.source_batch_id,s.source_experiment_id,s.source_topic_index,s.source_topic,s.idea,s.skill_id,
               s.skill_version,s.skill_snapshot,s.state,s.head_version_id,s.created_at,s.updated_at
        FROM creator_draft_sessions s WHERE s.id=:sid AND s.user_id=:uid
    """), {"sid": session_id, "uid": user_id}).mappings().first()
    if session is None:
        raise HTTPException(status_code=404, detail="文案会话不存在")
    messages = db.execute(text("""
        SELECT id,session_id,client_turn_id,reply_to_message_id,role,text,state,created_at
        FROM creator_draft_messages WHERE user_id=:uid AND session_id=:sid ORDER BY id
    """), {"uid": user_id, "sid": session_id}).mappings().all()
    return {"session": dict(session), "messages": [dict(row) for row in messages],
            "versions": draft_versions(db, user_id, session_id)}


def draft_versions(db: Session, user_id: int, session_id: int, version_id: int | None = None):
    rows = db.execute(text("""
        SELECT id,session_id,source,title,body,hashtags,parent_version_id,source_message_id,created_at
        FROM creator_draft_versions WHERE user_id=:uid AND session_id=:sid
          AND (CAST(:vid AS bigint) IS NULL OR id=:vid) ORDER BY id
    """), {"uid": user_id, "sid": session_id, "vid": version_id}).mappings()
    return [dict(row) for row in rows]


def accept_agent_message(db: Session, *, user_id: int, session_id: int, message_id: int) -> dict[str, Any]:
    session = db.execute(text("SELECT head_version_id FROM creator_draft_sessions WHERE id=:sid AND user_id=:uid FOR UPDATE"),
                         {"sid": session_id, "uid": user_id}).mappings().first()
    if session is None:
        raise HTTPException(status_code=404, detail="文案会话不存在")
    message = db.execute(text("""
        SELECT id,text,state FROM creator_draft_messages WHERE user_id=:uid AND session_id=:sid AND id=:mid
          AND role='assistant' AND state='complete'
    """), {"uid": user_id, "sid": session_id, "mid": message_id}).mappings().first()
    if message is None:
        raise HTTPException(status_code=404, detail="可采纳的文案不存在")
    original = db.execute(text("""
        SELECT id, source_message_id FROM creator_draft_versions
        WHERE user_id=:uid AND session_id=:sid AND source='agent_original'
    """), {"uid": user_id, "sid": session_id}).mappings().first()
    if original is not None:
        if original['source_message_id'] != message_id:
            raise HTTPException(409, '已采纳另一稿，请进入工作区查看')
        selected_key = original['id']
        working = db.execute(text("SELECT id FROM creator_draft_versions WHERE user_id=:uid AND session_id=:sid AND source='user' AND parent_version_id=:original_id ORDER BY id LIMIT 1"),
                             {"uid": user_id, "sid": session_id, "original_id": selected_key}).scalar_one_or_none()
        return {"original_version_id": selected_key, "version_id": working or session["head_version_id"]}
    try:
        content = json.loads(message["text"])
    except (TypeError, json.JSONDecodeError):
        raise HTTPException(status_code=422, detail="文案结果格式无效") from None
    if not valid_draft(content):
        raise HTTPException(status_code=422, detail="文案结果格式无效")
    original = create_draft_original(db, user_id=user_id, session_id=session_id, source_message_id=message_id, **content)
    working = save_draft_version(db, user_id=user_id, session_id=session_id,
                                 expected_parent_id=original["id"], title=original["title"],
                                 body=original["body"], hashtags=original["hashtags"])
    return {"original_version_id": original["id"], "version_id": working["id"]}


def add_draft_message(
    db: Session,
    *,
    user_id: int,
    session_id: int,
    client_turn_id: UUID | None,
    role: str,
    message: str,
    state: str,
) -> dict[str, Any]:
    limit = 4000 if role == "user" else 132000
    if role not in ("user", "assistant") or not 1 <= len(message) <= limit:
        raise HTTPException(status_code=422, detail="创作消息长度无效")
    row = db.execute(text("""
        INSERT INTO creator_draft_messages(user_id, session_id, client_turn_id, role, text, state)
        VALUES (:uid, :sid, :turn_id, :role, :message, :state)
        RETURNING id, user_id, session_id, client_turn_id, role, text, state, created_at
    """), {"uid": user_id, "sid": session_id, "turn_id": client_turn_id,
          "role": role, "message": message, "state": state}).mappings().one()
    return dict(row)


def create_draft_original(
    db: Session, *, user_id: int, session_id: int, title: str,
    body: str, hashtags: list[str], source_message_id: int | None = None,
) -> dict[str, Any]:
    if not 1 <= len(title.strip()) <= 200 or len(body) > 20000:
        raise HTTPException(status_code=422, detail="文案标题或正文长度无效")
    if len(hashtags) > 20 or any(not isinstance(tag, str) or len(tag) > 64 for tag in hashtags):
        raise HTTPException(status_code=422, detail="话题数量或长度无效")
    row = db.execute(text("""
        INSERT INTO creator_draft_versions(user_id, session_id, source, title, body, hashtags, source_message_id)
        VALUES (:uid, :sid, 'agent_original', :title, :body, CAST(:hashtags AS jsonb), :source_message_id)
        RETURNING id, user_id, session_id, source, title, body, hashtags, parent_version_id, source_message_id, created_at
    """), {"uid": user_id, "sid": session_id, "title": title.strip(), "body": body,
          "hashtags": json.dumps(hashtags, ensure_ascii=False), "source_message_id": source_message_id}).mappings().one()
    db.execute(text("""
        UPDATE creator_draft_sessions SET head_version_id=:vid, updated_at=CURRENT_TIMESTAMP
        WHERE id=:sid AND user_id=:uid AND head_version_id IS NULL
    """), {"vid": row["id"], "sid": session_id, "uid": user_id})
    return dict(row)


def save_draft_version(
    db: Session,
    *,
    user_id: int,
    session_id: int,
    expected_parent_id: int,
    title: str,
    body: str,
    hashtags: list[str],
) -> dict[str, Any]:
    if not 1 <= len(title.strip()) <= 200 or len(body) > 20000:
        raise HTTPException(status_code=422, detail="文案标题或正文长度无效")
    if len(hashtags) > 20 or any(not isinstance(tag, str) or len(tag) > 64 for tag in hashtags):
        raise HTTPException(status_code=422, detail="话题数量或长度无效")
    session = db.execute(text("""
        SELECT head_version_id FROM creator_draft_sessions
        WHERE id=:sid AND user_id=:uid FOR UPDATE
    """), {"sid": session_id, "uid": user_id}).mappings().first()
    if session is None:
        raise HTTPException(status_code=404, detail="文案会话不存在")
    if session["head_version_id"] != expected_parent_id:
        raise HTTPException(status_code=409, detail="草稿版本已更新，请刷新后再保存")
    row = db.execute(text("""
        INSERT INTO creator_draft_versions(user_id, session_id, source, title, body, hashtags, parent_version_id)
        VALUES (:uid, :sid, 'user', :title, :body, CAST(:hashtags AS jsonb), :parent_id)
        RETURNING id, user_id, session_id, source, title, body, hashtags, parent_version_id, created_at
    """), {"uid": user_id, "sid": session_id, "title": title.strip(), "body": body,
          "hashtags": json.dumps(hashtags, ensure_ascii=False), "parent_id": expected_parent_id}).mappings().one()
    db.execute(text("""
        UPDATE creator_draft_sessions SET head_version_id=:vid, updated_at=CURRENT_TIMESTAMP
        WHERE id=:sid AND user_id=:uid AND head_version_id=:parent_id
    """), {"vid": row["id"], "sid": session_id, "uid": user_id, "parent_id": expected_parent_id})
    return dict(row)
