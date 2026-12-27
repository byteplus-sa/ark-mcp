# Create-tool reference

Per-product behaviour of the create tools that the tool schemas do not spell out: flows, cross-field rules, gotchas, and recovery. Parameters, ranges and output fields are in each tool's schema (also [API reference](https://byteplus-sa.github.io/ark-mcp/api-reference/)); per-model limits are in [models-and-limits.md](models-and-limits.md); polling, persistence and artifact handling are in [polling-and-artifacts.md](polling-and-artifacts.md); background-job mechanics are in [workflows.md](workflows.md).

**Universal rules for every create tool below:** run it through `ark_job_submit` (or native task augmentation). Poll provider task IDs only when the job result returns them; Seedream, Seed Audio and Seed TTS return completed artifacts instead. **Never resubmit a create tool to poll or to retry an ambiguous failure: every submit is billed and none is idempotent.** Take exact model IDs from `ark_list_models`; `model` accepts exact IDs only.

- [Variations and dry runs](#variations-and-dry-runs)
- [Seedance](#seedance)
- [Seedream](#seedream)
- [Seed Audio](#seed-audio)
- [Seed TTS 3.0](#seed-tts-30)
- [OmniHuman](#omnihuman)

## Variations and dry runs

**There are no separate variation tools.** Set `variations` on the create tool.

| Tool | `variations` | Seeds | Where results land |
|---|---|---|---|
| `seedance_create_task` | 1-5, each a separate billed task | none | `tasks[]` with `task_id` or `error`; `submitted` / `failed` |
| `seedream_generate_image` | 1-10, one provider call each | base `seed` | `summary` (`VariationSummary`) |
| `seed_audio_generate` (1.0) | 1-5 | none (Seed Audio has no seed) | `summary` (`VariationSummary`) |

- **Partial failure is normal.** Each variation is independent; 4 of 5 can succeed and the call still returns 4 results plus 1 error. Read every `error` before concluding.
- **No per-variation timeout.** Queue wait never counts; one batch deadline bounds the call. A deadline or storage failure sets `error.phase`: `queued` (`QUEUE_TIMEOUT`, safe to retry), `generating` (may have completed, **do not retry blindly**), `persisting` (billed output not stored; the provider URL may still be in the result).
- **`variation_prompts`** must have exactly `variations` entries and replaces `prompt` (and satisfies "prompt required").
- **Local export:** image and audio variations need an `output_path` directory ending in `/`. Video variations are polled together with **one** `gen_task_get` call over all non-null `task_id`s.
- **`dry_run: true`** (Seedance and Seedream only) validates the request and returns a preview with `estimated_cost_usd` without billing. The preview reduces media URLs to scheme and host and Base64 to its size. Seedream reports `price_source="catalog"` when at least one fresh account rate contributed, or `price_source="builtin"` for public and fallback rates only. Draft and asset checks can still read provider records. Poll `ark_job_get` until the job finishes. Remove `dry_run` to run the generation.
- **Runtime validation reports everything at once.** Per-model limits are checked from the capability registry before any provider call, and all violations come back in one error ending with `Call ark_list_models(kind=...) for per-model limits.` Fix them together.

## Seedance

Needs `BYTEPLUS_MODELARK_API_KEY`. Video is **asynchronous**: `seedance_create_task` returns `tasks[].task_id`; poll with `gen_task_get` ([polling-and-artifacts.md](polling-and-artifacts.md)). States: `queued -> running -> succeeded | failed | cancelled | expired`.

### Model selection

**One tool covers every Seedance model**: 2.0 (Standard, Fast, Mini), 2.5, 2.6 and their Flash variants. `ark_list_models(kind='video')` lists the exact `model_id`s, their limits, and which are bound. Omit `model` for the default (`SEEDANCE_DEFAULT_MODEL`, regular Seedance 2.5 unless changed).

- **2.6** uses `dreamina-seedance-2-6-261215` at 720p, 1080p or 4K with up to
  30 images, 10 videos and 10 audio clips. **2.6 Flash** uses
  `dreamina-seedance-2-6-flash-261215` at 480p, 720p or 1080p with up to
  10 images, 5 videos and 5 audio clips. Both default to 720p, accept
  4–30 s and reject Draft.
- **2.5**: up to 30 s single pass, including 4K through `resolution="4k"` on the same model; richer references, structured editing and native extension (`omni_reference_task_type`), `mov` output, Draft mode, audio-only input. No extra feature flag or model.
- **2.5 Flash**: select `dreamina-seedance-2-5-flash-261115` on the same tool for
  480p/720p reference/edit/extend generation with up to 10 images, 5 videos and
  5 audio references and no Draft. It is included when bindings are empty. Add it
  explicitly to custom binding lists as `seedance_2_5_flash`. Listing it is
  not an account-activation check. 2.5 Flash has its own token prices.
- **2.0 family**: 4K on Standard, Fast/Mini for speed and cost, 15 s maximum, no Draft, no task types, no `output_format`, audio needs an image or video alongside it.

Family limits (resolutions, durations, reference counts, Draft final resolution): [models-and-limits.md](models-and-limits.md).

### Video pricing

- `preview.estimated_cost_usd` covers all variations. For supported 2.0, 2.5
  and 2.6 models without input video, specify a fixed `ratio`, `duration` and
  `resolution` when allowed. A fresh account rate for the exact model,
  resolution and input type takes priority over the
  [Singapore list price](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/model-pricing.md).
  2.6 Flash has a dedicated 480p rate. Do not assume the 720p rate or a discount.
- Video references, missing or adaptive dimensions and custom endpoints can
  return a flat estimate of $0.07 per 2.0 task or $0.35 per 2.5 or 2.6 task,
  including Flash. This can understate spend, especially when an input video
  triggers a token minimum.
- Poll the actual task ID with `gen_task_get`. A successful result with valid
  `usage.completion_tokens` and a saved rate updates the original UTC day's
  reservation once. The [budget rules](https://byteplus-sa.github.io/ark-mcp/runtime/#seedance-pricing)
  explain fixed overrides and fallbacks. Check the provider account for actual charges.

### Inputs and media rules

- **At least one of `prompt`, `variation_prompts`, `images`, `videos`, `audios`** is required (except with `draft_task_id`). Text-only input works on all families. Seedance 2.5 and 2.6 support audio-only input, including Flash.
- **Media is URL-only for video.** Every video reference must be an HTTPS URL or `asset://<asset_id>`. Images and audio also accept inline Base64 (size- and MIME-checked), but prefer URLs; local files go through `media_upload` first ([understanding-media-assets.md](understanding-media-assets.md)).
- **Private and link-local hosts are rejected** (SSRF policy); the URL must be publicly fetchable by the provider while the task is queued.
- **`asset://<asset_id>`** references the private asset library and is the only way to use AIGC virtual portraits, verified real people, and copyright IP. The asset must be `Active`. When AK/SK are configured and `SEEDANCE_ASSET_PREFLIGHT` is on, the server checks references before submitting (dry runs included): `Processing` or `Failed` assets fail fast with `asset_not_active`; a not-found lookup does **not** block, because console-authorized and copyright IP assets belong to other accounts.
- The input schema accepts an HTTPS or `asset://` string, a `{"url": ...}` object or an explicit URL object in `images`, `videos` and `audios`. Videos and audios have a fixed role.
- **Frame inputs** require exactly one `first_frame` and allow at most one `last_frame`. Omit `omni_reference_task_type` and keep reference images, videos and audio out of frame-based requests. A bare URL or `{"url": "..."}` selects `reference_image`. To set the first frame, pass `{"url": "https://cdn.example.com/start.jpg", "role": "first_frame"}`.
- **Prompt length:** schema max 32,000 characters; ModelArk recommends staying near 1,000 English words.

### Task types and auto-locked parameters

On 2.5 and 2.6, including Flash, `omni_reference_task_type` (`auto`, `reference`, `edit`, `extend`) forces the task type when auto-detection is ambiguous. **Write the prompt to match the type**, otherwise the provider fails the task with `TaskTypeMismatch`.

| Task | Aspect ratio | Duration |
|---|---|---|
| Video editing (`edit`) | Locked to the input video | Locked to the input video (about +/-0.3 s) |
| Video extension (`extend`) | Locked to the input video | Free |
| First or first/last-frame generation | Locked to the first image | Free |
| Text-to-video, standard reference | Free | Free (or `-1` for auto) |

**Server-side rejections** (instead of letting the provider fail with `InvalidParameter.TaskTypeConstraint` after billing a slot):

- `edit` and `extend` need at least one reference video, and `ratio` omitted or `adaptive`.
- `edit` also needs `duration` omitted or `-1`.
- Any request with `first_frame` / `last_frame` images needs `ratio` omitted or `adaptive`.
- 2.0 models reject `omni_reference_task_type` entirely.

### Draft mode (regular 2.5 only)

Start with a 480p preview, then render the selected Draft at 1080p or 4K. Each step is billed separately. A final without retained Draft input history uses the flat estimate.

1. `draft: true` with `resolution` omitted or `480p`. Combine with `variations` for several candidates.
2. Poll with `gen_task_get` until a Draft succeeds (`draft: true` in the result) and review it.
3. Call again with **only** `draft_task_id` (plus optional overrides below). It must be a succeeded Draft task **you own**, within **14 days of creation** (**7 days** if created before **2026-10-28 10:00 UTC+8**), and `variations` stays 1 with no `variation_prompts`.

**Reused from the Draft, so omit them (rejected even when identical):** `prompt`, `images`, `videos`, `audios`, `duration`, `ratio`, `generate_audio`, `omni_reference_task_type`. Omit `model` to reuse the Draft's model. The provider also reuses its seed. Set `resolution` to `"4k"` for a 4K final or omit it for 1080p. You can also set `return_last_frame`, `watermark`, `execution_expires_after`, `priority`, `safety_identifier`, and `output_format`.

`draft` and `draft_task_id` are mutually exclusive. On a model without Draft support (2.0, 2.5 Flash or either 2.6 variant) both are rejected.

```json
{ "prompt": "A cinematic 20-second chase through a night market", "duration": 20, "draft": true, "variations": 3 }
```

```json
{ "draft_task_id": "<succeeded draft task_id>", "resolution": "4k" }
```

### Output handling

- `recommended_poll_after_ms` is the delay before the first `gen_task_get`; it is `null` for dry runs.
- A single task and a variations batch return the same shape; check `failed` and each `tasks[].error` (`retryable`, `ambiguous_completion`, `phase`) before resubmitting only the failed indices.
- `output_format: mov` (2.5 and 2.6, including Flash) uses H.264 4:4:4 with PCM audio for post-production. Some players cannot play it.
- Provider video URLs expire in about 24 hours; persist from the poller, see [polling-and-artifacts.md](polling-and-artifacts.md).

## Seedream

Needs `BYTEPLUS_MODELARK_API_KEY`. **`seedream_generate_image` is the only Seedream tool**: text-to-image, image-to-image, reference editing, point/box edits, provider batches (`max_images`), parallel `variations`, and dry runs. A foreground direct call is rejected; run it through `ark_job_submit`.

### Prompt and edit rules

- **`prompt` is 1-4000 characters including any markup the tool adds**; with `images` it is the edit instruction. Optional only when `variation_prompts` is set.
- **Point and box edits** target the **first** image and require `images`. Pass structured `point` / `bbox`; **do not write the markup into the prompt**. The tool prepends `Image 1<bbox>x1 y1 x2 y2</bbox>` and/or `Image 1<point>x y</point>` (bbox first when both) to **every** variation prompt, which counts against the 4000 characters.
- Coordinates are normalized, top-left `0,0`, bottom-right `999,999`: `normalized = min(999, round(pixel / dimension * 1000))`.
- Reference limits and `size` / `output_format` sets differ per family; see [models-and-limits.md](models-and-limits.md).

### `max_images` versus `variations`

- **`max_images`** is one provider call returning up to 15 images: one request, one `usage`, results in `artifacts` and `item_errors`. Only on batch-capable families (Lite, 4.x); **Seedream 5.5 and 5.0 Pro do not support it**.
- **`variations`** is separate parallel calls: works on every model, supports `variation_prompts` and per-variation seeds, results in `summary` (`artifacts` and `usage` stay empty).
- **They cannot be combined** (`variations > 1` with `max_images > 1` is rejected). On 5.5 and Pro, use `variations`.

### Seeds

Seedream 5.5 does not document this compatibility field; omit it unless provider
acceptance is verified.

A fixed `seed` reproduces request settings, not guaranteed identical pixels. Single-call `-1` or omitted seed remains provider randomness, not a recovered actual seed. With `variations > 1`, `seed` is the **base seed**:

| `seed` | Per-variation seeds |
|---|---|
| omitted | Provider randomizes each; seed **not recorded** in `summary` |
| `-1` | Client picks a random seed per variation; **recorded** |
| `N` | `N, N+1, N+2, ...` wrapped modulo 2147483648; recorded |

### Transparent background

`background="transparent"` requires `output_format` omitted or `png`.
Seedream 5.5 (default) accepts text-only prompts and reference images
without alpha. It defaults to PNG even for ordinary generation.
`prompt_optimization="standard"` is accepted (provider default); `fast` is rejected.
`background="auto"` is the 5.5 default and follows the prompt; JPEG is always opaque.

Use 5.5 size tiers `1K`, `1.5K`, `2K` (default), or positive `WIDTHxHEIGHT`
with 921,600-8,294,400 pixels and width/height ratio 1/16-16, inclusive. For
4K UHD, use `size="3840x2160"`. Preview every variation with its references.
At list prices, 5.5 costs $0.020 for 1K or 1.5K and $0.035 for the default
2K, plus $0.008 per reference. Pro costs $0.045 through 1.5K or $0.090 for
2K, with the first reference free and $0.003 per additional reference.
Matching account prices take priority. Above 4,624,220 requested pixels,
5.5 always estimates $0.079 per output plus $0.008 per input reference
per variation. [ModelArk pricing](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/model-pricing)
Optional `safety_identifier` on 5.5/Pro must be a stable hashed user ID,
1-64 non-space printable ASCII characters. Previews and logs redact it.
`generations` preserves per-call usage, identifier echo, and provider-reported
image size, format and actual background, with image/variation indices and
matching artifact IDs. Missing values stay null; successful provider metadata
survives partial variation failures. Decomposition/OCR inputs are rejected.

On Seedream 5.0 Pro, transparency **edits exactly one PNG input that already has
transparent pixels**. It does not remove an opaque background. Non-PNG Base64
input is rejected locally; an opaque PNG fails at the provider with HTTP 400.
The following example selects Pro, which must be bound by the operator:

```json
{
  "model": "dola-seedream-5-0-pro-260628",
  "prompt": "Turn the circle into a glossy ceramic button, keep the background transparent",
  "images": [{ "kind": "url", "url": "https://cdn.example.com/circle-rgba.png" }],
  "background": "transparent",
  "output_format": "png"
}
```

### Persistence and local export

- `persist=true` (default) stores each image as a durable artifact. **A storage failure never drops a billed image**: the result carries the 24-hour provider URL (id `provider-url`) with `persistence_error`, or, for Base64 output, `fallback_data` inline up to `ARTIFACT_INLINE_FALLBACK_MAX_BYTES`. Check each artifact's `persistence_error` and download from `source_url`/`uri` before it expires. Details: [polling-and-artifacts.md](polling-and-artifacts.md).
- `persist=false` returns provider-URL references only.
- Explicit `response_format="b64_json"` with `persist=false` is rejected before
  submission, even for dry runs. Missing output yields `NO_OUTPUT`; unexpected
  Base64-only delivery without persistence yields `NO_DELIVERABLE_OUTPUT`.
- `generations` includes single/variation request IDs, submitted seeds,
  final-prompt hashes and allowlisted options excluding private media and
  identifiers. `images[].inspection` independently measures decoded format,
  dimensions and actual alpha: `verified`, `mismatch`, `invalid`, `unavailable`,
  or null for URL-only delivery. It preserves artifacts, never overwrites
  provider reports, and does not establish visual quality or trigger paid retries.
- Use the bounded [review/edit workflow](workflows.md#seedream-generate-review-edit)
  before accepting text, counts or geometry; publishing previews are a separate check.
- `output_path` (stdio local export) needs `persist=true` and **must be a directory ending in `/`** when `variations > 1` or `max_images > 1`.
- On Seedream 4.0, 4.5 and 5.0 Lite, estimates prefer `T2ICompletion` for
  text-only requests or `I2ICompletion` for edits, once per output. Missing
  or malformed usage counters can be null even when images are available.
- Seedream accepts `asset://` only with `BYTEPLUS_MODELARK_ASSET_REFERENCE_MODE=resolve` (experimental). The server must be able to look up the active image and sends its temporary URL.
- Dry-run cost covers `variations x max_images` images.

## Seed Audio


Run `seed_audio_generate` through `ark_job_submit` and read the generated
media from the completed job. Select `dola-seed-audio-1-5-261128` explicitly
for ModelArk generation or dubbing with `BYTEPLUS_MODELARK_API_KEY`.
For exact text or SSML with a selected `voice_id`, use Seed TTS below.

### Seed Audio 1.0

The default model needs `BYTEPLUS_SEED_SPEECH_API_KEY`. It produces a
full-scene clip (speech, ambience, music, effects) from a text prompt. The
provider URL expires after 2 hours, so keep `persist=true` (default).
For 1.0, choose `wav`, `mp3`, `pcm` or `ogg` in `output.format`. The artifact
MIME type follows the requested encoding and defaults to WAV. Check each
variation for an error if the provider returns no deliverable audio.

- **References: one kind only.** `audio_references` (up to 3: `speaker` ID, `url`, or `base64`) steer voice or scene; `image_reference` gives visual context. **Passing both is rejected.**
- **Base64 reference audio** is checked against the media limit (30 s by default for WAV) and the audio size cap before submission; prefer a URL for longer material.
- **Generated audio returned as Base64** has no file-size cap in the artifact store. In stdio mode, use `seed_media_export_artifact` to get the saved file path for large outputs.
- **`asset://` references** are rejected by default and follow `BYTEPLUS_MODELARK_ASSET_REFERENCE_MODE` like Seedream (see above); only Seedance uses them natively.
- **`text_prompt` is 1-3000 characters**; a line such as `Max duration: 20 seconds` in the prompt is only used for the cost estimate, not enforced.
- **Subtitles** (`output.subtitle`, `subtitle_type` `utterance` or `word`) are returned on the single-call result only.
- **Variations:** no seed exists, so variations differ only by sampling. With `variations > 1`, `artifact`, `duration_seconds`, `billing_duration_seconds` and `subtitle` are **null**; everything is in `summary` (`total`, `succeeded`, `failed`, per-variation `artifact` or `error`). `output_path` must then be a directory ending in `/`.
- `billing_duration_seconds` can differ from the actual `duration_seconds`.

### Seed Audio 1.5

- Use HTTPS or Base64 for image and audio references. This model rejects
  `asset://` even when the server enables experimental resolution for 1.0.
- The server reserves an estimate and settles valid `billing_duration_seconds`
  with the per-minute account rate at submission or the built-in operation
  rate. Separation already includes all tracks in the billing duration.
- For generation, start with `text_prompt`. Add up to six WAV or MP3
  `audio_references` and one optional `reference_video`, or a single
  `image_reference`. Reference audio accepts HTTPS URLs and Base64, with
  2-30 seconds and up to 15 MiB per clip.
- For stem separation, describe the requested stems in `text_prompt` and
  pass one 2-360 second WAV or MP3 in `separate_audio` as an HTTPS URL or a
  Base64 data URI. Use HTTPS for files near or above the 64 MiB request limit.
- For translation and dubbing, supply `dubbing_video` and
  `dubbing_config.target_language`. See [video dubbing and pronunciation](#video-dubbing-and-pronunciation).
- Use HTTPS for video URLs. Trusted local mode also accepts authorized
  `tos://` video URLs. On `403 AccessDenied`, check project authorization
  or use a temporary HTTPS URL from `media_presign`.
- `include` can request video and SRT or JSONL subtitles. Read `audio_tracks`
  and `video_artifact` for media, and `subtitles` and `subtitles_source` for
  the temporary subtitle URLs. Keep `persist=true` to store audio and video.
  Persisted Seed Audio 1.5 tracks can be up to 90 MiB each.
  For stdio local export, set `output_path` to a directory ending in `/`.
- Use one generation per job. For `output.format="ogg_opus"`, omit the
  sample rate or use 48000 Hz.

#### Video dubbing and pronunciation

Supply `dubbing_video` and `dubbing_config.target_language` (for example, `fil`
for Filipino). The dubbing request omits `text_prompt` and generation references.
The generation operation accepts free-text pronunciation cues in `text_prompt`.
Check that the source contains dialogue and the audio and video durations
differ by at most 500 ms.

- **Automatic dubbing.** Send the original video with its dialogue audio and
  omit `custom_subtitle`. The service recognizes the source speech and uses
  it to create the target-language dialogue. Omit `source_language`.
  ModelArk detects English or Chinese speech automatically. The server accepts
  the older `en` and `zh` values but omits them from provider requests.
  Optional `glossaries` guide the choice of translated words.
- **Scripted dubbing.** Set `custom_subtitle` to `{"format":"srt","url":"<HTTPS URL>"}`
  with a UTF-8 target-language SRT and cues up to 15 seconds. The SRT supplies
  the intended words and timing and skips machine translation. Omit `glossaries`.

Listen to the disputed words in the resulting dub to confirm pronunciation.
Check wording with a transcript and compare voices by ear when voice continuity
is part of the request.

## Seed TTS 3.0

`seed_tts_generate` is distinct text-to-speech, using the existing Seed Speech
key and `BYTEPLUS_SEED_AUDIO_BASE_URL`, with scope `seed:audio:generate`.
No new environment variable. Model is literal `dola-seed-tts-3.0`; discovery
uses service `seed_tts`, `kind="audio"` and `tts` limits.

- **Required background execution:** `ark_job_submit` or native tasks. HTTP
  JSONL is aggregated in the worker, not streamed as live MCP audio.
  Read the completed artifact from the job result, not `gen_task_get`.
- **Required input:** authorized `voice_id` and exactly one `text` or `ssml`.
  Each is capped at 10,000 characters; the SSML cap is local safety, not a
  claimed provider limit. Choose a Speaker ID for the target language from
  the [official voice list](https://docs.byteplus.com/en/docs/byteplusvoice/voicelist-3-0).
  Voice/session IDs have a local 256-character cap; language codes have 64.
- **`output_format`:** `format` is `mp3` (default), `pcm` or `ogg_opus`.
  `sample_rate` defaults to 24000 Hz; Opus requires 48000 Hz. Compressed
  `bit_rate` defaults to 64000 bits/second and accepts only 64000/160000.
  Omit it for PCM; MP3 at 8000 Hz accepts only 64000.
- **`voice_settings`:** `speed`/`volume` 0.5-2.0, integer `pitch` -12 to 12,
  `instructions` as up to 16 strings of 1-1000 characters (local caps),
  and boolean `similarity_boost` (default false).
  `language_code="auto"`, `enable_subtitle=false`, optional `session_id`,
  `text_normalization=true`, `enable_markdown_filter=false`, and
  `silence_duration` 0-30,000 milliseconds are separate input fields.
- **`pronunciation_dictionary`:** optional `{"tone": [...]}` with rules such
  as `omg/oh my god` or `北京/(bei3)(jing1)`. Local caps are 100 rules of up to
  1000 characters each.
- **Mandatory full-output persistence:** no `persist=false`. Optional stdio
  `output_path`/`overwrite` follows the existing local-write policy and jobs
  need `OUTPUT_ROOTS`. Do not pass Seed Audio's `output`, references or variations.
  Check `artifact.persistence_error` for the existing bounded inline fallback;
  failed storage above its cap is a tool error, not a provider URL to recover.
- **Result:** `artifact`, resolved `output_format`, `session_id`,
  `alignments` as `[{text, words: [{word, start_time, end_time}]}]` with
  word times in **seconds**, and available `request_id`/`provider_log_id`.
  Never invent a duration or provider URL; alignment endpoints are not full
  audio duration, and `session_id` is not an idempotency guarantee.
- The TTS 3.0 estimate uses USD 20 per million billable characters,
  including SSML and audio tags. Han ideographs count twice and other
  code points count once. The input limit uses the original length.

See the [Seed TTS 3.0 guide](https://byteplus-sa.github.io/ark-mcp/seed-tts/)
for a job example, official sources, and verification details.

## OmniHuman

One portrait image and one audio clip, with an optional prompt, become a
talking or performing avatar video. Disabled by default. Enable
`BYTEPLUS_OMNIHUMAN_ENABLED=true` with either `BYTEPLUS_CV_API_KEY` or a
dedicated `BYTEPLUS_CV_ACCESS_KEY` and `BYTEPLUS_CV_SECRET_KEY` pair. Temporary
signing credentials need `BYTEPLUS_CV_SESSION_TOKEN`. Never mix modes or
reuse ModelArk credentials. See [Vision AI setup](https://byteplus-sa.github.io/ark-mcp/api-keys/#byteplus-vision-ai-omnihuman).

When a daily limit is set, each submission requires **$21** of available
budget. Accepted or uncertain tasks keep this maximum duration estimate
even for short clips. Actual billing can differ.

- **`omnihuman_create_task` submits one task and is never retried automatically.** It returns `status="accepted"` and `task_id`; poll with `omnihuman_get_task` (cancel with `omnihuman_cancel_task`). Its poller defaults to persisting the finished video, because the provider URL lasts only about **one hour**; see [polling-and-artifacts.md](polling-and-artifacts.md).
- **Sources:** `image` and `audio` are public HTTPS URLs or `seed-media://artifacts/<id>`. Image limits: common formats (jpeg, png, webp, bmp, tiff, gif, heic, heif), under 30 MB, aspect 0.4-2.5, each side 300-6000 px. Audio: wav or mp3, under 15 MB, 4-300 s. **The video length follows the audio.**
- **`seed-media://` inputs need `ARTIFACT_BACKEND=object_storage`** so the server can presign them (1-hour URL). Otherwise `media_upload` the file and pass the presigned URL. The artifact's media type, MIME type and size are checked and reported as safe errors.
- `prompt` is optional scene, motion and camera guidance (max 2000 characters; zh, en, ja, ko, es-MX, id). `watermark` defaults to `true`.
