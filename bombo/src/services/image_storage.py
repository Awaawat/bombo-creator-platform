"""Private object storage adapter for creator image assets."""
from __future__ import annotations

import io
import os
from datetime import timedelta
from typing import BinaryIO


class MinioImageStore:
    def __init__(self) -> None:
        from minio import Minio

        endpoint = os.getenv("MINIO_ENDPOINT", "minio:9000")
        self.bucket = os.getenv("MINIO_BUCKET", "bombo-assets")
        self.client = Minio(
            endpoint,
            access_key=os.getenv("MINIO_ROOT_USER", "bombo-minio"),
            secret_key=os.getenv("MINIO_ROOT_PASSWORD", "bombo-minio-secret"),
            secure=os.getenv("MINIO_SECURE", "false").lower() == "true",
        )

    def put(self, key: str, data: bytes, mime_type: str) -> str:
        self.client.put_object(
            self.bucket,
            key,
            io.BytesIO(data),
            length=len(data),
            content_type=mime_type,
        )
        return key

    def get(self, key: str) -> bytes:
        response = self.client.get_object(self.bucket, key)
        try:
            return response.read()
        finally:
            response.close()
            response.release_conn()

    def delete(self, key: str) -> None:
        self.client.remove_object(self.bucket, key)

    def presigned_get_url(self, key: str, expiry_seconds: int = 300) -> str:
        return self.client.presigned_get_object(
            self.bucket, key, expires=timedelta(seconds=expiry_seconds)
        )


_store: MinioImageStore | None = None


def image_store() -> MinioImageStore:
    global _store
    if _store is None:
        _store = MinioImageStore()
    return _store


def reset_image_store() -> None:
    """Test/process helper; production callers should keep the shared client."""
    global _store
    _store = None
