"""Object-storage artifact store.

Persists generated media and its ownership metadata into the configured TOS or
S3 bucket instead of the pod-local filesystem, so durable ``seed-media://``
resources survive across replicas.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ark_mcp.artifacts._base import BaseArtifactStore, _mime_to_ext
from ark_mcp.artifacts.store import (
    ArtifactLocation,
    ArtifactMetadata,
    ArtifactPersistenceError,
    PresignedArtifact,
    artifact_limit_bytes,
)
from ark_mcp.config.env import get_settings
from ark_mcp.domain.artifacts import MediaType
from ark_mcp.domain.errors import ProviderError
from ark_mcp.observability.logger import debug as log_debug
from ark_mcp.providers.object_storage import make_object_storage_gateway
from ark_mcp.providers.retry import call_with_retry
from ark_mcp.security.safe_downloader import SafeDownloadError

if TYPE_CHECKING:
    from datetime import datetime

    from ark_mcp.config.env import Settings
    from ark_mcp.security.auth_context import AuthContext
    from ark_mcp.security.safe_downloader import SafeDownloader


def _trust_self_minted_host(_hostname: str) -> bool:
    return True


class ObjectStorageArtifactStore(BaseArtifactStore):
    """Artifact store backed by the configured TOS/S3 object-storage gateway."""

    _backend = "object_storage"

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        ttl_seconds: int | None = None,
        downloader: SafeDownloader | None = None,
    ) -> None:
        resolved = settings or get_settings()
        super().__init__(resolved, ttl_seconds, downloader)
        self._gateway = make_object_storage_gateway(resolved)
        self._sweep_logged = False

    @staticmethod
    def _data_key(artifact_id: str, ext: str) -> str:
        return f"artifacts/{artifact_id[:2]}/{artifact_id}{ext}"

    @staticmethod
    def _meta_key(artifact_id: str) -> str:
        return f"artifacts/{artifact_id[:2]}/{artifact_id}.meta.json"

    async def _save(self, raw: bytes, metadata: ArtifactMetadata) -> None:
        ref = metadata.ref
        await self._upload_with_retry(
            key=self._data_key(ref.id, _mime_to_ext(ref.mime_type)),
            data=raw,
            mime_type=ref.mime_type,
        )
        await self._upload_with_retry(
            key=self._meta_key(ref.id),
            data=metadata.model_dump_json().encode("utf-8"),
            mime_type="application/json",
        )

    async def _upload_with_retry(self, *, key: str, data: bytes, mime_type: str) -> None:
        """Upload one object, retrying transient provider failures.

        Object keys are fixed per artifact, so a repeated PUT is idempotent.
        Final failures surface as ``ArtifactPersistenceError('storage_failed')``.
        """
        try:
            await call_with_retry(
                lambda: self._gateway.upload_bytes(key=key, data=data, mime_type=mime_type)
            )
        except ProviderError as exc:
            raise ArtifactPersistenceError(
                "storage_failed",
                "Provider output could not be written to artifact storage.",
                retryable=exc.retryable,
            ) from exc

    async def _download_object(self, key: str, max_bytes: int) -> bytes:
        presigned = await self._gateway.presign_get(key=key)
        downloaded = await self._downloader.download(
            presigned,
            trusted_hosts=_trust_self_minted_host,
            max_bytes=max_bytes,
        )
        return downloaded.body

    async def _read(self, location: ArtifactLocation) -> bytes:
        ref = location.ref
        max_bytes = artifact_limit_bytes(ref.media_type)
        if ref.media_type == MediaType.AUDIO and ref.bytes is not None:
            max_bytes = max(1, ref.bytes)
        ext = _mime_to_ext(ref.mime_type)
        try:
            return await self._download_object(
                self._data_key(ref.id, ext),
                max_bytes,
            )
        except SafeDownloadError as exc:
            raise FileNotFoundError(f"Artifact '{ref.id}' not found.") from exc

    async def locate(self, artifact_id: str, auth: AuthContext | None = None) -> ArtifactLocation:
        """Return artifact metadata with no local path (object storage backend)."""
        self._validate_artifact_id(artifact_id)
        try:
            meta_bytes = await self._download_object(self._meta_key(artifact_id), 1_048_576)
            metadata = ArtifactMetadata.model_validate_json(meta_bytes)
        except (SafeDownloadError, ValueError) as exc:
            raise FileNotFoundError(f"Artifact '{artifact_id}' not found.") from exc

        return ArtifactLocation(path=None, ref=self._owned_ref(artifact_id, metadata, auth))

    async def presign(
        self,
        artifact_id: str,
        *,
        expires_in_seconds: int,
        auth: AuthContext | None = None,
    ) -> PresignedArtifact:
        """Mint a presigned GET URL for an artifact owned by ``auth``."""
        location = await self.locate(artifact_id, auth)
        key = self._data_key(artifact_id, _mime_to_ext(location.ref.mime_type))
        url = await self._gateway.presign_get(key=key, expires=expires_in_seconds)
        return PresignedArtifact(url=url, ref=location.ref)

    async def delete_expired(self, now: datetime) -> int:
        if not self._sweep_logged:
            log_debug("object_artifact_sweep_unsupported", backend="object_storage")
            self._sweep_logged = True
        return 0

    async def close(self) -> None:
        try:
            await self._gateway.close()
        finally:
            await super().close()
