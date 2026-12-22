"""Regional S3 service for secure short-lived presigned uploads and AI cleanup."""

import uuid
import boto3
from botocore.config import Config
from shared.config import (
    ALLOWED_IMAGE_MIME_TYPES,
    MAX_IMAGE_BYTES,
    PRESIGN_EXPIRATION_SECONDS,
    get_bucket_name,
    get_region,
)
from shared.responses import get_logger
from shared.validators import validate_mime_type

logger = get_logger(__name__)


def get_s3_client(region: str | None = None):
    """Create a regional SigV4 S3 client with explicit endpoint to avoid 307 redirects."""
    target_region = region or get_region()
    return boto3.client(
        "s3",
        region_name=target_region,
        endpoint_url=f"https://s3.{target_region}.amazonaws.com",
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "virtual"},
        ),
    )


def create_presigned_upload(raw_mime_type: str | None) -> dict:
    """Validate MIME type and issue a 60s SigV4 PUT presigned URL with UUID server key."""
    mime_type = validate_mime_type(raw_mime_type)
    bucket_name = get_bucket_name()
    region = get_region()

    ext = ALLOWED_IMAGE_MIME_TYPES[mime_type]
    s3_key = f"uploads/{uuid.uuid4()}.{ext}"

    s3_client = get_s3_client(region)
    upload_url = s3_client.generate_presigned_url(
        "put_object",
        Params={
            "Bucket": bucket_name,
            "Key": s3_key,
            "ContentType": mime_type,
        },
        ExpiresIn=PRESIGN_EXPIRATION_SECONDS,
    )

    final_url = f"https://{bucket_name}.s3.{region}.amazonaws.com/{s3_key}"
    logger.info("Issued presigned S3 upload key=%s mime=%s region=%s", s3_key, mime_type, region)

    return {
        "upload_url": upload_url,
        "s3_key": s3_key,
        "final_url": final_url,
        "content_type": mime_type,
        "expires_in": PRESIGN_EXPIRATION_SECONDS,
    }


def download_temp_image(object_key: str, fallback_mime: str) -> tuple[bytes, str]:
    """Download and validate a temporary image from the configured S3 bucket."""
    bucket_name = get_bucket_name()
    s3_client = get_s3_client()
    response = s3_client.get_object(Bucket=bucket_name, Key=object_key)
    data = response["Body"].read()

    if not data:
        raise ValueError("L'image uploadée sur S3 est vide.")
    if len(data) > MAX_IMAGE_BYTES:
        raise ValueError("L'image dépasse la taille maximale autorisée (10 Mo).")

    raw_ct = str(response.get("ContentType", fallback_mime)).split(";")[0].strip().lower()
    effective_mime = raw_ct if raw_ct in ALLOWED_IMAGE_MIME_TYPES else fallback_mime
    return data, effective_mime


def delete_temp_image_safely(object_key: str) -> None:
    """Immediately delete a temporary image after successful AI processing."""
    try:
        bucket_name = get_bucket_name()
        s3_client = get_s3_client()
        s3_client.delete_object(Bucket=bucket_name, Key=object_key)
        logger.info("Deleted temporary S3 image key=%s", object_key)
    except Exception as exc:
        logger.warning("Failed to delete temporary S3 image key=%s: %s", object_key, exc)
