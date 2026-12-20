"""Image workstream service helpers. All ownership is enforced by the caller-supplied user_id."""
from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Tuple
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session


def reference_limit(provider: str) -> int:
    limits = {'openai': 4, 'stability': 3}
    if provider not in limits:
        raise HTTPException(422, '暂不支持该生图供应商')
    return limits[provider]


def create_image_session(
    db: Session, *, user_id: int, draft_version_id: int,
    aspect_ratio: str, image_count: int, provider: Optional[str] = None,
    model_id: Optional[str] = None,
) -> Dict[str, Any]:
    """Create an image session bound to a Task 9A user draft version."""
    version = db.execute(text("""
        SELECT id FROM creator_draft_versions
        WHERE user_id=:uid AND id=:vid AND source='user'
    """), {"uid": user_id, "vid": draft_version_id}).mappings().first()
    if version is None:
        raise HTTPException(status_code=404, detail="文案版本不存在或不属于当前用户")
    if aspect_ratio not in ("3:4", "1:1"):
        raise HTTPException(status_code=422, detail="图片比例无效")
    provider = provider or 'openai'
    limit = reference_limit(provider)
    if not 1 <= image_count <= limit:
        raise HTTPException(status_code=422, detail=f'当前供应商每组支持 1–{limit} 张图片')
    row = db.execute(text("""
        INSERT INTO creator_image_sessions(user_id, draft_version_id, aspect_ratio, image_count, provider, model_id)
        VALUES (:uid, :vid, :ratio, :count, :provider, :model)
        RETURNING id, user_id, draft_version_id, aspect_ratio, image_count, status, provider, model_id, created_at
    """), {"uid": user_id, "vid": draft_version_id, "ratio": aspect_ratio,
           "count": image_count, "provider": provider, "model": model_id}).mappings().one()
    return dict(row)


def get_image_session(db: Session, *, user_id: int, session_id: int) -> Dict[str, Any]:
    """Return session + assets (sorted by ref_index). 404 if not owned."""
    session = db.execute(text("""
        SELECT id, user_id, draft_version_id, aspect_ratio, image_count, status, provider, model_id, created_at
        FROM creator_image_sessions WHERE user_id=:uid AND id=:sid
    """), {"uid": user_id, "sid": session_id}).mappings().first()
    if session is None:
        raise HTTPException(status_code=404, detail="图片会话不存在")
    assets = db.execute(text("""
        SELECT id, asset_type, mime_type, byte_size, ref_index, prompt, created_at
        FROM creator_image_assets
        WHERE user_id=:uid AND image_session_id=:sid
        ORDER BY COALESCE(ref_index, 999), id
    """), {"uid": user_id, "sid": session_id}).mappings().all()
    return {"session": dict(session), "assets": [dict(a) for a in assets]}


def add_reference_image(
    db: Session, *, user_id: int, image_session_id: int,
    storage_key: str, mime_type: str, byte_size: int,
    ref_index: int, width: Optional[int] = None, height: Optional[int] = None,
) -> Dict[str, Any]:
    """Insert a reference image asset. Only allowed when session is active."""
    status = db.execute(text(
        "SELECT status FROM creator_image_sessions WHERE user_id=:uid AND id=:sid"
    ), {"uid": user_id, "sid": image_session_id}).scalar_one_or_none()
    if status is None:
        raise HTTPException(status_code=404, detail="图片会话不存在")
    if status != "active":
        raise HTTPException(status_code=409, detail="图片会话已归档，不可再上传参考图")
    row = db.execute(text("""
        INSERT INTO creator_image_assets(user_id, image_session_id, asset_type, storage_key, mime_type, byte_size, ref_index, width, height)
        VALUES (:uid, :sid, 'reference', :key, :mime, :size, :idx, :w, :h)
        RETURNING id, user_id, image_session_id, asset_type, storage_key, mime_type, byte_size, ref_index, created_at
    """), {"uid": user_id, "sid": image_session_id, "key": storage_key, "mime": mime_type,
           "size": byte_size, "idx": ref_index, "w": width, "h": height}).mappings().one()
    return dict(row)


