# Private Asset Library (Real People, Virtual Portraits, Copyright IP)

The ModelArk **private asset library** stores trusted media that Seedance
may use as references. It is how you legitimately generate video with
**verified real people**, **your own virtual characters**, and
**copyrighted IP** made available in the console. The library comes with
**Dreamina Seedance Advanced Creation Rights**. The free *Entry* tier already
allows API access, with 50 assets / 50 groups and 3 `CreateAsset` calls per
minute.

Design and rationale: [`plans/PLAN_MODELARK_ASSET_LIBRARY.md`](../plans/PLAN_MODELARK_ASSET_LIBRARY.md).
Validation runbook: [`plans/PLAN_MODELARK_ASSET_LIBRARY_VALIDATION.md`](../plans/PLAN_MODELARK_ASSET_LIBRARY_VALIDATION.md).

## Concepts

| Concept | Meaning |
|---|---|
| **Asset group** | One subject: one real person, one virtual character, one product. Keep all of a subject's files in the same group. |
| **Asset** | One image, video or audio file in a group, e.g. `asset-20260318035710-kctzf`. |
| **`AIGC` group** | *Virtual Portrait* tab. Created by API. Must **not** resemble any real person. |
| **`LivenessFace` group** | *Real-human* tab. Created only by a real-person liveness verification that the person completes themselves. Every upload is face-matched to that person. |
| **Copyright IP** | *Copyright IP* tab. Console only; copy asset IDs from the console. |
| **`asset://<asset_id>`** | How an asset is referenced in generation requests. |

## Setup

Asset **management** needs BytePlus IAM AK/SK, which is separate from the
ModelArk API key. The tools are registered only when both keys are set:

```bash
BYTEPLUS_MODELARK_ACCESS_KEY=AKLT...        # or AKTP... for STS temporary keys
BYTEPLUS_MODELARK_SECRET_KEY=...
BYTEPLUS_MODELARK_SESSION_TOKEN=            # required only for AKTP... keys
```

