# Environment, transports, and architecture

Operator-side setup an agent occasionally needs: how the server is started,
which setting turns on which tools, how HTTP auth and scopes work, the runtime
services behind the tools, and the provider design. Model IDs and limits are
in [models-and-limits.md](models-and-limits.md). The full variable reference
is [Configuration](https://byteplus-sa.github.io/ark-mcp/configuration/); security detail
is [Security](https://byteplus-sa.github.io/ark-mcp/security/).

## Quick start

For a new connection, follow [Set Up Ark MCP](https://byteplus-sa.github.io/ark-mcp/setup/install/).
The skill does not install or configure the server. A local connection needs
the reviewed locked environment and the provider keys for requested products;
an existing shared server is configured by its operator.

Keep credentials in a private file outside repositories and shared folders.
The user enters them in a local non-AI editor; do not read back that file or
put its values in chat or client configuration. The client receives only the
non-secret `ARK_MCP_ENV_FILE` path and starts the local server automatically.
For exact preparation and launch details, use
[Manual Installation](https://byteplus-sa.github.io/ark-mcp/setup/manual-install/).

Use the repository's locked environment. The supported FastMCP range is
`fastmcp[tasks]>=4.1.8,<4.2`; the lockfile includes security fixes absent from
the former 4.0.x environment. Do not independently downgrade the framework or
its task and MCP SDK dependencies.

- **HTTP is stateless Streamable HTTP** with Host/Origin protection on
  (`MCP_ALLOWED_HOSTS`, `MCP_ALLOWED_ORIGINS`). Operator launch instructions
  are in [Transports](https://byteplus-sa.github.io/ark-mcp/transports/).
- **Verify** with the `seed-health://status` resource or, on HTTP, `GET /health`,
  `/ready`, `/metrics`.
- Output-path arguments (`output_path`, `output_dir`, `save_to`) work on stdio
  only, inside MCP roots or `OUTPUT_ROOTS` ([polling-and-artifacts.md](polling-and-artifacts.md)).
- For a single-organization deployment, use the Caddy/authenticated-HTTP/Redis Compose kit in
  the repository's `deploy/compose/` and the [self-hosting guide](https://byteplus-sa.github.io/ark-mcp/self-hosting/). Keep one
  replica and configure both spend and rate limits.
- For BytePlus hosting, the repository's `deploy/terraform/byteplus/` provisions
  one Ubuntu 24.04 AMD64 ECS host, HTTPS networking, a retained EBS state disk,
  and optional private TOS. Follow the
  [Terraform guide](https://byteplus-sa.github.io/ark-mcp/byteplus-terraform/):
  mount verified storage at `/srv/ark-mcp`, install a root-owned mode-0600 private
  `.env`, then activate. Never supply application secrets to Terraform or format
  a recovered disk. Bootstrap changes plan VM replacement; deletion/storage
  guards require operator-reviewed maintenance. Offline tests are not a live
  deployment certification.
  The checkout's `scripts/deploy_byteplus.py` offers `init`, `plan`, approved
  `deploy`, `resume`, sanitized `status`, nonbillable `verify`, and approved
  application-only `update`. Use a new private mode-0700 workspace and mode-0600
  config/provider/token inputs. CLI defaults to a 40-GiB state disk and closed
  SSH; null hostname selects EIP-derived sslip.io DNS. Preflight checks access
  and pinned Linux AMD64 shared-key image metadata, not guaranteed quota or
  exact cost. Private GHCR pulls require explicit temporary credentials.
  Keep provider/team/Redis/job secrets out of Terraform and plaintext ECS
  commands; encrypted transfer publishes validated config without overwrite.
  Resume polls saved invocation IDs; unknown acceptance requires reconciliation,
  failed guest operations require deliberate `--retry-failed`. Never retry
  ambiguous paid submissions or rotate retained secrets. `update` preserves
  state and changes only MCP's installed Compose image, not Terraform bootstrap.
  This is a checkout CLI, not an account-login or one-click web wizard.
  Operators should start with the guide's
  [requirements](https://byteplus-sa.github.io/ark-mcp/byteplus-terraform/#requirements),
  [dependency setup](https://byteplus-sa.github.io/ark-mcp/byteplus-terraform/#set-up-dependencies),
  and [IAM setup](https://byteplus-sa.github.io/ark-mcp/byteplus-terraform/#set-up-iam-and-credentials).
  The deployment workstation needs macOS/Linux, Python 3.12+, uv and Terraform
  1.9 to below 2.0; ArkCLI, bytedcli and local Docker are not required. Infrastructure
  AK/SK/STS credentials are separate from product bearer keys and the shared
  MCP key. Root guest-command access is privileged; the permission checklist
  is not a validated least-privilege IAM policy. Members connecting to an
  existing server need none of these operator tools or cloud credentials.
  [Secret Manager](https://byteplus-sa.github.io/ark-mcp/secret-manager/) supports
  operator-side pinned generic-secret versions for first deployment and
  `config status`, `config plan`, approved `config apply`, and unsubmitted
  `config discard`. The protected reference binds Johor KMS region, account,
  project, name and exact version UUID. The bundle supports ModelArk, Seed Speech
  and Vision AI product keys, and missing entries disable products. The guided
  deployment and Secret Manager accept only the Vision AI bearer key. If a bundle
  has a retired field, pin a new version containing only the supported fields
  before deployment or configuration planning. Never retrieve real secret values
  through an agent merely to inspect configuration. Status is local and redacted.
  Secret reads use scoped operator IAM, never new VM IAM credentials. Approved
  sync recreates only MCP, preserves shared-key/job/storage configuration and
  resumes staged bytes and accepted IDs. Pause producers and drain jobs before
  applying. Health/discovery/dry runs do not validate provider credentials.
  Existing frozen/manual deployments require a separately reviewed migration.
  Account enablement, IAM scoping and live Secret Manager sync are unverified.
- Releases use `vX.Y.Z` tags, GitHub wheel/source/checksum assets, and versioned
  GHCR images. `latest` is a release; `edge` is a main build. Prefer a digest
  pin for deployment. PyPI publishing is not configured. Release publication
  does not update a source checkout or restart an MCP client; see the
  [release guide](https://byteplus-sa.github.io/ark-mcp/releases/).

## What enables what

**Do not assume a fixed tool count.** A tool registers only when its gate
passes; the server degrades to whatever is configured. `ark_list_models.services`
and `seed-health://status` report what is on.
The catalog contains 32 tools. The `moderation` service and
`Moderation lookup configured` health line report configuration, not provider
entitlement or shared-key permission.

| Setting | Enables |
|---|---|
| (always) | `ark_list_models`, `ark_job_*`, `seed_media_get_artifact`, `seed_media_export_artifact`, `seed_media_persist_url`, `seed-health://status` |
| `BYTEPLUS_MODELARK_API_KEY` | `seedream_generate_image`, `seedance_create_task`, `gen_task_get` / `gen_task_list` / `gen_task_cancel_or_delete`, `seed_understand`, `seed_audio_understand`, Seed Audio 1.5 on `seed_audio_generate` |
| `BYTEPLUS_SEED_SPEECH_API_KEY` | Seed Audio 1.0 on `seed_audio_generate`, `seed_tts_generate`, `speech_to_text` |
| `BYTEPLUS_OMNIHUMAN_ENABLED=true` with either `BYTEPLUS_CV_API_KEY` or both `BYTEPLUS_CV_ACCESS_KEY` and `BYTEPLUS_CV_SECRET_KEY` | `omnihuman_create_task`, `omnihuman_get_task`, `omnihuman_cancel_task`. Default off. Include `BYTEPLUS_CV_SESSION_TOKEN` for temporary signing credentials. |
| `BYTEPLUS_MODELARK_ACCESS_KEY` + `BYTEPLUS_MODELARK_SECRET_KEY` | `ark_asset_group_ensure`, `ark_asset_group_list`, `ark_asset_create`, `ark_asset_list`, `ark_asset_update`, `ark_asset_verification_start`, `ark_asset_verification_result` (plus `BYTEPLUS_MODELARK_SESSION_TOKEN` for STS `AKTP...` keys) |
| `BYTEPLUS_MODELARK_ASSETS_ALLOW_DELETE=true` + AK/SK | Additionally registers the irreversible `ark_asset_delete` (default off) |
| `BYTEPLUS_MODELARK_MODERATION_ENABLED=true` + AK/SK | `ark_moderation_get`, foreground-only account-wide trusted stdio/local-mode loopback lookup (default off; STS also needs session token) |
| `TOS_ACCESS_KEY` + `TOS_SECRET_KEY` + `TOS_BUCKET` (default backend) | `media_upload`, `media_presign` |
| `OBJECT_STORAGE_BACKEND=s3` + `S3_ACCESS_KEY` + `S3_SECRET_KEY` + `S3_BUCKET` | Same two tools on S3 or S3-compatible storage (`S3_ENDPOINT`) |

Gotchas that follow from the gates:

- **OmniHuman uses dedicated Vision AI credentials.** Mixed bearer and signing
  fields or a partial signing pair fail startup. `BYTEPLUS_CV_BASE_URL` is
  bearer-only. Signed calls use `cv.byteplusapi.com` in `ap-singapore-1`.
  Both use `BYTEPLUS_OMNIHUMAN_REQ_KEY`. Keep ModelArk and deployment keys separate.
- **Seed TTS adds no environment variable:** it reuses
  `BYTEPLUS_SEED_AUDIO_BASE_URL` and the Seed Speech key. Literal model
  `dola-seed-tts-3.0` appears under `kind="audio"` with `tts` limits and
  service `seed_tts`. Discovery is not a voice/account-access check.
- **ModelArk configuration registers the `gen_task_*` tools** for Seedance tasks.
- **Seedance asset references need only the ModelArk key**: `asset://<id>` is
  accepted natively. AK/SK are needed to manage assets, and for the optional
  pre-submit check (`SEEDANCE_ASSET_PREFLIGHT`, default `true`, needs AK/SK).
- **Object storage selects one backend**; credentials for the other do not
  register the tools. `media_upload` and `media_presign` register together.
- **The `group_created_empty` cleanup hint** ("delete the empty group") only
  works when `ark_asset_delete` is registered.
- **`BYTEPLUS_MODELARK_ASSET_REFERENCE_MODE`** (`off` default, `resolve`):
  Seedream and Seed Audio 1.0 reject `asset://` references; `resolve` swaps in the
  asset's temporary URL (experimental, needs AK/SK). Seed Audio 1.5 always
  rejects these references.
- **`BYTEPLUS_MODELARK_ASSET_CREATE_QPM`** (default `3`) is a client-side
  `CreateAsset` pacing limit; match your tier: 3 Entry, 120 Advanced, 300 Premium.
- **Cached account pricing** also uses ModelArk AK/SK. Refresh runs in the
  background every `BYTEPLUS_MODELARK_PRICING_REFRESH_SECONDS` (86400 by
  default; `0` disables, positive values have a 60-second minimum).
  Discovery reads the cache only. Image, understanding and supported
  [Seedance estimates](tool-reference.md#video-pricing) use recognized
  fresh rates, otherwise built-in rates. Seed Audio 1.5 uses the matching
  per-minute rate at submission to settle valid usage. Configuring these keys
  also registers asset tools, but the fixed shared-key scopes exclude them.
- **Moderation entitlement is separate:** Advanced Creation Rights, whitelist
  activation and IAM `GetModerationResult` are required. For an isolated lookup,
  disable pricing refresh with `BYTEPLUS_MODELARK_PRICING_REFRESH_SECONDS=0`;
  do not broaden a moderation-only IAM policy for assets or pricing.
- A custom model ID must be bound (`SEEDREAM_MODEL_BINDINGS`,
  `SEEDANCE_MODEL_BINDINGS`, `SEED_UNDERSTANDING_MODEL_BINDINGS`); see [models-and-limits.md](models-and-limits.md).
- Empty Seedance bindings add 2.5 Flash, 2.6 and 2.6 Flash alongside the
  selected default (regular 2.5 unless overridden). Explicit lists remain
  authoritative. Bind endpoints to `seedance_2_5_flash`, `seedance_2_6` or
  `seedance_2_6_flash` as appropriate. Verify account access separately.

### Provider hosts and timeouts

| Variable | Default | Notes |
|---|---|---|
| `BYTEPLUS_MODELARK_BASE_URL` | `https://ark.ap-southeast.bytepluses.com/api/v3` | Key is region-scoped; must match |
| `BYTEPLUS_SEED_AUDIO_BASE_URL`, `SEED_SPEECH_ASR_BASE_URL` | `https://voice.ap-southeast-1.bytepluses.com` | Seed Audio 1.0 and Seed TTS share the first. ASR uses the second. |
| `BYTEPLUS_MODELARK_OPENAPI_BASE_URL` | `https://ark.ap-southeast-1.byteplusapi.com` | Assets, moderation and pricing control plane (signed with AK/SK) |
| `SEED_SPEECH_ASR_POLL_INTERVAL_SECONDS` / `_MAX_SECONDS` | `3` / `600` | Server-side ASR polling cadence and ceiling |
| `BYTEPLUS_CONNECT_TIMEOUT_MS` / `BYTEPLUS_REQUEST_TIMEOUT_MS` | `10000` / `600000` | Provider connect and full-request timeouts |
| `SEED_UNDERSTANDING_TIMEOUT_MS` | request timeout | `seed_understand` and `seed_audio_understand`; deep thinking can need more |

## Transport and auth

| Mode | Where | Behaviour |
|---|---|---|
| `MCP_AUTH_MODE=local` (Python default) | stdio or loopback HTTP | One trusted principal `local`; no scopes checked |
| `MCP_AUTH_MODE=api_key` | HTTP | One shared team bearer key, verified against `MCP_API_KEY_SHA256`; shared identity, data access and budget |

- Docker, Compose and Terraform default to `api_key`.
- **Fail closed:** HTTP on a non-loopback `MCP_HOST` with `local` auth refuses to
  start. Over loopback, any local process that can reach the port acts as
  `local` (all clients of one loopback server see each other's background jobs),
  so do not proxy it.
- **Shared-key mode requires** `MCP_API_KEY_SHA256` (64 lowercase hex characters).
  Generate with `python scripts/generate_mcp_key.py /private/new-team.key`;
  raw key is written to a new mode-0600 file, only the hash is output. On
  Terraform hosts use `/opt/ark-mcp/generate_mcp_key.py`. Never read or echo a
  real key into chat or tool logs. Send it through client bearer headers over HTTPS.
  There is no login or OAuth discovery. The fixed `shared-team` tenant/principal
  has ordinary generation/media/task scopes but no account-wide asset or moderation
  privileges. All members share data, budget, and concurrency. Rotate for everyone
  when membership changes: drain work, update the hash, recreate the application
  container (plain restart does not reload `.env`). Preserve SQLite, Redis,
  artifacts and the task encryption key.
- **Breaking change:** the old `jwt` mode is rejected. Retired `MCP_JWT_*`,
  `MCP_TENANT_CLAIM` and `MCP_PUBLIC_BASE_URL` settings are not used. Old user
  or local ownership is not automatically transferred to `shared-team`.
  Generic bearer claims remain internal for ownership tests; the tenant claim
  key is fixed to `tenant_id`, not configurable. See
  [migration guidance](https://byteplus-sa.github.io/ark-mcp/self-hosting/#breaking-change-migration).
- **Create scopes are per product** (that is where spend happens); read and
  delete scopes are shared. `ark_list_models` and `ark_job_*` need a principal
  but no scope: job tools enforce the **target tool's** scope at submit time.
- `seed-health://status`, `/health`, `/ready`, `/metrics` are not scope-protected.

### Fixed ordinary team scopes

These scopes are enforced by the server, not assigned through roles or
selected by the client. Provider credentials and feature gates still apply.

| Scope | Tools |
|---|---|
| `seedream:generate` | `seedream_generate_image` |
| `seedance:create` | `seedance_create_task` |
| `gen:read` / `gen:delete` | `gen_task_get`, `gen_task_list` / `gen_task_cancel_or_delete` (Seedance tasks) |
| `seed:audio:generate` | `seed_audio_generate`, `seed_tts_generate` |
| `seed:asr:transcribe` | `speech_to_text` |
| `understanding:read` | `seed_understand`, `seed_audio_understand` |
| `omnihuman:create` / `:read` / `:cancel` | `omnihuman_create_task` / `omnihuman_get_task` / `omnihuman_cancel_task` |
| `media:upload` | `media_upload`, `seed_media_persist_url` |
| `media:presign` | `media_presign` |
| `artifacts:read` | `seed_media_get_artifact`, `seed_media_export_artifact`, `seed-media://artifacts/{id}` |

Account-wide `assets:*` and `moderation:*` privileges are excluded. Use
trusted local stdio for administration with the relevant provider gates;
setting AK/SK or feature flags does not grant shared-key callers access.
In particular, `moderation:read` is a catalog permission label, not a scope
granted to shared HTTP. Loopback access requires `MCP_AUTH_MODE=local`.

## HTTP rate limiting and readiness

- **Rate limit** (HTTP only): `RATE_LIMIT_RPM` (default `0` = off) per client IP
  token bucket, `RATE_LIMIT_BURST` (`0` = RPM). Over the limit returns `429` with
  `Retry-After` and `X-RateLimit-*` headers. Enable
  `RATE_LIMIT_TRUST_PROXY_HEADERS` **only** behind a proxy that overwrites
  `X-Forwarded-For`, or clients can pick their own bucket.
- **Request body cap:** `MCP_HTTP_MAX_BODY_BYTES` (default 300 MiB, sized for the
  largest Base64 video); oversize returns `413`.
- **`/health`** is liveness only. **`/ready`** returns `503` until the ownership
  store answers and the artifact directory is writable.
  `READINESS_CHECK_PROVIDERS=true` also probes each configured provider
  (`READINESS_PROVIDER_TIMEOUT_SECONDS`, default 2.0 each) and reports
  `reachable` / `unreachable` per provider.

## Persistence and runtime

| Service | Behaviour | Settings |
|---|---|---|
| Artifact store | Durable media, metadata, ownership, TTL cleanup; a billed output is never dropped because storage failed | `ARTIFACT_BACKEND` (`filesystem` default, or `object_storage`), `ARTIFACT_DIR` (`~/.ark-mcp/artifacts`), `ARTIFACT_TTL_SECONDS` (7 days), `ARTIFACT_SWEEP_INTERVAL_SECONDS` |
| Ownership / budget / cache state | SQLite, single instance; task ID to principal mapping enforced for Seedance | `STATE_BACKEND=sqlite`, `STATE_PRUNE_MAX_AGE_DAYS` (30; minimum 14 for authenticated HTTP with regular 2.5 enabled), `PERSISTENCE_CACHE_MAX_SIZE` / `_TTL_SECONDS` |
| Budget ledger | Per-principal UTC daily spend estimate, shared by the whole team on hosted HTTP. A call that would exceed the limit is rejected before it reaches the provider | `DAILY_BUDGET_USD` (finite nonnegative number, `0` records without blocking) |
| Provider limiters | Per-provider concurrency; one shared-team principal semaphore on authenticated HTTP (local mode skips the principal semaphore; moderation also has a dedicated quota guard) | `PROVIDER_MAX_CONCURRENCY` (5), `PRINCIPAL_MAX_CONCURRENCY` (3) |
| Moderation quota | Ten admitted lookups per rolling minute per runtime, shared across callers/ID types; exhaustion returns `LOCAL_RATE_LIMITED` with no provider call; in-memory, not distributed | Fixed bound; independent of HTTP RPM and concurrency settings |
| Safe downloader | SSRF-safe provider-output downloads with IP pinning and redirect validation; retries timeouts, network errors, 408/429/5xx with 1s, 2s, 4s backoff; never retries policy failures | `ARTIFACT_DOWNLOAD_TIMEOUT_SECONDS` (120), `ARTIFACT_DOWNLOAD_MAX_ATTEMPTS` (3) |
| Background jobs | FastMCP task backend behind `ark_job_*`; the default in-memory backend is process-local, so a restart discards active and retained jobs | `FASTMCP_DOCKET_URL` (`memory://`), `FASTMCP_DOCKET_CONCURRENCY` (10), `FASTMCP_TASKS_ENCRYPTION_KEY` (required for shared-key auth with Redis) |

- **Draft ownership:** authenticated HTTP with ModelArk credentials and any
  `seedance_2_5` binding requires `STATE_PRUNE_MAX_AGE_DAYS >= 14`, including
  custom/non-default bindings. Shorter overrides fail at startup; the default
  30 is safe. Flash-only, legacy-only, local, and disabled ModelArk settings
  keep the one-day minimum. Increasing retention cannot restore pruned ownership.
- **Inline fallback:** if storage fails for inline Base64 output (Seed Audio 1.0, Seed TTS,
  Seedream `b64_json`), it is returned inline up to
  `ARTIFACT_INLINE_FALLBACK_MAX_BYTES` (default 8 MiB; `0` disables).
  `MCP_INLINE_MEDIA_MAX_BYTES` (8 MiB) caps inline image/audio content blocks.
- **Seed TTS always persists full output:** HTTP JSONL aggregation happens in
  a required background job, not a live MCP audio stream. No `persist=false`
  or provider URL; the bounded storage fallback above still applies.
  `BYTEPLUS_REQUEST_TIMEOUT_MS` bounds total stream wall-clock and per-read
  time. Events and metadata each have an 8 MiB cap, with total wire size
  derived from the audio artifact cap plus metadata. No new env settings.
  Optional stdio `output_path`/`overwrite` still needs
  `OUTPUT_ROOTS` inside jobs.
- **`MEDIA_UPLOAD_BATCH_MAX_BYTES`** (default 500 MiB) caps the total decoded
  size of one `media_upload` call; only exceeding it fails the whole call.
  Presigned URLs live `TOS_PRESIGN_TTL_SECONDS` / `S3_PRESIGN_TTL_SECONDS`
  (60 to 604800, default 1800).
- **Single process only:** artifact, ownership, budget, cache, and limiter state
  are not shared across replicas.

### Retry policy

`ark_moderation_get` bypasses automatic retries: at most one provider request
per admitted foreground lookup, no result persistence. Lookup pricing is
unspecified and live success remains unverified; see
[Moderation Lookup](https://byteplus-sa.github.io/ark-mcp/moderation/).

**Only safe failures are retried.** A provider error is retried (up to 3
attempts, 0.25s base delay doubling to a 4s cap, 20% jitter, honouring
`Retry-After`) only when it is marked `retryable` and **not**
`ambiguous_completion`. Billed create calls whose completion is ambiguous
(timeouts, 5xx after submit) are never retried automatically: check the task
or resubmit deliberately. Chat-completion understanding calls do not retry
timeouts at all, since a second full-length attempt would double latency and
cost (429 and 5xx are still retried).

## Architecture

**Three provider gateways sit behind one normalized domain layer**, each with
its own host and credential:

```mermaid
flowchart LR
    Client[MCP client] --> Server[FastMCP server<br/>tools, resources, ark_job_*]
    Server --> Domain[Domain layer<br/>validation, budget, ownership, artifacts]
    Domain --> MA[ModelArk<br/>Bearer key]
    Domain --> SS[Seed Speech<br/>X-Api-Key]
    Domain -.-> CV["Vision AI<br/>OmniHuman, bearer or signed"]
    Domain -.-> OA[ModelArk OpenAPI<br/>AK/SK V4 signing]
    Domain --> Store[(Artifact store<br/>+ SQLite state)]
```

| Provider | Auth | Products |
|---|---|---|
| ModelArk data plane | `Authorization: Bearer <BYTEPLUS_MODELARK_API_KEY>` | Seedream, Seedance, Seed Audio 1.5 and multimodal understanding |
| Seed Speech | `X-Api-Key: <BYTEPLUS_SEED_SPEECH_API_KEY>` | Seed Audio 1.0, Seed TTS 3.0 and Speech-to-Text |
| Vision AI (optional) | Vision AI bearer key or dedicated signed OpenAPI requests | OmniHuman 2.0 |
| ModelArk OpenAPI (optional) | IAM AK/SK, V4 signatures | Private asset library, opt-in moderation lookup and cached pricing |

Inputs are validated against a model-capability registry before quota is spent
([models-and-limits.md](models-and-limits.md)). For tool inputs and outputs see
the tool schemas and [API reference](https://byteplus-sa.github.io/ark-mcp/api-reference/).
