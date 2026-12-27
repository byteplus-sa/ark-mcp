"""Validation, ownership, metadata and metrics shared by both artifact backends."""

from __future__ import annotations

import hashlib
import uuid
from abc import abstractmethod
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from ark_mcp.artifacts.store import (
    ArtifactLocation,
    ArtifactMetadata,
    ArtifactPersistenceError,
    ArtifactPersistenceErrorCode,
    ArtifactStore,
    StoredArtifact,
    artifact_base64_limit_bytes,
    artifact_limit_bytes,
)
from ark_mcp.domain.artifacts import ArtifactRef, MediaType
from ark_mcp.observability.logger import info as log_info
from ark_mcp.observability.metrics import ARTIFACT_OPERATIONS
from ark_mcp.security.auth_context import AuthContext
from ark_mcp.security.media_policy import (
    decode_base64_safely,
    validate_audio_mime,
    validate_image_mime,
    validate_video_mime,
)
from ark_mcp.security.safe_downloader import (
    SafeDownloader,
    SafeDownloadError,
    SafeDownloadErrorCode,
)

if TYPE_CHECKING:
    from collections.abc import Callable

    from ark_mcp.config.env import Settings

# Host allowlist for downloading provider output URLs.
_TRUSTED_HOST_SUFFIXES: tuple[str, ...] = (
    ".bytepluses.com",
    ".byteplus.com",
    ".bytedance.com",
    ".bytednsdoc.com",
    ".volces.com",
)


def _is_trusted_host(hostname: str) -> bool:
    """Check if a hostname is in the trusted provider/TOS allowlist."""
    return hostname.lower().endswith(_TRUSTED_HOST_SUFFIXES)


def trusted_host_policy(extra_suffixes: tuple[str, ...] = ()) -> Callable[[str], bool]:
    """Return the host predicate: the global allowlist plus per-call ``extra_suffixes``.

    Extra suffixes let one caller (for example OmniHuman output downloads) trust a
    provider CDN without widening the policy for every other tool.
    """
    if not extra_suffixes:
        return _is_trusted_host
    if any(not suffix.startswith(".") for suffix in extra_suffixes):
        raise ValueError("Extra trusted host suffixes must start with a dot.")
    suffixes = _TRUSTED_HOST_SUFFIXES + tuple(s.lower() for s in extra_suffixes)

    def is_trusted(hostname: str) -> bool:
        return hostname.lower().endswith(suffixes)

    return is_trusted


# Generic binary content-types that carry no useful file-type signal. When a
# provider returns one of these for a known file extension (e.g. .mp4), keep
# the caller-supplied MIME type instead of adopting the generic header.
_GENERIC_OCTET_STREAM: frozenset[str] = frozenset(
    {
        "application/octet-stream",
        "binary/octet-stream",
    }
)


def _translate_download_error(exc: SafeDownloadError) -> ArtifactPersistenceError:
    code_map: dict[SafeDownloadErrorCode, ArtifactPersistenceErrorCode] = {
        "untrusted_host": "untrusted_output_host",
        "redirect_rejected": "untrusted_output_host",
        "too_large": "output_too_large",
        "source_expired": "source_expired",
        "invalid_url": "download_failed",
        "http_error": "download_failed",
        "network_error": "download_failed",
    }
    return ArtifactPersistenceError(
        code_map[exc.code],
        exc.safe_message,
        retryable=exc.retryable,
    )


_MIME_TO_EXT: dict[str, str] = {
    "audio/wav": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp3": ".mp3",
    "audio/aac": ".aac",
    "audio/mp4": ".m4a",
    "audio/flac": ".flac",
    "audio/ogg": ".ogg",
    "audio/pcm": ".pcm",
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "video/mp4": ".mp4",
    "video/quicktime": ".mov",
    "video/webm": ".webm",
}


def _mime_to_ext(mime_type: str) -> str:
    return _MIME_TO_EXT.get(mime_type, "")


