# Tools Reference

The catalog contains 32 tools; the exposed set is conditional. `seed_media_get_artifact`,
`seed_media_export_artifact`, and `seed_media_persist_url` are always
available, provider tools are registered only when their credentials
are configured, and `media_upload` and `media_presign` are registered when
object storage credentials (TOS or S3) are present. Each
tool accepts a Pydantic input model and returns a Pydantic output model as
structured content. All tools accept a `ctx: Context` parameter for progress
reporting and logging.

Hosted HTTP accepts only the shared MCP key. Scope checks below use the fixed
ordinary team allowlist, not per-user grants. All members share tenant/principal
`shared-team`, including task, artifact and upload ownership, budgets and
cancellations. Account-wide asset and moderation administration is excluded
even when provider gates register those tools; use trusted local stdio for it.
See [Security](security.md#scope-taxonomy).

## Tool Contract for MCP Clients

Every tool is self-describing through its JSON schema — MCP clients do not
need external documentation to understand inputs and outputs. The following
contract is enforced for all tools:

- **Tool descriptions.** Each tool's `description` comes from the handler
  function's docstring. It explains what the tool does, what it accepts, and
  what it returns.
- **Field descriptions on every input and output field.** Every Pydantic
  `Field` includes a `description` that explains the field's meaning, units,
  valid values, and constraints. This includes nested and shared domain models
  (`ArtifactRef`, `VariationSummary`, `SeedanceTaskSettings`, etc.).
- **Tool annotations.** Each tool declares MCP hints (`readOnlyHint`,
  `destructiveHint`, `idempotentHint`, `openWorldHint`) so clients can reason
  about side effects before calling.
- **Output schemas.** Each tool registers a `output_schema` (via
  `model_json_schema()`) so clients get typed structured content, not just
  text.
- **Error handling.** Provider errors are returned as `ToolResult` with
  `is_error=True` and a human-readable text summary. The declared output
  schema always represents the success shape; error results carry no
  `structured_content` to avoid schema-validation conflicts under strict MCP
  clients.

### Long-running tool execution

Long-running tools run through the ordinary `ark_job_*` tools described below
by default, because most clients cannot negotiate MCP task augmentation; a
client that can negotiate it may call the tools with native task metadata
instead. In this reference, **background result** means the original tool
result under terminal `ark_job_get.result`, or the terminal `tasks/get`
response on the native path.

The following tools require background execution. Their direct contracts
advertise `execution.taskSupport="required"` with a two-second recommended poll
interval:

- `media_upload` (1-50 files per call)
- `seed_audio_generate` (single clip or variations)
- `seed_tts_generate` (text-to-speech, complete persisted audio)
- `speech_to_text`
- `seedream_generate_image` (generation, editing, variations, and dry runs)
- `seedance_create_task` (every Seedance model, including variations and dry runs)
- `omnihuman_create_task` (when enabled with [Vision AI credentials](api-keys.md#byteplus-vision-ai-omnihuman))
- `seed_understand`
- `seed_audio_understand`

A client submits these through `ark_job_submit`, receives an Ark job ID without
holding a tool call open, and polls `ark_job_get` until it reaches a terminal
status. A task-capable client can instead call the tool with task metadata and
poll `tasks/get`. Either way the terminal response contains the final tool
output, and a foreground direct call to a required target is rejected before
any provider request is made. For Seedance and OmniHuman create tools, the
background result contains the provider task ID. Poll Seedance tasks with
`gen_task_get` and OmniHuman tasks with `omnihuman_get_task`. Resubmitting a
create tool starts a second billed task.

The following retrieval tools advertise `execution.taskSupport="optional"`:

- `gen_task_get`
- `seed_media_persist_url`
- `omnihuman_get_task`

Use foreground execution for quick status checks with persistence disabled.
Use background execution when `persist_output=true` and a completed media file
may need to be downloaded and copied into durable storage. Artifact reads,
presigning, list operations, and cancel/delete operations remain foreground.
`ark_moderation_get` is foreground-only and excluded from `ark_job_submit`
and native task augmentation.

### Writing outputs to local paths

On stdio transport, generation and retrieval tools can write their output
straight to a local file, so a client does not need a separate
`seed_media_export_artifact` call:

| Tool | Field | Notes |
|---|---|---|
| `seedream_generate_image` | `output_path` | Must be a directory (ending with `/`) when `variations > 1` or `max_images > 1`; extra images written to a file path get `-2`, `-3` suffixes |
| `seed_audio_generate` | `output_path` | Must be a directory ending in `/` for Seed Audio 1.5 and for 1.0 with `variations > 1` |
| `seed_tts_generate` | `output_path` | Complete audio artifact; persistence is mandatory, with no `persist` switch |
| `gen_task_get` | `output_dir` | One file per artifact: every output of each succeeded task |
| `seed_understand`, `seed_audio_understand` | `save_to` | Writes the final answer, not media |

`output_path` names a file, or a directory when it ends with `/`; files written
into a directory are named `<artifact_id>.<ext>`. Every tool that has one of
these fields also has `overwrite` (default `false`). The rules are the same
everywhere:

- **stdio only.** The fields are rejected on HTTP transport.
- **Absolute paths inside an allowed output root.** The roots are the client's
  MCP roots (`roots/list`) when the client provides them, otherwise
  `OUTPUT_ROOTS` (comma-separated absolute directories). With neither, path
  writing is disabled and the field is rejected. A background job
  (`ark_job_submit`) has no MCP roots, so it always needs `OUTPUT_ROOTS`;
  `persist_output=true` itself works without it.
- **Validated before the provider call**, so a bad path never produces paid
  output that cannot be written.
- **Needs a persisted artifact.** `output_path`/`output_dir` require
  `persist=true` (generation tools) or `persist_output=true` (retrieval tools).
  Seed TTS always persists; do not pass a `persist` argument.
- **Exclusive, symlink-safe writes.** An existing file is replaced only with
  `overwrite=true`; a file that already holds identical bytes counts as
  success, so repeated polls stay idempotent.
- **A failed local write never fails the call.** The durable artifact is kept
  and the reference reports `local_path` (on success) or `export_error`.

See [Security](security.md#local-output-paths) for the full output-root
policy.

## ark_list_models

**Call this first.** Lists the models this server is configured to call, with
the limits the server validates before submitting, and reports which optional
services are enabled. Read-only, no provider calls, always registered, and
needs no scope.

### Input

| Field | Type | Required | Description |
|---|---|---|---|
| `kind` | `"video"` \| `"image"` \| `"audio"` \| `"understanding"` | No | Filter to one kind; omit for all |

### Output

- **`models`**: one entry per configured binding with `model_id` (the exact
  value to pass as `model`), `family`, `kind`, `is_default`, `tool`, and a
  kind-specific limits object:
  - `video`: resolutions, `duration_seconds` (inclusive; `-1` auto is always
    accepted), ratios, reference-count maxima, Draft support and final
    resolution, audio-only input, `task_types`, `output_formats` and a nullable
    `availability_note` for provider availability caveats.
  - `image`: reference maximum, output formats, batch support, sizes,
    transparent-background support.
  - `audio`: Seed Audio generation models use `audio` for supported
    operations, formats, reference counts and variations. The Seed TTS model
    `dola-seed-tts-3.0` uses `tts` for character limits, output formats and the
    voice ID requirement.
  - `understanding`: modalities accepted by the named `tool`, media-part maximum, thinking,
    reasoning efforts, response formats. Both the default model for requests
    with audio and the default for requests without audio are marked
    `is_default`.
- **`services`**: `modelark`, `seed_audio`, `seed_tts`,
  `speech_to_text`, `omnihuman`, `object_storage`,
  `asset_library`, `asset_delete`, and `moderation`, each with `enabled` and, when disabled,
  a `reason` naming the setting to change (never a secret value).
- **`models[].pricing`**: cached account catalog rates, or null for an uncached
  model. Each rate includes `charge_type`, `price`, `list_price`, and `unit`.
- **`pricing_status` / `pricing_note`**: `live` when a fresh catalog snapshot
  exists, otherwise `unavailable` with a safe explanation. Discovery never
  waits for a catalog request. The background refresher requires AK/SK and
  `BYTEPLUS_MODELARK_PRICING_REFRESH_SECONDS` greater than zero.
- A repeated model, inconsistent count or incomplete page sequence aborts a
  catalog refresh. The previous prices remain available only until their
  original freshness deadline.

Models are listed only when their service is enabled. All Seedance models
share the ModelArk service. Discovery does not verify account entitlement.
`moderation` reports its flag + AK/SK gate, not model coverage, whitelist
activation or shared-key permission. See [moderation.md](moderation.md).

The audio-understanding entry (`kind="understanding"`) names
`seed_audio_understand`, advertises only `audio`
with an eight-clip limit, and uses the server-configured model without a
`model` argument. This remains true when audio and visual defaults share an
ID. Image/video requests use `seed_understand`; discovery does not imply
that the two handlers can accept mixed audio/visual inputs.
Seed Audio 1.0 and Seed TTS require the Seed Speech key. Seed Audio 1.5
requires the ModelArk key. Discovery reports which models are configured.

## Background-job tools

`ark_job_capabilities`, `ark_job_submit`, `ark_job_get`, and `ark_job_cancel`
are ordinary MCP tools and the default way to run long operations, since
task-augmented tool calls are not yet widely supported by clients.
They do not make long operations synchronous: `ark_job_submit` validates the
selected target, durably enqueues it on the same Docket worker used by native
MCP tasks, and returns an Ark job ID. All four tools are always registered;
capabilities include only provider tools enabled by configuration and permitted
by the fixed shared-team scopes in `api_key` mode.

### ark_job_capabilities

Takes no input. Returns a list of `targets`; each target contains `tool_name`,
`task_mode`, `required_scope`, `description`, and the original tool's
`input_schema`. This operation is read-only and idempotent.

### ark_job_submit

| Field | Type | Required | Description |
|---|---|---|---|
| `tool_name` | string | Yes | A target returned by `ark_job_capabilities` |
| `arguments` | object | Yes | Exact arguments object accepted by the original tool, normally `{"input": {...}}` |

Returns `job_id`, `target_tool`, `status="working"`, `created_at`, `ttl_ms`, and
`poll_after_ms`. Submission is non-idempotent. If the response is lost, do not
blindly resubmit because the worker or provider may already have accepted the
operation.

### ark_job_get

| Field | Type | Required | Description |
|---|---|---|---|
| `job_id` | string | Yes | Ark job ID returned by `ark_job_submit` |

Returns job status and timestamps. A terminal response includes the original
MCP tool result under `result`, preserving its `content`, `structured_content`,
`is_error`, and `meta` fields. The Ark job ID is distinct from a provider task
ID contained inside the original result.

### ark_job_cancel

| Field | Type | Required | Description |
|---|---|---|---|
| `job_id` | string | Yes | Ark job ID owned by the current principal |

Returns `status="cancelled"` after cooperative local cancellation. It does not
guarantee that provider-side work already accepted upstream was cancelled.
Unknown and cross-principal IDs use the same unavailable response boundary. In
local auth mode jobs are process-local: a job created by a different `ark-mcp`
process is also unavailable, so submit and poll through the same server (or run
one shared HTTP server for all local clients).

## seed_media_get_artifact

Retrieve persisted media inline by artifact ID.

**Annotations:** `readOnlyHint=True`, `destructiveHint=False`,
`idempotentHint=True`, `openWorldHint=False`

### Input

| Field | Type | Required | Description |
|---|---|---|---|
| `artifact_id` | string | Yes | Artifact ID returned by a previous generation call |

### Output

Returns `SeedMediaGetArtifactOutput` with `artifact_id`, `media_type`,
`mime_type`, `sha256`, `bytes`, and Base64 `data`.

## seed_media_export_artifact

Locate or copy a persisted artifact on the local filesystem. Returns the
absolute on-disk path instead of streaming Base64 through the MCP context.
Stdio transport only — the client and server must share a filesystem.

**Annotations:** `readOnlyHint=False`, `destructiveHint=False`,
`idempotentHint=True`, `openWorldHint=False`

### Input

| Field | Type | Required | Description |
|---|---|---|---|
| `artifact_id` | string | Yes | Artifact ID returned by a previous generation call |
| `destination_path` | string | No | Absolute file path inside an allowed output root where the server writes an atomic copy; omit to return the canonical store path |
| `overwrite` | boolean | No | Replace an existing destination file with different content (default: false) |

`destination_path` follows the [local output path](#writing-outputs-to-local-paths)
rules: it must be absolute and inside an allowed output root (client MCP roots,
or `OUTPUT_ROOTS`), and an existing file with different content is replaced
only when `overwrite=true`. An existing file with identical content is always
accepted. With the object-storage artifact backend, `destination_path` is
required because the store keeps no local file.

### Output

Returns `SeedMediaExportArtifactOutput` with `artifact_id`, `path`,
`media_type`, `mime_type`, `bytes`, `sha256`, and `copied`. `copied` is `false`
when `path` is the canonical store location (filesystem backend) and `true`
when the artifact was copied to `destination_path` (or an identical copy was
already there).

## seed_media_persist_url

Persist a temporary provider output URL as a durable artifact. Use it when a
generation or retrieval result returned an artifact with `id="provider-url"`.
Call it before the provider URL expires. Always registered, with the
`media:upload` scope in `api_key` mode.

Only trusted BytePlus provider hosts are accepted. The URL goes through the
same SSRF-resistant downloader, host allowlist, redirect re-validation, and
media-type size limits. Audio can request a limit up to 90 MiB.

**Execution:** Optional background job. Large videos are safer in the
background.

**Annotations:** `readOnlyHint=False`, `destructiveHint=False`,
`idempotentHint=False`, `openWorldHint=True`

### Input

| Field | Type | Required | Description |
|---|---|---|---|
| `url` | string | Yes | Temporary HTTPS provider URL, typically the `uri` of an `ArtifactRef` whose `id` is `provider-url` |
| `media_type` | "image" \| "audio" \| "video" | Yes | Logical media type of the output |
| `mime_type` | string | Yes | Expected MIME type (e.g. `video/mp4`); a specific provider `Content-Type` takes precedence |
| `source_expires_at` | string | No | ISO-8601 expiry of the provider URL, copied from the original `ArtifactRef.source_expires_at` |
| `max_download_bytes` | integer | No | Audio-only cap up to 94,371,840 bytes (90 MiB). Copy `persistence_error.artifact_limit_bytes` when retrying a large audio track. |

### Output

Returns `SeedMediaPersistUrlOutput` with `artifact`, the new durable
`ArtifactRef`. A persistence failure is a tool error that names the failure
code and whether it is retryable.

## omnihuman_create_task / omnihuman_get_task / omnihuman_cancel_task

Generate a video of a person speaking or performing from one portrait image and
one audio clip with BytePlus OmniHuman 2.0 (`realman_avatar_picture_omni20_cv`).
The three tools require `BYTEPLUS_OMNIHUMAN_ENABLED=true` and one
[Vision AI credential set](api-keys.md#byteplus-vision-ai-omnihuman). Use
`BYTEPLUS_CV_API_KEY` or a dedicated `BYTEPLUS_CV_ACCESS_KEY` and
`BYTEPLUS_CV_SECRET_KEY` pair. Temporary pairs need `BYTEPLUS_CV_SESSION_TOKEN`.
Keep ModelArk credentials separate.

**Execution:** `omnihuman_create_task` is a required background job and
`omnihuman_get_task` supports optional background execution for video
persistence. `omnihuman_cancel_task` is a plain foreground tool.

### Input (`omnihuman_create_task`)

| Field | Type | Required | Description |
|---|---|---|---|
| `image` | string | Yes | Public HTTPS URL or `seed-media://artifacts/<id>`. jpeg/png/webp/bmp/tiff/gif/heic/heif, under 30 MB, aspect ratio 0.4-2.5, 300-6000 px per side |
| `audio` | string | Yes | Public HTTPS URL or `seed-media://artifacts/<id>`. wav or mp3, under 15 MB, 4-300 seconds |
| `prompt` | string | No | Scene, movement, or camera guidance (up to 2000 characters; zh, en, ja, ko, es-MX, id) |
| `watermark` | boolean | No | Provider watermark; defaults to `true` |

Artifact references need an object-storage artifact backend
(`ARTIFACT_BACKEND=object_storage`) so BytePlus can fetch a presigned URL
(valid one hour) minted for the calling principal. With the filesystem backend,
upload the file with `media_upload` and pass the presigned URL instead. The
server validates artifact type, MIME type, and size; for plain URLs it applies
the SSRF policy only, and BytePlus validates dimensions and duration.

### Output

- `omnihuman_create_task` returns `task_id`, `status="accepted"`, and
  `recommended_poll_after_ms`. Submission is never retried automatically.
- `omnihuman_get_task` returns `status` (`queued`, `running`, `succeeded`,
  `failed`, `canceled`, `expired`, `not_found`). On the first successful poll
  with `persist_output=true` it copies the provider video into a durable
  `seed-media://` artifact (`video`). Persist the temporary HTTPS `source_url`
  promptly. Each successful poll estimates `source_expires_at` as one hour
  from that poll. Polling again does not guarantee a renewed link.
  Supports `output_path` on stdio.
- `omnihuman_cancel_task` returns `canceled`. Only queued tasks can be
  canceled; a started task returns `canceled=false` with an explanation.
  Immediately after creation the provider can reject the new ID as invalid
  (`50200`); retry after a few seconds. Tasks usually start within seconds, so
  cancelation is only practical when the provider queue is busy.

**Audio failures surface after submission.** The provider does not validate audio
duration or content when the task is submitted (a 2-second clip is accepted); the
task fails during processing and `omnihuman_get_task` then returns `status="failed"`.
Check `error.code` and `error.message`. Bearer responses may include a detailed
duration error. Signed requests expose only sanitized codes or HTTP status
because provider diagnostics can echo signed headers.
That failure is permanent, so do not keep polling or retry it unchanged.

**Long audio:** the documented limit is 4-300 seconds and under 15 MB. A 300-second
WAV only fits at low sample rates (16 kHz mono is about 9.6 MB, 24 kHz mono about
14.4 MB); 44.1 kHz or 48 kHz WAV is 26-58 MB and is rejected for size. Use MP3
(300 s at 128 kbps is about 4.8 MB) or generate shorter clips. `media_upload`
accepts at most 10 MB of audio.

Tasks are retained by the provider for 12 hours. Auth scopes:
`omnihuman:create`, `omnihuman:read`, `omnihuman:cancel`.

## Private asset library (`ark_asset_*`)

Registered when `BYTEPLUS_MODELARK_ACCESS_KEY` and
`BYTEPLUS_MODELARK_SECRET_KEY` are set. They manage asset groups (one subject
per group), upload trusted media, and run real-person verification for
Dreamina Seedance Advanced Creation Rights. Full guide, workflows and limits:
[assets.md](assets.md).

| Tool | Purpose |
|---|---|
| `ark_asset_group_ensure` | Reuse or create the AIGC group named exactly `subject` (idempotent); concurrent calls are serialized within one server event loop |
| `ark_asset_group_list` | List groups (`group_type` `AIGC` default or `LivenessFace`), or read 1-20 groups of any type by `group_ids`; unreadable IDs come back in `errors` |
| `ark_asset_create` | Add 1–20 files of one subject to one group; waits for `Active` (background-job capable). `group_created_empty` flags a new subject group whose sources all failed |
| `ark_asset_list` | List assets with filters, or read 1-20 assets by `asset_ids` (IDs or `asset://` references); returns status, type, group and `asset_uri`, with unreadable IDs in `errors` |
| `ark_asset_update` | Rename an asset (`asset_id`), or rename / re-describe a group (`group_id`); exactly one target |
| `ark_asset_verification_start` / `ark_asset_verification_result` | Real-person liveness verification → `LivenessFace` group ID |
| `ark_asset_delete` | Delete one asset (`asset_id`) or group (`group_id`). Irreversible; only with `BYTEPLUS_MODELARK_ASSETS_ALLOW_DELETE=true` and `confirm: true`. Deleting a group deletes its assets, so a non-empty group is refused unless `cascade: true` |

Asset calls hold the shared `modelark-openapi` rate-limit slot only around
each provider request, so processing waits and verification polling never
block a Seedance asset preflight.

Seedream and Seed Audio 1.0 reject `asset://` unless
`BYTEPLUS_MODELARK_ASSET_REFERENCE_MODE=resolve` (experimental), which sends
the asset's temporary download URL. The lookup uses the configured project
and requires an active asset of the requested media type. A conflicting
project in the response stops generation. Seed Audio 1.5 rejects asset URIs
in either mode.

## ark_moderation_get

Retrieve provider-reported block reasons for one existing media record.
Requires `BYTEPLUS_MODELARK_MODERATION_ENABLED=true` (default off) and complete
ModelArk AK/SK. Account-wide trusted stdio/local-mode loopback only;
`moderation:read` is excluded from shared-key HTTP. Call directly in the
foreground, never through ordinary jobs or native tasks.

**Annotations:** `readOnlyHint=True`, `destructiveHint=False`,
`idempotentHint=True`, `openWorldHint=True`.

| Input | Required | Description |
|---|---|---|
| `id` | Yes | Strict string; trimmed, 1-256 characters, no internal whitespace, controls or URI schemes; bare provider ID, not Ark job ID or `asset://` |
| `type` | Yes | `task_id`, `asset_id` or `request_id`; regular Seedance 2.5 requires `task_id` |

Extra input fields are rejected. Success returns `id`, `type`, and
`block_reasons[]` (`label`, `sub_label`, nullable optional `detail`).
Unknown categories are preserved; explanations are untrusted text.
Errors are text-only tool results. Empty reasons or `NotFound.Id` never mean
approval or safety. Ten lookups per rolling minute per runtime; no automatic
retries or result persistence, and no zero-cost claim. Eligibility, unsupported
coverage and live-unverified status: [moderation.md](moderation.md).

## seed_audio_generate

Generate full-scene audio through Seed Speech with the default Seed Audio 1.0
model, or select [Seed Audio 1.5](#seed-audio-15) explicitly for ModelArk.
For text-to-speech with a selected `voice_id`, use
[seed_tts_generate](#seed_tts_generate).

**Execution:** Required background job. Submit it through `ark_job_submit`
(or native task augmentation) and read the completed generation from the
background result.

**Annotations:** `readOnlyHint=False`, `destructiveHint=False`,
`idempotentHint=False`, `openWorldHint=True`

### Seed Audio 1.0 input

| Field | Type | Required | Description |
|---|---|---|---|
| `text_prompt` | string | No* | Text describing the audio (1-3000 chars) |
| `audio_references` | list[AudioReference] | No | Up to 3 audio references (speaker/url/base64). Base64 WAV preflight-checked against 30s limit. Mutually exclusive with `image_reference` |
| `image_reference` | ReferenceImageInput | No | Image reference (mutually exclusive with audio) |
| `output` | AudioOutputOptions | No | Format, sample rate, speech rate, pitch |
| `watermark` | AudioWatermarkOptions | No | AIGC watermark controls |
| `variations` | integer | No | Independent generations to run in parallel (1-5, default 1). Seed Audio has no seed, so variations differ by the model's sampling |
| `variation_prompts` | list[string] | No | One prompt per variation (each 1-3000 chars), overriding `text_prompt`; must have exactly `variations` entries |
| `persist` | boolean | No | Whether to persist output (default: true) |
| `output_path` | string | No | Local file, or directory ending with `/` (**required when `variations > 1`**); stdio only, requires `persist=true`. See [local output paths](#writing-outputs-to-local-paths) |
| `overwrite` | boolean | No | Allow `output_path` to replace an existing file (default: false) |

\* Either `text_prompt` or `variation_prompts` must be provided.

### Seed Audio 1.0 output

Returns a `SeedAudioGenerateOutput`. For a single clip it carries
`duration_seconds`, `billing_duration_seconds`, `artifact`, optional
`subtitle`, `request_id`, `provider_log_id`, and optional `source_url`.

**With `variations > 1`, `artifact`, `duration_seconds`, and
`billing_duration_seconds` are `null`** and `summary` (`VariationSummary`)
carries `total`, `succeeded`, `failed`, and per-variation results (artifact or
error).

If the billed audio cannot be stored, the call still succeeds: `artifact`
carries a `persistence_error` and is either the provider URL
(`id="provider-url"`) or, when the provider returned no URL, the inline bytes
in `fallback_data` (`id="inline-fallback"`, up to
`ARTIFACT_INLINE_FALLBACK_MAX_BYTES`). See
[Artifacts](artifacts.md#persistence-failures).

### Seed Audio 1.0 examples

```json
{
  "text_prompt": "Hello, welcome to BytePlus."
}
```

Three takes written to a local directory:

```json
{
  "text_prompt": "A warm narrator says: welcome back to the show.",
  "variations": 3,
  "output_path": "/Users/me/Audio/takes/"
}
```

### Seed Audio 1.5

Set `model` to `dola-seed-audio-1-5-261128`. The server uses
`BYTEPLUS_MODELARK_API_KEY` and `BYTEPLUS_MODELARK_BASE_URL` for one generation
per background job. Discover the model with `ark_list_models(kind="audio")`.
The listing reflects server configuration. Provider activation is required.
Each server runtime allows up to two concurrent Seed Audio 1.5 provider calls.
Generation is for scenes with speech and optional music or sound effects.
The daily budget reserves the built-in audio estimate, with a 15-second
fallback when the prompt supplies no duration hint. The server settles valid
`billing_duration_seconds` using the matching per-minute account rate at
submission or the [built-in rate](runtime.md) for that operation. If the
original duration is missing, zero or out of range, this field is null and
the budget retains the estimate.

| Mode | Inputs |
|---|---|
| Generate from text or media | `text_prompt`, with up to six WAV or MP3 `audio_references` and one optional `reference_video`, or with a single `image_reference`. |
| Separate stems | `text_prompt` describing the tracks to isolate, and `separate_audio` with a WAV or MP3 HTTPS URL or Base64 data URI. |
| Translate and dub | `dubbing_video` and `dubbing_config.target_language`. Omit the text prompt and other media inputs. ModelArk detects English or Chinese speech automatically. The server accepts the legacy `source_language` field and omits it from both translation and scripted dubbing requests. |

Reference audio clips are 2–30 seconds each, up to 15 MiB per clip and 180
seconds total. For separation, use one WAV or MP3 from 2 to 360 seconds. An
inline source uses `data:audio/wav;base64,...` or `data:audio/mp3;base64,...`.
Use HTTPS when the Base64 data and the rest of the request would exceed
64 MiB. The server checks inline WAV durations when they can be read from
the header. ModelArk validates durations for URLs and MP3 files.

Use one JPEG, PNG, WebP, BMP, TIFF, GIF, HEIC or HEIF image up to 10 MiB,
via HTTPS or Base64 with the matching MIME type. ModelArk checks image
dimensions and aspect ratio. Video inputs are 4–360 second MP4 or MOV clips
served via HTTPS. Trusted local mode also accepts `tos://` video URLs
when ModelArk can read the bucket. If ModelArk returns `403 AccessDenied`,
check [project authorization](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/project-configuration#4eb1b277)
or use a time-limited HTTPS URL from `media_presign`. Keep the bucket private.
For dubbing, pass
`dubbing_config.glossaries` with `source` and `target` pairs to guide
translation, or `dubbing_config.custom_subtitle` with `format: "srt"` and an
HTTPS URL to dub from an existing target-language SRT. Custom SRT must be
UTF-8 with segments up to 15 seconds. `dialogue_enhancement` accepts `off`,
`low`, `medium`, and `high`.

For dubbing, use a clip with clearly audible dialogue and keep the audio
and video track durations within 500 ms of one another. ModelArk can reject
a larger difference before translation. If the provider returns an
uncertain error, retain the request ID and check its status before resubmitting.

`output.format` accepts `wav`, `mp3`, `pcm`, or `ogg_opus` and defaults to
`wav`. For Opus, omit `output.sample_rate` or use `48000`. `output` also
accepts `speech_rate`, `loudness_rate`, and `pitch_rate`. Use `include` to request
`video_url`, `subtitles.srt`, or `subtitles.jsonl`. For video translation,
`subtitles_source.srt` and `subtitles_source.jsonl` request source-language
subtitles. `watermark`, `output.subtitle`, `output.subtitle_type`, and
variation controls beyond the default single request apply to 1.0.

Read every item in `audio_tracks` for audio and stem results. The entries
carry artifact fields plus `track_type` and `description` when supplied.
The background result identifies `provider` as `byteplus-modelark` and
includes `generation_id`, provider-reported durations in seconds, and
`video_artifact` when returned.
Audio and video use the artifact store by default. The server allows up to
90 MiB per generated 1.5 audio track. For stdio export, set
`output_path` to a directory ending in `/`. Outputs beyond the artifact size
limits remain available through temporary provider URLs. `subtitles` and
`subtitles_source` list temporary `{format, url}` entries for requested formats.

Pass these tool arguments to translate and dub a video in a background job.

```json
{
  "model": "dola-seed-audio-1-5-261128",
  "dubbing_video": "https://media.example.com/source.mp4",
  "dubbing_config": {"target_language": "fr"},
  "include": ["video_url", "subtitles.srt", "subtitles_source.srt"]
}
```

## seed_tts_generate

Generate speech with literal model `dola-seed-tts-3.0`, required `voice_id`,
and exactly one `text` or `ssml`. Text is limited to 10,000 characters;
SSML has a local 10,000-character safety bound.

**Execution:** Required background job through `ark_job_submit` or native
tasks. Reuses `BYTEPLUS_SEED_SPEECH_API_KEY`, `BYTEPLUS_SEED_AUDIO_BASE_URL`,
and the `seed:audio:generate` scope; no new environment variable.

The worker aggregates provider HTTP JSONL into one complete audio artifact.
It is **not a live MCP audio stream**. Persistence is mandatory, with no
`persist=false` option. Optional `output_path`/`overwrite` follows the
[stdio output policy](#writing-outputs-to-local-paths).

Output contains `provider`, `model`, `artifact`, resolved `output_format`, `session_id`,
`alignments` (`text` and `words` with `word`, `start_time`, `end_time` in
seconds), and available `request_id`/`provider_log_id`. No duration or
provider download URL is fabricated. Read the result from `ark_job_get`,
not `gen_task_get`; inspect `artifact.persistence_error` for the existing
bounded storage fallback.

See [Seed TTS 3.0](seed-tts.md) for voice selection, the optional
`pronunciation_dictionary.tone` rules, MP3/PCM/Opus defaults, a job example,
and published billing (USD 20/million characters including SSML/audio tags).

## seedream_generate_image

**The only Seedream tool**: text-to-image, image-to-image and reference
editing, point or box edits, transparent PNG generation (5.5), transparency-preserving
edits (5.0 Pro), provider batches
(`max_images`), and parallel variations. Registered when
`BYTEPLUS_MODELARK_API_KEY` is set and uses the `seedream:generate` scope in `api_key` mode.

**Execution:** Required background job. Submit it through `ark_job_submit` (or
native task augmentation).

**Annotations:** `readOnlyHint=False`, `destructiveHint=False`,
`idempotentHint=False`, `openWorldHint=True`

### Model selection and validation

- **`model` takes an exact configured ID** from `ark_list_models(kind='image')`;
  omit it to use `SEEDREAM_DEFAULT_MODEL`.
- **Model limits are checked at runtime.** Every violation (reference count,
  `output_format`, `size`, `max_images` without batch support,
  `prompt_optimization`, transparent background rules) is reported in one
  error that ends with `Call ark_list_models(kind='image') for per-model limits.`

Built-in family limits (`ark_list_models` is authoritative for your server):

| Family | Max reference images | `max_images` batch | `output_format` | `background="transparent"` |
|---|---|---|---|---|
| Seedream 5.5 (default) | 10 | No (use `variations`) | `png` (default), `jpeg` | Text-only or reference-based generation |
| Seedream 5.0 Pro | 10 | No (use `variations`) | `png`, `jpeg` | Existing transparent PNG only |
| Seedream Lite | 14 | Yes | `png`, `jpeg` | No |
| Seedream 4.x | 14 | Yes | `jpeg` | No |

5.5's model ID is `dola-seedream-5-5-261028`; account authorization is required.
Its `seed` compatibility field is not documented by the GA API; omit it unless
provider acceptance has been verified. See the [contract notes](models.md#image-capabilities-imagecapabilities).
Explicit existing defaults stay unchanged. See the
[upgrade note](configuration.md#seedream-default-model-upgrade-note).

### Input

| Field | Type | Required | Description |
|---|---|---|---|
| `prompt` | string | No* | What to generate, or the edit instruction when `images` are given (1-4000 chars, including any point/bbox markup) |
| `images` | list[ReferenceImageInput] | No | Reference or source images; per-model maximum checked at runtime. Accepts URLs, Base64, and `asset://<asset_id>` |
| `point` | EditCoordinate | No | Edit mode: `{x, y}` in normalized `0..999` space on the **first** image. Requires `images` |
| `bbox` | EditBbox | No | Edit mode: `{x1, y1, x2, y2}` in normalized `0..999` space (`x1 <= x2`, `y1 <= y2`) on the **first** image. Requires `images` |
| `model` | string | No | Exact configured model ID; omit for the default |
| `size` | string | No | Seedream 5.5 accepts `1K`, `1.5K`, `2K` (default), or positive `WIDTHxHEIGHT` with 921,600-8,294,400 pixels and width/height ratio 1/16-16, inclusive. For 4K UHD, use `3840x2160`. ModelArk validates sizes for older families |
| `seed` | integer | No | `-1` to `2147483647`. For a single call it is sent as is. **With `variations > 1` it is the base seed**: omitted lets the provider randomize each variation, `-1` picks a random seed per variation (recorded in `summary`), and `N` uses `N`, `N+1`, `N+2`, ... |
| `max_images` | integer | No | Images from one provider call (1-15), batch-capable models only. **Cannot be combined with `variations > 1`** |
| `output_format` | `"png"` \| `"jpeg"` | No | Defaults to `png` on 5.5 and for transparent output; otherwise provider default |
| `response_format` | `"url"` \| `"b64_json"` | No | Base64 requires `persist=true`; invalid combinations are rejected before submission, even for dry runs |
| `watermark` | boolean | No | AIGC watermark |
| `prompt_optimization` | `"standard"` \| `"fast"` | No | 5.5: `standard` only (provider default); `fast` rejected. 5.0 Pro defaults to `SEEDREAM_PROMPT_OPTIMIZATION_MODE` (`standard`) |
| `background` | `"auto"` \| `"opaque"` \| `"transparent"` | No | 5.5 defaults to `auto` (prompt decides; JPEG always opaque). `auto` is 5.5-only. `transparent` requires PNG output; 5.5 accepts text or references without alpha; Pro requires exactly one already-transparent PNG |
| `safety_identifier` | string | No | 5.5/Pro: stable hashed end-user ID, 1-64 non-space printable ASCII characters. Never send raw personal data; redacted from previews and logs |
| `variations` | integer | No | Independent generations to run in parallel (1-10, default 1); partial failures are reported per variation |
| `variation_prompts` | list[string] | No | One prompt per variation, overriding `prompt`; must have exactly `variations` entries |
| `persist` | boolean | No | Whether to persist output (default: true) |
| `dry_run` | boolean | No | Preview request bodies and cost without generating or billing. Resolving `asset://` references can still contact the provider (default: false) |
| `output_path` | string | No | Local file, or directory ending with `/` (**required when `variations > 1` or `max_images > 1`**); stdio only, requires `persist=true`. See [local output paths](#writing-outputs-to-local-paths) |
| `overwrite` | boolean | No | Allow `output_path` to replace an existing file (default: false) |

\* Either `prompt` or `variation_prompts` must be provided.

Unknown fields, including `layer_decomposition` and
`layer_decomposition_options`, are rejected before job submission.
Layer decomposition and rich-text OCR are not exposed.

With `point` or `bbox`, the tool prepends coordinate markup to every prompt
(`Image 1<bbox>x1 y1 x2 y2</bbox>` and/or `Image 1<point>x y</point>`), so
refer to the target as "Image 1" in the instruction.

### Output

Returns `SeedreamGenerateOutput`:

| Field | Description |
|---|---|
| `provider`, `model`, `created_at` | Provider (`byteplus-modelark`), model ID used, and ISO-8601 timestamp |
| `dry_run` | `true` when nothing was generated; see `preview` |
| `artifacts` | Images from a single call (`variations=1`); empty for variations and dry runs |
| `item_errors` | Single-call image errors: `NO_OUTPUT` for empty/missing output, `NO_DELIVERABLE_OUTPUT` for unexpected Base64-only output without persistence |
| `usage` | Single-call usage, including provider-reported `input_images`, `generated_images`, `output_tokens`, and legacy token fields; `null` for variations and dry runs |
| `summary` | `VariationSummary` when `variations > 1`: `total`, `succeeded`, `failed`, and per-variation `index`, `seed`, artifact or error |
| `generations` | Completed calls ordered by `variation_index`, with `request_id`, submitted `seed`, final `prompt_sha256` and allowlisted `request_options`; per-call provider usage/identifier echo and `images` with artifact mapping, provider reports and independent `inspection`. Absent provider values stay null; empty for dry runs |
| `preview` | Dry run only. Includes redacted `requests`, `estimated_cost_usd` and `price_source`. `catalog` means at least one fresh account rate contributed. `builtin` uses public or fallback rates only |

Malformed optional usage counters are left null. A valid output remains
available even if the provider omits usage or sends an invalid usage object.

Image inspection reports decoded dimensions, format and actual alpha separately
from provider claims: `verified`, `mismatch`, `invalid` or `unavailable`, or null
for URL-only delivery. It retains billed artifacts without rerolls; verified
bytes do not establish visual acceptance. A single-call seed of `-1` or null is
provider randomness, not a recovered actual seed. Full contracts:
[API reference](api-reference.md#3-seedream_generate_image),
[image inspection](artifacts.md#seedream-image-inspection) and
[bounded review/edit](integration-guide.md#seedream-review-and-edit).

A storage failure does not fail the call. Each image degrades on its own:
URL outputs come back as `id="provider-url"` references to the temporary
provider URL, and `b64_json` outputs as `id="inline-fallback"` references with
the bytes in `fallback_data`, both with `persistence_error` set. Items that were
already stored are unaffected.

### Examples

Text-to-image:

```json
{"prompt": "A lighthouse on a cliff at golden hour, watercolor", "size": "2048x2048"}
```

Preview a 4K UHD request with Seedream 5.5.

```json
{
  "model": "dola-seedream-5-5-261028",
  "prompt": "A lighthouse on a cliff at golden hour, watercolor",
  "size": "3840x2160",
  "dry_run": true
}
```

At list prices, one 5.5 variation with one reference costs an estimated
$0.028 at 1K or 1.5K and $0.043 at the default 2K. Matching account rates
take priority. Above 4,624,220 requested pixels, the preview and daily budget
use $0.079 per output plus $0.008 per input reference per variation.
See [Seedream pricing and batch settlement](runtime.md#seedream-pricing) and
[ModelArk pricing](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/model-pricing).

Box edit of the first image:

```json
{
  "prompt": "Replace the object in the box with a red bicycle",
  "images": [{"kind": "url", "url": "https://cdn.example.com/street.png"}],
  "bbox": {"x1": 120, "y1": 400, "x2": 560, "y2": 900}
}
```

Generate a transparent PNG from text with Seedream 5.5 (`arguments.input`):

```json
{
  "model": "dola-seedream-5-5-261028",
  "prompt": "Realistic embroidered heart and daisy stickers, cream stitched borders, transparent background",
  "size": "2K",
  "response_format": "url",
  "output_format": "png",
  "background": "transparent",
  "watermark": true
}
```

Edit an image with transparency on Seedream 5.0 Pro (bind/select Pro; the input PNG must
already have transparent pixels):

```json
{
  "prompt": "Turn the circle into a glossy ceramic button, keep the background transparent",
  "images": [{"kind": "url", "url": "https://cdn.example.com/circle-transparent.png"}],
  "background": "transparent",
  "output_format": "png"
}
```

Four variations with a deterministic base seed, previewed first:

```json
{
  "tool_name": "seedream_generate_image",
  "arguments": {
    "input": {
      "prompt": "Minimal poster of a fox, flat colors",
      "variations": 4,
      "seed": 1000,
      "dry_run": true
    }
  }
}
```

Drop `dry_run` (and add `output_path` ending in `/` on stdio) to generate.

## seedance_create_task

**One tool serves Seedance 2.0, 2.5 and 2.6, including their variants.**
Pick the model with `model`. Set `variations` to create several tasks in
parallel or `dry_run` to preview the request and its cost without billing.
The tool requires `BYTEPLUS_MODELARK_API_KEY` and uses the `seedance:create`
scope in `api_key` mode.

**Execution:** Required background job. Submit it through `ark_job_submit` (or
native task augmentation). Poll `ark_job_get` until the job finishes, even
for a dry run. Draft and asset checks may still read provider records. For a
paid submission, poll the returned task IDs with [`gen_task_get`](#gen_task_get).
**Never resubmit the create tool to poll.** Each submission starts new billed tasks.

**Annotations:** `readOnlyHint=False`, `destructiveHint=False`,
`idempotentHint=False`, `openWorldHint=True`

### Model selection and validation

- **`model` takes an exact configured ID** from `ark_list_models(kind='video')`,
  which also lists each model's limits. Omit it to use `SEEDANCE_DEFAULT_MODEL`
  (default `dreamina-seedance-2-5-260628`, Seedance 2.5).
- **4K on regular 2.5.** Set `resolution="4k"` on
  `dreamina-seedance-2-5-260628` or a configured 2.5 endpoint for ordinary
  generation or a Draft final.
- **Regular 2.6** uses `dreamina-seedance-2-6-261215` for 720p, 1080p and 4K.
- **Flash** uses `dreamina-seedance-2-5-flash-261115` for 2.5 or
  `dreamina-seedance-2-6-flash-261215` for 2.6. Empty bindings
  add both Flash models and regular 2.6 alongside the selected default.
  [Explicit lists](configuration.md#seedance-26-and-26-flash) must include each desired ID.
- **The input schema advertises the widest limits; the model's own limits are
  checked at runtime.** Every violation (resolution, ratio, duration, reference
  counts, priority and expiry ranges, Draft, audio-only input, task type,
  `output_format`) is reported in one error that ends with
  `Call ark_list_models(kind='video') for per-model limits.`

Built-in family limits (`ark_list_models` is authoritative for what your
server has configured):

| Family | Resolutions | Duration (s) | Max images / videos / audios | Draft (final resolution) | Audio-only input | `omni_reference_task_type` | `output_format` |
|---|---|---|---|---|---|---|---|
| Seedance 2.0 | 480p, 720p, 1080p, 4k | 4-15 | 9 / 3 / 3 | No | No | No | No |
| Seedance 2.0 Fast, 2.0 Mini | 480p, 720p | 4-15 | 9 / 3 / 3 | No | No | No | No |
| Seedance 2.5 | 480p, 720p, 1080p, 4k | 4-30 | 30 / 10 / 10 | Yes (1080p default, 4k optional) | Yes | `auto`, `reference`, `edit`, `extend` | `mp4`, `mov` |
| Seedance 2.5 Flash | 480p, 720p | 4-30 | 10 / 5 / 5 | No | Yes | `auto`, `reference`, `edit`, `extend` | `mp4`, `mov` |
| Seedance 2.6 | 720p, 1080p, 4k | 4-30 | 30 / 10 / 10 | No | Yes | `auto`, `reference`, `edit`, `extend` | `mp4`, `mov` |
| Seedance 2.6 Flash | 480p, 720p, 1080p | 4-30 | 10 / 5 / 5 | No | Yes | `auto`, `reference`, `edit`, `extend` | `mp4`, `mov` |

**Both 2.6 models default to 720p.** Select `resolution="480p"` on
2.6 Flash for an ordinary 480p video. Neither 2.6 model supports Draft.
2.6 Flash uses a dedicated 480p token rate.

**For a more useful preview**, specify `duration`, `ratio` and `resolution`
when the task allows. Supported 2.0, 2.5 and 2.6 models, including both Flash
variants, use token rates matched to the model, resolution and input type.
Adaptive settings, video references and custom endpoints can produce a
flat estimate that understates spend. Poll each task with `gen_task_get` so
valid completion usage can update the original reservation once. See
[Seedance pricing and settlement](runtime.md#seedance-pricing).

### Input

| Field | Type | Required | Description |
|---|---|---|---|
| `prompt` | string | No | Text prompt (1-32,000 chars). Optional when media or `variation_prompts` are given |
| `images` | list[SeedanceImageInput] | No | Up to 30 (per-model maximum at runtime); roles `first_frame`, `last_frame`, `reference_image`. Each entry may be a plain URL string, `asset://<asset_id>`, or `{"url": ...}` (coerced to `role=reference_image`) |
| `videos` | list[SeedanceVideoInput] | No | Up to 10 reference videos (per-model maximum at runtime); URL string, `asset://<asset_id>`, or `{"url": ...}` |
| `audios` | list[SeedanceAudioInput] | No | Up to 10 reference audio clips (per-model maximum at runtime). Seedance 2.5 and 2.6 models accept audio as the only media input. Seedance 2.0 models need an image or video as well |
| `model` | string | No | Exact configured model ID from `ark_list_models(kind='video')`; omit for the default. With `draft_task_id`, omit it to reuse the Draft task's model |
| `resolution` | `"480p"` \| `"720p"` \| `"1080p"` \| `"4k"` | No | Output resolution checked per model. `draft=true` uses `480p`. `draft_task_id` accepts `1080p` (default) or `4k` |
| `ratio` | `"16:9"` \| `"4:3"` \| `"1:1"` \| `"3:4"` \| `"9:16"` \| `"21:9"` \| `"adaptive"` | No | The default aspect ratio is `adaptive`. Omit `ratio` or use `adaptive` for all frame inputs and for edit or extend requests on Seedance 2.5 and 2.6 |
| `duration` | integer | No | `-1` for auto, or 4 up to the model's maximum (15 for 2.0, 30 for 2.5 and 2.6). `edit` requires `-1` or omitted |
| `omni_reference_task_type` | `"auto"` \| `"reference"` \| `"edit"` \| `"extend"` | No | Seedance 2.5 and 2.6 models only. `edit`/`extend` need at least one reference video and `ratio` omitted or `adaptive`. `edit` also needs `duration` omitted or `-1` |
| `output_format` | `"mp4"` \| `"mov"` | No | Seedance 2.5 and 2.6 models only. `mov` uses H.264, YUV 4:4:4, and PCM audio for post-production. Some players cannot play it |
| `generate_audio` | boolean | No | Generate an audio track |
| `watermark` | boolean | No | AIGC watermark (default: false) |
| `return_last_frame` | boolean | No | Return the last frame as a separate image output |
| `execution_expires_after` | integer | No | Seconds before an unfinished task expires (3600-259200) |
| `priority` | integer | No | Priority (0-9) |
| `safety_identifier` | string | No | Safety identifier (max 64 chars) |
| `draft` | boolean | No | Draft mode step 1 (regular Seedance 2.5 only) creates a 480p preview. Mutually exclusive with `draft_task_id`. See [Draft mode](#draft-mode) |
| `draft_task_id` | string | No | Draft mode step 2: render a succeeded Draft task as the final video. Requires `variations=1` |
| `variations` | integer | No | Tasks to create in parallel (1-5, default 1). **Each variation is a separate billed task**; partial failures are reported per variation |
| `variation_prompts` | list[string] | No | One prompt per variation (each 1-32,000 chars), overriding `prompt`; must have exactly `variations` entries |
| `dry_run` | boolean | No | Validate and return the provider request bodies and a cost estimate without submitting or billing (default: false) |

At least one of `prompt`, `variation_prompts`, `images`, `videos` or `audios` is required (except
with `draft_task_id`), and `variations > 1` needs `prompt` or
`variation_prompts`. Text-only input is supported for text-to-video.

The input schema accepts URL strings, objects with `url`, and explicit
URL objects with `kind` for all three reference lists. For example,
`"audios": ["asset://asset-demo"]` and
`"audios": [{"kind": "url", "url": "asset://asset-demo"}]` are equivalent.

**For frame-based generation**, supply exactly one `first_frame` image
and optionally one `last_frame`. Do not combine frames with reference
images, videos or audio. Omit `omni_reference_task_type` for frame inputs.
On 2.5 and 2.6, including Flash, `"auto"` is also accepted.
A bare image URL selects `reference_image`. To specify a frame, pass
`{"url": "https://cdn.example.com/start.jpg", "role": "first_frame"}`.

Private asset library references (`asset://<asset_id>`, see
[assets.md](assets.md)) are passed through natively. Refer to them in the
prompt by position ("Image 1", "Video 1"), never by ID. With AK/SK configured,
a `GetAsset` preflight rejects `Processing` or `Failed` assets before billing.

#### Auto-locked parameters by task type

When the provider detects (or is hinted via `omni_reference_task_type`)
that the task is video editing, extension, or first/last-frame generation,
certain parameters are auto-derived from the input media:

| Task type | Aspect ratio | Duration |
|---|---|---|
| Video editing | Locked to input video | Locked to input video (±0.3s) |
| Video extension | Locked to input video | Set freely |
| First/last-frame | Locked to first image | Set freely |
| Text-to-video / reference | Set freely | Set freely (or `-1`) |

### Draft mode

Draft mode is a two-step flow for checking a video cheaply before paying for
the final render. **Only regular Seedance 2.5 supports Draft mode.**

1. Call `seedance_create_task` with `draft: true` and the usual prompt and
   media. The tool sends `draft=true` at `480p`, the only Draft resolution. The
   Draft is billed as a normal 480p video, and `gen_task_get` reports
   `draft: true`. `variations` may be greater than 1 to compare several Drafts.
2. Once the Draft task has `succeeded`, call `seedance_create_task` again with
   `draft_task_id` set to its task ID (and `variations=1`). The provider reuses
   the Draft task's model, prompt, media, duration, ratio, seed,
   `generate_audio`, and `omni_reference_task_type`, so those fields (and
   `draft`, even `false`) must be omitted; the provider rejects them even when
   they match. Set `resolution` to `"4k"` for a 4K final or omit it for 1080p.
   `return_last_frame`, `watermark`, `execution_expires_after`, `priority`,
   `safety_identifier`, and `output_format` can be set again; omitted values
   use the model defaults, not the Draft's values. The final video is billed
   separately at its resolution.

Before submitting step 2, the tool checks that the caller owns the Draft task,
that it succeeded, that it was created in Draft mode, and that it is within
**14 days of creation** (**7 days** if created before **2026-10-28 10:00 UTC+8**).
If `model` is omitted, the tool uses the Draft task's model; a
different `model` is rejected.

For a 4K final, pass this as `arguments.input` in the background job:

```json
{
  "draft_task_id": "<succeeded draft task ID>",
  "resolution": "4k"
}
```

### Output

Returns `SeedanceCreateTaskOutput`, **one shape for a single task, variations,
and dry runs**:

| Field | Description |
|---|---|
| `model`, `family` | Resolved model ID and family |
| `dry_run` | `true` when nothing was submitted; see `preview` |
| `tasks` | One entry per requested variation, in order (empty for a dry run): `index` (0-based; 0 for a single request), `task_id` (poll with `gen_task_get`; for `draft=true`, pass it as `draft_task_id` once the Draft succeeds; `null` when submission failed), `request_id`, and `error` (`code`, `message`, `request_id`, `retryable`, `ambiguous_completion`, `phase`) |
| `submitted`, `failed` | Number of submissions the provider accepted and that failed |
| `recommended_poll_after_ms` | Suggested delay before the first `gen_task_get` poll; `null` for a dry run |
| `preview` | Dry runs return `requests` (one provider body per variation, with HTTPS URLs reduced to scheme and host, inline Base64 reduced to its size, and `asset://` references kept) and `estimated_cost_usd` (the planning total for all variations) |

### Examples

Single Seedance 2.5 task (default model):

```json
{
  "prompt": "A paper boat drifts down a rain-soaked street at dusk",
  "resolution": "1080p",
  "duration": 8
}
```

To validate a 480p Flash request without generating a video, pass this
input through `ark_job_submit`. For regular 2.6, change `model` to
`dreamina-seedance-2-6-261215` and `resolution` to `720p`, `1080p` or `4k`.

```json
{
  "tool_name": "seedance_create_task",
  "arguments": {
    "input": {
      "model": "dreamina-seedance-2-6-flash-261215",
      "prompt": "A paper boat drifts down a rain-soaked street at dusk",
      "resolution": "480p",
      "duration": 8,
      "dry_run": true
    }
  }
}
```

Seedance 2.5 Flash multimodal reference generation (the `arguments.input` of
`ark_job_submit`, with `tool_name="seedance_create_task"`):

```json
{
  "model": "dreamina-seedance-2-5-flash-261115",
  "prompt": "Use Video 1 POV and Audio 1 as music for a fruit tea promotional ad.",
  "images": [
    "https://ark-doc.tos-ap-southeast-1.bytepluses.com/doc_image/r2v_tea_pic1.jpg",
    "https://ark-doc.tos-ap-southeast-1.bytepluses.com/doc_image/r2v_tea_pic2.jpg"
  ],
  "videos": ["https://ark-doc.tos-ap-southeast-1.bytepluses.com/doc_video/r2v_tea_video1.mp4"],
  "audios": ["https://ark-doc.tos-ap-southeast-1.bytepluses.com/doc_audio/r2v_tea_audio1.mp3"],
  "resolution": "720p",
  "generate_audio": true,
  "ratio": "16:9",
  "duration": 11,
  "watermark": false,
  "dry_run": true
}
```

Plain image URLs use `reference_image`, so the explicit 16:9 ratio is valid.
Remove `dry_run` only when ready to submit a billed task. Discovery does not
verify account activation.

Three variations on an explicit model, submitted as a background job:

```json
{
  "tool_name": "seedance_create_task",
  "arguments": {
    "input": {
      "model": "dreamina-seedance-2-0-260128",
      "variations": 3,
      "variation_prompts": [
        "The cat walks forward slowly through the garden",
        "The cat looks around curiously",
        "The cat jumps onto a stone wall"
      ],
      "images": ["https://cdn.example.com/cat.png"],
      "resolution": "720p",
      "duration": 5
    }
  }
}
```

Dry run (returns `preview`, bills nothing):

```json
{"prompt": "Slow dolly shot of a lighthouse at dawn", "duration": 20, "dry_run": true}
```

Draft step 2 (render the final video from a succeeded Draft):

```json
{"draft_task_id": "cgt-20261017-draft"}
```

## gen_task_get

Check the status and outputs of video tasks for any configured Seedance
model. Pass every task ID you are waiting on in one call. The tool requires
`BYTEPLUS_MODELARK_API_KEY` and the `gen:read` scope in `api_key` mode.

The server makes one provider list call per page of 20 task IDs, up to three
pages. It fetches full details for omitted tasks, entries without a model ID,
and succeeded Seedance entries without a video URL.
Persistence uses a per-task single-flight cache. Later polls fill missing or
failed outputs without downloading cached successful outputs again. MOV
outputs retain `video/quicktime` and `.mov` filenames on directory export.

**Execution:** Optional background job; background execution is required when
`persist_output=true`.

**Annotations:** `readOnlyHint=False`, `destructiveHint=False`,
`idempotentHint=True`, `openWorldHint=False`

### Input

| Field | Type | Required | Description |
|---|---|---|---|
| `task_ids` | list[string] | Yes | 1-50 provider task IDs from `seedance_create_task`. Duplicates are ignored |
| `persist_output` | boolean | No | Copy each succeeded task's outputs into durable storage, once per task (default: **false**) |
| `output_dir` | string | No | Local directory for each succeeded task's files (`<artifact_id>.<ext>`); stdio only, requires `persist_output=true`. See [local output paths](#writing-outputs-to-local-paths) |
| `overwrite` | boolean | No | Allow `output_dir` writes to replace existing files (default: false) |

### Output

Returns `GenTaskGetOutput`:

| Field | Description |
|---|---|
| `tasks` | One `GenTask` per found task, in request order |
| `errors` | Task IDs that could not be checked, each with `task_id`, `code` (`NOT_OWNED`, `NOT_FOUND`, or a provider code), and `message` |
| `all_terminal` | `true` when every found task has finished, so polling can stop |
| `active_tasks` | Number of found tasks still queued or running |
| `recommended_poll_after_ms` | Suggested delay before the next poll (5000 while any task is active); `null` when `all_terminal` |

Each `GenTask` contains:

| Field | Description |
|---|---|
| `task_id`, `model` | Provider task ID and the model that ran it |
| `family` | Configured Seedance model family |
| `kind` | `video` |
| `status` | `queued`, `running`, `succeeded`, `failed`, `cancelled`, or `expired` |
| `created_at`, `updated_at` | ISO-8601 creation and last status-change times |
| `outputs` | List of `TaskOutputFile`: roles `video` and optional `last_frame`. Empty until the task succeeds |
| `error` | Provider failure `code` and `message` when failed |
| `usage` | Token usage reported by the provider |
| `draft` | `true` for a Seedance Draft task (480p preview); pass `task_id` as `draft_task_id` within 14 days of creation (7 if created before 2026-10-28 10:00 UTC+8). |
| `settings` | Provider-reported generation settings such as resolution, duration, ratio and audio. Non-null top-level values take precedence over nested content |
| `queue` | Server-derived queue timing for a queued or running video task (below); `null` once finished |

Each `TaskOutputFile` carries `role`, the expiring provider `source_url`
(about 24 hours, kept even when persistence is skipped or fails),
`source_expires_at`, `persistence` (`not_requested`, `persisted`, or
`failed`), a durable `artifact` when persisted (with `local_path` when also
exported), and a safe `persistence_issue` when the copy failed. Re-persist a
failed output with `seed_media_persist_url` before its source URL expires.

Task IDs not created by the caller are reported in `errors`. Tasks whose model
ID has no Seedance binding return `NOT_FOUND`. A failure of the provider list
call itself fails the whole call.

`queue` (`SeedanceQueueInfo`) is set only while the task is `queued` or
`running` and is `null` once it finishes. It is derived by this server from the
task's own timestamps, because ModelArk publishes no queue position or ETA:

| Field | Description |
|---|---|
| `queued_seconds` | Seconds queued: now minus `created_at` while queued, or `updated_at` minus `created_at` once running (approximate) |
| `running_seconds` | Seconds since the last status update while running (approximate) |
| `service_tier` | `default` or `flex`; flex tasks usually queue longer |
| `expires_at` | ISO-8601 time after which the provider fails an unfinished task: `created_at + execution_expires_after` |
| `expires_at_estimated` | `true` when the provider did not report `execution_expires_after` and the 48-hour default was assumed |
| `hint` | Human-readable summary to relay to the user |

### Example

Foreground status poll of three tasks:

```json
{"task_ids": ["cgt-20261017-aaaa", "cgt-20261017-bbbb", "cgt-20261017-cccc"]}
```

Once `all_terminal` is `true`, keep the outputs durably (and optionally write
them locally) through a background job:

```json
{
  "tool_name": "gen_task_get",
  "arguments": {
    "input": {
      "task_ids": ["cgt-20261017-aaaa", "cgt-20261017-bbbb"],
      "persist_output": true,
      "output_dir": "/Users/me/Videos/seedance/"
    }
  }
}
```

### Polling workflow

1. Submit `seedance_create_task` through `ark_job_submit`, poll
   `ark_job_get`, and read the provider `task_id` (or every variation's task
   ID) from the job result.
2. Call `gen_task_get` in the foreground with all the task IDs and the default
   `persist_output=false`. `queued` or `running` is not a failure; wait
   `recommended_poll_after_ms` and poll again.
3. When `all_terminal` is `true`, call `gen_task_get` once more through
   `ark_job_submit` with `persist_output=true` before the ~24-hour source URLs
   expire.

**Never resubmit the create tool to poll**: that creates a second billed task.

## gen_task_list

List your tasks for configured Seedance models, **newest first**, from the last
7 days (the provider's list window). Registered when
`BYTEPLUS_MODELARK_API_KEY` is set and uses the `gen:read` scope in `api_key` mode. Use
`gen_task_get` for outputs.

**Annotations:** `readOnlyHint=True`, `destructiveHint=False`,
`idempotentHint=True`, `openWorldHint=False`

### Input

| Field | Type | Required | Description |
|---|---|---|---|
| `page_size` | integer | No | Maximum tasks to return (1-100, default 20) |
| `cursor` | string | No | Opaque `next_cursor` from a previous call made with the same filters |
| `status` | `queued` \| `running` \| `succeeded` \| `failed` \| `cancelled` \| `expired` | No | Only return tasks in this status |
| `model` | string | No | Only return tasks run by this exact configured Seedance model ID |
| `task_ids` | list[string] | No | Only return these task IDs (up to 100); IDs the caller does not own are skipped |

### Output

Returns `GenTaskPage` with `tasks` (newest first) and `next_cursor`. Each
summary has `task_id`, `model`, `kind` (`video`),
`status`, `created_at`, and `error` (when failed). Follow `next_cursor` until
it is `null`. **A page may hold fewer than `page_size` tasks while
`next_cursor` is non-null**, so keep paging.

**Cursors are bound to their filters.** Changing `status`, `model`,
`task_ids`, or `page_size` between pages rejects the cursor; repeat the
original filters or start again without a cursor.

**Ownership:** For the local stdio principal the tool lists the account's
tasks directly from the provider. For every other principal it pages the caller's owned task IDs from the ownership
store in slices of 100 and asks the provider only for those IDs, so the
provider request URL never overflows and other callers' tasks are never
listed.

## gen_task_cancel_or_delete

Cancel a queued task or delete a terminal task for a configured Seedance model.
Requires `BYTEPLUS_MODELARK_API_KEY` and the `gen:delete` scope in `api_key` mode.
The tool verifies the model binding before issuing DELETE. Deleting the task
makes its outputs unavailable through `gen_task_get`.

**Annotations:** `readOnlyHint=False`, `destructiveHint=True`,
`idempotentHint=False`, `openWorldHint=True`

### Input

| Field | Type | Required | Description |
|---|---|---|---|
| `task_id` | string | Yes | Seedance provider task ID |
| `mode` | "cancel" \| "delete" | Yes | Operation mode |
| `expected_status` | "queued" \| "succeeded" \| "failed" \| "expired" | Yes | Expected current status |
| `confirm` | true | Yes | Explicit confirmation required |

The handler fetches the current task state and rejects the operation if the
actual status does not match `expected_status`. This prevents accidental
cancellation of a running task.

### DELETE Semantics

| Current Status | Cancel | Delete |
|---|---|---|
| `queued` | Yes → `cancelled` | No |
| `running` | No | No |
| `succeeded` | No | Yes |
| `failed` | No | Yes |
| `expired` | No | Yes |
| `cancelled` | No | No |


## Parallel Variations

`seedream_generate_image`, `seed_audio_generate`, and `seedance_create_task`
take a `variations` field that generates multiple variations in a single call.
Each variation runs independently — partial failures are captured per
variation.

Variations have no individual wall-clock timeout, and time spent waiting for a
concurrency slot never counts against a variation. One batch deadline bounds
the whole call (see [Multi-Generation](multi-generation.md#deadlines-and-failure-phases)).
A variation stopped by the deadline or by a storage failure reports
`error.phase`: `queued` (never started, code `QUEUE_TIMEOUT`, safe to retry),
`generating` (provider call in flight, may have completed), or `persisting`
(output generated, storing it failed). Ordinary provider errors leave `phase`
null. Outputs that could not be stored but have a provider URL or fit inline
are returned as successful variations with `persistence_error` set.

### Seedream and Seed Audio 1.0 variations

Variations are part of the base tools: set `variations` (and optionally
`variation_prompts`) on [`seedream_generate_image`](#seedream_generate_image)
(1-10; `seed` is the base seed) or [`seed_audio_generate`](#seed_audio_generate)
(1-5). The output's `summary` (`VariationSummary`) holds `total`,
`succeeded`, `failed`, and per-variation results (artifact or error); write
every persisted variation locally with `output_path` set to a directory ending
in `/`.

### Seedance variations

Seedance variations are part of [`seedance_create_task`](#seedance_create_task):
set `variations` (1-5) and optionally `variation_prompts`. Each variation is a
separate billed provider task. The background result lists every variation in
`tasks` (with `task_id` or `error`); poll all task IDs in one
`gen_task_get` call.

## seed_understand

Understand images and videos, or reason about a task, through the Seed 2.1
multimodal model. Deep thinking is always on; `reasoning_effort` (default
`medium`) sets its depth. The tool returns only the model's final answer: the
reasoning trace is discarded and never returned, logged, or saved. The default
model is `dola-seed-2-1-turbo-260628` (Seed 2.1 Turbo); `dola-seed-evolving` (the
latest Seed-series Pro-tier model) is also supported as a recognized built-in
ID — set `SEED_UNDERSTANDING_DEFAULT_MODEL=dola-seed-evolving` to opt in; its
family auto-resolves to `pro` so no explicit `SEED_UNDERSTANDING_MODEL_FAMILY`
is required. Other custom model IDs can be registered via
`SEED_UNDERSTANDING_MODEL_BINDINGS`.

**Execution:** Required background job. Submit through `ark_job_submit`, or
call the tool with native task metadata on a task-capable client; its direct
contract declares `execution.taskSupport="required"`. Both return a local job
ID before ModelArk finishes and use
the server-recommended two-second polling interval. Foreground direct calls are
rejected immediately. Choose a task TTL that covers the expected analysis
duration. The chat request timeout is `SEED_UNDERSTANDING_TIMEOUT_MS` (defaults
to `BYTEPLUS_REQUEST_TIMEOUT_MS`).

**Annotations:** `readOnlyHint=False` (because `save_to` writes local files),
`destructiveHint=False`, `idempotentHint=False`, `openWorldHint=True`

### Input

| Field | Type | Required | Description |
|---|---|---|---|
| `prompt` | string | Yes | The question or task for the model to reason about (1-32,000 chars) |
| `images` | list[UnderstandingImageInput] | No | Images to understand (URL or Base64, max 32) |
| `videos` | list[UnderstandingVideoInput] | No | Videos to understand (URL only, max 32) |
| `system` | string | No | Optional system instruction (max 32,000 chars) |
| `model` | string | No | Override the configured Seed 2.1 model ID |
| `reasoning_effort` | "low" \| "medium" \| "high" | No | Depth of deep thinking (default: `medium`); always sent |
| `response_format` | UnderstandingResponseFormat | No | Constrain the answer to JSON or a JSON Schema, enforced by the provider during generation |
| `json_retry` | integer | No | Extra attempts (0-2, default 0) when a JSON answer fails to parse or validate; each is a new billed completion |
| `save_to` | string | No | Absolute file path (stdio only, inside an output root) where the answer is written; validated before the model is called |
| `overwrite` | boolean | No | Allow `save_to` to replace an existing file with different content (default: false) |
| `return_content` | "full" \| "summary" \| "none" | No | How much of the answer to inline (default: `full`; `summary` is the first 2,000 characters) |
| `temperature` | float | No | Sampling temperature (0.0-2.0) |
| `max_tokens` | integer | No | Maximum output tokens (1-32,768), including deep-thinking tokens. Defaults to 32,768. |
| `top_p` | float | No | Nucleus sampling probability (0.0-1.0) |
| `repetition_penalty` | float | No | Repetition penalty (0.0-2.0). Ark-only parameter. |
| `thinking` | boolean | No | **Deprecated, ignored.** `thinking=false` only logs a warning; it will be removed |

**UnderstandingImageInput** and **UnderstandingVideoInput** are `MediaSource`
subclasses with the appropriate MIME validation and size limits. Video Base64
is not supported by the chat endpoint — upload local videos via `media_upload`
first to get an HTTPS URL.

**UnderstandingResponseFormat:**

| Field | Type | Required | Description |
|---|---|---|---|
| `type` | "text" \| "json_object" \| "json_schema" | Yes | `json_object` requires any valid JSON object; `json_schema` requires JSON that satisfies `json_schema` |
| `json_schema.name` | string | With `json_schema` | Schema name (1-64 chars: letters, digits, `_`, `-`) |
| `json_schema.schema` | object | With `json_schema` | JSON Schema (draft 2020-12), at most 64 KB serialized; checked for validity before the call |
| `json_schema.description` | string | No | Optional description (max 2,000 chars) |
| `json_schema.strict` | boolean | No | Ask the provider to enforce the schema strictly (default: true) |

Keep schema references self-contained. The server resolves `$ref` and
`$dynamicRef` against the supplied document without retrieving external schemas.
Use `json_schema` for array answers. The server validates answers locally and
reports the first failure it encounters with a JSON Pointer when available.
When that fails and `json_retry > 0`, the prompt is re-sent with the violation
appended. A retry is never attempted when the answer was cut off by
`max_tokens` (`finish_reason="length"`). Raise `max_tokens` for truncated answers.
If the budget blocks a retry or the provider fails, the last billed answer and
its recorded usage remain available. Check `schema_violation` before using it.
The [budget ledger](runtime.md#understanding-pricing) prices each attempt
separately, including any audio and cache hits, before combining usage totals.

`save_to` writes pretty-printed JSON when the answer parsed as JSON, otherwise
UTF-8 text. It follows the [local output path](#writing-outputs-to-local-paths)
rules. If the write fails after the completion was billed, the call still
succeeds, `saved_path` stays null, and the full answer is returned inline even
when `return_content` was `summary` or `none`.

### Output

Returns `SeedUnderstandOutput`:

| Field | Description |
|---|---|
| `model`, `completion_id`, `request_id` | Model used and provider IDs for tracing |
| `choices` | Completion choices; see below |
| `usage` | `prompt_tokens`, `completion_tokens` (including reasoning), `total_tokens`, and `reasoning_tokens` when the provider reports it — summed over all attempts |
| `attempts` | Completions that produced an answer, including successful retry calls |
| `saved_path`, `saved_bytes` | Where `save_to` wrote the answer and its size, when set |

Each choice has `content` (the final answer, truncated for `summary`, empty for
`none`), `content_chars` (full answer length), `content_truncated`, `parsed`
(the answer as JSON when a JSON `response_format` parsed and validated —
returned even with `summary` or `none`), `schema_violation` (`path`, `message`,
`finish_reason`, when the JSON did not parse or validate), and
`finish_reason`. There is no `reasoning_content` field.

Chat timeouts are reported as `TIMEOUT` with `retryable=true` and
`ambiguous_completion=false`, but they are **not** retried automatically,
because a second full-length thinking run doubles latency and token cost.
429 and 5xx responses are still retried.

### Example

```json
{
  "prompt": "Describe what happens in this video and identify the objects in this image.",
  "videos": [{"kind": "url", "url": "https://.../sample.mp4", "mime_type": "video/mp4"}],
  "images": [{"kind": "url", "url": "https://.../frame.png", "mime_type": "image/png"}],
  "reasoning_effort": "medium",
  "max_tokens": 4096
}
```

Structured review written straight to disk:

```json
{
  "prompt": "Review this ad against the template and return the beats.",
  "videos": [{"kind": "url", "url": "https://.../ad.mp4", "mime_type": "video/mp4"}],
  "response_format": {
    "type": "json_schema",
    "json_schema": {
      "name": "ad_review",
      "schema": {
        "type": "object",
        "properties": {"beats": {"type": "array", "items": {"type": "string"}}},
        "required": ["beats"]
      }
    }
  },
  "json_retry": 1,
  "save_to": "/Users/me/project/reviews/ad.json",
  "return_content": "none"
}
```

## seed_audio_understand

Understand, transcribe, translate, or reason about audio clips (speech, music,
or sound) through a ModelArk chat model that accepts audio input. Typical uses:
transcription, speech translation, speaker or emotion analysis, summaries,
meeting minutes, and questions about what is heard. For long-form transcription
with word-level timings, use [`speech_to_text`](#speech_to_text).

The model is configured by `SEED_AUDIO_UNDERSTANDING_MODEL` (default
`seed-2-0-lite-260428`); it is not a per-call argument. Any ModelArk model that
accepts Chat Completions `input_audio` parts with deep thinking can be swapped in
without a code change. Deep thinking is always on and only the final answer is
returned, exactly as with `seed_understand`.

**Execution:** Required background job, same as `seed_understand`: submit through
`ark_job_submit` (or native task metadata) and poll. Scope `understanding:read`;
timeout `SEED_UNDERSTANDING_TIMEOUT_MS`.

**Annotations:** `readOnlyHint=False` (because `save_to` writes local files),
`destructiveHint=False`, `idempotentHint=False`, `openWorldHint=True`

### Input

| Field | Type | Required | Description |
|---|---|---|---|
| `prompt` | string | Yes | The question or task about the audio (1-32,000 chars) |
| `audios` | list[UnderstandingAudioInput] | Yes | Audio clips (1-8), sent to the model in order |
| `delivery` | `"auto"` \| `"direct"` \| `"files_api"` | No | Default `auto`: retry rejected URL audio through Files API; `direct`: return rejections; `files_api`: upload URLs first |
| `system`, `reasoning_effort`, `response_format`, `json_retry`, `save_to`, `overwrite`, `return_content`, `temperature`, `max_tokens`, `top_p`, `repetition_penalty` | — | No | Same as [`seed_understand`](#seed_understand) |

**UnderstandingAudioInput** is a `MediaSource` (`kind`, `url`, `data`,
`mime_type`):

- `kind="url"` — an HTTPS URL; the provider fetches and decodes it. For local
  files, upload with `media_upload` first.
- `kind="base64"` — raw Base64 (no `data:` prefix), at most 10 MB decoded.
  `mime_type` is required: `audio/wav`, `audio/mpeg`, `audio/flac`,
  `audio/aac`, or `audio/mp4` (m4a), plus their `x-` aliases. The provider
  rejects Base64 Ogg/Opus and raw PCM; pass those as URLs.

The default model's direct URL limit is 25 MiB. Files API uploads support up to
512 MB per file, including video containers whose soundtrack is analyzed along
with sparsely sampled frames (0.2 fps). Those frames also consume input tokens.
In `auto` mode, a 400 rejection mentioning audio triggers at most one Files API
retry; unrelated errors are returned. Base64 stays inline in every mode.
Uploads are processed sequentially, awaited until active, and deleted after
success, failure, or cancellation. Best-effort deletion can fail; uploads then
expire after roughly one day. An ambiguous upload timeout is not retried.
Malformed upload success responses also return non-retryable
`INVALID_RESPONSE` with `ambiguous_completion=true`. A recoverable, safe file ID
is deleted best-effort; without one, expiry is the only cleanup fallback.

With `seed-2-0-lite-260428`, `json_schema` is enforced by the provider but
`json_object` is not, so use `json_schema` (or `json_retry`) when you need JSON.

### Output

Returns `SeedAudioUnderstandOutput`: the `SeedUnderstandOutput` fields plus
`audio_delivery` (one route per input: `url`, `base64`, `files_api_audio`, or
`files_api_video`) and `delivery_fallback_reason` (the rejection that triggered
fallback, otherwise null). `model` is the configured audio model.

### Example

```json
{
  "prompt": "Summarize this call and list action items with owners.",
  "audios": [{"kind": "url", "url": "https://.../call.m4a"}],
  "reasoning_effort": "medium",
  "save_to": "/Users/me/project/notes/call-summary.md"
}
```

## speech_to_text

Transcribe audio to text via Seed Speech ASR. Submits audio via HTTP and polls
internally until transcription is complete. After submission, transient query failures
retry the poll with the same request ID within the original polling deadline.
The [standard file API](https://docs.byteplus.com/en/docs/byteplusvoice/asraudiofile)
uses a fixed `X-Api-Sequence: -1` and an empty JSON object for every query.
An unresolved final poll keeps the estimated charge. The error includes the
original ASR `request_id` and, when available, a separate diagnostic `log_id`.
Investigate the original request before submitting again to avoid a second charge.

**Execution:** Required background job. The local MCP task or Ark job ID
protects the provider polling window, which can run for up to the configured
600-second default. Its background result contains the complete
`TranscriptionResult`. There is no separate provider task tool or object-storage
upload requirement.

**Annotations:** `readOnlyHint=True`, `destructiveHint=False`,
`idempotentHint=True`, `openWorldHint=False`

### Input

| Field | Type | Required | Description |
|---|---|---|---|
| `audio` | AsrAudioInput | Yes | Audio source (see below) |
| `options` | AsrRequestOptions | No | Transcription feature toggles (see below) |

**AsrAudioInput** — provide exactly one source:

| Field | Type | Required | Description |
|---|---|---|---|
| `audio_url` | string | No\* | HTTPS URL on an allowed provider or TOS host |
| `audio_data` | string | No\* | Base64-encoded audio bytes |
| `audio_file_path` | string | No\* | Absolute local file path (stdio transport only) |
| `audio_format` | `wav` \| `mp3` \| `ogg` \| `raw` \| `flac` | Yes | Audio format |

\* Provide exactly one of `audio_url`, `audio_data`, or `audio_file_path`.

The server downloads URL inputs before submission. It accepts subdomains of
`bytepluses.com`, `byteplus.com`, `bytedance.com`, `bytednsdoc.com` and
`volces.com` after network safety checks. Use a short-lived TOS download URL
or pass the audio bytes as Base64. S3 presigning does not grant the server
permission to fetch an arbitrary host. Each input is limited to **200 MiB**.

**AsrRequestOptions:**

| Field | Type | Required | Description |
|---|---|---|---|
| `language` | string | No | BCP-47 language code. Default: `en-US` |
| `enable_punc` | boolean | No | Enable automatic punctuation |
| `enable_itn` | boolean | No | Enable inverse text normalization (number formatting) |

### Output

Returns `SpeechToTextOutput` with `result` (`TranscriptionResult`) and
optional `log_id`.

**TranscriptionResult:**

| Field | Type | Description |
|---|---|---|
| `text` | string | Full transcript text |
| `utterances` | list[TranscriptionUtterance] | Utterance-level segments with timestamps |
| `duration_ms` | integer | Total audio duration in milliseconds |

**TranscriptionUtterance:**

| Field | Type | Description |
|---|---|---|
| `text` | string | Utterance text |
| `start_time_ms` | integer | Start time in milliseconds |
| `end_time_ms` | integer | End time in milliseconds |
| `words` | list[TranscriptionWord] | Word-level detail |
| `speaker_id` | string | Speaker label (if diarization is enabled) |
| `channel_id` | string | Audio channel (if channel split is enabled) |

**TranscriptionWord:**

| Field | Type | Description |
|---|---|---|
| `text` | string | Word text |
| `confidence` | float | Recognition confidence (0.0–1.0) |
| `start_time_ms` | integer | Start time in milliseconds |
| `end_time_ms` | integer | End time in milliseconds |

### Example

```json
{
  "audio": {
    "audio_url": "https://example.tos-ap-southeast-1.bytepluses.com/meeting.wav",
    "audio_format": "wav"
  },
  "options": {
    "language": "en-US",
    "enable_punc": true,
    "enable_itn": true
  }
}
```

## media_upload

Upload 1-50 image, audio, or video files to object storage (TOS or S3) and
receive a presigned HTTPS URL for each. Registered with object storage and
uses the `media:upload` scope in `api_key` mode.

**Execution:** Required background job (use `ark_job_submit`), because one
item can hold up to 200 MiB of video.

**Annotations:** `readOnlyHint=False`, `destructiveHint=False`,
`idempotentHint=False`, `openWorldHint=True`

### Input

| Field | Type | Required | Description |
|---|---|---|---|
| `items` | list[MediaUploadItem] | Yes | 1-50 files to upload |
| `expires_in_seconds` | integer | No | Presigned URL validity (60–604800) applied to every item. Defaults to the configured TTL |
| `max_concurrent` | integer | No | Uploads running at the same time (1-8, default 4) |

**MediaUploadItem:**

| Field | Type | Required | Description |
|---|---|---|---|
| `media_type` | "image" \| "audio" \| "video" | Yes | Media category for MIME and size validation |
| `mime_type` | string | No* | MIME type such as `video/mp4`; optional for `file_path` items (guessed from the file extension), required for `data` items |
| `data` | string | No** | Base64-encoded media bytes |
| `file_path` | string | No** | Absolute local path; stdio transport only |
| `key_prefix` | string | No | Defaults to `references`. Start with an ASCII letter or digit. Use ASCII letters, digits, `-` and `_` with `/` between nonempty segments. |

\* A `file_path` item whose MIME type cannot be guessed fails on its own and
asks for `mime_type`. \*\* Provide exactly one of `data` or `file_path` per
item.

Every item is validated, and the total decoded size is checked against
`MEDIA_UPLOAD_BATCH_MAX_BYTES` (default 500 MiB), before any upload starts.
**An oversized request fails as a whole**; split it into smaller calls.

### Output

Returns `MediaUploadOutput`:

| Field | Description |
|---|---|
| `items` | Per-item results in request order: `index`, `file_path` (as given), `url`, `object_key` (reusable with `media_presign`), `expires_at`, `mime_type`, `bytes`, and on failure `error` and `retryable` |
| `succeeded`, `failed` | Number of items uploaded and failed |
| `total_bytes` | Bytes uploaded across successful items |

**Items fail independently** (validation, missing file, or provider error)
without failing the call, so always check `failed` and `items[].error`.

### Example

```json
{
  "tool_name": "media_upload",
  "arguments": {
    "input": {
      "items": [
        {"media_type": "video", "file_path": "/Users/me/clips/reference.mp4"},
        {"media_type": "image", "mime_type": "image/png", "data": "<base64>"}
      ],
      "expires_in_seconds": 3600
    }
  }
}
```

## media_presign

Generate fresh presigned HTTPS GET URLs for 1-100 existing objects without
re-uploading. Use it when a previously uploaded reference's URL has expired
or is about to expire. Registered with object storage and uses the
`media:presign` scope in `api_key` mode.

**Annotations:** `readOnlyHint=True`, `destructiveHint=False`,
`idempotentHint=True`, `openWorldHint=False`

### Input

| Field | Type | Required | Description |
|---|---|---|---|
| `object_keys` | list[string] | Yes | Object keys returned by prior `media_upload` calls (1–100) |
| `expires_in_seconds` | integer | No | Presigned URL validity (60–604800) applied to every key. Defaults to the configured TTL |

### Output

Returns `MediaPresignOutput` with `items` in input order (each with
`object_key`, `url`, `expires_at`, and on failure `code`, `error`, and
`request_id`), plus `succeeded` and `failed`. **Failures are per key**:
`INVALID_KEY` (malformed key), `NOT_OWNED` (not uploaded by the caller),
`INTERNAL`, or a provider error code. Check `failed`.