def create_image_task(
    db: Session, *, user_id: int, image_session_id: int,
    client_task_id: UUID, prompt_set: List[Dict[str, Any]],
) -> tuple[Dict[str, Any], bool]:
    """Create or replay an image generation task.

    Returns (task, just_created).
    just_created is True only when this call INSERTed the row;
    replays of an existing client_task_id return (task, False).
    """
    existing = db.execute(text("""
        SELECT id, user_id, image_session_id, client_task_id, status, prompt_set,
               generated_asset_ids, error_message, created_at
        FROM creator_image_tasks WHERE user_id=:uid AND client_task_id=CAST(:ctid AS uuid)
    """), {"uid": user_id, "ctid": str(client_task_id)}).mappings().first()
    if existing:
        if existing['image_session_id'] != image_session_id:
            raise HTTPException(409, '该任务 ID 已绑定其他图片会话')
        if existing['prompt_set'] != prompt_set:
            raise HTTPException(409, '该任务 ID 已绑定其他图片描述')
        return dict(existing), False
    running = db.execute(text("""
        SELECT id, user_id, image_session_id, client_task_id, status, prompt_set,
               generated_asset_ids, error_message, created_at
        FROM creator_image_tasks
        WHERE user_id=:uid AND image_session_id=:sid AND status='running'
        ORDER BY id DESC LIMIT 1
    """), {"uid": user_id, "sid": image_session_id}).mappings().first()
    if running:
        if running['prompt_set'] != prompt_set:
            raise HTTPException(409, '当前图片会话已有不同描述的生成任务正在运行')
        return dict(running), False
    try:
        row = db.execute(text("""
            INSERT INTO creator_image_tasks(user_id, image_session_id, client_task_id, prompt_set)
            VALUES (:uid, :sid, CAST(:ctid AS uuid), CAST(:prompts AS jsonb))
            RETURNING id, user_id, image_session_id, client_task_id, status, prompt_set, created_at
        """), {"uid": user_id, "sid": image_session_id, "ctid": str(client_task_id),
               "prompts": json.dumps(prompt_set, ensure_ascii=False)}).mappings().one()
        return dict(row), True
    except IntegrityError:
        # Concurrent insert with same client_task_id: roll back aborted txn, return winner
        db.rollback()
        winner = db.execute(text("""
            SELECT id, user_id, image_session_id, client_task_id, status, prompt_set,
                   generated_asset_ids, error_message, created_at
            FROM creator_image_tasks WHERE user_id=:uid AND client_task_id=CAST(:ctid AS uuid)
        """), {"uid": user_id, "ctid": str(client_task_id)}).mappings().first()
        if winner:
            return dict(winner), False
        raise


def get_image_task(db: Session, *, user_id: int, client_task_id: UUID) -> Dict[str, Any]:
    """Return an image task by client_task_id for the given user."""
    row = db.execute(text("""
        SELECT id, user_id, image_session_id, client_task_id, status, prompt_set,
               generated_asset_ids, error_message, created_at
        FROM creator_image_tasks WHERE user_id=:uid AND client_task_id=CAST(:ctid AS uuid)
    """), {"uid": user_id, "ctid": str(client_task_id)}).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="生成任务不存在")
    return dict(row)


def complete_image_task(db: Session, *, task_id: int, user_id: int, asset_ids: List[int]) -> None:
    db.execute(text("""
        UPDATE creator_image_tasks
        SET status='complete', generated_asset_ids=CAST(:ids AS bigint[]), updated_at=CURRENT_TIMESTAMP
        WHERE user_id=:uid AND id=:tid AND status='running'
    """), {"uid": user_id, "tid": task_id, "ids": asset_ids})


def fail_image_task(db: Session, *, task_id: int, user_id: int, error_message: str) -> None:
    db.execute(text("""
        UPDATE creator_image_tasks
        SET status='failed', error_message=:msg, updated_at=CURRENT_TIMESTAMP
        WHERE user_id=:uid AND id=:tid AND status='running'
    """), {"uid": user_id, "tid": task_id, "msg": error_message})
