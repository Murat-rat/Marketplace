"""All S3 calls of the seller Lambda (kept here so tests can replace them).

The bucket is private. Sellers upload straight to S3 with a short-lived
pre-signed POST whose conditions pin the exact key, the Content-Type and the
size; the Lambda then checks the object before linking it to a product.

Nothing touches the network at import time: the client is created lazily.

Environment:
    IMAGES_BUCKET   name of the private S3 bucket
"""

import os

MAX_BYTES = 5 * 1024 * 1024
POST_EXPIRES_SECONDS = 300

_client = None


def _s3():
    global _client
    if _client is None:
        import boto3  # included in the Lambda runtime
        from botocore.config import Config
        # SigV4 like common/s3_urls.py; short timeouts so a missing VPC
        # endpoint fails fast instead of eating the whole Lambda timeout.
        _client = boto3.client("s3", config=Config(
            signature_version="s3v4",
            connect_timeout=3,
            read_timeout=5,
            retries={"max_attempts": 2},
        ))
    return _client


def bucket() -> str | None:
    return os.environ.get("IMAGES_BUCKET") or None


def presigned_post(key: str, content_type: str) -> dict:
    """Return {"url", "fields"} for a browser-style POST upload of exactly `key`.

    boto3 adds the bucket and the exact key to the policy conditions itself.
    """
    return _s3().generate_presigned_post(
        Bucket=bucket(),
        Key=key,
        Fields={"Content-Type": content_type},
        Conditions=[
            {"Content-Type": content_type},
            ["content-length-range", 1, MAX_BYTES],
        ],
        ExpiresIn=POST_EXPIRES_SECONDS,
    )


def head(key: str) -> dict | None:
    """Return {"size", "content_type"} of the object, or None if it does not exist."""
    from botocore.exceptions import ClientError
    try:
        meta = _s3().head_object(Bucket=bucket(), Key=key)
    except ClientError as err:
        if err.response.get("Error", {}).get("Code") in ("404", "NoSuchKey", "NotFound"):
            return None
        raise
    return {"size": meta.get("ContentLength", 0), "content_type": meta.get("ContentType", "")}


def read_head(key: str, n: int = 16) -> bytes:
    """Return the first `n` bytes of the object (ranged GET, never the whole file)."""
    obj = _s3().get_object(Bucket=bucket(), Key=key, Range=f"bytes=0-{n - 1}")
    body = obj["Body"]
    try:
        return body.read(n)
    finally:
        body.close()


def delete(key: str) -> None:
    _s3().delete_object(Bucket=bucket(), Key=key)
