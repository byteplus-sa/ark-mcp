"""Offline checks of the no-argument S3 smoke command with the real gateway."""

from __future__ import annotations

import os
import subprocess
import sys
from functools import partial
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from botocore.exceptions import ClientError
from scripts import smoke_test_s3 as smoke


def test_cli_import_order_constructs_tls_client_in_a_clean_process(tmp_path):
    # Pytest has already imported ark_mcp and patched SSLContext at collection.
    # Exercise the actual SDK constructor before any application imports.
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
from unittest.mock import patch
from urllib.parse import urlsplit
with patch("socket.socket.connect", side_effect=AssertionError("network disabled")):
    from scripts import smoke_test_s3
    client = smoke_test_s3._client(smoke_test_s3.get_settings())
    url = client.generate_presigned_url("get_object", Params={"Bucket":"isolated-bucket", "Key":"test"})
    assert urlsplit(url).hostname.endswith("s3.ap-southeast-1.amazonaws.com")
    client.close()
""",
        ],
        cwd=Path(__file__).resolve().parents[2],
        env={
            "HOME": str(tmp_path),
            "PYTHONPATH": "src",
            "ARK_MCP_ENV_FILE": os.devnull,
            "AWS_CONFIG_FILE": os.devnull,
            "AWS_SHARED_CREDENTIALS_FILE": os.devnull,
            "AWS_EC2_METADATA_DISABLED": "true",
            "OBJECT_STORAGE_BACKEND": "s3",
            "S3_REGION": "ap-southeast-1",
            "S3_BUCKET": "isolated-bucket",
            "S3_ACCESS_KEY": "synthetic",
            "S3_SECRET_KEY": uuid4().hex,
        },
        check=True,
        timeout=20,
    )


def failure(code: str, status: int) -> ClientError:
    return ClientError(
        {
            "Error": {"Code": code, "Message": "private-error"},
            "ResponseMetadata": {"HTTPStatusCode": status},
        },
        "Smoke",
    )


class Bucket:
    """One writable test key at a time, plus unrelated data outside the run."""

    def __init__(self):
        self.mode = None
        self.problem = None
        self.objects = {"references/image/smoke-test-upload": {"Body": b"keep"}}
        self.writes = []
        self.deletes = []
        self.downloads = []
        self.closed = False

    def get_bucket_versioning(self, *, Bucket):
        assert Bucket == "isolated-bucket"
        return {"Status": self.mode} if self.mode else {}

    def head_object(self, *, Bucket, Key, VersionId=None):
        assert Bucket == "isolated-bucket"
        if self.problem == "denied":
            raise failure("AccessDenied", 403)
        if self.problem == "missing-head-response":
            return None
        if self.problem == "collision":
            return {"Metadata": {}}
        if Key not in self.objects:
            raise failure("404", 404)
        item = self.objects[Key]
        if VersionId:
            assert item["VersionId"] == VersionId
        return item.copy()

    def put_object(self, *, Bucket, Key, Body, ContentType, Metadata, IfNoneMatch):
        assert Bucket == "isolated-bucket" and IfNoneMatch == "*"
        assert Key not in self.objects
        if self.problem == "race":
            self.objects[Key] = {"Metadata": {}, "Body": b"keep"}
            raise failure("PreconditionFailed", 412)
        self.writes.append(Key)
        item = {
            "Body": Body,
            "ContentType": ContentType,
            "Metadata": Metadata,
            "ETag": f'"{uuid4().hex}"',
        }
        if self.mode and self.problem != "missing-version":
            item["VersionId"] = "null" if self.mode == "Suspended" else uuid4().hex
        self.objects[Key] = item
        if self.problem == "lost-put":
            raise TimeoutError("private-error")
        return item.copy()

    def delete_object(self, *, Bucket, Key, IfMatch, VersionId=None):
        assert Bucket == "isolated-bucket" and Key in self.writes
        assert IfMatch == self.objects[Key]["ETag"]
        assert VersionId == self.objects[Key].get("VersionId")
        self.deletes.append(Key)
        if self.problem == "denied-delete":
            raise failure("AccessDenied", 403)
        if self.problem != "retained":
            del self.objects[Key]
        return {}

    def generate_presigned_url(self, operation, *, Params, ExpiresIn):
        assert operation == "get_object" and Params["Bucket"] == "isolated-bucket"
        return f"https://storage.example.test/{Params['Key']}?private-signature={ExpiresIn}"

    def download(self, request):
        key = request.url.path.removeprefix("/")
        item = self.objects[key]
        self.downloads.append(key)
        body, mime, status = item["Body"], item["ContentType"], 200
        if len(self.downloads) == 2:
            if self.problem == "wrong-content":
                body = body[::-1]
            if self.problem == "short":
                body = body[:-1]
            if self.problem == "wrong-type":
                mime = "text/plain"
            if self.problem == "redirect":
                status = 302
            if self.problem == "replaced":
                item["Metadata"] = {"ark-smoke": "different-run"}
            if self.problem == "changed-etag":
                item["ETag"] = '"different"'
        return httpx.Response(
            status,
            headers={"Content-Type": mime, "Location": "https://other.invalid/"},
            stream=httpx.ByteStream(body),
        )

    def close(self):
        self.closed = True


@pytest.fixture
def bucket(monkeypatch):
    bucket = Bucket()
    monkeypatch.setenv("OBJECT_STORAGE_BACKEND", "s3")
    monkeypatch.setenv("S3_BUCKET", "isolated-bucket")
    monkeypatch.setenv("S3_REGION", "ap-southeast-1")
    monkeypatch.setenv("S3_ACCESS_KEY", "synthetic")
    monkeypatch.setenv("S3_SECRET_KEY", "synthetic")

    def connect(service, **params):
        assert service == "s3" and params["region_name"] == "ap-southeast-1"
        assert params["aws_access_key_id"] == params["aws_secret_access_key"] == "synthetic"
        return bucket

    monkeypatch.setattr(smoke.boto3, "client", connect)
    monkeypatch.setattr(
        smoke.httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(bucket.download)),
    )
    return bucket


@pytest.mark.parametrize("mode", [None, "Enabled", "Suspended"])
async def test_multiple_runs_only_remove_their_own_exact_versions(bucket, mode):
    bucket.mode = mode
    for _ in range(2):
        assert await smoke.main() == 0
    assert len(set(bucket.writes)) == 4
    assert all(key.startswith("references/smoke-") for key in bucket.writes)
    assert bucket.downloads == [key for key in bucket.writes for _ in range(2)]
    assert bucket.writes == bucket.deletes
    assert bucket.objects == {"references/image/smoke-test-upload": {"Body": b"keep"}}
    assert bucket.closed


@pytest.mark.parametrize("problem", ["collision", "denied", "race", "missing-head-response"])
async def test_preexisting_or_inaccessible_object_is_never_changed(bucket, problem):
    bucket.problem = problem
    assert await smoke.main() == 1
    assert not bucket.writes and not bucket.deletes
    assert all(item["Body"] == b"keep" for item in bucket.objects.values())
    assert bucket.closed


@pytest.mark.parametrize(
    "problem", ["wrong-content", "short", "wrong-type", "redirect", "lost-put"]
)
async def test_bad_download_or_lost_response_fails_and_reconciles_the_write(
    bucket, problem, capsys
):
    bucket.problem = problem
    bucket.mode = "Enabled"
    assert await smoke.main() == 1
    assert len(bucket.writes) == 1 and bucket.writes == bucket.deletes
    assert len(bucket.downloads) == (0 if problem == "lost-put" else 2)
    output = capsys.readouterr()
    assert "private-" not in output.out + output.err
    assert "Cleanup unverified" not in output.err


@pytest.mark.parametrize(
    "problem", ["missing-version", "changed-etag", "replaced", "denied-delete", "retained"]
)
async def test_unsafe_or_unverified_cleanup_is_never_reported_as_success(bucket, problem, capsys):
    bucket.problem = problem
    bucket.mode = "Enabled"
    assert await smoke.main() == 1
    assert len(bucket.writes) == 1 and bucket.writes[0] in bucket.objects
    if problem not in {"denied-delete", "retained"}:
        assert not bucket.deletes
    output = capsys.readouterr()
    assert "Cleanup unverified" in output.err and bucket.writes[0] in output.err
    assert "private-" not in output.out + output.err


@pytest.mark.parametrize(
    "name,value",
    [
        ("OBJECT_STORAGE_BACKEND", "tos"),
        ("S3_REGION", ""),
        ("S3_ENDPOINT", "http://untrusted.example.test"),
    ],
)
async def test_unsafe_configuration_never_opens_a_client(bucket, monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    monkeypatch.setattr(
        smoke.boto3, "client", lambda *_a, **_kw: pytest.fail("unexpected dispatch")
    )
    assert await smoke.main() == 1
