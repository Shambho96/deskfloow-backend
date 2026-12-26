import re
import uuid
from typing import Dict, Optional
from urllib.parse import urlparse

import boto3
from botocore.config import Config as BotoConfig

from app.config import settings

MAX_POS_IMAGE_BYTES = 5 * 1024 * 1024  # 5 MB hard cap for menu images

ALLOWED_IMAGE_CONTENT_TYPES: Dict[str, str] = {
    "image/jpeg": "jpg",
    "image/jpg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
    "image/gif": "gif",
}


def _get_s3_client():
    kwargs = {
        "region_name": settings.AWS_REGION,
        "endpoint_url": f"https://s3.{settings.AWS_REGION}.amazonaws.com",
        "config": BotoConfig(
            signature_version="s3v4",
            s3={"addressing_style": "virtual"},
        ),
    }
    if settings.AWS_ACCESS_KEY_ID and settings.AWS_SECRET_ACCESS_KEY:
        kwargs["aws_access_key_id"] = settings.AWS_ACCESS_KEY_ID
        kwargs["aws_secret_access_key"] = settings.AWS_SECRET_ACCESS_KEY
    return boto3.client("s3", **kwargs)


def _public_base_url() -> str:
    if settings.AWS_S3_PUBLIC_BASE_URL:
        return settings.AWS_S3_PUBLIC_BASE_URL.rstrip("/")
    return f"https://{settings.AWS_S3_BUCKET}.s3.{settings.AWS_REGION}.amazonaws.com"


def create_pos_menu_image_upload_url(
    outlet_id: int,
    filename: str,
    content_type: str,
    content_length: Optional[int] = None,
) -> Dict[str, str]:
    """Generates a short-lived S3 presigned PUT URL for a POS menu item image."""
    if not settings.AWS_S3_BUCKET:
        raise ValueError("AWS_S3_BUCKET is not configured on the server.")

    if content_length is not None:
        if content_length <= 0 or content_length > MAX_POS_IMAGE_BYTES:
            raise ValueError(f"Image size must be between 1 byte and {MAX_POS_IMAGE_BYTES // (1024 * 1024)} MB.")

    norm_type = (content_type or "").split(";")[0].strip().lower()
    ext = ALLOWED_IMAGE_CONTENT_TYPES.get(norm_type)
    if not ext:
        raise ValueError("Unsupported image type. Allowed: JPEG, PNG, WebP, GIF.")

    safe_stem = re.sub(r"[^a-zA-Z0-9_-]+", "-", (filename or "dish").rsplit(".", 1)[0]).strip("-")[:40] or "dish"
    object_key = f"pos-menu/outlet-{outlet_id}/{safe_stem}-{uuid.uuid4().hex[:12]}.{ext}"

    params = {
        "Bucket": settings.AWS_S3_BUCKET,
        "Key": object_key,
        "ContentType": norm_type,
    }
    if content_length is not None:
        params["ContentLength"] = int(content_length)

    client = _get_s3_client()
    upload_url = client.generate_presigned_url(
        ClientMethod="put_object",
        Params=params,
        ExpiresIn=300,
    )
    return {
        "upload_url": upload_url,
        "public_url": f"{_public_base_url()}/{object_key}",
        "object_key": object_key,
    }


def delete_s3_object_by_url(image_url: str, outlet_id: Optional[int] = None) -> None:
    """Best-effort deletion of an S3 object scoped strictly to the caller's outlet prefix."""
    if not image_url or not settings.AWS_S3_BUCKET:
        return
    try:
        parsed = urlparse(image_url)
        expected_base = urlparse(_public_base_url())
        if parsed.scheme not in ("http", "https") or parsed.netloc != expected_base.netloc:
            return
        key = parsed.path.lstrip("/")
        if ".." in key:
            return
        required_prefix = f"pos-menu/outlet-{int(outlet_id)}/" if outlet_id is not None else "pos-menu/"
        if not key.startswith(required_prefix):
            return
        client = _get_s3_client()
        client.delete_object(Bucket=settings.AWS_S3_BUCKET, Key=key)
    except Exception:
        pass
