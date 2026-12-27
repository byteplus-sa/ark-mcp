# Runtime Services

The server lifespan owns a single `RuntimeServices` object
(`src/ark_mcp/runtime.py`) that is built once at startup and closed at
shutdown. Every tool retrieves it via `get_runtime(ctx)`. This document
describes its operational services, including concurrency limiting, the daily
budget ledger, provider-task and object-key ownership, persistence caching,
per-task persistence single-flight, and the provider retry policy.

Persistent ownership, budget and cache state lives in a single SQLite database at
`<artifact_dir>/runtime.sqlite3` (default `artifact_dir` is `.artifacts`),
shared by the ownership stores, budget ledger, and task-artifact cache. The
ownership table also stores MCP task owners and atomic execution claims. The
database is opened in WAL mode (`PRAGMA journal_mode=WAL`) with a
`busy_timeout`; each store's
synchronous `sqlite3.Connection` is guarded by a per-instance `asyncio.Lock`
and every query is dispatched to a worker thread via `asyncio.to_thread`, so
SQLite access never blocks the event loop. These stores are still
**single-process only** — horizontal scaling requires a distributed
replacement.

## `RuntimeServices` fields

| Field | Type | Built from |
|---|---|---|
| `settings` | `Settings` | input settings |
| `artifact_store` | `FilesystemArtifactStore` | `FilesystemArtifactStore(artifact_dir, ttl_seconds, downloader)` |
| `safe_downloader` | `SafeDownloader` | `SafeDownloader(timeout, connect_timeout)` |
| `ownership_store` | `SQLiteTaskOwnershipStore` | `SQLiteTaskOwnershipStore(database_path)` |
| `object_key_ownership_store` | `SQLiteObjectKeyOwnershipStore` | `SQLiteObjectKeyOwnershipStore(database_path)` |
| `budget_ledger` | `BudgetLedger` | `BudgetLedger(database_path, daily_limit_usd)` |
| `provider_limiters` | `ProviderLimiters` | `ProviderLimiters(provider_limit, principal_limit)` |
| `moderation_query_limiter` | `ModerationQueryLimiter` | process-local rolling-minute guard, ten admitted lookups |
| `task_artifact_cache` | `TaskArtifactCache` | `SQLiteTaskArtifactCache(database_path, ttl_seconds, max_size)` |
| `task_artifact_locks` | `TaskArtifactPersistenceLocks` | process-local lock registry |

`close_runtime_services` closes five subsystems in order: `artifact_store`,
`ownership_store`, `object_key_ownership_store`, `budget_ledger`, and
`task_artifact_cache`. The `SafeDownloader` is closed **indirectly** —
`FilesystemArtifactStore.close()` calls `self._downloader.close()`. The
provider/principal limiters, moderation quota guard and per-task lock registry
have no close method.

## Concurrency limiters (`ProviderLimiters`)

Two distinct layers, acquired together for every billable call:

- **Provider-level** — one global `asyncio.Semaphore` per provider bucket:
  `"modelark"`, `"modelark-openapi"`, `"seed-speech"`,
  `"vision-cv"`, `"tos"`, and `"s3"`.
  Each is independently sized to `provider_limit`, so the default cap is five
  concurrent calls per provider rather than five shared across all providers.
- **Principal-level** — one `asyncio.Semaphore(principal_limit)` per
  `(tenant_id, principal_id)` pair. An `asyncio.Lock` guards cache lookup
  and creation.

`acquire(provider, owner)` is an async context manager that holds **both**
the provider bucket semaphore and the principal's semaphore for the duration
of the call.

For a **local principal** (stdio transport, or HTTP local mode), the
per-principal semaphore is **skipped**: a single trusted local caller is
bounded by the provider limit for concurrency; moderation also has a dedicated
ten-lookups-per-rolling-minute guard. Without this semaphore exemption, the default
`PRINCIPAL_MAX_CONCURRENCY=3` would silently cap *all* concurrent calls across
every provider at 3 — below the per-provider limit of 5 — making parallel
local generation appear to "serialize under load." The per-principal bound
applies to authenticated shared-key HTTP. Every member is principal and tenant
`shared-team`, so the default is three concurrent billable calls across the
whole team and all providers, not three per member.

| Env var | Default | Constraint | Used as |
|---|---|---|---|
| `PROVIDER_MAX_CONCURRENCY` | `5` | `ge=1` | per-bucket provider limit |
| `PRINCIPAL_MAX_CONCURRENCY` | `3` | `ge=1` | whole-team principal limit on shared-key HTTP; skipped in local mode |

