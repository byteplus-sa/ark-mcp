# Model Capability Registry

The capability registry (`config/model_capabilities.py`) describes, per
configured model, what inputs the server will accept before it ever calls
the provider. It validates image sizes, output formats, video resolutions,
and durations against family-specific rules, so unsupported requests fail fast
with an actionable `ValueError`.

## Families

`ModelFamily` (`StrEnum`) includes:

| Member | Value |
|---|---|
| `SEEDREAM_5_5` | `seedream_5_5` |
| `SEEDREAM_PRO` | `seedream_pro` |
| `SEEDREAM_LITE` | `seedream_lite` |
| `SEEDREAM_4X` | `seedream_4x` |
| `SEEDANCE_2` | `seedance_2` |
| `SEEDANCE_2_FAST` | `seedance_2_fast` |
| `SEEDANCE_2_MINI` | `seedance_2_mini` |
| `SEEDANCE_2_5` | `seedance_2_5` |
| `SEEDANCE_2_5_FLASH` | `seedance_2_5_flash` |
| `SEEDANCE_2_6` | `seedance_2_6` |
| `SEEDANCE_2_6_FLASH` | `seedance_2_6_flash` |
| `SEED_2_1_PRO` | `seed_2_1_pro` |
| `SEED_2_1_TURBO` | `seed_2_1_turbo` |

The binding enums (`config/env.py`):

- `SeedreamFamily`: `SEEDREAM_5_5 = "seedream_5_5"`, `PRO = "pro"`, `LITE = "lite"`, `V4X = "4x"`.
- `SeedanceFamily`: `STANDARD = "standard"`, `FAST = "fast"`, `MINI = "mini"`,
  `SEEDANCE_2_5 = "seedance_2_5"`, `SEEDANCE_2_5_FLASH = "seedance_2_5_flash"`,
  `SEEDANCE_2_6 = "seedance_2_6"`, `SEEDANCE_2_6_FLASH = "seedance_2_6_flash"`.
- `SeedUnderstandingFamily`: `PRO = "pro"`, `TURBO = "turbo"`.

## Image capabilities (`ImageCapabilities`)

| Field | `SEEDREAM_5_5` | `PRO` | `LITE` | `4X` |
|---|---|---|---|---|
| `max_references` | 10 | 10 | 14 | 14 |
| `supports_batch` | `False` | `False` | `True` | `True` |
| `supports_streaming` | `False` | `False` | `True` | `True` |
| `supported_output_formats` | `("png", "jpeg")` | `("png", "jpeg")` | `("png", "jpeg")` | `("jpeg",)` |
| `default_output_format` | `"png"` | `None` | `None` | `None` |
| `supported_sizes` | `("1K", "1.5K", "2K")` | `None` | `None` | `None` |
| `custom_size_pixels_range` | `(921600, 8294400)` | `None` | `None` | `None` |
| `custom_size_aspect_ratio_range` | `(1/16, 16)` | `None` | `None` | `None` |
| `supports_watermark` | `True` | `True` | `True` | `True` |
| `supports_prompt_optimization` | `True` | `True` | `True` | `True` |
| `prompt_optimization_modes` | `("standard",)` | `("standard", "fast")` | `("standard", "fast")` | `("standard", "fast")` |
| `default_prompt_optimization_mode` | `None` | `SEEDREAM_PROMPT_OPTIMIZATION_MODE` (`"standard"`) | `None` | `None` |
| `supports_transparent_background` | `True` | `True` | `False` | `False` |
| `supports_transparent_generation` | `True` | `False` | `False` | `False` |
| `supports_auto_background` | `True` | `False` | `False` | `False` |
| `supports_safety_identifier` | `True` | `True` | `False` | `False` |

