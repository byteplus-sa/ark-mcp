"""History-derived properties for artifact identity, delivery, expiry and uploads."""

from __future__ import annotations

import base64
import gzip
import json
import os
from datetime import UTC, datetime, timedelta
from itertools import product
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from ark_mcp.artifacts.export import LocalExportTarget, export_refs
from ark_mcp.artifacts.filesystem_store import FilesystemArtifactStore, trusted_host_policy
from ark_mcp.artifacts.image_inspection import inspect_image_bytes
from ark_mcp.artifacts.object_storage_store import ObjectStorageArtifactStore
from ark_mcp.artifacts.store import artifact_base64_limit_bytes, artifact_limit_bytes
from ark_mcp.domain.artifacts import MediaType
from ark_mcp.security import output_paths
from ark_mcp.security.auth_context import AuthContext
from ark_mcp.security.media_policy import check_base64_size
from ark_mcp.security.output_paths import OutputPathError, resolve_output_path, write_output_file
from ark_mcp.security.safe_downloader import SafeDownloader, SafeDownloadError
from ark_mcp.security.url_policy import UrlValidationError, validate_url
from ark_mcp.tools._persistence import persist_base64
from ark_mcp.tools.media_presign import validate_object_key
from ark_mcp.tools.media_upload import (
    MediaUploadInput,
    MediaUploadItem,
    UploadRequest,
    media_upload,
)
from ark_mcp.tools.seed_media_get_artifact import SeedMediaGetArtifactInput, seed_media_get_artifact
from tests.fixtures.fake_context import FakeContext
from tests.fixtures.images import solid_image
from tests.unit.test_object_storage_presign import FakeDownloader, FakeGateway


