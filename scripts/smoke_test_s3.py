"""Exercise the configured S3 gateway without submitting inference requests.

Run with an explicitly scoped test bucket and OBJECT_STORAGE_BACKEND=s3:
    uv run python scripts/smoke_test_s3.py

Requires versioning discovery, object HEAD/GET, conditional PUT and DELETE,
and permission to verify absence. Versioned buckets also need version reads
and deletes. Use an isolated bucket with test retention for interrupted runs.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from contextlib import closing
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

from ark_mcp.config.env import Settings, get_settings
from ark_mcp.providers.s3.client import S3Gateway

# Initialize ark_mcp's TLS trust store before botocore captures SSLContext.
# isort: split
import boto3
import httpx
from botocore.config import Config
from botocore.exceptions import ClientError
from pyvips import Image


class SmokeFailure(Exception):
    """A fixed, safe diagnostic. Never echo provider errors or signed URLs."""


def _client(settings: Settings) -> Any:
    if settings.object_storage_backend != "s3" or not settings.has_s3:
        raise SmokeFailure("Select the S3 backend and configure its test bucket.")
    if not settings.s3_region.strip() or "s3_region" not in settings.model_fields_set:
        raise SmokeFailure("Set S3_REGION explicitly.")
    endpoint = settings.s3_endpoint or None
    if endpoint:
        url = urlsplit(endpoint)
        local = url.scheme == "http" and url.hostname in {"127.0.0.1", "::1", "localhost"}
        if (
            (url.scheme != "https" and not local)
            or not url.hostname
            or url.username is not None
            or url.query
            or url.fragment
        ):
            raise SmokeFailure("Use an HTTPS S3 endpoint or local loopback test service.")
    elif settings.s3_region != "us-east-1":
        # Match S3Gateway. A global presigned URL can redirect to the bucket region.
        endpoint = f"https://s3.{settings.s3_region}.amazonaws.com"
    return boto3.client(
        "s3",
        aws_access_key_id=settings.s3_access_key,
        aws_secret_access_key=settings.s3_secret_key,
        region_name=settings.s3_region,
        endpoint_url=endpoint,
        config=Config(
            signature_version="s3v4",
            s3={"addressing_style": "path"} if settings.s3_endpoint else {},
            ignore_configured_endpoint_urls=True,
            retries={"total_max_attempts": 1},
        ),
    )


def _head(client: Any, target: dict[str, str]) -> dict[str, Any] | None:
    try:
        result = client.head_object(**target)
    except ClientError as exc:
        meta = exc.response.get("ResponseMetadata", {})
        if (
            meta.get("HTTPStatusCode") == 404
            and exc.response.get("Error", {}).get("Code")
            in {"404", "NoSuchKey", "NoSuchVersion", "NotFound"}
            and "x-amz-delete-marker" not in meta.get("HTTPHeaders", {})
        ):
            return None
        raise
    if not isinstance(result, dict):
        raise SmokeFailure("Invalid object metadata. Cannot verify existence.")
    return result


class SmokeObject:
    """Add create-only semantics and retain the PUT receipt the gateway discards."""

    def __init__(self, client: Any, bucket: str, key: str) -> None:
        self.client = client
        self.generate_presigned_url = client.generate_presigned_url
        self.target = {"Bucket": bucket, "Key": key}
        self.marker = uuid4().hex
        self.receipt: dict[str, Any] = {}

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        if any(kwargs.get(k) != v for k, v in self.target.items()):
            raise SmokeFailure("Unexpected upload target.")
        self.receipt = self.client.put_object(
            **kwargs, IfNoneMatch="*", Metadata={"ark-smoke": self.marker}
        )
        return self.receipt

    def cleanup(self, versioned: bool) -> None:
        # A timed-out PUT may have committed. Only our independent marker can
        # authorize reconciliation, even when the original response was lost.
        target = self.target.copy()
        if version := self.receipt.get("VersionId"):
            target["VersionId"] = version
        head = _head(self.client, target)
        if head is None or head.get("Metadata", {}).get("ark-smoke") != self.marker:
            raise SmokeFailure("Cannot confirm object ownership.")
        observed = head.get("VersionId")
        if (version and observed != version) or (versioned and not observed):
            raise SmokeFailure("Cannot confirm exact object version.")
        if observed:
            target["VersionId"] = observed
        etag = head.get("ETag")
        if not etag or etag == "*" or self.receipt.get("ETag", etag) != etag:
            raise SmokeFailure("Cannot confirm object ETag.")
        self.client.delete_object(**target, IfMatch=etag)
        if _head(self.client, target) is not None:
            raise SmokeFailure("Object still exists after cleanup.")


async def _check_download(http: httpx.AsyncClient, url: str, data: bytes, mime: str) -> None:
    async with http.stream("GET", url) as response:
        if response.status_code != 200 or response.headers.get("content-type") != mime:
            raise SmokeFailure("Unexpected download status or media type.")
        offset = 0
        async for part in response.aiter_raw():
            if data[offset : offset + len(part)] != part:
                raise SmokeFailure("Downloaded content differs.")
            offset += len(part)
        if offset != len(data):
            raise SmokeFailure("Incomplete download.")


async def _roundtrip(
    client: Any,
    http: httpx.AsyncClient,
    settings: Settings,
    key: str,
    data: bytes,
    mime: str,
    versioned: bool,
) -> None:
    obj = SmokeObject(client, settings.s3_bucket, key)
    if await asyncio.to_thread(_head, client, obj.target) is not None:
        raise SmokeFailure("Object already exists. No write attempted.")
    gateway = S3Gateway(client=obj, bucket=settings.s3_bucket)
    try:
        write = asyncio.create_task(gateway.upload_bytes(key=key, data=data, mime_type=mime))
        try:
            await asyncio.shield(write)
        except asyncio.CancelledError:
            # The gateway writes in a thread. Wait for it before checking ownership.
            await write
            raise
        for ttl in (60, 120):
            url = await gateway.presign_get(key=key, expires=ttl)
            await _check_download(http, url, data, mime)
    finally:
        await gateway.close()
        try:
            await asyncio.to_thread(obj.cleanup, versioned)
        except Exception:
            print(f"Cleanup unverified. Reconcile only this test key: {key}", file=sys.stderr)
            raise


async def main() -> int:
    try:
        settings = get_settings()
        with closing(_client(settings)) as client:
            policy = await asyncio.to_thread(
                client.get_bucket_versioning, Bucket=settings.s3_bucket
            )
            if (
                policy.get("Status") not in (None, "Enabled", "Suspended")
                or policy.get("MFADelete") == "Enabled"
            ):
                raise SmokeFailure("Bucket requires unsupported version cleanup.")
            run = uuid4()
            png = Image.new_from_memory(run.bytes, 2, 2, 4, "uchar").pngsave_buffer()
            # Container header only. This exercises storage MIME handling, never inference.
            video = b"\x00\x00\x00\x14ftypmp42\x00\x00\x00\x00mp42\x00\x00\x00\x18free" + run.bytes
            async with httpx.AsyncClient(timeout=30, follow_redirects=False) as http:
                for mime, payload in (("image/png", png), ("video/mp4", video)):
                    key = f"references/smoke-{run.hex}/{mime.split('/')[0]}/{uuid4()}"
                    await _roundtrip(
                        client, http, settings, key, payload, mime, bool(policy.get("Status"))
                    )
    except SmokeFailure as exc:
        print(f"S3 smoke failed. {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"S3 smoke failed ({type(exc).__name__}).", file=sys.stderr)
        return 1
    print("S3 smoke passed. Two uploads, four verified downloads and both objects removed.")
    return 0


if __name__ == "__main__":
    argparse.ArgumentParser(description=__doc__).parse_args()
    sys.exit(asyncio.run(main()))
