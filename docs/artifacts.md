# Durable Artifacts

Provider media URLs expire. By default the server saves generated media in
the artifact store and exposes it as a stable MCP resource
`seed-media://artifacts/{artifact_id}`.
This document describes the artifact store, its lifecycle, and the
ownership model.

**Seed TTS is different:** `seed_tts_generate` aggregates provider HTTP JSONL
into complete audio and always persists it. There is no `persist=false`, live
MCP audio stream, or provider download URL to recover with
`seed_media_persist_url`. Retain the resolved `output_format`, particularly for
raw PCM; word alignments use seconds and do not establish full audio duration.
Use artifact reads/export or optional stdio `output_path`/`overwrite`.
See [Seed TTS 3.0](seed-tts.md).

## Two expiry windows — keep them distinct

| Concept | Where | Default | Meaning |
|---|---|---|---|
| **Provider URL expiry** (`source_expires_at`) | On `ArtifactRef` or the OmniHuman poll result | 2h for Seed Audio 1.0, 24h for Seedream and Seedance, about 1h for OmniHuman, none for Seed TTS | Estimated lifetime of the original provider link |
| **Local artifact TTL** (`expires_at`) | on `ArtifactRef`, from `ARTIFACT_TTL_SECONDS` | 604800 (7 days), must be `> 0` | how long the persisted copy is kept |

Seed Audio 1.5 persists returned audio tracks and requested video by default.
It returns subtitle files as temporary provider URLs. Its result leaves
`source_expires_at` unset for audio tracks and video.

The local TTL is **independent** of the provider URL expiry. Even after the
provider URL has expired, the `seed-media://artifacts/{id}` resource remains
readable until the local TTL elapses.

## Storage backend

Two backends are available. `filesystem` stores artifacts on local disk;
`object_storage` stores them in the configured TOS/S3 bucket (via
`ObjectStorageArtifactStore`). For `object_storage`, TTL enforcement is
delegated to a bucket lifecycle policy — `delete_expired` is a no-op there.

| Env var | Default | Notes |
|---|---|---|
| `ARTIFACT_BACKEND` | `"filesystem"` | `filesystem` or `object_storage` (requires TOS/S3 credentials) |
| `ARTIFACT_DIR` | `~/.ark-mcp/artifacts` | local media + `runtime.sqlite3` state; resolved via `Path(...).expanduser().resolve()` |
| `ARTIFACT_TTL_SECONDS` | `604800` (7 days) | must be `> 0` |

`FilesystemArtifactStore` (`artifacts/filesystem_store.py`) lays out
artifacts **sharded by the first 2 characters of the UUIDv4 id**:

```text
<artifact_dir>/
└── <id[:2]>/
    ├── <id>[.<ext>]         # raw media bytes, with a known MIME extension when available
    └── <id>.meta.json       # ArtifactMetadata sidecar
```

- `artifact_id` is `str(uuid.uuid4())` — a canonical UUIDv4 string. Any
  non-UUIDv4 id is rejected by `_validate_artifact_id`, and `_safe_path`
  resolves the joined path and ensures it stays inside the base directory
  (path-traversal guard).
- Writes are **atomic** (`_atomic_write`): `tempfile.mkstemp` in the shard
  dir, then `os.replace`; on any exception the temp file is unlinked.
- The store publishes the blob before the sidecar. If writing the sidecar
  raises, the filesystem backend removes the blob. Reads check the sidecar
  ID and owner before opening the blob. They try its recorded MIME extension
  first, then legacy bare IDs and other known extensions.
- Every stored artifact is SHA-256 hashed (`sha256` on `ArtifactRef`).
- The store is created with `mkdir(parents=True, exist_ok=True)` in
  `__init__`; there is no explicit `ping()` method.

## `ArtifactRef` (`domain/artifacts.py`)