The IAM user needs `ArkFullAccess` on the ModelArk project. All settings are
listed in [configuration.md](configuration.md#private-asset-library-aksk).

**Using** assets in Seedance needs only the normal `BYTEPLUS_MODELARK_API_KEY`:
`asset://` references work even without AK/SK, for example for assets created
or authorized in the console.

## Tools

| Tool | Provider action | Notes |
|---|---|---|
| `ark_asset_group_ensure` | `ListAssetGroups` + `CreateAssetGroup` | **The only way to create an AIGC group.** Reuses the single AIGC group named exactly `subject`, or creates it, so repeating the call is safe. Fails with `ambiguous_asset_group` if several share the name. |
| `ark_asset_group_list` | `ListAssetGroups` / `GetAssetGroup` | Lists by `group_type` (`AIGC` default, or `LivenessFace`) and fuzzy `name`, paged with `next_token`. **With `group_ids` (1-20, any group type) it reads those groups by ID instead**; `group_ids` cannot be combined with `name`, `next_token` or `sort_order`, and unreadable IDs are returned in `errors` (`id`, `code`, `message`). |
| `ark_asset_create` | `CreateAsset` ×N, then `GetAsset` polling | Up to 20 files of **one** subject into one group (`group_id` or `subject`). Sources are public HTTPS `url`s or `media_upload` `object_key`s. Waits until Active/Failed by default. Per-file errors are reported inline. `group_created_empty: true` means this call created the subject's group but every source failed; delete it with `ark_asset_delete` if you don't need it (that tool exists only when `BYTEPLUS_MODELARK_ASSETS_ALLOW_DELETE=true`). Background-job capable. |
| `ark_asset_list` | `ListAssets` / `GetAsset` | Status, type, group, `asset_uri`, `last_inference_time`, and a temporary `preview_url`. Filters by `group_ids`, `statuses` and `name`, paged with `next_token`. **With `asset_ids` (1-20 IDs or `asset://` references) it reads those assets instead**; `asset_ids` cannot be combined with the filters, and unreadable IDs are returned in `errors`. |
| `ark_asset_update` | `UpdateAsset` / `UpdateAssetGroup` | Exactly one of `asset_id` or `group_id`, plus `name` and/or `description` (`description` only with `group_id`). Asset names are for search only; the model never sees them. Returns `asset` or `group`. |
| `ark_asset_verification_start` | `CreateVisualValidateSession` | Returns an H5 liveness link for the person to open, plus a token valid for about 30 minutes. |
| `ark_asset_verification_result` | `GetVisualValidateResult` | Returns the verified person's `LivenessFace` `group_id`; `wait_seconds` polls. Background-job capable. |
| `ark_asset_delete` | `DeleteAsset` / `DeleteAssetGroup` | **Irreversible.** Exactly one of `asset_id` or `group_id`, and `confirm: true`. Registered only with `BYTEPLUS_MODELARK_ASSETS_ALLOW_DELETE=true`. Deleting a group also removes its assets, so **a non-empty group is refused unless `cascade: true`**. Returns `id`, `kind` (`asset` or `group`), and `deleted`. |

Asset management acts on the whole BytePlus account, not per MCP principal, so
the shared HTTP key excludes all asset scopes (`assets:read`, `assets:write`,
`assets:verify`, `assets:delete`). These management workflows require trusted
local access with AK/SK; registering the tools does not grant shared-key users
access. Existing authorized `asset://` references still work for Seedance
generation over HTTP.

`subject` lookup and creation is serialized within one server event loop. If
separate stdio servers or replicas may create the same subject concurrently,
pre-create its group and pass `group_id` to `ark_asset_create`. A lookup that
cannot exhaust its group pages fails with `asset_group_scan_incomplete` instead
of creating a possibly duplicate group.

Asset tools hold the shared `modelark-openapi` rate-limit slot only around
each provider request. Processing waits (`wait_until_active`), `CreateAsset`
spacing, and verification polling therefore never block a Seedance asset
preflight running at the same time.

**Check individual results before retrying an upload.** A missing or malformed
creation ID leaves the provider outcome uncertain. The tool preserves the
other source results and keeps `group_created_empty` false. Inspect the
group's members before retrying or deleting it.

## Workflows

### Inspect an existing content block

For an eligible already-blocked material asset, call `ark_moderation_get`
directly with `{"input":{"id":"synthetic-asset-id","type":"asset_id"}}`;
use a bare ID, not `asset://`. This separate default-off feature requires
AK/SK, `BYTEPLUS_MODELARK_MODERATION_ENABLED=true`, Advanced Creation Rights,
whitelist activation and IAM `GetModerationResult`. It is account-wide trusted
stdio/local-mode loopback only, never shared-key HTTP or background execution.
Records must be within fourteen days and created after whitelist activation.
Lookup does not alter moderation, make an asset Active, or prove safety;
live success remains unverified. See [moderation.md](moderation.md) for bounds.

### Virtual character → Seedance

1. Make or collect clearly fictional images of the character: a front-facing
   close-up and a full-body shot, portrait orientation.
2. `media_upload` each local file (or use public HTTPS URLs).
3. `ark_asset_create` with `subject: "Teal Hero"` and the sources. All files
   land in the same AIGC group.
4. When `all_active` is true, pass the returned `asset_uri` values to
   `seedance_create_task` (on a Seedance 2.5 model, the default), for example
   `images: ["asset://asset-…"]`, and refer to them in the prompt as "Image 1", "Image 2" by position, never by ID.

### Verified real person → Seedance

1. Call `ark_asset_verification_start` with an HTTPS `callback_url` you control.
   Use a valid port and omit embedded credentials. Send the
   `h5_link` **only** to the person being verified; they consent and complete
   the liveness check themselves.
2. `ark_asset_verification_result` with the token (use `wait_seconds` to
   poll). It returns that person's `LivenessFace` `group_id`.
3. `ark_asset_create` with that `group_id` and **only that person's** media.
   Uploads whose face does not match are rejected.
4. Use the `asset://` references in Seedance as above.

Real-human assets that another account authorized to you through the
console QR flow can be used by ID in Seedance, but the management tools can't
see them.

### Delete an asset or group

**Deletion is opt-in and permanent.** Set
`BYTEPLUS_MODELARK_ASSETS_ALLOW_DELETE=true` before starting the MCP server;
`ark_asset_delete` then registers. Inspect the target first with
`ark_asset_list` (`asset_ids`) or `ark_asset_group_list` (`group_ids`), and
list a group's members with `ark_asset_list` (`group_ids`). Pass the exact
ID and `confirm: true`. Both `confirm` and `cascade` require JSON booleans.

```json
{"input":{"asset_id":"asset-EXAMPLE","confirm":true}}
```

To delete a group, pass `group_id` instead. A group that still holds assets
is refused with `asset_group_not_empty`; delete its assets first, or add
`"cascade": true` to delete the group and its assets together:

```json
{"input":{"group_id":"group-EXAMPLE","confirm":true,"cascade":true}}
```

**Without cascade, deletion requires a verified empty group.** An unknown
group type, a malformed response, or an empty page with a continuation token
stops the deletion. Inspect the group and its remaining pages before retrying.

The AIGC group deletion path was verified live with a remaining asset: both
the group and that asset returned 404 afterward. If a delete call times out or
returns 5xx, read the target again before any retry because the provider may
already have deleted it.

### Copyright IP

Choose the IP and accept its terms in the console (*Copyright Library*), copy
the asset ID, and use `asset://<id>` in Seedance. Content from CJ7 (a film
directed by Stephen Chow) is billed at 1.1× the video price.

## `asset://` in generation tools

| Tool family | Behaviour |
|---|---|
| Seedance 2.0 / 2.5 / 2.6 (`images`, `videos`, `audios`) | The server forwards `asset://` unchanged. Live runs verified an image on regular 2.5 and paired video and audio on 2.0. Asset references on 2.5 Flash and both 2.6 variants remain unverified live. With AK/SK, `SEEDANCE_ASSET_PREFLIGHT` stops submission if `GetAsset` reports `Processing` or `Failed`. An unreadable asset does not block submission. |
| Seedream (`images`) and Seed Audio 1.0 (`audio_references`, `image_reference`) | The default `BYTEPLUS_MODELARK_ASSET_REFERENCE_MODE=off` rejects `asset://` locally. With `resolve` (experimental, needs AK/SK) the server fetches the asset in the configured project and substitutes its temporary URL. The asset must be `Active` with the requested ID and media type. A conflicting project stops resolution. |
| Seed Audio 1.5 | Rejects `asset://` in both modes. Use HTTPS or Base64 for audio and image references. |
| Everything else (understanding, speech-to-text) | Rejected. |

> **Resolve mode caveat.** In resolve mode the model receives an ordinary URL,
> without the asset library's trust or authorization guarantees, and provider
> moderation may still block real faces. Whether verified real-human or
> copyright material may be sent to Seedream or Seed Audio this way is not yet
> confirmed by BytePlus. Treat it as experimental.

## Limits

| Type | Formats | Limits |
|---|---|---|
| Image | jpeg, png, webp, bmp, tiff, gif, heic/heif | W/H 0.4–2.5; each side 300–6000 px; < 30 MB |
| Video | mp4, mov | 2–30 s; 24–60 fps; each side 300–6000 px; ≤ 200 MB |
| Audio | wav, mp3 | 2–30 s; ≤ 15 MB |

- `CreateAsset` is asynchronous with no upload-time SLA. The server spaces
  calls to `BYTEPLUS_MODELARK_ASSET_CREATE_QPM`: 3 on Entry, 120 on Advanced,
  300 on Premium.
- `ListAssetGroups` and `ListAssets` require a group-type filter; the tools
  default it to `AIGC`.
- Assets live in one `ProjectName` and only work with inference endpoints in
  the same project.
- When a paid tier lapses, you can't add assets during the 15-day grace period.
  After it, **assets created during the paid period are deleted permanently**.

## Security notes

- AK/SK are startup configuration only (env or `/run/secrets`), never tool
  arguments. Prefer a dedicated IAM user scoped to the asset project, or STS
  keys with a session token.
- The verification `h5_link` embeds temporary credentials. The server never
  logs it or the token. An unusable token or unsafe link leaves session creation
  unresolved. Avoid automatically submitting a second request. A token echoed
  in the group ID is rejected.
- `CreateAsset` source URLs pass the same SSRF policy as other media URLs.
  `asset://` is never fetched by the server.
- `skip_moderation` is off by default and only takes effect after content
  pre-filter is disabled in the console.