**Seedream 5.5 is the built-in image default.** Start with the
[Seedream tool reference](/ark-mcp/tool-reference/seedream-generate-image/#seedream-5-5)
for transparent images and request previews.
This integration covers generation and editing,
not layer decomposition or OCR; those input fields are rejected. `background="transparent"` supports a text-only
prompt or up to ten references without requiring existing alpha. 5.0 Pro retains
its requirement for exactly one already-transparent PNG. Transparent output
uses PNG when `output_format` is omitted; JPEG is rejected locally.

5.5 accepts the presets `1K`, `1.5K`, and `2K` (default), or positive
`WIDTHxHEIGHT` dimensions with 921,600-8,294,400 pixels and a width/height
ratio of 1/16-16, inclusive. Request 4K UHD with `size="3840x2160"`,
portrait UHD with `2160x3840`, or the largest square with `2880x2880`.
ModelArk validates sizes for older families.

`background` defaults to `auto` on 5.5: the prompt determines transparency,
except JPEG is always opaque. Explicit `prompt_optimization="standard"` is
accepted; `fast` is rejected. Omitted optimization uses the provider's standard
default, not the Pro-only operator setting.

Discovery exposes named tiers, custom-size bounds, `background_modes`,
`prompt_optimization_modes`, and `supports_safety_identifier`, alongside the
transparency flags. Optional `safety_identifier` accepts 1-64 non-space printable
ASCII characters on 5.5 and Pro. Use a stable hashed user identifier, not raw
personal data. Dry-run previews and structured logs redact it; generation
metadata preserves the provider's echo.

The generation controls and size/reference bounds match the GA
[image API](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/image-generation-api)
(accessed 2026-11-27). Seedream 5.5 does not document `seed` in either the
parameter reference or the official OpenAPI schema. The MCP retains it as an
explicit compatibility field; omit it unless provider acceptance has been
verified. The schema also lags GA fields such as `background="auto"`, so schema
omissions alone are not proof of rejection. These contract checks do not
establish live editing quality, output alpha or account access. Use the opt-in
`scripts/smoke_seedream55.py` checks and review the results before release;
the script is offline by default.

Per-call provenance records the provider request ID, submitted seed, final-prompt
SHA-256 and allowlisted options. Advisory byte inspection measures format,
dimensions and actual alpha without replacing provider reports. It does not
prove prompt adherence or visual quality; see [artifacts](artifacts.md#seedream-image-inspection)
and the [review/edit workflow](integration-guide.md#seedream-review-and-edit).

> `default_prompt_optimization_mode` controls what 5.0 Pro sends as
> `optimize_prompt_options.mode` when a caller omits `prompt_optimization`. It
> is operator-configurable through `SEEDREAM_PROMPT_OPTIMIZATION_MODE` and
> defaults to `standard` for prompt-following quality; set `fast` to favor
> latency.
>
> **Both modes are accepted by the 5.0 Pro API** — verified against the live
> endpoint, where `fast` and `standard` each returned HTTP 200 with an image.
> An earlier field report that `fast` is rejected did not reproduce. The choice
> is a quality-versus-latency tradeoff, not a compatibility constraint.
>
> An explicit per-call `prompt_optimization` always wins over the configured
> default; families without a default send no mode and the provider applies its
> own.

> Images have no separate `ratio` tool input. 5.5 custom `WIDTHxHEIGHT`
> dimensions are checked against `custom_size_aspect_ratio_range` and
> `custom_size_pixels_range`; older families leave those bounds unspecified.

## Video capabilities (`VideoCapabilities`)

The three Seedance 2.0 families share: `max_reference_images=9`,
`max_reference_videos=3`, `max_reference_audios=3`, `supports_seed=False`,
`supports_camera_fixed=False`, `supports_frames=False`,
`supports_service_tier_flex=False`, `duration_range=(4, 15)`,
`priority_range=(0, 9)`, `execution_expires_after_range=(3600, 259200)`.

The server checks output resolution against the selected family, including for custom endpoints.

| Family | `supported_resolutions` |
|---|---|
| `seedance_2_5` | `("480p", "720p", "1080p", "4k")` |
| `seedance_2_5_flash` | `("480p", "720p")` |
| `seedance_2_6` | `("720p", "1080p", "4k")` |
| `seedance_2_6_flash` | `("480p", "720p", "1080p")` |
| `MINI` | `("480p", "720p")` |
| `FAST` | `("480p", "720p")` |
| `STANDARD` | `("480p", "720p", "1080p", "4k")` |

**Seedance 2.5 and 2.6** accept 4–30 seconds or `-1` for automatic duration.
The server accepts up to 30 images, 10 videos and 10 audio clips for regular
models, or 10 images, 5 videos and 5 audio clips for Flash (20 total).
Both generations accept audio as the only media input, `auto`, `reference`,
`edit` or `extend` as task types, and `mp4` or `mov` as output formats.

**Both 2.6 models default to 720p.** The [create-task API](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/create-video-generation-task-api)
also supports 480p for 2.6 Flash as an ordinary generation. The
[model release notes](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/model-release-announcement)
list both models. `ark_list_models` returns `null` for `video.availability_note`
on both families, including custom endpoints. Verify account access separately
from discovery and dry runs. A Singapore smoke test on 2026-12-20 generated
and retrieved a four-second silent 720p video from text on each 2.6 model.

**Only regular 2.5 supports Draft mode.** Draft previews are `480p`.
Discovery reports the default final resolution as `draft_final_resolution`
(`1080p`) and the accepted values as `draft_final_resolutions`
(`["1080p", "4k"]`). Models without Draft support report `null` and
`[]`, respectively. Drafts created at or after **2026-10-28 10:00 UTC+8**
(02:00 UTC) are valid for **14 days**. Earlier Drafts retain **seven days**.
The server checks the provider's creation timestamp. If it is missing or
unparsable, the provider decides whether the Draft has expired.

The [Seedance 2.6 model page](https://ai.byteplus.com/ark/region:ap-southeast-1/model/detail?name=dreamina-seedance-2-6)
and [2.6 and 2.5 tutorial](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/seedance-2-5-and-2-6)
(checked 2026-12-20) document 4K on both regular models and 4K Draft finals
on regular 2.5.

No extra model or feature flag is needed for 4K. Custom endpoints use the
limits of their bound family. See also the [Seedance 2.5 Draft tutorial](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/seedance-2-5).

Dry runs return the redacted request and a [cost estimate](runtime.md#seedance-pricing).
They may look up a Draft or check assets, but never submit a generation task.
Both built-in 2.6 models support token-based estimates and settlement.
2.6 Flash has separate rates for 480p, 720p and 1080p.

**Every Seedance model is called through one tool, `seedance_create_task`.**
Its input schema advertises the widest limits; at runtime the tool checks the
request against the selected model's `VideoCapabilities` (including
`supported_ratios`) and reports every violation in one error that points to
`ark_list_models(kind='video')`, which exposes these limits to clients.

## Seed Audio

`ark_list_models(kind="audio")` lists the configured Seed Audio generation
models under `audio` limits. Both use `seed_audio_generate`.

| Model ID | Availability | Operations | Variations |
|---|---|---|---|
| `seed-audio-1.0` | Default with `BYTEPLUS_SEED_SPEECH_API_KEY` | Generation with up to three audio references or one image | 1–5 |
| `dola-seed-audio-1-5-261128` | Select explicitly with `BYTEPLUS_MODELARK_API_KEY` | Generation with one image or up to one video and six audio references. Also supports stem separation and video dubbing. | 1 |

The `audio` limits describe operations, output formats, reference counts,
and the number of variations. Service status and discovery reflect configured
credentials. The provider checks access when the job runs. See the
[tool inputs and outputs](tools.md#seed-audio-15).

## Seed TTS 3.0

`ark_list_models(kind="audio")` lists literal model `dola-seed-tts-3.0`,
served by `seed_tts_generate`, with a `tts` limits object. Service `seed_tts`
is enabled by the existing `BYTEPLUS_SEED_SPEECH_API_KEY`; no ModelArk key,
custom endpoint binding or new model environment variable is needed.
Discovery is configuration-only and does not establish voice or account access.

`tts` contains only `max_text_characters=10000`, `max_ssml_characters=10000`
(local SSML safety bound), `output_formats` (`mp3`, `pcm`, `ogg_opus`) and
`requires_voice_id=true`. Sample-rate combinations and voice controls belong
to the tool input schema, not discovery. See [Seed TTS 3.0](seed-tts.md).

This `kind="audio"` model is separate from `seed_audio_understand`, whose
model remains `kind="understanding"`, and from full-scene `seed_audio_generate`.
TTS runs in a required background job, aggregates provider HTTP JSONL and
persists the complete audio; it does not stream live over MCP.

## Seed Speech ASR (Speech-to-Text)

Speech-to-text uses the Seed Speech ASR HTTP API. It reuses
`BYTEPLUS_SEED_SPEECH_API_KEY` — the same key that powers Seed Audio 1.0 and Seed TTS. Audio
is submitted via HTTP and polled until transcription is complete; the full
`TranscriptionResult` is returned in the background result after the client
submits through the ordinary `ark_job_*` tools, or native MCP task augmentation
where supported.

ASR does not expose a separate provider task tool: its HTTP submit-and-poll
lifecycle is contained within the Ark background job.

Supported audio formats: `wav`, `mp3`, `ogg`, `raw`, `flac`.

The HTTP base URL is configured via `SEED_SPEECH_ASR_BASE_URL` (default
`https://voice.ap-southeast-1.bytepluses.com`). Poll interval and max wait
are tunable via `SEED_SPEECH_ASR_POLL_INTERVAL_SECONDS` and
`SEED_SPEECH_ASR_POLL_MAX_SECONDS`.

## Default model IDs

| Field | Env var | Default | Implied family |
|---|---|---|---|
| `seedream_default_model` | `SEEDREAM_DEFAULT_MODEL` | `dola-seedream-5-5-261028` | `SEEDREAM_5_5` |
| `seedance_default_model` | `SEEDANCE_DEFAULT_MODEL` | `dreamina-seedance-2-5-260628` | `SEEDANCE_2_5` |
| `seed_understanding_default_model` | `SEED_UNDERSTANDING_DEFAULT_MODEL` | `dola-seed-2-1-turbo-260628` | `TURBO` |
| `seed_audio_understanding_model` | `SEED_AUDIO_UNDERSTANDING_MODEL` | `seed-2-0-lite-260428` | — (single model, no family registry) |

The "implied family" defaults are hard-coded in `Settings.validate_model_bindings`
and apply only when the default model ID equals one of the recognized built-in
IDs. `dola-seedream-5-0-pro-260628` remains recognized as `PRO` when explicitly
configured. See the [default upgrade note](configuration.md#seedream-default-model-upgrade-note).
`dola-seed-evolving` is also a recognized built-in ID that auto-resolves to
family `PRO` when explicitly set as the default (no need to set
`SEED_UNDERSTANDING_MODEL_FAMILY` for it).

`SEED_AUDIO_UNDERSTANDING_MODEL` is a plain model ID for `seed_audio_understand`
with no family binding. It must accept Chat Completions `input_audio` parts
with deep thinking; `seed-2-0-lite-260428` is an interim choice and is expected
to be replaced by a newer audio-capable model.

The default model limits direct URL audio to 25 MiB. `seed_audio_understand`
can upload URL audio/video through the Files API (up to 512 MB per file);
video frames sampled at 0.2 fps also consume input tokens. `delivery` selects
automatic fallback, direct-only input, or explicit Files API upload.
See [audio understanding](tools.md#seed_audio_understand).

`ark_list_models` also returns cached account-specific pricing when AK/SK
enables the background pricing refresher. Unavailable or stale rates are null.
Image, understanding and [eligible Seedance estimates](runtime.md#seedance-pricing)
use recognized fresh catalog units. Custom Seedance endpoint IDs use fixed
per-task estimates even when bound to a known family.

## Environment variables

| Env var | Format | Default |
|---|---|---|
| `SEEDREAM_MODEL_BINDINGS` | JSON array of `{"model_id": str, "family": "seedream_5_5"\|"pro"\|"lite"\|"4x"}` | `[]` |
| `SEEDANCE_MODEL_BINDINGS` | JSON array of `{"model_id": str, "family": "standard"\|"fast"\|"mini"\|"seedance_2_5"\|"seedance_2_5_flash"\|"seedance_2_6"\|"seedance_2_6_flash"}` | `[]` |
| `SEED_UNDERSTANDING_MODEL_BINDINGS` | JSON array of `{"model_id": str, "family": "pro"\|"turbo"}` | `[]` |
| `SEEDREAM_MODEL_FAMILY` | single family string | `""` |
| `SEEDANCE_MODEL_FAMILY` | single family string | `""` |
| `SEED_UNDERSTANDING_MODEL_FAMILY` | single family string | `""` |

Examples (from `.env.example`):

```
SEEDREAM_MODEL_BINDINGS=[{"model_id":"my-image-endpoint","family":"pro"}]
SEEDANCE_MODEL_BINDINGS=[{"model_id":"my-video-endpoint","family":"standard"}]
```

## How a `model_id` resolves to a family

Resolution is **binding-table based, not string-pattern based** (no inference
from the model ID string):

1. If `SEEDREAM_MODEL_BINDINGS` (resp. `SEEDANCE_MODEL_BINDINGS`) is set, it
   is the source of truth — each binding explicitly pairs `model_id` ↔
   `family`.
2. If the bindings list is empty and `SEEDREAM_MODEL_FAMILY` (resp.
   `SEEDANCE_MODEL_FAMILY`) is non-empty, a single binding is synthesized
   from the default model ID + that family.
3. If both are empty and the default model ID equals a recognized built-in
   ID, its known family is used (Seedream `SEEDREAM_5_5` or legacy `PRO`,
   Seedance `STANDARD`, `SEEDANCE_2_5`, `SEEDANCE_2_5_FLASH`, `SEEDANCE_2_6`
   or `SEEDANCE_2_6_FLASH`,
   Seed understanding `TURBO` for the default `dola-seed-2-1-turbo-260628`,
   and `PRO` for `dola-seed-evolving` when explicitly opted in).
4. Otherwise (custom default model, no family, no bindings) → startup fails
   with `ValueError`.

When synthesizing Seedance bindings from an empty list, the server also adds
2.5 Flash, 2.6 and 2.6 Flash, skipping the selected default if
already present. Non-empty lists are authoritative. Regular 2.5 remains the
default when `SEEDANCE_DEFAULT_MODEL` is omitted. See the
[model IDs and bindings](configuration.md#seedance-26-and-26-flash).

## Validation rules

`CapabilityRegistry` methods (`get_image_capabilities(model_id)`,
`get_video_capabilities(model_id)`, `list_image_models()`,
`list_video_models()`, plus `validate_image_size`,
`validate_output_format`, `validate_resolution`, `validate_duration`):

| Check | Rejected when |
|---|---|
| Unknown `model_id` | not in the configured registry (`ValueError` lists allowed IDs) |
| Image `output_format` | not in `supported_output_formats` (e.g. `png` on a `4X` model, which only supports `jpeg`) |
| Image `size` | Not a supported named tier or valid custom dimensions. 5.5 enforces pixel-count and aspect-ratio bounds; older families leave sizes to the provider |
| Video `resolution` | not in `supported_resolutions` (e.g. `1080p`/`4k` on `MINI`/`FAST`) |
| Video `duration` | outside `duration_range` unless `-1` (auto) |

Settings startup additionally rejects: duplicate model IDs within a
family's bindings, a default model ID missing from bindings, a custom
default model with no family/binding, unknown family strings, non-HTTPS
provider URLs, non-positive `ARTIFACT_TTL_SECONDS` /
`MCP_INLINE_MEDIA_MAX_BYTES` / timeouts, invalid allowed origins, shared-key
auth with a missing or malformed `MCP_API_KEY_SHA256`, and non-loopback HTTP
without `MCP_AUTH_MODE=api_key`.

## Module-level singleton

- `get_capability_registry()` — returns a process-cached `CapabilityRegistry`
  (lazily built).
- `refresh_capability_registry()` — force-rebuilds after config changes (call
  `refresh_settings()` first).

## What the registry does not do

- [Seedance pricing](runtime.md#seedance-pricing) is separate from capability
  validation. Exact model IDs and input settings determine the estimate.
  The family alone supplies only a flat fallback.
- It does **not** infer size or ratio limits for families without configured bounds.
- It does **not** call the provider — it is a local, pre-flight validation
  layer built entirely from configuration.

## Checking capability drift

The server validates requests against the static registry in
`config/model_capabilities.py`. `ark_list_models` reports those limits to
clients, restricting understanding modalities and media counts to the named
tool's input contract (audio-only, up to eight clips for
`seed_audio_understand`). To compare the registry with BytePlus's ArkModels catalog:

```bash
make audit-capabilities CATALOG=path/to/arkmodels.json
```

The dump may be an ArkModels list or `arkcli models get <id> --format json`
output. Each row reports `OK`, `DRIFT` or `UNKNOWN` for one parameter of one
configured binding; `--strict` exits non-zero on drift. **The report is
advisory.** The ArkModels catalog has known stale entries (for example,
Seedance 2.5 Draft mode marked unsupported, which the official tutorial shows
working), so review drift against the official docs before changing the
registry.
