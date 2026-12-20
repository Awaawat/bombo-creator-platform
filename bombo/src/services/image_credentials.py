"""Encrypted storage for user-configured image-provider API credentials.

Fernet key is read from the CREATOR_IMAGE_FERNET_KEY environment variable.
When absent, credential endpoints return 503.
"""
from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.orm import Session

# Lazily initialised Fernet instance
_fernet = None


def _get_fernet():
    global _fernet
    if _fernet is None:
        key = os.getenv("CREATOR_IMAGE_FERNET_KEY", "").strip()
        if not key:
            raise HTTPException(status_code=503, detail="API key 服务未配置")
        from cryptography.fernet import Fernet
        _fernet = Fernet(key.encode("utf-8"))
    return _fernet


def save_credentials(db: Session, *, user_id: int, provider: str, api_key: str, model_id: str) -> Dict[str, Any]:
    """Encrypt and upsert a user's credential for a provider."""
    encrypted = _get_fernet().encrypt(api_key.encode("utf-8")).decode("ascii")
    db.execute(text("""
        INSERT INTO user_api_credentials(user_id, provider, api_key_encrypted, model_id, updated_at)
        VALUES (:uid, :provider, :key, :model, CURRENT_TIMESTAMP)
        ON CONFLICT (user_id, provider)
        DO UPDATE SET api_key_encrypted = EXCLUDED.api_key_encrypted,
                      model_id = EXCLUDED.model_id,
                      updated_at = CURRENT_TIMESTAMP
    """), {"uid": user_id, "provider": provider, "key": encrypted, "model": model_id})
    row = db.execute(text("""
        SELECT provider, model_id FROM user_api_credentials
        WHERE user_id=:uid AND provider=:provider
    """), {"uid": user_id, "provider": provider}).mappings().one()
    return dict(row)


def get_credentials(db: Session, *, user_id: int, provider: str) -> Dict[str, Any]:
    """Return the decrypted key for a specific provider. Raises 404 if not found."""
    row = db.execute(text("""
        SELECT api_key_encrypted, model_id FROM user_api_credentials
        WHERE user_id=:uid AND provider=:provider
    """), {"uid": user_id, "provider": provider}).mappings().first()
    if row is None:
        raise HTTPException(status_code=404, detail="该供应商尚未配置")
    key_bytes = row["api_key_encrypted"].encode("utf-8")
    decrypted = _get_fernet().decrypt(key_bytes).decode("utf-8")
    return {"provider": provider, "model_id": row["model_id"], "api_key": decrypted}


def list_providers(db: Session, *, user_id: int) -> List[Dict[str, str]]:
    """List configured providers without exposing the key."""
    rows = db.execute(text("""
        SELECT provider, model_id FROM user_api_credentials
        WHERE user_id=:uid ORDER BY provider
    """), {"uid": user_id}).mappings().all()
    return [{"provider": r["provider"], "model_id": r["model_id"]} for r in rows]
