"""Filesystem-backed artifact store.

Implements atomic temp-file rename, SHA-256, MIME validation, ownership
metadata, and TTL cleanup. Used for local ``stdio`` deployment.
"""

from __future__ import annotations

import asyncio
import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from ark_mcp.artifacts._base import (
    _MIME_TO_EXT,
    BaseArtifactStore,
    _is_trusted_host,
    _mime_to_ext,
    trusted_host_policy,
)
from ark_mcp.artifacts.store import ArtifactLocation, ArtifactMetadata
from ark_mcp.config.env import get_settings
from ark_mcp.domain.artifacts import ArtifactRef
from ark_mcp.observability.logger import info as log_info
from ark_mcp.observability.logger import warning as log_warning

if TYPE_CHECKING:
    from ark_mcp.security.auth_context import AuthContext
    from ark_mcp.security.safe_downloader import SafeDownloader

__all__ = ["FilesystemArtifactStore", "_is_trusted_host", "_mime_to_ext", "trusted_host_policy"]

_LEGACY_EXTENSIONS = ("", *sorted(set(_MIME_TO_EXT.values())))


class FilesystemArtifactStore(BaseArtifactStore):
    """Filesystem-backed artifact store for local ``stdio`` deployment."""

    _backend = "filesystem"

    def __init__(
        self,
        *,
        artifact_dir: str | None = None,
        ttl_seconds: int | None = None,
        downloader: SafeDownloader | None = None,
    ) -> None:
        settings = get_settings()
        self._base_dir = Path(artifact_dir or settings.artifact_dir).expanduser().resolve()
        self._base_dir.mkdir(parents=True, exist_ok=True)
        super().__init__(settings, ttl_seconds, downloader)

    def _metadata_path(self, artifact_id: str) -> Path:
        self._validate_artifact_id(artifact_id)
        return self._safe_path(artifact_id[:2], f"{artifact_id}.meta.json")

    def _safe_path(self, *parts: str) -> Path:
        path = self._base_dir.joinpath(*parts).resolve()
        try:
            path.relative_to(self._base_dir)
        except ValueError as exc:
            raise ValueError("Artifact path escapes the configured artifact directory.") from exc
        return path

    async def _save(self, raw: bytes, metadata: ArtifactMetadata) -> None:
        await asyncio.to_thread(self._write_pair, raw, metadata)

    def _write_pair(self, raw: bytes, metadata: ArtifactMetadata) -> None:
        ref = metadata.ref
        path = self._safe_path(ref.id[:2], ref.id + _mime_to_ext(ref.mime_type))
        meta_path = self._metadata_path(ref.id)
        self._atomic_write(path, raw)
        try:
            self._atomic_write(meta_path, metadata.model_dump_json().encode("utf-8"))
        except Exception:
            # A blob without its sidecar cannot be retrieved or expired.
            path.unlink(missing_ok=True)
            raise

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        """Atomically write bytes using a temporary file in the target directory."""
        path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=path.parent, prefix=".tmp_")
        try:
            with os.fdopen(fd, "wb") as file_obj:
                file_obj.write(data)
            os.replace(tmp_path, path)
        except Exception:
            if os.path.exists(tmp_path):
                os.unlink(tmp_path)
            raise

    async def locate(self, artifact_id: str, auth: AuthContext | None = None) -> ArtifactLocation:
        """Resolve the on-disk path and metadata of an owned artifact."""
        metadata = self._load_metadata(self._metadata_path(artifact_id))
        ref = self._owned_ref(artifact_id, metadata, auth)
        # Try the recorded format first. Older stores used bare IDs or different suffixes.
        expected = _mime_to_ext(ref.mime_type)
        for ext in dict.fromkeys((expected, *_LEGACY_EXTENSIONS)):
            path = self._safe_path(artifact_id[:2], artifact_id + ext)
            if path.is_file():
                return ArtifactLocation(path=path, ref=ref)
        raise FileNotFoundError(f"Artifact '{artifact_id}' not found.")

    async def _read(self, location: ArtifactLocation) -> bytes:
        if location.path is None:
            raise FileNotFoundError("Artifact path not found.")
        return await asyncio.to_thread(location.path.read_bytes)

    @staticmethod
    def _load_metadata(meta_path: Path) -> ArtifactMetadata:
        """Load v2 metadata, mapping legacy v1 records to the local owner."""
        if not meta_path.exists():
            raise FileNotFoundError("Artifact metadata not found.")

        raw_metadata = json.loads(meta_path.read_text())
        if raw_metadata.get("schema_version") == 2:
            return ArtifactMetadata.model_validate(raw_metadata)

        return ArtifactMetadata(
            ref=ArtifactRef.model_validate(raw_metadata),
            principal_id="local",
            tenant_id="local",
        )

    def _delete_expired_artifact(self, meta_file: Path, blobs: list[Path], now: datetime) -> bool:
        if meta_file.is_symlink():
            return False

        metadata = json.loads(meta_file.read_text())
        ref = metadata["ref"] if metadata.get("schema_version") == 2 else metadata
        expires_at = ref.get("expires_at")
        if not expires_at or datetime.fromisoformat(expires_at) > now:
            return False

        artifact_id = ref["id"]
        if self._metadata_path(artifact_id) != meta_file:
            raise ValueError("Artifact ID does not match its metadata path.")

        for blob in blobs:
            if blob.is_symlink() or blob.is_file():
                blob.unlink(missing_ok=True)
        meta_file.unlink()
        return True

    async def delete_expired(self, now: datetime | None = None) -> int:
        """Delete expired artifacts without blocking the event loop during a sweep."""
        return await asyncio.to_thread(self._sweep, now or datetime.now(UTC))

    def _sweep(self, now: datetime) -> int:
        deleted = 0
        for shard in self._base_dir.glob("[0-9a-f][0-9a-f]"):
            try:
                if shard.is_symlink() or not shard.is_dir():
                    continue
                entries = list(shard.iterdir())
            except OSError as exc:
                log_warning(
                    "artifact_shard_scan_failed", shard=shard.name, error=type(exc).__name__
                )
                continue
            # Index each shard once. The first dot separates the exact UUID from
            # any extension, including retired formats unknown to this version.
            blobs: dict[str, list[Path]] = {}
            sidecars = []
            for path in entries:
                if path.name.endswith(".meta.json"):
                    sidecars.append(path)
                else:
                    blobs.setdefault(path.name.partition(".")[0], []).append(path)
            for meta_file in sidecars:
                artifact_id = meta_file.name.removesuffix(".meta.json")
                try:
                    if self._delete_expired_artifact(meta_file, blobs.get(artifact_id, []), now):
                        deleted += 1
                except Exception as exc:
                    log_warning(
                        "artifact_cleanup_error", meta_file=str(meta_file), error=type(exc).__name__
                    )

        if deleted:
            log_info("artifacts_expired_deleted", count=deleted)
        return deleted