@pytest.mark.parametrize("backend", ["filesystem", "object_storage"])
async def test_artifact_reads_bind_bytes_id_ttl_and_both_owner_fields(
    backend: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2170d2f, 0a53f3f, bcdd8ed. Swapping valid sidecars must never transfer access."""
    gateway = FakeGateway()
    monkeypatch.setattr(
        "ark_mcp.artifacts.object_storage_store.make_object_storage_gateway", lambda _: gateway
    )
    store = (
        FilesystemArtifactStore(artifact_dir=str(tmp_path))
        if backend == "filesystem"
        else ObjectStorageArtifactStore(downloader=FakeDownloader(gateway))
    )
    owner = AuthContext(principal_id="a", tenant_id="x")
    monkeypatch.setattr(
        "ark_mcp.tools.seed_media_get_artifact.get_runtime",
        lambda _: SimpleNamespace(artifact_store=store),
    )
    monkeypatch.setattr("ark_mcp.tools.seed_media_get_artifact.get_principal", lambda _: owner)
    try:
        for mime, ext in [
            ("image/png", ".png"),
            ("audio/wav", ".wav"),
            ("video/quicktime", ".mov"),
        ]:
            kind = MediaType(mime.split("/")[0])
            ref = await store.put_base64(
                "eA==", kind, mime, auth=owner, source_expires_at="2000-01-01T00:00:00Z"
            )
            result = await seed_media_get_artifact(
                SeedMediaGetArtifactInput(artifact_id=ref.id), FakeContext()
            )
            assert (result.data, result.expires_at, result.sha256) == (
                "eA==",
                ref.expires_at,
                ref.sha256,
            )
            for principal, tenant in product("ab", "xy"):
                other = AuthContext(principal_id=principal, tenant_id=tenant)
                if other != owner:
                    for read in (store.locate, store.get):
                        with pytest.raises(PermissionError):
                            await read(ref.id, auth=other)
            second = await store.put_base64("eQ==", kind, mime)
            if backend == "filesystem":
                location = await store.locate(ref.id, owner)
                assert location.path.suffix == ext
                metadata = location.path.with_suffix(".meta.json")
                metadata.write_bytes(
                    (await store.locate(second.id)).path.with_suffix(".meta.json").read_bytes()
                )
            else:
                gateway.objects[f"artifacts/{ref.id[:2]}/{ref.id}.meta.json"] = gateway.objects[
                    f"artifacts/{second.id[:2]}/{second.id}.meta.json"
                ]
            for read in (store.locate, store.get):
                with pytest.raises(FileNotFoundError):
                    await read(ref.id)
    finally:
        await store.close()


async def test_expiry_is_exact_id_scoped_and_idempotent(tmp_path: Path) -> None:
    """17a58be. Mixed v1/v2, retired suffixes and exact TTL boundaries in the same shard."""
    now = datetime.now(UTC)
    shard = tmp_path / "ab"
    shard.mkdir()
    kept = set()
    cases = product((1, 2), (-1, 0, 1), ("", ".retired", ".old.format"))
    for index, (version, offset, suffix) in enumerate(cases):
        key = f"ab000000-0000-4000-8000-{index:012x}"
        ref = {"id": key, "expires_at": (now + timedelta(seconds=offset)).isoformat()}
        blob, meta, other = (shard / (key + ext) for ext in (suffix, ".meta.json", "-another"))
        blob.write_bytes(b"x")
        meta.write_text(json.dumps(ref if version == 1 else {"schema_version": 2, "ref": ref}))
        other.touch()
        kept.add(other)
        if offset > 0:
            kept.update([blob, meta])
    store = FilesystemArtifactStore(artifact_dir=str(tmp_path))
    try:
        assert await store.delete_expired(now) == 12
        assert await store.delete_expired(now) == 0
        assert set(shard.iterdir()) == kept
    finally:
        await store.close()


async def test_failed_sidecar_leaves_no_orphan_or_lost_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """5bd0821, 0c8d5f4. Repeated failures preserve all billed siblings in order."""
    store = FilesystemArtifactStore(artifact_dir=str(tmp_path))
    write = store._atomic_write

    def fail_sidecar(path: Path, data: bytes) -> None:
        if path.name.endswith(".meta.json"):
            raise OSError("offline")
        write(path, data)

    monkeypatch.setattr(store, "_atomic_write", fail_sidecar)
    payloads = [bytes(range(n)) for n in range(1, 5)]
    try:
        refs = [
            await persist_base64(
                store,
                data=base64.b64encode(raw).decode(),
                media_type=MediaType.AUDIO,
                mime_type="audio/wav",
                source_expires_at=None,
                auth=None,
            )
            for raw in payloads
        ]
        assert not any(p.is_file() for p in tmp_path.rglob("*"))
        for overwrite in (False, True):
            target = LocalExportTarget(tmp_path, [tmp_path], is_dir=True, overwrite=overwrite)
            saved = await export_refs(store, refs, target, auth=None)
            assert [Path(ref.local_path).read_bytes() for ref in saved] == payloads
    finally:
        await store.close()


def test_output_caps_cover_exact_decoded_sizes_without_allocating_large_buffers() -> None:
    """d72cf09, 97902dd. Inline audio is uncapped, image and video caps are inclusive."""
    assert artifact_base64_limit_bytes(MediaType.AUDIO) is None
    for media, mib in [(MediaType.AUDIO, 10), (MediaType.IMAGE, 32), (MediaType.VIDEO, 200)]:
        cap = artifact_limit_bytes(media)
        assert cap == mib * 1024 * 1024
        if media != MediaType.AUDIO:
            assert artifact_base64_limit_bytes(media) == cap
    for raw_size in range(1, 10):
        encoded = base64.b64encode(bytes(raw_size)).decode()
        assert check_base64_size(encoded, raw_size) == raw_size
        with pytest.raises(ValueError):
            check_base64_size(encoded, raw_size - 1)


def test_transparency_depends_on_minimum_alpha_and_not_pixel_position() -> None:
    """e09048e. Move a single nonopaque pixel across an otherwise opaque image."""
    for alpha, pos in product((0, 1, 254, 255), ((0, 0), (1, 1), (2, 2))):
        image = solid_image((3, 3), (255, 255, 255, 255))
        marked = image.draw_rect((255, 255, 255, alpha), *pos, 1, 1, fill=True)
        inspection = inspect_image_bytes(marked.pngsave_buffer())
        assert inspection.status == "verified"
        assert inspection.has_transparency == (alpha < 255)


def test_host_scope_and_mixed_dns_fail_closed(capfd: pytest.CaptureFixture[str]) -> None:
    """f31330b, 5c88027, 8a0b08e. Scoped suffixes never expand the next call."""
    for domain in (
        "byteplus.com",
        "bytepluses.com",
        "bytednsdoc.com",
        "bytedance.com",
        "volces.com",
        "tiktokcdn.com",
    ):
        for case, extra in product((str.upper, str.lower), ((), (".tiktokcdn.com",))):
            trusted = trusted_host_policy(extra)
            assert trusted(case(f"media.{domain}")) == (bool(extra) or domain != "tiktokcdn.com")
            for host in (domain, "prefix" + domain, domain + ".example.org"):
                assert not trusted(case(host))
    for address in ("127.0.0.1", "::1", "10.0.0.2"):
        values = (address, "93.184.216.34")
        for addresses in (values, values[::-1]):
            with pytest.raises(UrlValidationError) as caught:
                validate_url(
                    "https://private.example.org/data", resolver=lambda *_args, ips=addresses: ips
                )
            output = str(capfd.readouterr()) + caught.value.safe_message
            assert address not in output and "private.example.org" not in output


@pytest.mark.parametrize("status", [403, 404, 408, 410, 429, 500, 503])
async def test_retry_classification_depends_on_status_not_error_page_size(status: int) -> None:
    """5bd0821. Retry once for transient errors, never for policy or expiry failures."""
    for size in (0, 16, 17):
        count = 0

        def handle(request: httpx.Request, error_size: int = size) -> httpx.Response:
            nonlocal count
            count += 1
            if count == 1:
                return httpx.Response(status, content=b"x" * error_size)
            return httpx.Response(200, content=b"ok")

        client = SafeDownloader(
            transport=httpx.MockTransport(handle), max_attempts=2, retry_base_delay_seconds=0
        )
        try:
            request = client.download(
                "https://cdn.byteplus.com/file", trusted_hosts=trusted_host_policy(), max_bytes=16
            )
            if status in (408, 429, 500, 503):
                assert (await request).body == b"ok" and count == 2
            else:
                with pytest.raises(SafeDownloadError) as caught:
                    await request
                assert count == 1 and not caught.value.retryable
                assert caught.value.code == (
                    "source_expired" if status in (404, 410) else "http_error"
                )
        finally:
            await client.close()


async def test_compressed_output_is_decoded_once_and_bounded_by_decoded_length() -> None:
    for size in (128, 129, 1024):
        raw = b"z" * size

        def response(request: httpx.Request, payload: bytes = raw) -> httpx.Response:
            return httpx.Response(
                200, headers={"content-encoding": "gzip"}, content=gzip.compress(payload)
            )

        client = SafeDownloader(transport=httpx.MockTransport(response))
        try:
            for limit in (size - 1, size, size + 1):
                task = client.download(
                    "https://cdn.byteplus.com/file",
                    trusted_hosts=trusted_host_policy(),
                    max_bytes=limit,
                )
                if size <= limit:
                    assert (await task).body == raw
                else:
                    with pytest.raises(SafeDownloadError) as caught:
                        await task
                    assert caught.value.code == "too_large"
        finally:
            await client.close()


@pytest.mark.parametrize("portable", [True, False])
def test_output_publication_is_idempotent_and_replaces_only_with_consent(
    portable: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """6318b5a, 85b9066. Chunk boundaries and read permissions cannot alter overwrite policy."""
    if portable:
        monkeypatch.setattr(output_paths, "_DIR_FD_SUPPORTED", False)
    monkeypatch.setattr(output_paths, "_COMPARE_CHUNK_BYTES", 3)
    with pytest.raises(OutputPathError):
        resolve_output_path(str(tmp_path), roots=[tmp_path], kind="file")
    target = tmp_path / "media"

    def write(data: bytes, overwrite: bool = False) -> str:
        return write_output_file(target, data, roots=[tmp_path], overwrite=overwrite).status

    for size in range(8):
        data = bytes(range(size))
        write(data, overwrite=True)
        assert write(data) == "already_present"
        for i in range(size):
            other = data[:i] + b"z" + data[i + 1 :]
            with pytest.raises(OutputPathError):
                write(other)
            assert target.read_bytes() == data

    open_file = os.open

    def deny_read(
        path: str | Path, flags: int, mode: int = 0o777, *, dir_fd: int | None = None
    ) -> int:
        if Path(path).name == target.name:
            raise PermissionError
        return open_file(path, flags, mode, dir_fd=dir_fd)

    with monkeypatch.context() as patch:
        patch.setattr(output_paths.os, "open", deny_read)
        with pytest.raises(OutputPathError):
            write(b"new")
        assert write(b"new", overwrite=True) == "overwritten"
    assert target.read_bytes() == b"new"


async def test_background_exports_use_configured_roots_when_session_missing(tmp_path: Path) -> None:
    """82cde37. Every absent session variant preserves configured roots."""
    settings = SimpleNamespace(output_root_paths=[str(tmp_path)])
    for context in (None, FakeContext(), SimpleNamespace(session=None)):
        assert await output_paths.allowed_output_roots(context, settings) == [tmp_path.resolve()]


def test_uploaded_keys_are_reusable_and_exactly_one_nonempty_source_is_required() -> None:
    """ea76ae0. Exhaust short prefix strings including a final newline."""
    for data, path in product((None, "", "eA=="), (None, "", "/example.png")):
        if (data, path) not in ((None, "/example.png"), ("eA==", None)):
            with pytest.raises(ValueError):
                UploadRequest(media_type="image", mime_type="image/png", data=data, file_path=path)
    for length in range(1, 4):
        for chars in product("a0_-/\né", repeat=length):
            prefix = "".join(chars)
            key = prefix + "/image/example"
            if prefix[0] not in "a0" or any(c not in "a0_-/" for c in prefix) or "//" in key:
                with pytest.raises(ValueError):
                    UploadRequest(
                        media_type="image", mime_type="image/png", data="eA==", key_prefix=prefix
                    )
                with pytest.raises(ValueError):
                    validate_object_key(prefix)
            else:
                item = UploadRequest(
                    media_type="image", mime_type="image/png", data="eA==", key_prefix=prefix
                )
                assert validate_object_key(key) == f"{item.key_prefix}/image/example"


async def test_upload_limits_are_enforced_on_decoded_batch_before_dispatch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """551e05b. Every split of a five-byte upload exceeds the same four-byte budget."""
    settings = SimpleNamespace(has_object_storage=True, media_upload_batch_max_bytes=4)
    monkeypatch.setattr("ark_mcp.tools.media_upload.get_settings", lambda: settings)
    for split in range(1, 5):
        items = [
            MediaUploadItem(
                media_type="image", mime_type="image/png", data=base64.b64encode(bytes(n)).decode()
            )
            for n in (split, 5 - split)
        ]
        with pytest.raises(ValueError, match="MEDIA_UPLOAD_BATCH_MAX_BYTES"):
            await media_upload(MediaUploadInput(items=items), FakeContext())


async def test_unavailable_shard_does_not_block_unrelated_expiry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(UTC)
    store = FilesystemArtifactStore(artifact_dir=str(tmp_path))
    original = Path.iterdir

    def unavailable(path: Path):
        if path.name == "aa":
            raise PermissionError("inaccessible")
        return original(path)

    for name in ("aa", "bb", "cc"):
        shard = tmp_path / name
        shard.mkdir()
        key = name + "000000-0000-4000-8000-000000000001"
        (shard / f"{key}.meta.json").write_text(
            json.dumps({"id": key, "expires_at": now.isoformat()})
        )
    monkeypatch.setattr(Path, "iterdir", unavailable)
    try:
        assert await store.delete_expired(now) == 2
        assert len(list(original(tmp_path / "aa"))) == 1
    finally:
        await store.close()


def test_object_storage_factory_uses_selected_account_and_region(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from unittest.mock import Mock

    from ark_mcp.config.env import Settings, get_settings
    from ark_mcp.providers.object_storage import make_object_storage_gateway

    outer = get_settings()
    for backend, path, key in (
        ("s3", "ark_mcp.providers.s3.client.boto3.client", "region_name"),
        ("tos", "ark_mcp.providers.tos.client.tos.TosClientV2", "region"),
    ):
        factory = Mock()
        monkeypatch.setattr(path, factory)
        for region in ("region-a", "region-b"):
            values = {
                f"{backend.upper()}_{k}": value
                for k, value in (
                    ("BUCKET", "fixture"),
                    ("ACCESS_KEY", "synthetic"),
                    ("SECRET_KEY", "synthetic"),
                    ("REGION", region),
                )
            }
            settings = Settings(_env_file=None, OBJECT_STORAGE_BACKEND=backend, **values)
            make_object_storage_gateway(settings)
            assert factory.call_args.kwargs[key] == region
            assert get_settings() is outer