The per-principal `TTLCache` defaults to `maxsize=10_000` and
`ttl=86_400` (24h). A weak reference keeps an evicted semaphore discoverable
while any request holds or awaits it. New arrivals continue to share those
permits until the final caller releases its reference.

> For parallel variation tools, a third local `asyncio.Semaphore(max_concurrent=5)`
> is created per batch by `run_variation_batch` (see [Parallel
> variations](#parallel-variations-tools_parallelpy)). It composes with — and is independent
> of — these provider/principal limiters.

## Concurrency and timeouts

Parallel calls use the concurrency limiters above; moderation additionally
uses its dedicated rolling-minute guard below. There is no server-wide
serialization lock. The other bounds:

| Bound | Default | Code | Effect |
|---|---|---|---|
| Provider request | `BYTEPLUS_REQUEST_TIMEOUT_MS=600000` (10 min), connect `BYTEPLUS_CONNECT_TIMEOUT_MS=10000` | `config/env.py` | Per HTTP call to a provider; timeouts are classified in [Error taxonomy](#error-taxonomy) |
| HTTP graceful shutdown | equals `BYTEPLUS_REQUEST_TIMEOUT_MS` | `__main__.py` (`timeout_graceful_shutdown`) | In-flight HTTP requests get up to one provider timeout to finish on shutdown |
| SQLite lock wait | `busy_timeout=5000` ms | `runtime.py::_open_sqlite_connection` | A blocked writer waits up to 5 s in its worker thread, never on the event loop |
| HTTP request body | `MCP_HTTP_MAX_BODY_BYTES=314572800` (300 MiB) | `config/env.py` | A value below the 200 MiB video limit × 4/3 (Base64) logs `http_body_limit_below_media_upload_max` at startup |
| Variation batch | `variation_batch_deadline(...)` | `tools/_parallel.py` | See [Parallel variations](#parallel-variations-tools_parallelpy) |

- **A client's foreground deadline is not a server timeout.** Generation,
  understanding, transcription and upload tools use task mode `required`, so
  they run in the background worker and a foreground call is rejected before
  the provider is called. See
  [SPEC_BACKGROUND_JOBS.md](../specs/SPEC_BACKGROUND_JOBS.md) and
  [troubleshooting](troubleshooting.md#client-timeouts-vs-provider-latency).
- **Large media should not travel inside JSON-RPC.** Use `media_upload` with a
  file path (stdio) or the presign and direct-upload path; the body limit only
  bounds inlined Base64.

Seed TTS aggregates HTTP JSONL inside its required background job.
`BYTEPLUS_REQUEST_TIMEOUT_MS` bounds total stream wall-clock time in addition
to per-read timeouts. Local caps are 8 MiB per event and 8 MiB metadata, with
total wire size derived from the audio artifact cap plus metadata. No new env
setting or live MCP audio stream is introduced. Full output always goes
through persistence with the existing bounded storage fallback; see
[Seed TTS 3.0](seed-tts.md).

## Moderation query quota

`RuntimeServices.moderation_query_limiter` admits ten lookups per rolling minute,
shared across callers and ID types in one runtime. `ark_moderation_get` acquires
the `modelark-openapi` concurrency slot before reserving quota. Exhaustion
returns `LOCAL_RATE_LIMITED` promptly with a retry delay and no provider call.
Dispatched failures and cancelled reservations consume quota; cancellation
while waiting for concurrency does not. All paths release concurrency and close
any per-call client. The in-memory guard resets on restart and does not coordinate
replicas or other account clients; provider throttling remains authoritative.

Lookup is foreground-only, account-wide trusted local access, without task
ownership filtering, automatic retries or result persistence. It does not use
the billable-generation budget flow; pricing is unspecified, not zero.
See [moderation.md](moderation.md) for eligibility and live-unverified status.

## Artifact persistence single-flight

`RuntimeServices.task_artifact_locks` is a process-local
`TaskArtifactPersistenceLocks` registry keyed by `(provider, task_id)`. A lock
entry exists only while a holder or waiter is active and is removed when its
user count reaches zero. Seedance and OmniHuman polling use it to recheck the
durable task-artifact cache inside the critical section and share a just-created
artifact with concurrent waiters, while different task IDs remain concurrent.
Cache failures are best-effort: they emit safe warnings but do not erase a
successful provider result or an artifact that was already created.

This coordination is intentionally single-process, matching the current SQLite
state backend. A future distributed state backend requires a distributed
single-flight mechanism.

## Daily budget + cost estimation

### Budget ledger (`BudgetLedger`)

SQLite-backed, same file as the ownership store. Schema:

```sql
CREATE TABLE budget_reservations (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    usage_date TEXT NOT NULL,        -- UTC date (ISO)
    principal_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    product TEXT NOT NULL,
    amount_usd REAL NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('reserved', 'committed', 'released'))
)
```

Three-state lifecycle: `reserved` → `committed` (charged) **or**
`reserved` → `released` (rolled back). Only rows with `status IN
('reserved', 'committed')` count against the limit.

- `reserve(owner, estimate)` — when a limit is configured, sums the principal's
  spend using an index on UTC date and owner or reuses the last verified
  balance for that day and owner. Record-only mode skips the sum.
  If `current + amount` would exceed the limit, the ledger increments
  `ark_mcp_budget_rejections_total{product}` and raises
  `BudgetExceededError` **before** the provider is called. Otherwise inserts
  a `reserved` row and returns a `BudgetReservation`.
- `commit(reservation, amount_usd=None, video_charge=None)` marks the row
  `committed` and replaces the estimate when complete usage is available.
  For [Seedance](#seedance-pricing), an accepted task can carry a rate for later settlement.
- `release(reservation)` — marks the row `released`.

**SQLite remains authoritative.** Each capped ledger keeps at most one
balance in memory. Inside `BEGIN IMMEDIATE`, it checks the day, owner and
SQLite's change counters. A commit on another connection changes
`PRAGMA data_version`, even for unrelated tables. The ledger checks its own
writes with `total_changes` and advances the balance only after a successful
reservation commit. Settling at the original estimate keeps the same balance.
Releases, measured charges and unexpected writes force a fresh sum on the
next request. Restarts always start with an empty cache.

**Reservations and measured charges must be finite, nonnegative numbers.**
Boolean flags are invalid prices. Invalid usage leaves the previous valid
measurement in place, or the reservation estimate if none was available. Near
the limit, SQLite counts how often each price occurs among active charges
in the same reservation transaction. The ledger multiplies each price's
decimal representation by its count and adds the proposed charge, independently
of the caller's decimal precision. This allows charges of $0.10 and $0.20 to
fit a $0.30 cap and rejects any positive charge once the cap is reached.

| Env var | Default | Behavior |
|---|---|---|
| `DAILY_BUDGET_USD` | `0.0` | Per-principal UTC daily limit. Numeric zero enables **record-only mode**. A positive finite amount enables **reject mode**. |

The daily window is the UTC calendar date, scoped per `(principal_id, tenant_id)`.
On shared-key HTTP, every member uses `shared-team` for both values, so this is
one team-wide cap. Rotating the MCP key does not reset the budget history.

### Cost estimation (`tools/_cost.py`)

Seedream and understanding tools reserve an estimate before each billable
request. They use the same price snapshot for admission and settlement and
round each request up to the nearest micro-dollar. The following built-in
rates use [ModelArk Singapore pricing](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/model-pricing.md).
The ledger estimates spend. Check the provider account for actual charges.

#### Seedream pricing

| Model | Input references per request | Output price by pixel count |
|---|---|---|
| 5.5 | $0.008 each | $0.020 through 2,601,123 pixels, $0.035 through 4,624,220, $0.079 above |
| 5.0 Pro | First free, then $0.003 each | $0.045 through 2,610,000 pixels, $0.090 above |
| 5.0 Lite, 4.5, 4.0 | Free | $0.035, $0.040 and $0.030 respectively |

The [image API](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/image-generation-api.md)
defaults 5.5 and Pro to `2K`. Both `1K` and `1.5K` use the smaller tier.
Fresh per-piece rates override matching units, including zero prices.
For 5.5 and Pro, these units are `ToICompletion`, `ToILargeCompletion` and
`ToIPrompt`. Above 4,624,220 requested pixels, 5.5 always uses the published
output and reference rates and reports `price_source="builtin"`.
Other custom endpoints without a matching catalog rate use $0.03 per output.
Seedream 4.0, 4.5 and 5.0 Lite use `T2ICompletion` without reference images
and `I2ICompletion` with one or more references. Each generated image is
priced once. If the matching rate is missing, the server uses a generic
`ToICompletion` price when available, then the model's built-in price.

The preview adds the separate reservations for all variations, including
their references. A sequential batch reserves `max_images` outputs once.
When `usage.generated_images` agrees with the successful response entries,
the ledger can settle a smaller batch or use a valid reported `data[].size`
for the actual output tier. Missing or inconsistent usage leaves the estimate
in place. Subsequent storage failures do not erase a generation charge.

#### Seedance pricing

**A video preview is a planning estimate.** Each variation reserves its own
amount. The dry run sums those amounts using one price snapshot. A paid run
uses the rates available at submission, which may have changed since preview.
Drafts and final renders are separate billed tasks.

For these exact model IDs with matching family bindings, the server prefers
a fresh account rate for the resolution and whether the input contains video.
It converts the matching `NV2V` (no video) or `V2V` completion price from
thousands to millions of tokens. A zero rate stays zero. Without a usable
catalog rate, `ap-southeast-1` uses the [published ModelArk prices](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/model-pricing.md)
below (checked 2026-12-27). Other regions require a matching account rate
for token settlement. Each pair is **USD per million tokens without / with
input video**.

| Model ID | 480p | 720p | 1080p | 4K |
|---|---|---|---|---|
| `dreamina-seedance-2-6-261215` | — | $11.70 / $7.00 | $12.80 / $7.70 | $5.20 / $3.20 |
| `dreamina-seedance-2-6-flash-261215` | $5.20 / $3.20 | $4.70 / $2.80 | $4.20 / $2.50 | — |
| `dreamina-seedance-2-5-260628` | $10.70 / $6.40 | $10.70 / $6.40 | $11.70 / $7.00 | $4.70 / $2.90 |
| `dreamina-seedance-2-5-flash-261115` | $7.00 / $4.30 | $7.00 / $4.30 | — | — |
| `dreamina-seedance-2-0-260128` | $7.00 / $4.30 | $7.00 / $4.30 | $7.70 / $4.70 | $4.00 / $2.40 |
| `dreamina-seedance-2-0-fast-260128` | $5.60 / $3.30 | $5.60 / $3.30 | — | — |
| `dreamina-seedance-2-0-mini-260615` | $3.50 / $2.10 | $3.50 / $2.10 | — | — |

**2.6 Flash has a dedicated 480p rate.** If the catalog lacks the matching
480p price, the server never substitutes the 720p rate. The Singapore
fallback uses list prices without assuming a promotional discount.

With a fixed aspect ratio and duration and no video input, the server uses
the [documented pixel dimensions](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/create-video-generation-task-api.md)
and estimates `floor(width × height × (24 × seconds + 1) / 1024)` tokens.
The extra frame is inferred from four-second samples, so other durations may
differ. The default is 720p, a Draft is 480p and a final defaults to 1080p.
For example, a four-second 16:9 regular 2.5 Draft estimates 38,830 tokens
($0.415481), and its 1080p final estimates 196,425 tokens ($2.298173).

**Flat fallbacks can understate spend.** Missing or adaptive dimensions,
automatic or missing duration, unknown rates, custom endpoints and video
references can trigger a reservation of $0.07 per 2.0 task or $0.35 per 2.5
or 2.6 task, including Flash. Input video length and the provider's variable
minimum token count are unknown at submission. A final needs retained Draft
input history to select a token rate.
An explicit `register_video_cost_override` fixes the per-task cost and
disables token settlement for that submission.

**Poll with `gen_task_get` even if you do not save the output.** When a rate
is known, SQLite links the accepted task to its reservation in
`budget_video_charges`, including when a flat amount was reserved. The first
successful poll with valid [`usage.completion_tokens`](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/get-video-generation-task-api.md)
replaces the original UTC day's estimate with `tokens × saved rate / 1,000,000`,
rounded up to the nearest micro-dollar. Never add `total_tokens` to this count.
The owner, task and model must match, as must the resolution when reported.
Repeated polls and artifact persistence cannot charge the task again.

Listing tasks alone, missing or inconsistent usage, unsuccessful tasks and
older reservations without a saved rate leave the estimate unchanged. The
link expires with the reservation. Settlement can raise or lower recorded
spend, including above `DAILY_BUDGET_USD` after admission. The provider
account remains authoritative for actual charges.

#### Understanding pricing

Each attempt, including a JSON retry, reserves input plus `max_tokens`
(32,768 by default, including reasoning). Text uses UTF-8 length plus protocol
overhead. For pure audio on `seed-2-0-lite-260428`, the server adds 50,400
audio tokens per request, rounding the [approximate 6.25 tokens per second](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/audio-understanding.md)
up to seven over the 120-minute limit. The limit excludes embedded video
audio. Other media, including video soundtracks, reserve the full input
context. A Files API fallback recalculates the reservation.

| Standard model and prompt length | Regular / cached input | Audio / cached audio | Output |
|---|---|---|---|
| `dola-seed-2-1-turbo-260628` without audio | $0.50 / $0.10 | — | $2.50 |
| `seed-2-0-lite-260428` through 128,000 tokens | $0.25 / $0.05 | $3.75 / $0.75 | $2.00 |
| Same Lite model above 128,000 tokens | $0.50 / $0.10 | $7.50 / $1.50 | $4.00 |

Rates are USD per million tokens. A fresh `InferencePrompt` and
`InferenceCompletion` pair enables account rates. Matching `ContextSessionHit`,
`AudioPrompt` and `AudioCacheHit` prices apply where available. Explicit zero
prices stay free. Boolean values invalidate the catalog refresh. Lite above
128,000 prompt tokens uses the public upper tier because the catalog snapshot
has no separate long-context tier. Unrecognized IDs use the generic fallback
when catalog prices are unavailable.

The ledger selects the tier per attempt using [Chat usage](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/chat-api.md).
It counts cached audio once at the intersection of audio and cache totals,
and counts reasoning once within completion tokens. Missing or inconsistent
totals retain the reservation. Reliable totals with an incomplete breakdown
use the highest applicable uncached input rate. MCP returns aggregate token
counts across attempts.

#### Audio, transcription and avatars

**The reservation can differ from the charge.** Seed Audio and ASR keep
the admission formulas below, with a 10-second floor and nearest-cent
rounding (ties to even). Each audio variation reserves its own prompt's
duration hint, capped at 120 seconds, or 15 seconds if missing. ASR initially
estimates seconds from byte count at 32,000 bytes per second. Compressed audio
and long outputs can cost more than these estimates.

On success, the ledger replaces the estimate with valid provider usage
before local delivery and rounds up once to a micro-dollar per request.

| Tool | Usage for settlement | Built-in USD rate |
|---|---|---|
| [Seed Audio 1.0](https://docs.byteplus.com/docs/en/byteplusvoice/audiopricing.md) | Original duration before post-processing, up to 120 seconds | $0.15/min |
| [Seed Audio 1.5](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/model-pricing#audio-price) | `usage.duration_ms`, up to 360 seconds or 2,160 seconds summed across separated tracks | $0.15/min for text or non-video references, $0.90/min for video references, $0.60/min for dubbing, $0.05/min for separation |
| [Standard file ASR](https://docs.byteplus.com/docs/en/byteplusvoice/asrbilling.md) | `result.duration_ms`, under five hours | $0.12/hour |

**Seed Audio 1.5 captures the account rate at submission.** A fresh `Minute`
price overrides the matching built-in rate, including when the price is zero.
The server uses `AudioCompletion` for text and non-video references,
`AudioV2ACompletion` for video references, `AudioDubbingCompletion` for dubbing
and `AudioEditCompletion` for stem separation. Missing, stale or incompatible
rates fall back to the table. The original duration already includes all
separated tracks.

Missing, zero, invalid or out-of-range duration keeps the estimate. After
ASR accepts audio, an unresolved poll also keeps the reservation. Repeating
the tool would submit another transcription. A definitive rejection releases
the reservation.

[Seed TTS](seed-tts.md#bounds-and-billing) counts each Han ideograph twice
and other Unicode code points once, including SSML markup. The local input
limit still applies to the unweighted text.

**OmniHuman** accepts remote media and supplies no reliable duration at
submission. The server reserves **$21 per task** using the
[300-second limit](https://docs.byteplus.com/docs/en/byteplus-vision/omnihuman-2-0-video-generation.md)
and [published $0.07/second rate](https://www.byteplus.com/en/product/OmniHuman).
A lower remaining budget blocks submission. Accepted and uncertain requests
retain the full estimate even for short clips or a later cancellation.
Check the provider bill for the actual charge.

#### Price sources and generic estimates

**Live prices.** With AK/SK configured, the server loads the account's prices
(discounts applied) from `ListModelChargeItems` in the background at startup and refreshes them
every `BYTEPLUS_MODELARK_PRICING_REFRESH_SECONDS` (default 86400, 24 hours). The snapshot
lives in a separate price book for each server (`providers/modelark/pricing.py`) keyed by
catalog name, which is the configured model ID without its trailing version
date. A snapshot older than twice the refresh interval is ignored. If a refresh
fails, the previous snapshot is kept until it expires and the failure is logged
as `pricing_refresh_failed`. The `cost_estimate` log line carries
`price_source` (`live` or `builtin`, plus `fallback` and `override` for Seedance).
The refresher uses the server's resolved settings for credentials, endpoint,
region, model bindings, timeouts, and snapshot freshness, including when the
server was constructed with explicit settings instead of environment defaults.

**Built-in rates** (used when there is no fresh price for the model):

| Constant | Value |
|---|---|
| `COST_PER_IMAGE` | `0.03` USD generic fallback |
| `COST_PER_AUDIO_SECOND` | `0.0031` USD |
| `COST_PER_TTS_MILLION_CHARACTERS` | `20.0` USD; includes SSML/audio tags |
| `COST_PER_VIDEO_TASK` / `COST_PER_VIDEO_TASK_2_5` | $0.07 for 2.0 / $0.35 for 2.5 and 2.6, including Flash, as flat fallbacks |
| `COST_PER_STT_SECOND` | `0.0006` USD |
| `COST_UNDERSTANDING_INPUT_PER_MTOK` / `_OUTPUT_PER_MTOK` | `0.50` / `3.00` USD generic fallback per million tokens |
| `DEFAULT_MAX_CONCURRENT` | `5` |

`estimate_cost(product, variations, ..., model_id=None)`:

| `product` | Formula |
|---|---|
| `"image"` | Generic quantity times the per-piece catalog or fallback rate, rounded up to one micro-dollar. The tool uses [Seedream pricing](#seedream-pricing). |
| `"understanding"` | Generic input and output token totals at the catalog or fallback rates, rounded up to one micro-dollar. The tools use [understanding pricing](#understanding-pricing). |
| `"audio"` | `round(variations * max(duration_seconds, 10) * 0.0031, 2)` — **floor of 10 seconds per variation** |
| `"tts"` | Weighted character count × $20 per million, including SSML |
| `"video"` | Variations times a fixed override or family fallback. The tool uses [Seedance pricing](#seedance-pricing). |
| `"stt"` | Built-in per-second rate with a 10 second floor |
| (any other) | `0.0` |

## Provider task ownership (`SQLiteTaskOwnershipStore`)

Ownership of asynchronous provider task IDs, so one principal cannot read,
cancel, retrieve, or delete another's tasks. Schema:

```sql
CREATE TABLE IF NOT EXISTS task_ownership (
    provider TEXT NOT NULL,
    task_id TEXT NOT NULL,
    principal_id TEXT NOT NULL,
    tenant_id TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(provider, task_id)
)
```

| Method | Behavior |
|---|---|
| `record(provider, task_id, owner)` | `INSERT ... ON CONFLICT(provider, task_id) DO UPDATE` — re-recording **upserts** to the new owner. |
| `claim(provider, task_id, owner)` | Inserts only an unclaimed task ID. On a duplicate, Seedance verifies the original owner and preserves cached outputs. |
| `require_owner(provider, task_id, owner)` | Row missing: if `owner.is_local` returns silently (local mode is permissive for unrecorded tasks), else `PermissionError`. Row present but mismatched: `PermissionError("Task is not owned by the current principal.")`. |
| `list_owned_tasks(provider, owner, *, since, before, limit)` | Returns owned tasks newest first, including `since` and excluding the `(created_at, task_id)` cursor. |
| `ping()` | `SELECT 1` liveness probe (used by the `/ready` route). |
| `close()` | closes the connection. |

Every lookup is scoped by `provider` and `task_id`; owner listings also require
both `principal_id` and `tenant_id`. The `is_local` shortcut only affects the
missing-row branch — a row that exists and belongs to someone else still raises,
even in local mode.

On first open, the ownership store normalizes legacy UTC timestamps to six
fractional digits and records SQLite `user_version=1`. This keeps whole-second
timestamps ordered consistently with pagination cursors. When recovering a
leftover legacy table, existing provider-scoped rows take precedence.

> This is distinct from **artifact ownership**, which is stored in
> `.meta.json` sidecars next to the artifact bytes
> (`artifacts/filesystem_store.py`). See [artifacts.md](artifacts.md).

## Persistence cache

`RuntimeServices.task_artifact_cache` is a `SQLiteTaskArtifactCache` backed by
the same `runtime.sqlite3` database as the ownership store and budget ledger.
Schema:

```sql
CREATE TABLE IF NOT EXISTS task_artifacts (
    provider TEXT NOT NULL,
    task_id TEXT NOT NULL,
    artifacts_json TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY(provider, task_id)
)
```

It caches provider task lookups → artifact references (`dict[str, ArtifactRef | None]`).
The TTL defaults to 86,400 seconds (24h), matching the longest provider media-URL
expiry window (24h for image/video; audio URLs expire in 2h), so resolved artifact
references for a provider task ID are not re-resolved while still valid. Entries
older than `PERSISTENCE_CACHE_TTL_SECONDS` are lazily ignored on read. Each write
evicts any excess over `PERSISTENCE_CACHE_MAX_SIZE` in the same transaction,
using the creation-time index to select the oldest rows first.

Unlike the previous in-memory `TTLCache`, the SQLite-backed cache **survives
server restarts** — a restart no longer loses cached task→artifact mappings.

| Env var | Default | Used as |
|---|---|---|
| `PERSISTENCE_CACHE_MAX_SIZE` | `10_000` | max rows before oldest eviction |
| `PERSISTENCE_CACHE_TTL_SECONDS` | `86_400` | TTL in seconds; entries older than this are ignored on read |

## Retry policy (`providers/retry.py`)

`RetryPolicy` is a frozen dataclass with hard-coded defaults (no env vars):

| Field | Default |
|---|---|
| `max_attempts` | `3` |
| `base_delay_seconds` | `0.25` |
| `max_delay_seconds` | `4.0` |
| `jitter_ratio` | `0.2` |
| `retry_timeouts` | `True` |

`call_with_retry(operation, *, policy=None, sleep=asyncio.sleep,
random_value=random.random)`:

- **Only `ProviderError` is retried**, and only when `exc.retryable` **and**
  `not exc.ambiguous_completion` **and** `attempt < max_attempts` **and**
  (`policy.retry_timeouts` or `exc.code != "TIMEOUT"`). `seed_understand`
  and `seed_audio_understand` disable automatic timeout retries because a
  second thinking run can double latency and cost. Throttled requests may
  retry. A 5xx after submitting a chat completion can indicate a billable
  outcome and suppresses automatic replay.
- **Check the task or request ID before resubmitting.** Provider gateways
  can classify a failure as transient even when the request may have succeeded.
  MCP error text and per-variation errors report `retryable=False` whenever
  `ambiguous_completion=True` to prevent duplicate work and charges.
- Any non-`ProviderError` propagates immediately (no retry, no wrapping).
- **Backoff**:
  - If `exc.error.retry_after_seconds is not None` (provider `Retry-After`):
    `delay = min(retry_after_seconds, max_delay_seconds)` — **no jitter**.
  - Otherwise exponential with symmetric jitter:
    `base = min(base_delay * 2**(attempt-1), max_delay)`;
    `jitter = base * jitter_ratio * (random*2 - 1)`;
    `delay = max(0.0, base + jitter)`.
- Each retry increments `ark_mcp_retry_attempts_total{provider, operation}`.

## Billable call composition (`billed_provider_slot`)

A single async context manager ties the above together:

```python
async with billed_provider_slot(ctx, provider=..., product=..., estimated_cost_usd=...):
    # 1. reserve budget  (raises BudgetExceededError before dispatch if over)
    # 2. acquire provider + principal semaphores
    # 3. (caller runs the provider call, typically via call_with_retry)
```

Outcome handling:

| Outcome | Budget action |
|---|---|
| Success | `commit` at the measured amount when supplied, otherwise at the estimate |
| `ProviderError` with `ambiguous_completion` | `commit` (treats as billable — may have succeeded) |
| `ProviderError` with `code="TIMEOUT"` (any, including retryable read timeouts) | `commit` (a timed-out completion may still have consumed billable tokens) |
| Other `ProviderError` | `release` |
| Cancellation after the provider slot was acquired (call dispatched) | `commit` (outcome unknown) |
| Cancellation while the SQLite reservation is running | Wait for the transaction to settle and release any reservation it created |
| Cancellation while still waiting for a limiter slot | `release` |
| Any other exception | `release` |

In all error cases the exception is re-raised. SQLite work stays serialized
through cancellation and settlement, including compensation before a provider
call starts.

## Error taxonomy

| Class | Module | Raised by | Meaning |
|---|---|---|---|
| `ProviderError` | `domain/errors.py` | provider gateways + transport normalizers | wraps a `NormalizedProviderError`; the single retryable error type |
| `BudgetExceededError` | `runtime.py` (extends `ValueError`) | `BudgetLedger.reserve` | daily budget would be exceeded; raised before dispatch |
| `ValueError` | builtin | `ProviderLimiters`, `RetryPolicy`, `resolve_prompts` | config/argument validation |
| `RuntimeError` | builtin | `get_runtime`, `BudgetLedger.reserve` | missing runtime services / reservation ID |
| `PermissionError` | builtin | `get_principal`, `require_owner` | missing token, missing principal/tenant claims, ownership mismatch |

`NormalizedProviderError` carries: `provider` (`modelark` or `seed-speech`),
`operation`, `http_status`, `code`, `message`, `request_id`, `retryable`,
`ambiguous_completion`, `retry_after_seconds`. Transport-layer normalizers in
`BaseHttpGateway`:

| Method | `code` | `retryable` | `ambiguous_completion` |
|---|---|---|---|
| `normalize_timeout(op)` (mutation, default `side_effect=True`) | `TIMEOUT` | `False` | `True` |
| `normalize_timeout(op, side_effect=False)` (read-only) | `TIMEOUT` | `True` | `False` |
| `normalize_connection_error` | `CONNECTION_ERROR` | `True` | `None` |
| `normalize_transport_error` | `TRANSPORT_ERROR` | `True` internally | `side_effect` (defaults to `None`) |

Timeout classification depends on whether the call can create provider state:

| Call | Examples | Timeout result | Auto-retried? |
|---|---|---|---|
| Mutation | Seedance create, cancel, delete; Seedream/Seed Audio/Seed TTS generate | `retryable=False`, `ambiguous_completion=True` | No — reconcile by task/request ID |
| Read-only poll | Seedance `get_task`/`list_tasks`, ASR `query_asr`, OmniHuman task polls | `retryable=True`, `ambiguous_completion=False` | Yes |
| Chat completion | `seed_understand`, `seed_audio_understand` | `retryable=True`, `ambiguous_completion=False` | No (`retry_timeouts=False`) |
| Moderation lookup | `ark_moderation_get` | `retryable=True`, `ambiguous_completion=False` | No; one request per admitted lookup |

## Parallel variations (`tools/_parallel.py`)

Re-exports `DEFAULT_MAX_CONCURRENT = 5`.

- **`generate_seeds(...)`** — derives Seedream variation seeds from
  the request's `seed` (the base seed): `None` → provider-randomized (seed
  not recorded); `-1` → per-variation `secrets.randbelow(2**31)` (recorded);
  `N` → deterministic `(N + i) % 2**31`.
- **`resolve_prompts(base_prompt, variation_prompts, count)`** — uses
  `variation_prompts` if given; else `[base_prompt] * count`; raises if
  neither is provided.
- **`gather_with_timeout(coros, timeout)`** — per-coroutine
  `asyncio.wait_for` + `asyncio.gather(..., return_exceptions=True)`; returns
  exceptions and `asyncio.TimeoutError` **as elements**, never raises. Still
  exported but no longer used by the variation tools.
- **`variation_batch_deadline(count, settings, *, max_concurrent=5,
  provider_attempts=3, persists=True)`** — `ceil(count / max_concurrent) ×
  (request_timeout × provider_attempts + download_timeout ×
  download_attempts)`; the download term is dropped when `persists=False`
  (Seedance variations).
- **`run_variation_batch(count, factory, *, batch_deadline,
  max_concurrent=5)`** — local `asyncio.Semaphore(max_concurrent)` around
  `factory(idx, progress)`. There is no per-variation timeout; slot waiting
  never counts. At `batch_deadline`, unfinished variations are cancelled and
  classified by `VariationProgress.phase`: `queued` → `QUEUE_TIMEOUT`
  (retryable), `generating`/`persisting` → `TIMEOUT` (ambiguous), or the
  factory's recorded `partial` result (an unpersisted provider-URL artifact)
  when persisting. Unexpected exceptions map to `GATHER_ERROR`. A variation counts as succeeded iff it
  produced an `artifact` **or** a `task_id`. Returns `VariationSummary(total,
  succeeded, failed, variations)`. One variation failing never breaks the
  others; the batch always returns exactly `count` entries.

See [api-reference.md](api-reference.md) for `VariationResult` /
`VariationSummary` / `VariationError` field tables.


## MCP task execution claims

`TaskOwnershipStore.claim(provider, task_id, owner) -> bool` uses an atomic
`INSERT ... ON CONFLICT DO NOTHING`, returning true only for the first claim.
The `mcp` namespace binds protocol tasks to their application owners; the
`mcp-execution` namespace records the first entry into a required-task handler.
Neither namespace changes provider task IDs or provider ownership checks.

Execution claims are not released on failure or cancellation: provider work may
already have been accepted. A restarted worker encountering an existing claim
fails before entering the handler and asks for reconciliation. Foreground status
checks and optional background persistence remain repeatable. Claims are stored
in the same SQLite file, share its locking/transaction behavior, and follow the
existing ownership retention policy. The queue, database and configured snapshot
encryption key must stay together across restarts.
