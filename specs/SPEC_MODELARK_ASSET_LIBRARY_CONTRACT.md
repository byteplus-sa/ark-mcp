---
title: ModelArk Private Asset Library Provider Contract
type: spec
status: draft
horizon: current
created: 2026-09-24
updated: 2026-12-27
tags: [byteplus, modelark, assets, openapi, seedance]
source:
  - https://docs.byteplus.com/en/docs/ModelArk/2318271
  - https://docs.byteplus.com/en/docs/ModelArk/2318278
  - https://docs.byteplus.com/en/docs/ModelArk/2333565
  - https://docs.byteplus.com/en/docs/ModelArk/1520757
  - https://docs.byteplus.com/en/docs/ModelArk/1541523
  - https://docs.byteplus.com/api/docs/byteplusvoice/seedaudio-01
  - https://ai.byteplus.com/ark/region:ap-southeast-1/docs/create-asset-api.md
related:
  - "[[PLAN_MODELARK_ASSET_LIBRARY]]"
  - "[[PLAN_MODELARK_ASSET_LIBRARY_VALIDATION]]"
---
<!-- markdownlint-disable MD013 MD025 -->

# ModelArk Private Asset Library Provider Contract

## Scope and evidence

**Verified AIGC paths include images, video and audio.** On 2026-09-24 the raw
probe and a later live MCP run used temporary BytePlus STS credentials, a
synthetic cartoon image, and the `default` ModelArk project. The exact test
resources, prompt, and results are in
[the validation runbook](../plans/PLAN_MODELARK_ASSET_LIBRARY_VALIDATION.md).
On 2026-12-27, a separate project in the same region used temporary STS
credentials and one synthetic character's four-second MP4 and WAV. The
session covered project-scoped uploads, activation, renaming, generation,
deletion and missing-ID checks. The [CreateAsset contract](https://ai.byteplus.com/ark/region:ap-southeast-1/docs/create-asset-api.md)
was checked on that date. Completed real-human verification and copyright-IP
generation remain unverified.

## Authentication and routing

**Asset management uses signed BytePlus OpenAPI requests.** The verified
host is `ark.ap-southeast-1.byteplusapi.com`, service `ark`, region
`ap-southeast-1`, version `2024-01-01`, and HMAC-SHA256 signing. Temporary
STS credentials require `X-Security-Token` in the signed headers.

**Generation uses a separate Bearer API key.** The verified data-plane base
URL is `https://ark.ap-southeast.bytepluses.com/api/v3`. The key used for
Seedance generation does not replace OpenAPI AK/SK for asset management.

```mermaid
sequenceDiagram
    participant Client
    participant TSP
    participant Assets as ModelArk OpenAPI
    participant Video as ModelArk Data Plane
    Client->>TSP: Request temporary AK/SK and session token
    Client->>Assets: Signed CreateAssetGroup and CreateAsset
    Assets-->>Client: Group ID and asset ID
    Client->>Assets: Signed GetAsset
    Assets-->>Client: Status Active
    Client->>Video: Bearer Create video task with asset://asset-id
    Video-->>Client: Task ID, then succeeded video
```

## Verified management actions

| Action | Request fields used | Observed result |
|---|---|---|
| `ListAssetGroups` | `Filter: {GroupType: "AIGC"}`, `MaxResults`, `ProjectName` | `Result.Items` and `Result.NextToken`. Omitting `Filter` returned `MissingParameter.Filter`. |
| `CreateAssetGroup` | `Name`, `Description`, `GroupType: "AIGC"`, `ProjectName` | `Result.Id` identified the new group. |
| `GetAssetGroup` | `Id`, `ProjectName` | Returned the newly created AIGC group with its name, description, type, and project. |
| `UpdateAssetGroup` | `Id`, `Description`, `ProjectName` | Updated the test group's description; a subsequent `GetAssetGroup` returned the new value. Updating `Name` was not tested. |
| `CreateAsset` | `GroupId`, public HTTPS `URL`, `AssetType: "Image"`, `Name`, `ProjectName` | `Result.Id` identified the new asset. |
| `GetAsset` | `Id`, `ProjectName` | `Result.Status` reached `Active`; the result also contained `GroupId`, `AssetType`, `Name`, `Moderation`, timestamps, and a temporary `URL`. |
| `ListAssets` | `Filter: {GroupType: "AIGC", GroupIds: [...]}`, `MaxResults`, `ProjectName` | Returned the new asset in the requested group. Other filters and pagination were not tested. |
| `UpdateAsset` | `Id`, `Name`, `ProjectName` | Renamed the new asset; a subsequent `GetAsset` returned the new name. |
| `DeleteAsset` | `Id`, `ProjectName` | Deleted one AIGC image asset. The other asset in the same group remained `Active`; a subsequent `GetAsset` on the deleted ID returned HTTP 404 `NotFound.asset_id`. |
| `DeleteAssetGroup` | `Id`, `ProjectName` | Deleted a nonempty AIGC group. A subsequent `GetAssetGroup` returned HTTP 404 `NotFound.group_id`, and `GetAsset` on its remaining member returned HTTP 404 `NotFound.asset_id`. |

**`asset://<asset-id>` is the durable reference for Seedance.** Treat the
`URL` returned by `GetAsset` as temporary and sensitive; do not store it
in durable documentation or logs.

## Verified generation behavior

| Provider | Input | Observed behavior |
|---|---|---|
| Seedance 2.5 | `content[].image_url.url = "asset://<asset-id>"` with `role = "reference_image"` | Task submission and generation succeeded. A four-second, 480p silent video retained the synthetic subject. |
| Seedance 2.5 through MCP | `seedance_2_5_create_task` via `ark_job_submit`, then `seedance_get_task` | Task succeeded with an Active AIGC asset. A second background job persisted the video; a fresh MCP process reopened it with matching SHA-256 and a readable 4.042-second, 480 × 854 video stream. |
| Seedance 2.0 through MCP | `seedance_create_task` with one bare `asset://` string each in `videos` and `audios` | Both preflight reads passed. A four-second 480p request completed. `gen_task_get` persisted a 640 × 640 video with audio. Both streams decoded. |
| Seedance 2.5 and Flash | Same video and audio strings with `dry_run=true` | Both previews preserved the references and checked both assets. No final render tested for this pair on these models. |
| Seedream 5.0 Pro | `image = "asset://<asset-id>"` | HTTP 400 `InvalidParameter`: invalid URL in `image`. |
| Seed Audio 1.0 | `references[].image_url = "asset://<asset-id>"` | HTTP 400, code `45001132`: unsupported `asset` protocol scheme. |

**URL resolution worked for synthetic assets.** With
`BYTEPLUS_MODELARK_ASSET_REFERENCE_MODE=resolve`, Seedream 5.5 edited an
image, and Seed Audio 1.0 generated clips from an image and from an audio
asset in separate requests. Rights for real-human or copyright assets
still require provider confirmation.

## Unverified contract areas

- Real-human callback completion and face matching.
- Copyright-IP management or discovery through OpenAPI.
- Quota, project-mismatch, and face-mismatch error codes.
- `UpdateAssetGroup.Name`, additional `ListAssets` filters, sorting, and pagination.
- Other regions and long-lived BytePlus AK/SK.
- Resolve-to-URL rights and behavior for real-human and copyright assets.

Do not infer these behaviors from the successful AIGC image probe.

## Verification sessions and error handling

The synthetic session exercised the following calls without submitting
any biometric data or completing the callback.

| Action | Request fields sent | Basis |
|---|---|---|
| `CreateVisualValidateSession` | `CallbackURL`, `ProjectName` → `BytedToken`, `H5Link` | Received a session link |
| `GetVisualValidateResult` | `BytedToken`, `ProjectName` | MCP reported a pending result without a verified group |

Server behavior tied to this contract:

- A `ResponseMetadata.Error` is treated as a failure even with HTTP 200;
  `InvalidAccessKey` (100009) and `InvalidSecretToken` (100026) are
  non-retryable.
- 429 and throttling codes are retryable. A 5xx on a mutating action
  (`Create*`, `Update*`, `Delete*`, `CreateVisualValidateSession`) is
  ambiguous and never retried automatically.
- A redirect or malformed success envelope leaves the mutation unresolved.
  A valid update or delete may return only metadata with a request ID.
  Verify the exact resource ID before retrying an uncertain mutation.
- The HTTPS callback must have a host, a valid optional port and no embedded
  credentials. Session creation must return an HTTPS link and a printable,
  whitespace-free token usable by the result tool (8–512 characters).
  An unusable response leaves session creation unresolved. An echoed token
  cannot identify the verified asset group.
- `asset://` is forwarded only to Seedance. For Seedream and Seed Audio 1.0 the
  server rejects it (`BYTEPLUS_MODELARK_ASSET_REFERENCE_MODE=off`) or
  substitutes the `GetAsset` URL (`resolve`, experimental). The lookup uses
  the configured project. The response must identify the requested asset,
  have status `Active` and supply the requested media type. An explicit
  conflicting project fails resolution. Seed Audio 1.5 rejects asset URIs.