class BaseArtifactStore(ArtifactStore):
    """Keep provider input handling and the persisted sidecar contract identical."""

    _backend: str

    def __init__(
        self, settings: Settings, ttl_seconds: int | None, downloader: SafeDownloader | None
    ) -> None:
        self._ttl_seconds = ttl_seconds or settings.artifact_ttl_seconds
        self._downloader = downloader or SafeDownloader(
            timeout=settings.artifact_download_timeout_seconds,
            connect_timeout=settings.connect_timeout_ms / 1000,
            max_attempts=settings.artifact_download_max_attempts,
        )

    @staticmethod
    def _validate_artifact_id(artifact_id: str) -> None:
        try:
            parsed = uuid.UUID(artifact_id, version=4)
        except (ValueError, AttributeError) as exc:
            raise ValueError(f"Invalid artifact ID format: '{artifact_id}'") from exc
        if str(parsed) != artifact_id:
            raise ValueError(f"Invalid artifact ID format: '{artifact_id}'")

    @staticmethod
    def _owned_ref(
        artifact_id: str, metadata: ArtifactMetadata, auth: AuthContext | None
    ) -> ArtifactRef:
        if metadata.ref.id != artifact_id:
            raise FileNotFoundError(f"Artifact '{artifact_id}' not found.")
        owner = auth or AuthContext()
        if metadata.principal_id != owner.principal_id or metadata.tenant_id != owner.tenant_id:
            raise PermissionError("Artifact is not owned by the current principal.")
        return metadata.ref

    async def put_base64(
        self,
        data: str,
        media_type: MediaType,
        mime_type: str,
        source_expires_at: str | None = None,
        auth: AuthContext | None = None,
    ) -> ArtifactRef:
        """Store Base64-encoded media and return a durable artifact reference."""
        raw = decode_base64_safely(data, artifact_base64_limit_bytes(media_type), label=media_type)
        return await self._store_bytes(raw, media_type, mime_type, source_expires_at, auth)

    async def copy_from_trusted_url(
        self,
        url: str,
        media_type: MediaType,
        mime_type: str,
        source_expires_at: str | None = None,
        auth: AuthContext | None = None,
        extra_trusted_host_suffixes: tuple[str, ...] = (),
        *,
        max_download_bytes: int | None = None,
    ) -> ArtifactRef:
        """Download media from a trusted provider URL and store it.

        Only downloads from configured BytePlus/TOS host allowlists, plus any
        ``extra_trusted_host_suffixes`` (dot-prefixed) granted for this call.
        Validates URL, MIME, and size before storage.
        """
        trusted_hosts = trusted_host_policy(extra_trusted_host_suffixes)
        max_bytes = (
            artifact_limit_bytes(media_type) if max_download_bytes is None else max_download_bytes
        )
        try:
            downloaded = await self._downloader.download(
                url,
                trusted_hosts=trusted_hosts,
                max_bytes=max_bytes,
            )
        except SafeDownloadError as exc:
            raise _translate_download_error(exc) from exc

        # Validate MIME from content-type if the header is present.
        content_type = downloaded.content_type or ""
        if content_type and content_type != mime_type and content_type not in _GENERIC_OCTET_STREAM:
            log_info(
                "artifact_mime_mismatch",
                expected=mime_type,
                actual=content_type,
                url_host="trusted-provider",
            )
            mime_type = content_type

        if len(downloaded.body) > max_bytes:
            raise ArtifactPersistenceError(
                "output_too_large",
                f"Provider output exceeds the {max_bytes}-byte artifact limit.",
                retryable=False,
            )

        try:
            return await self._store_bytes(
                downloaded.body, media_type, mime_type, source_expires_at, auth
            )
        except ArtifactPersistenceError:
            raise
        except ValueError as exc:
            raise ArtifactPersistenceError(
                "invalid_output_mime",
                "Provider output has an unsupported media type.",
                retryable=False,
            ) from exc
        except OSError as exc:
            raise ArtifactPersistenceError(
                "storage_failed",
                "Provider output could not be written to artifact storage.",
                retryable=True,
            ) from exc

    async def _store_bytes(
        self,
        raw: bytes,
        media_type: MediaType,
        mime_type: str,
        source_expires_at: str | None,
        auth: AuthContext | None,
    ) -> ArtifactRef:
        """Store raw bytes atomically and return an ``ArtifactRef``."""
        {
            "image": validate_image_mime,
            "audio": validate_audio_mime,
            "video": validate_video_mime,
        }[media_type](mime_type)

        owner = auth or AuthContext()
        artifact_id = str(uuid.uuid4())
        sha256 = hashlib.sha256(raw).hexdigest()
        now = datetime.now(UTC)
        expires_at = now + timedelta(seconds=self._ttl_seconds)

        ref = ArtifactRef(
            id=artifact_id,
            uri=f"seed-media://artifacts/{artifact_id}",
            media_type=media_type,
            mime_type=mime_type,
            bytes=len(raw),
            sha256=sha256,
            created_at=now.isoformat(),
            expires_at=expires_at.isoformat(),
            source_expires_at=source_expires_at,
        )

        # Write versioned ownership metadata alongside the artifact.
        metadata = ArtifactMetadata(
            ref=ref,
            principal_id=owner.principal_id,
            tenant_id=owner.tenant_id,
        )
        await self._save(raw, metadata)
        log_info(
            "artifact_stored",
            artifact_id=artifact_id,
            media_type=media_type,
            mime_type=mime_type,
            bytes=len(raw),
            backend=self._backend,
        )
        ARTIFACT_OPERATIONS.labels(
            operation="put",
            status="success",
            media_type=media_type,
        ).inc()
        return ref

    @abstractmethod
    async def _save(self, raw: bytes, metadata: ArtifactMetadata) -> None:
        """Publish the data first and the ownership sidecar last."""

    @abstractmethod
    async def _read(self, location: ArtifactLocation) -> bytes:
        """Read bytes from a location verified by this backend."""

    async def get(self, artifact_id: str, auth: AuthContext | None = None) -> StoredArtifact:
        """Retrieve bytes only after checking the sidecar ID, tenant and principal."""
        location = await self.locate(artifact_id, auth)
        ref = location.ref
        data = await self._read(location)
        ARTIFACT_OPERATIONS.labels(
            operation="get", status="success", media_type=ref.media_type
        ).inc()
        return StoredArtifact(
            data=data,
            media_type=ref.media_type,
            mime_type=ref.mime_type,
            artifact_id=artifact_id,
            expires_at=ref.expires_at,
        )

    async def close(self) -> None:
        await self._downloader.close()