| Field | Type | Default | Notes |
|---|---|---|---|
| `id` | `str` | — | unique artifact id (UUIDv4) |
| `uri` | `str` | — | `seed-media://artifacts/{id}` |
| `media_type` | `MediaType` | — | `image` / `audio` / `video` |
| `mime_type` | `str` | — | e.g. `image/png` |
| `bytes` | `int \| None` | `None` | size in bytes |
| `sha256` | `str \| None` | `None` | SHA-256 hex digest |
| `created_at` | `str` | — | ISO-8601 creation timestamp |
| `expires_at` | `str \| None` | `None` | ISO-8601 local-artifact expiry |
| `source_expires_at` | `str \| None` | `None` | ISO-8601 provider URL expiry |
| `persistence_error` | `ArtifactPersistenceIssue \| None` | `None` | set when the output was generated (and billed) but not stored; see [Persistence failures](#persistence-failures) |
| `fallback_data` | `str \| None` | `None` | Base64 output bytes, only for `inline-fallback` references |
| `local_path` | `str \| None` | `None` | absolute local path written for `output_path` / `output_dir` |
| `export_error` | `str \| None` | `None` | why the requested local copy was not written |

`MediaType` is a `StrEnum`: `IMAGE`, `AUDIO`, `VIDEO`.

## The store protocol (`artifacts/store.py`)

`ArtifactStore` is a `@runtime_checkable Protocol` (all methods `async`). The
`auth` parameter is the ownership context (`PrincipalContext`, defaults to
`None`).

| Method | Signature | Returns / Raises |
|---|---|---|
| `put_base64` | `(data, media_type, mime_type, source_expires_at=None, auth=None)` | `ArtifactRef` |
| `copy_from_trusted_url` | `(url, media_type, mime_type, source_expires_at=None, auth=None)` | downloads from a trusted provider URL, stores it → `ArtifactRef` |
| `get` | `(artifact_id, auth=None)` | `StoredArtifact` |
| `locate` | `(artifact_id, auth=None)` | `ArtifactLocation` — `path` is `None` for object-storage backends |
| `delete_expired` | `(now)` | deletes expired artifacts; returns count |
| `close` | `()` | release backend resources |

> There is **no explicit `delete(artifact_id)`** on the protocol — only
> `delete_expired(now)`.

### `put_base64` / `copy_from_trusted_url` flow (`_store_bytes`)

1. Apply the output size policy. Trusted URL downloads default to 32 MiB for
   images, 10 MiB for audio, and 200 MiB for video. Seed Audio 1.5 uses a 90 MiB
   limit per audio track during generation. Inline generated images and video
   use the default output limits. The store decodes inline generated audio
   without a file-size cap. The provider-bound image upload limit is 10 MiB.
2. Validate the MIME via `validate_image_mime` / `validate_audio_mime` /
   `validate_video_mime`.
3. Resolve `owner = auth or AuthContext()`.
4. Generate `artifact_id = str(uuid.uuid4())`, compute `sha256`.
5. `expires_at = now + ttl_seconds`; build `ArtifactRef(uri=f"seed-media://artifacts/{artifact_id}", ...)`.
6. Atomic-write the artifact bytes, then atomic-write the
   `ArtifactMetadata` sidecar.
7. Increment `ark_mcp_artifact_operations_total{operation="put", status="success", media_type}`.

Object storage uses the recorded audio size to bound reads of stored audio.

`copy_from_trusted_url` passes a host-suffix allowlist
(`.bytepluses.com`, `.byteplus.com`, `.bytedance.com`,
`.bytednsdoc.com`, `.volces.com`, `.tos-ap-southeast.bytepluses.com`) as the
`trusted_hosts` predicate to `SafeDownloader.download`. A caller can extend it for
one download with `extra_trusted_host_suffixes` (dot-prefixed); `omnihuman_get_task`
uses this for `.tiktokcdn.com`. If the downloaded
`content_type` differs from the supplied `mime_type`, it logs
`artifact_mime_mismatch` and overrides the MIME with the actual content type.

### Download and upload retries

A GET on a provider output URL has no side effects, so `SafeDownloader`
retries retryable failures — timeouts, network errors, and 408/429/5xx
responses — up to `ARTIFACT_DOWNLOAD_MAX_ATTEMPTS` times (default 3), waiting
1s, 2s, 4s, ... between attempts. Each attempt is bounded by
`ARTIFACT_DOWNLOAD_TIMEOUT_SECONDS` (default 120). Both backends use the same
settings. Policy failures — untrusted host, rejected redirect, oversized body,
expired source — are never retried.

The object-storage backend also retries transient failures of its data and
metadata uploads (object keys are fixed per artifact, so a repeated PUT is
idempotent); a final failure surfaces as `storage_failed`.

## Persistence failures

**OmniHuman has a separate recovery path.** A completed task can return
`status="succeeded"` with `persistence="failed"`, a top-level
`persistence_issue` and `video=null`. Keep its `task_id`. For retryable failures,
run `omnihuman_get_task` again in the background with `persist_output=true`.
Only this poller adds the Vision-specific trusted hosts. The temporary
`source_url` can expire even if a later poll updates the expiry estimate.

When persistence fails after the retries above and a URL or bounded inline
fallback is available, the tool call still succeeds and the returned
`ArtifactRef` carries `persistence_error` (`ArtifactPersistenceIssue`):

| Field | Meaning |
|---|---|
| `code` | `untrusted_output_host`, `output_too_large`, `invalid_output_mime`, `source_expired`, `download_failed`, or `storage_failed` |
| `message` | credential- and URL-safe explanation |
| `retryable` | whether persisting again may succeed |
| `artifact_limit_bytes` | byte cap for the artifact source, or `null` for uncapped inline audio |
| `source_url_expires_at` | when the unpersisted provider URL expires |

The reference takes one of two shapes:

| `id` | Used for | Where the bytes are |
|---|---|---|
| `provider-url` | URL outputs (Seedream `url`, Seedance video/last frame) and inline outputs that also came with a provider URL | `uri` is the temporary provider URL, valid until `source_expires_at` |
| `inline-fallback` | Inline outputs with no provider URL (Seed Audio 1.0, Seed TTS aggregated audio, Seedream `b64_json`) | `fallback_data`, up to `ARTIFACT_INLINE_FALLBACK_MAX_BYTES` (default 8 MiB; `0` disables) |

Inline Base64 is retried once against the store before falling back. An inline
output larger than `ARTIFACT_INLINE_FALLBACK_MAX_BYTES` with no provider URL
still fails the call. Invalid or oversized Base64 is a validation error, not a
persistence failure.

To recover a `provider-url` reference, call `seed_media_persist_url` with its
`uri`, `media_type`, `mime_type`, and `source_expires_at` before the URL
expires. For audio, copy `persistence_error.artifact_limit_bytes` into
`max_download_bytes` to preserve the generation-time limit. Use
`94371840` (90 MiB) for a large Seed Audio 1.5 track returned with
`persist=false`. The tool downloads only trusted provider hosts and returns
a new durable `ArtifactRef`.

In variation batches, a variation whose output was generated but not stored
reports `error.phase="persisting"`.

For `gen_task_get`, an unpersisted result is not cached, so the
next poll with `persist_output=true` tries again while the provider URL is
still valid.

## Local copies

On stdio transport, `output_path` / `output_dir` on generation and get tools,
and `destination_path` on `seed_media_export_artifact`, write a copy of the
durable artifact to a local file inside an allowed output root (client MCP
roots, else `OUTPUT_ROOTS`). Bytes come from the local store file, or from the
store for object storage; `inline-fallback` references are written from
`fallback_data`. Multiple inline fallbacks in one directory export use
distinct names such as `output.png` and `output-2.png`.
A `provider-url` reference cannot be written locally and gets
an `export_error` asking you to persist it first. A failed local write never
affects the durable artifact or fails the call. See
[Security](security.md#local-output-paths) for the path policy.

## Seedream image inspection

`generations[].images[].inspection` measures persisted bytes or inline fallback
bytes independently of provider metadata. URL-only references are not downloaded
just for inspection and have `inspection=null`. Explicit
`response_format="b64_json"` requires `persist=true`, including dry runs.

The inspector allows static PNG/JPEG only, verifies and decodes within the image
byte limit (32 MiB) and a 36-million-pixel cap, and reports decoded dimensions,
format and whether any pixel has alpha below 255. An RGBA image with all-opaque
pixels is not transparent. Inspection runs off the event loop, with a 10-second
wait bound; cancellation cannot forcibly stop an already-running decoder thread.

| Status | Meaning |
|---|---|
| `verified` | Valid bytes; checked claims agree |
| `mismatch` | Valid bytes disagree with requested/provider/artifact format, custom dimensions or explicit background |
| `invalid` | Malformed, truncated, animated, unsupported or over-limit image |
| `unavailable` | Artifact retrieval or inspection did not finish successfully |

`issues` contains safe codes, not private URLs or raw exception messages.
Requested size tiers and `background="auto"` are not exact pixel/alpha claims.
Provider-reported fields remain unchanged, absent values remain null, and billed
artifacts are retained without automatic regeneration. Inspection is advisory:
it is neither content moderation nor text, count, geometry or aesthetic review.

Publishing is a separate consumer responsibility. After embedding an image in a
document or sheet, verify its inline preview in that destination; a successful
upload or attachment token does not establish that the viewer renders it.

## Artifact ownership (`.meta.json`)

`ArtifactMetadata` (versioned, `schema_version: Literal[2] = 2`) is written
beside each artifact:

| Field | Type |
|---|---|
| `schema_version` | `2` |
| `ref` | `ArtifactRef` |
| `principal_id` | `str` |
| `tenant_id` | `str` |

`get(artifact_id, auth)` enforces ownership: `owner = auth or AuthContext()`,
and raises `PermissionError("Artifact is not owned by the current
principal.")` unless `metadata.principal_id == owner.principal_id` **and**
`metadata.tenant_id == owner.tenant_id`. A v1 `ArtifactRef`-only sidecar
(without ownership) is migrated to v2 with `principal_id="local"`,
`tenant_id="local"`.

> This is distinct from **Seedance task ownership**, which lives in the
> SQLite `task_ownership` table in `runtime.py`. Artifact ownership lives in
> JSON sidecars, not in SQLite.

## The resource URI

The `seed-media://artifacts/{id}` URI is constructed inline inside
`BaseArtifactStore._store_bytes` in `artifacts/_base.py` and stored on `ArtifactRef.uri`. The
MCP resource handler (`get_artifact`) in `server.py` reads it with
`auth=component_auth(resolved_settings, "artifacts:read")` and passes the
resolved principal to `runtime.artifact_store.get(...)`.

> `artifacts/registry.py` is a **compatibility guard**, not the active
> registry. `get_artifact_store()` always raises
> `RuntimeError("The global artifact registry was removed; obtain the store
> from RuntimeServices in the FastMCP lifespan context.")`. Obtain the store
> from `RuntimeServices` (via the FastMCP lifespan context), never via this
> legacy function.

## Expiry and cleanup

`delete_expired(now)` scans each UUID shard once in a worker thread. It
groups blob names by the exact ID before the first dot, including retired
formats, and deletes the artifact and sidecar when `metadata.ref.expires_at <= now`.
Failures are logged as `artifact_cleanup_error` and skipped; it logs
`artifacts_expired_deleted count=N` when something was deleted, and returns
the deleted count.

A background sweeper runs inside the server lifespan every
`ARTIFACT_SWEEP_INTERVAL_SECONDS` (default 3600). It calls `delete_expired`
plus the ownership/budget/cache `prune`/`prune_expired` methods, each with its
own error isolation. For `ARTIFACT_BACKEND=object_storage`, `delete_expired`
is a no-op — enforce TTL there with a bucket lifecycle policy instead.

## What is not persisted here

- **Seedance task ownership** and the **budget ledger** live in SQLite
  (`runtime.sqlite3`), not in the artifact store. See
  [runtime.md](runtime.md).
- **Provider task lookups** are cached in `RuntimeServices.task_artifact_cache`
  (`SQLiteTaskArtifactCache`, same database as ownership/budget) to avoid
  re-resolving still-valid provider URLs. The cache survives server restarts.
