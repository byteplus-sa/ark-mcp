"""Environment configuration for the Ark Seed MCP server.

Loads custom environment variables (provider credentials, model bindings,
artifact storage, transport settings) via Pydantic Settings. FastMCP's own
settings (log level, etc.) are handled separately by FastMCP.

Provider credentials are startup configuration only and never tool arguments.
If a credential is absent, the server must not register that product's tool set.
"""

from __future__ import annotations

import os
import re
from contextlib import contextmanager
from contextvars import ContextVar
from enum import StrEnum
from functools import cached_property, lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, Self
from urllib.parse import urlsplit

from pydantic import (
    AliasChoices,
    BaseModel,
    Field,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict, SettingsError

from ark_mcp.domain import pricing

if TYPE_CHECKING:
    from collections.abc import Iterator, Mapping
    from urllib.parse import SplitResult

    from ark_mcp.config.model_capabilities import CapabilityRegistry


def _parse_setting_url(value: str, setting: str) -> SplitResult:
    try:
        return urlsplit(value)
    except ValueError:
        raise ValueError(f"{setting} must contain a valid URL.") from None


def validate_asset_callback_url(callback_url: str, field: str) -> None:
    """Check the client-side redirect without fetching it or exposing the URL."""
    try:
        parsed = urlsplit(callback_url)
        valid = (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.port != 0
            and callback_url.isprintable()
            and " " not in callback_url
            and "\\" not in callback_url
        )
    except ValueError:
        valid = False
    if not valid:
        raise ValueError(f"{field} must be an HTTPS URL without embedded credentials.")


def _configured_family[Family: StrEnum](
    kind: type[Family], prefix: str, model: str, override: str, defaults: Mapping[str, Family]
) -> Family:
    """Resolve explicit families first. Only exact built-in IDs have defaults."""
    if value := override.strip().lower():
        try:
            return kind(value)
        except ValueError:
            raise ValueError(f"{prefix}_MODEL_FAMILY is not a valid {kind.__name__}.") from None
    if model in defaults:
        return defaults[model]
    raise ValueError(
        f"A custom {prefix}_DEFAULT_MODEL requires {prefix}_MODEL_FAMILY or {prefix}_MODEL_BINDINGS."
    )


def resolve_env_file() -> str:
    """Return the env file to load, honoring an explicit absolute override.

    ``env_file`` is resolved by pydantic-settings relative to the process
    working directory. An MCP client that spawns this server from another
    directory therefore finds no ``.env``, and the server starts with no
    provider credentials and no provider tools. ``ARK_MCP_ENV_FILE`` lets a
    client point at the file explicitly instead of relying on the cwd.
    """
    override = os.environ.get("ARK_MCP_ENV_FILE", "").strip()
    return override or ".env"


def _warn_if_http_body_limit_blocks_media_upload(body_bytes: int) -> None:
    """Warn when the HTTP body limit cannot carry the largest media upload.

    ``MediaLimits.video_max_bytes`` (200 MiB) is the largest Base64 media the
    upload tool accepts, and Base64 inflates ~4/3x inside the JSON-RPC envelope.
    A body limit below that will 413 on inlined large uploads, so we warn — but
    do not fail — because an operator may intentionally keep a small body cap
    and route large media through ``media_upload`` (presign) or a file path.
    """
    from ark_mcp.observability.logger import warning as log_warning
    from ark_mcp.security.media_policy import MediaLimits

    video_max_bytes = MediaLimits().video_max_bytes
    inflated = (video_max_bytes * 4) // 3
    if body_bytes < inflated:
        log_warning(
            "http_body_limit_below_media_upload_max",
            mcp_http_max_body_bytes=body_bytes,
            media_video_max_bytes=video_max_bytes,
            note=(
                "Inlined Base64 media uploads larger than this body limit will be "
                "rejected with HTTP 413; use the presign/direct-upload path for large media."
            ),
        )


class SeedreamFamily(StrEnum):
    SEEDREAM_5_5 = "seedream_5_5"
    PRO = "pro"
    LITE = "lite"
    V4X = "4x"


class SeedanceFamily(StrEnum):
    STANDARD = "standard"
    FAST = "fast"
    MINI = "mini"
    SEEDANCE_2_5 = "seedance_2_5"
    SEEDANCE_2_5_FLASH = "seedance_2_5_flash"
    SEEDANCE_2_6 = "seedance_2_6"
    SEEDANCE_2_6_FLASH = "seedance_2_6_flash"


SEEDANCE_2_5_FLASH_MODEL_ID = "dreamina-seedance-2-5-flash-261115"
SEEDANCE_2_6_MODEL_ID = "dreamina-seedance-2-6-261215"
SEEDANCE_2_6_FLASH_MODEL_ID = "dreamina-seedance-2-6-flash-261215"
SEEDANCE_DRAFT_MAX_AGE_DAYS = 14

# Empty bindings include these choices alongside the configured default.
_SEEDANCE_ADDITIONAL_MODELS = {
    SEEDANCE_2_5_FLASH_MODEL_ID: SeedanceFamily.SEEDANCE_2_5_FLASH,
    SEEDANCE_2_6_MODEL_ID: SeedanceFamily.SEEDANCE_2_6,
    SEEDANCE_2_6_FLASH_MODEL_ID: SeedanceFamily.SEEDANCE_2_6_FLASH,
}
_SEEDANCE_BUILTINS = {
    "dreamina-seedance-2-0-260128": SeedanceFamily.STANDARD,
    "dreamina-seedance-2-5-260628": SeedanceFamily.SEEDANCE_2_5,
    **_SEEDANCE_ADDITIONAL_MODELS,
}


class SeedUnderstandingFamily(StrEnum):
    PRO = "pro"
    TURBO = "turbo"


_IMAGE_FAMILIES = {
    "dola-seedream-5-5-261028": SeedreamFamily.SEEDREAM_5_5,
    "dola-seedream-5-0-pro-260628": SeedreamFamily.PRO,
}
_UNDERSTANDING_FAMILIES = {
    "dola-seed-2-1-turbo-260628": SeedUnderstandingFamily.TURBO,
    "dola-seed-evolving": SeedUnderstandingFamily.PRO,
}


class AuthMode(StrEnum):
    LOCAL = "local"
    API_KEY = "api_key"


class ImageModelBinding(BaseModel):
    model_id: str = Field(min_length=1)
    family: SeedreamFamily


class VideoModelBinding(BaseModel):
    model_id: str = Field(min_length=1)
    family: SeedanceFamily


class UnderstandingModelBinding(BaseModel):
    model_id: str = Field(min_length=1)
    family: SeedUnderstandingFamily


class Settings(BaseSettings):
    """Application settings loaded from environment / .env file.

    Uses ``validation_alias`` (not ``alias``) for environment variable name
    overrides so that field names are preserved for serialization and code
    access. See https://pydantic.dev/docs/validation/latest/concepts/pydantic_settings/.

    ``secrets_dir`` points to ``/run/secrets`` (Docker / Kubernetes) and
    emits a warning when the directory does not exist. Individual fields can
    also be overridden by placing a file named after the field (or its
    validation alias) in the secrets directory.
    """

    model_config = SettingsConfigDict(
        env_file=resolve_env_file(),
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
        validate_default=True,
        secrets_dir="/run/secrets" if Path("/run/secrets").is_dir() else None,
    )

    # --- Provider credentials ------------------------------------------------

    modelark_api_key: str = Field(default="", validation_alias="BYTEPLUS_MODELARK_API_KEY")
    seed_speech_api_key: str = Field(
        default="",
        validation_alias="BYTEPLUS_SEED_SPEECH_API_KEY",
        description="Seed Speech API key for Seed Audio, Seed TTS 3 and ASR (speech-to-text).",
    )
    cv_api_key: str = Field(
        default="",
        repr=False,
        validation_alias="BYTEPLUS_CV_API_KEY",
        description="BytePlus Vision AI Bearer API key for OmniHuman.",
    )
    cv_access_key: str = Field(
        default="",
        repr=False,
        exclude=True,
        validation_alias="BYTEPLUS_CV_ACCESS_KEY",
        description="Dedicated access key for signed Vision AI requests instead of bearer auth.",
    )
    cv_secret_key: str = Field(
        default="",
        repr=False,
        exclude=True,
        validation_alias="BYTEPLUS_CV_SECRET_KEY",
        description="Dedicated secret key paired with BYTEPLUS_CV_ACCESS_KEY.",
    )
    cv_session_token: str = Field(
        default="",
        repr=False,
        exclude=True,
        validation_alias="BYTEPLUS_CV_SESSION_TOKEN",
        description="Session token when the Vision AI signing keys are temporary credentials.",
    )

    # --- Provider base URLs --------------------------------------------------

    modelark_base_url: str = Field(
        default="https://ark.ap-southeast.bytepluses.com/api/v3",
        validation_alias="BYTEPLUS_MODELARK_BASE_URL",
    )
    seed_audio_base_url: str = Field(
        default="https://voice.ap-southeast-1.bytepluses.com",
        validation_alias="BYTEPLUS_SEED_AUDIO_BASE_URL",
        description="Seed Speech base URL shared by Seed Audio and Seed TTS 3.",
    )
    cv_base_url: str = Field(
        default="https://openapi.cv.bytepluses.com",
        validation_alias="BYTEPLUS_CV_BASE_URL",
        description="Vision AI bearer API base URL. Signed calls always use cv.byteplusapi.com.",
    )

    # --- OmniHuman feature flag ----------------------------------------------

    omnihuman_enabled: bool = Field(
        default=False,
        validation_alias="BYTEPLUS_OMNIHUMAN_ENABLED",
        description=(
            "Feature flag for OmniHuman 2.0 tools. Disabled by default. When false, no "
            "OmniHuman tools are registered even if Vision AI credentials are configured."
        ),
    )
    omnihuman_req_key: str = Field(
        default="realman_avatar_picture_omni20_cv",
        min_length=1,
        validation_alias="BYTEPLUS_OMNIHUMAN_REQ_KEY",
        description="Vision AI service identifier sent as req_key for OmniHuman requests.",
    )

    # --- ModelArk OpenAPI (private asset library, AK/SK signed) -------------

    modelark_access_key: str = Field(
        default="",
        validation_alias="BYTEPLUS_MODELARK_ACCESS_KEY",
        description=(
            "BytePlus IAM access key ID for signed ModelArk OpenAPI calls (assets, moderation, pricing). "
            "Long-term (AKLT...) or STS temporary (AKTP..., requires the session token)."
        ),
    )
    modelark_secret_key: str = Field(
        default="",
        validation_alias="BYTEPLUS_MODELARK_SECRET_KEY",
        description="BytePlus IAM secret access key paired with BYTEPLUS_MODELARK_ACCESS_KEY.",
    )
    modelark_moderation_enabled: bool = Field(
        default=False,
        validation_alias="BYTEPLUS_MODELARK_MODERATION_ENABLED",
        description=(
            "Enable account-wide moderation block-reason lookup for trusted local callers. "
            "Requires AK/SK, Advanced Creation Rights and provider whitelist activation; "
            "disabled by default and denied to shared HTTP key holders."
        ),
    )
    modelark_session_token: str = Field(
        default="",
        validation_alias="BYTEPLUS_MODELARK_SESSION_TOKEN",
        description="STS session token; required only for temporary (AKTP...) credentials.",
    )
    modelark_openapi_base_url: str = Field(
        default="https://ark.ap-southeast-1.byteplusapi.com",
        validation_alias="BYTEPLUS_MODELARK_OPENAPI_BASE_URL",
        description="ModelArk OpenAPI (control plane) HTTPS base URL.",
    )
    modelark_region: str = Field(
        default="ap-southeast-1",
        min_length=1,
        validation_alias="BYTEPLUS_MODELARK_REGION",
        description="Region used in the OpenAPI signing credential scope.",
    )
    modelark_pricing_refresh_seconds: int = Field(
        default=86400,
        ge=0,
        validation_alias="BYTEPLUS_MODELARK_PRICING_REFRESH_SECONDS",
        description=(
            "Seconds between live price refreshes from the ModelArk pricing catalog "
            "(requires AK/SK). Prices older than twice this interval are ignored and cost "
            "estimates fall back to built-in rates. 0 disables live pricing."
        ),
    )
    modelark_project_name: str = Field(
        default="default",
        min_length=1,
        validation_alias="BYTEPLUS_MODELARK_PROJECT_NAME",
        description=(
            "Default ModelArk project for asset groups and assets. Assets are only usable by "
            "inference endpoints in the same project."
        ),
    )
    modelark_assets_allow_delete: bool = Field(
        default=False,
        validation_alias="BYTEPLUS_MODELARK_ASSETS_ALLOW_DELETE",
        description="Register the irreversible ark_asset_delete tool (assets and groups).",
    )
    modelark_asset_create_qpm: int = Field(
        default=3,
        ge=1,
        le=6000,
        validation_alias="BYTEPLUS_MODELARK_ASSET_CREATE_QPM",
        description=(
            "Client-side CreateAsset rate limit in requests per minute. Match your Advanced "
            "Creation Rights tier: 3 (Entry), 120 (Advanced), 300 (Premium)."
        ),
    )
    modelark_asset_verify_callback_url: str = Field(
        default="",
        validation_alias="BYTEPLUS_MODELARK_ASSET_VERIFY_CALLBACK_URL",
        description=(
            "Default HTTPS CallbackURL for real-person verification sessions when a call "
            "does not supply one."
        ),
    )
    modelark_asset_reference_mode: Literal["off", "resolve"] = Field(
        default="off",
        validation_alias="BYTEPLUS_MODELARK_ASSET_REFERENCE_MODE",
        description=(
            "How Seedream and Seed Audio 1.0 handle asset://<id>. 'off' rejects them locally. "
            "'resolve' substitutes the temporary GetAsset URL (experimental, needs AK/SK). "
            "Seedance accepts asset URIs natively. Seed Audio 1.5 always rejects them."
        ),
    )
    seedance_asset_preflight: bool = Field(
        default=True,
        validation_alias="SEEDANCE_ASSET_PREFLIGHT",
        description=(
            "Check asset:// references with GetAsset before a billed Seedance submit and "
            "stop early when an asset is still Processing or Failed. Needs AK/SK."
        ),
    )

    # --- Seed Speech ASR (STT) configuration ---------------------------------

    seed_speech_asr_base_url: str = Field(
        default="https://voice.ap-southeast-1.bytepluses.com",
        validation_alias="SEED_SPEECH_ASR_BASE_URL",
        description="Seed Speech ASR HTTP base URL.",
    )
    seed_speech_asr_poll_interval_seconds: float = Field(
        default=3.0,
        ge=0.5,
        le=60.0,
        validation_alias="SEED_SPEECH_ASR_POLL_INTERVAL_SECONDS",
        description="Seconds between ASR query polls.",
    )
    seed_speech_asr_poll_max_seconds: float = Field(
        default=600.0,
        ge=10.0,
        le=3600.0,
        validation_alias="SEED_SPEECH_ASR_POLL_MAX_SECONDS",
        description="Maximum total seconds to wait for ASR result.",
    )

    # --- Model bindings ------------------------------------------------------

    seedream_prompt_optimization_mode: Literal["standard", "fast"] = Field(
        default="standard",
        validation_alias="SEEDREAM_PROMPT_OPTIMIZATION_MODE",
        description=(
            "Prompt optimization mode Seedream 5.0 Pro uses when a caller omits "
            "prompt_optimization: 'standard' for prompt-following quality, 'fast' for "
            "lower latency. Both are accepted by the provider. An explicit per-call "
            "value always wins, and other Seedream families send no mode regardless."
        ),
    )
    seedream_default_model: str = Field(
        default="dola-seedream-5-5-261028",
        validation_alias="SEEDREAM_DEFAULT_MODEL",
    )
    seedance_default_model: str = Field(
        default="dreamina-seedance-2-5-260628",
        validation_alias="SEEDANCE_DEFAULT_MODEL",
    )
    seedream_model_family: str = Field(
        default="",
        validation_alias="SEEDREAM_MODEL_FAMILY",
        description="Explicit family: 'seedream_5_5', 'pro', 'lite', or '4x'. Empty = infer from model ID.",
    )
    seedance_model_family: str = Field(
        default="",
        validation_alias="SEEDANCE_MODEL_FAMILY",
        description=(
            "Explicit family: 'standard', 'fast', 'mini', 'seedance_2_5', "
            "'seedance_2_5_flash', 'seedance_2_6', or 'seedance_2_6_flash'. Empty = infer."
        ),
    )
    seedream_model_bindings: list[ImageModelBinding] = Field(
        default_factory=list,
        validation_alias="SEEDREAM_MODEL_BINDINGS",
    )
    seedance_model_bindings: list[VideoModelBinding] = Field(
        default_factory=list,
        validation_alias="SEEDANCE_MODEL_BINDINGS",
    )
    seed_understanding_default_model: str = Field(
        default="dola-seed-2-1-turbo-260628",
        validation_alias="SEED_UNDERSTANDING_DEFAULT_MODEL",
    )
    seed_understanding_model_family: str = Field(
        default="",
        validation_alias="SEED_UNDERSTANDING_MODEL_FAMILY",
        description="Explicit family: 'pro' or 'turbo'. Empty = infer from default model ID.",
    )
    seed_understanding_model_bindings: list[UnderstandingModelBinding] = Field(
        default_factory=list,
        validation_alias="SEED_UNDERSTANDING_MODEL_BINDINGS",
    )
    seed_audio_understanding_model: str = Field(
        default="seed-2-0-lite-260428",
        min_length=1,
        validation_alias="SEED_AUDIO_UNDERSTANDING_MODEL",
        description=(
            "ModelArk model ID used by seed_audio_understand. Must accept Chat "
            "Completions input_audio parts with deep thinking."
        ),
    )

    # --- MCP transport -------------------------------------------------------

    mcp_transport: str = Field(
        default="stdio",
        validation_alias=AliasChoices("MCP_TRANSPORT", "FASTMCP_TRANSPORT"),
    )
    mcp_host: str = Field(
        default="127.0.0.1",
        validation_alias=AliasChoices("MCP_HOST", "FASTMCP_HOST"),
    )
    mcp_port: int = Field(
        default=3000,
        ge=1,
        le=65535,
        validation_alias=AliasChoices("MCP_PORT", "FASTMCP_PORT"),
    )
    mcp_allowed_origins: str = Field(default="", validation_alias="MCP_ALLOWED_ORIGINS")
    mcp_allowed_hosts: str = Field(
        default="127.0.0.1,localhost,[::1]",
        validation_alias="MCP_ALLOWED_HOSTS",
    )
    mcp_auth_mode: AuthMode = Field(default=AuthMode.LOCAL, validation_alias="MCP_AUTH_MODE")
    mcp_api_key_sha256: SecretStr = Field(
        default=SecretStr(""),
        validation_alias="MCP_API_KEY_SHA256",
        description="Lowercase SHA-256 hex digest of the shared MCP bearer key; never the raw key.",
    )
    readiness_check_providers: bool = Field(
        default=False,
        validation_alias="READINESS_CHECK_PROVIDERS",
        description=(
            "When true, the /ready endpoint also checks provider connectivity. "
            "Increases probe latency by up to READINESS_PROVIDER_TIMEOUT_SECONDS "
            "per configured provider."
        ),
    )
    readiness_provider_timeout_seconds: float = Field(
        default=2.0,
        ge=0.5,
        le=10.0,
        validation_alias="READINESS_PROVIDER_TIMEOUT_SECONDS",
        description="Per-provider timeout for readiness connectivity checks.",
    )
    rate_limit_rpm: int = Field(
        default=0,
        ge=0,
        validation_alias="RATE_LIMIT_RPM",
        description="Maximum HTTP requests per minute per client IP. 0 disables rate limiting.",
    )
    rate_limit_burst: int = Field(
        default=0,
        ge=0,
        validation_alias="RATE_LIMIT_BURST",
        description="Maximum burst size for the token bucket. 0 defaults to RATE_LIMIT_RPM.",
    )
    rate_limit_trust_proxy_headers: bool = Field(
        default=False,
        validation_alias="RATE_LIMIT_TRUST_PROXY_HEADERS",
        description=(
            "Trust the first X-Forwarded-For entry for rate-limit keys instead of the "
            "socket peer IP. Only enable behind a trusted proxy that overwrites the header."
        ),
    )

    # --- Artifact persistence ------------------------------------------------

    artifact_backend: Literal["filesystem", "object_storage"] = Field(
        default="filesystem",
        validation_alias="ARTIFACT_BACKEND",
        description=(
            "Durable artifact storage backend. 'filesystem' stores artifacts on "
            "local disk; 'object_storage' stores them in the configured TOS/S3 bucket."
        ),
    )
    state_backend: Literal["sqlite"] = Field(
        default="sqlite",
        validation_alias="STATE_BACKEND",
        description=(
            "Backend for task ownership, budget, and artifact-cache state. "
            "Only 'sqlite' (single instance) is implemented today."
        ),
    )
    artifact_sweep_interval_seconds: int = Field(
        default=3600,
        ge=60,
        validation_alias="ARTIFACT_SWEEP_INTERVAL_SECONDS",
        description="Interval in seconds between background artifact/state expiry sweeps.",
    )
    state_prune_max_age_days: int = Field(
        default=30,
        ge=1,
        validation_alias="STATE_PRUNE_MAX_AGE_DAYS",
        description=(
            "Maximum age in days for task-ownership, budget, and cache rows before pruning. "
            "Authenticated HTTP with regular Seedance 2.5 requires at least 14 days."
        ),
    )
    artifact_dir: str = Field(default="~/.ark-mcp/artifacts", validation_alias="ARTIFACT_DIR")
    artifact_ttl_seconds: int = Field(default=604800, validation_alias="ARTIFACT_TTL_SECONDS")
    mcp_inline_media_max_bytes: int = Field(
        default=8388608, validation_alias="MCP_INLINE_MEDIA_MAX_BYTES"
    )
    artifact_download_timeout_seconds: float = Field(
        default=120.0,
        gt=0,
        validation_alias="ARTIFACT_DOWNLOAD_TIMEOUT_SECONDS",
        description=(
            "Timeout in seconds for each attempt to download provider output into "
            "artifact storage (both filesystem and object-storage backends)."
        ),
    )
    artifact_download_max_attempts: int = Field(
        default=3,
        ge=1,
        le=10,
        validation_alias="ARTIFACT_DOWNLOAD_MAX_ATTEMPTS",
        description=(
            "Maximum attempts for a retryable provider output download "
            "(timeouts, network errors, 408/429/5xx). Downloads are side-effect free."
        ),
    )
    artifact_inline_fallback_max_bytes: int = Field(
        default=8 * 1024 * 1024,
        ge=0,
        validation_alias="ARTIFACT_INLINE_FALLBACK_MAX_BYTES",
        description=(
            "When inline Base64 output (Seed Audio, Seedream b64_json) cannot be stored, "
            "return it inline up to this decoded size instead of dropping it. 0 disables."
        ),
    )
    output_roots: str = Field(
        default="",
        validation_alias="OUTPUT_ROOTS",
        description=(
            "Comma-separated absolute directories where stdio tools may write files "
            "(output_path, output_dir, save_to, destination_path). The client's MCP roots "
            "are used when available; when neither is set, path writing is disabled."
        ),
    )
    mcp_http_max_body_bytes: int = Field(
        default=300 * 1024 * 1024,
        ge=1,
        validation_alias="MCP_HTTP_MAX_BODY_BYTES",
        description=(
            "Maximum Streamable HTTP request body in bytes. Defaults large enough to "
            "inline the largest supported Base64 media upload (200 MiB video inflates "
            "~4/3x when Base64-encoded inside the JSON-RPC envelope)."
        ),
    )

    # --- TOS object storage -------------------------------------------------

    tos_access_key: str = Field(default="", validation_alias="TOS_ACCESS_KEY")
    tos_secret_key: str = Field(default="", validation_alias="TOS_SECRET_KEY")
    tos_security_token: str = Field(default="", validation_alias="TOS_SECURITY_TOKEN")
    tos_bucket: str = Field(default="", validation_alias="TOS_BUCKET")
    tos_region: str = Field(default="ap-southeast-1", validation_alias="TOS_REGION")
    tos_endpoint: str = Field(
        default="tos-ap-southeast-1.bytepluses.com",
        validation_alias="TOS_ENDPOINT",
    )
    tos_presign_ttl_seconds: int = Field(
        default=1800,
        ge=60,
        le=604800,
        validation_alias="TOS_PRESIGN_TTL_SECONDS",
    )

    # --- S3 object storage (Amazon S3 / S3-compatible) -----------------------

    s3_access_key: str = Field(default="", validation_alias="S3_ACCESS_KEY")
    s3_secret_key: str = Field(default="", validation_alias="S3_SECRET_KEY")
    s3_bucket: str = Field(default="", validation_alias="S3_BUCKET")
    s3_region: str = Field(default="us-east-1", validation_alias="S3_REGION")
    s3_endpoint: str = Field(default="", validation_alias="S3_ENDPOINT")
    s3_presign_ttl_seconds: int = Field(
        default=1800,
        ge=60,
        le=604800,
        validation_alias="S3_PRESIGN_TTL_SECONDS",
    )
    object_storage_backend: Literal["tos", "s3"] = Field(
        default="tos",
        validation_alias="OBJECT_STORAGE_BACKEND",
    )

    # --- HTTP timeouts (milliseconds) ---------------------------------------

    connect_timeout_ms: int = Field(default=10000, validation_alias="BYTEPLUS_CONNECT_TIMEOUT_MS")
    request_timeout_ms: int = Field(
        default=600000,
        validation_alias="BYTEPLUS_REQUEST_TIMEOUT_MS",
        description=(
            "10-minute request timeout covers long synchronous generations "
            "(Seedream Pro can take 60-150s, longer under cold start or queue)."
        ),
    )

    seed_understanding_timeout_ms: int | None = Field(
        default=None,
        gt=0,
        validation_alias="SEED_UNDERSTANDING_TIMEOUT_MS",
        description=(
            "Request timeout for seed_understand and seed_audio_understand chat completions. "
            "Deep thinking is always on, so long analyses may need more than "
            "BYTEPLUS_REQUEST_TIMEOUT_MS. "
            "Defaults to BYTEPLUS_REQUEST_TIMEOUT_MS."
        ),
    )
    media_upload_batch_max_bytes: int = Field(
        default=500 * 1024 * 1024,
        ge=1,
        validation_alias="MEDIA_UPLOAD_BATCH_MAX_BYTES",
        description="Maximum total decoded bytes accepted by one media_upload call.",
    )

    # --- Runtime policy -----------------------------------------------------

    provider_max_concurrency: int = Field(
        default=5,
        ge=1,
        validation_alias="PROVIDER_MAX_CONCURRENCY",
    )
    principal_max_concurrency: int = Field(
        default=3,
        ge=1,
        validation_alias="PRINCIPAL_MAX_CONCURRENCY",
    )
    daily_budget_usd: pricing.UsdAmount = Field(
        default=0.0,
        validation_alias="DAILY_BUDGET_USD",
        description="Per-principal UTC daily limit. Zero records usage without blocking.",
    )
    persistence_cache_max_size: int = Field(
        default=10_000,
        ge=1,
        validation_alias="PERSISTENCE_CACHE_MAX_SIZE",
        description="Maximum number of provider task IDs cached in the artifact-resolution cache.",
    )
    persistence_cache_ttl_seconds: int = Field(
        default=86_400,
        ge=60,
        validation_alias="PERSISTENCE_CACHE_TTL_SECONDS",
        description=(
            "TTL in seconds for cached provider task to artifact mappings. "
            "Entries older than this are ignored on read."
        ),
    )
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = Field(
        default="INFO",
        validation_alias="ARK_LOG_LEVEL",
    )

    # --- Convenience flags ---------------------------------------------------

    def model_copy(self, *, update: Mapping[str, Any] | None = None, deep: bool = False) -> Self:
        """A copied server configuration must rebuild the registry from its own bindings."""
        copied = super().model_copy(update=update, deep=deep)
        copied.__dict__.pop("capabilities", None)
        return copied

    @cached_property
    def capabilities(self) -> CapabilityRegistry:
        """Model bindings belong to this settings instance, including in embedded servers."""
        from ark_mcp.config.model_capabilities import CapabilityRegistry

        return CapabilityRegistry(self)

    @property
    def has_modelark(self) -> bool:
        """Whether a ModelArk data plane API key is configured."""
        return bool(self.modelark_api_key)

    @property
    def has_understanding(self) -> bool:
        """Whether Seed 2.1 understanding is configured (reuses ModelArk key)."""
        return bool(self.modelark_api_key)

    @property
    def has_seed_audio(self) -> bool:
        """Whether Seed Speech credentials for Seed Audio 1.0 and Seed TTS are configured."""
        return bool(self.seed_speech_api_key)

    @property
    def has_seed_audio_generation(self) -> bool:
        """Whether credentials for either Seed Audio generation model are configured."""
        return self.has_seed_audio or self.has_modelark

    @property
    def has_omnihuman(self) -> bool:
        """Whether OmniHuman 2.0 is enabled with dedicated Vision AI credentials."""
        return self.omnihuman_enabled and bool(
            self.cv_api_key or (self.cv_access_key and self.cv_secret_key)
        )

    def validate_cv_credentials(self) -> None:
        """Require one complete Vision AI credential set if signing is selected."""
        fields = (self.cv_access_key, self.cv_secret_key, self.cv_session_token)
        if not any(fields):
            return
        if self.cv_api_key:
            raise ValueError("BYTEPLUS_CV_API_KEY cannot be combined with Vision AI signing keys.")
        if not (self.cv_access_key and self.cv_secret_key):
            raise ValueError(
                "Signed Vision AI requires BYTEPLUS_CV_ACCESS_KEY and BYTEPLUS_CV_SECRET_KEY."
            )
        if any(not value.isascii() or not value.isprintable() or " " in value for value in fields):
            raise ValueError(
                "Vision AI signing credentials must be printable ASCII without spaces."
            )

    @property
    def has_modelark_openapi(self) -> bool:
        """Whether AK/SK for signed ModelArk OpenAPI calls are configured."""
        return bool(self.modelark_access_key and self.modelark_secret_key)

    @property
    def has_modelark_moderation(self) -> bool:
        """Whether moderation lookup is explicitly enabled with complete AK/SK."""
        return self.modelark_moderation_enabled and self.has_modelark_openapi

    @property
    def has_tos(self) -> bool:
        """Whether TOS object storage credentials are configured."""
        return bool(self.tos_access_key and self.tos_secret_key and self.tos_bucket)

    @property
    def has_s3(self) -> bool:
        """Whether S3 object storage credentials are configured."""
        return bool(self.s3_access_key and self.s3_secret_key and self.s3_bucket)

    @property
    def has_object_storage(self) -> bool:
        """Whether the *selected* object-storage backend is configured."""
        if self.object_storage_backend == "s3":
            return self.has_s3
        return self.has_tos

    @property
    def presign_ttl_seconds(self) -> int:
        """Presign TTL of the *selected* backend."""
        if self.object_storage_backend == "s3":
            return self.s3_presign_ttl_seconds
        return self.tos_presign_ttl_seconds

    @property
    def daily_budget_limit(self) -> float | None:
        """Check unvalidated settings copies before interpreting zero as record-only mode."""
        if not pricing.valid_usd_amount(self.daily_budget_usd):
            raise ValueError("DAILY_BUDGET_USD must be a finite nonnegative amount.")
        return self.daily_budget_usd or None

    @property
    def output_root_paths(self) -> list[str]:
        """Configured OUTPUT_ROOTS entries (unresolved, non-empty)."""
        return [item.strip() for item in self.output_roots.split(",") if item.strip()]

    @property
    def has_stt(self) -> bool:
        """Whether Seed Speech ASR (STT) is configured. Reuses the Seed Speech key."""
        return bool(self.seed_speech_api_key)

    @property
    def allowed_origins(self) -> list[str]:
        """Parse the comma-separated allowed origins list."""
        if not self.mcp_allowed_origins:
            return []
        return [origin.strip() for origin in self.mcp_allowed_origins.split(",") if origin.strip()]

    @property
    def allowed_hosts(self) -> list[str]:
        return [host.strip() for host in self.mcp_allowed_hosts.split(",") if host.strip()]

    @field_validator("mcp_transport")
    @classmethod
    def validate_transport(cls, v: str) -> str:
        if v not in {"stdio", "http"}:
            raise ValueError("MCP_TRANSPORT must be stdio or http.")
        return v

    @field_validator("log_level", mode="before")
    @classmethod
    def normalize_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator(
        "modelark_base_url",
        "seed_audio_base_url",
        "seed_speech_asr_base_url",
        "cv_base_url",
        "modelark_openapi_base_url",
    )
    @classmethod
    def validate_provider_url(cls, value: str, info: ValidationInfo) -> str:
        env_var_map = {
            "modelark_openapi_base_url": "BYTEPLUS_MODELARK_OPENAPI_BASE_URL",
            "modelark_base_url": "BYTEPLUS_MODELARK_BASE_URL",
            "seed_audio_base_url": "BYTEPLUS_SEED_AUDIO_BASE_URL",
            "seed_speech_asr_base_url": "SEED_SPEECH_ASR_BASE_URL",
            "cv_base_url": "BYTEPLUS_CV_BASE_URL",
        }
        variable = env_var_map.get(info.field_name or "", "BYTEPLUS_PROVIDER_BASE_URL")
        parsed = _parse_setting_url(value, variable)
        if parsed.scheme != "https" or not parsed.hostname:
            raise ValueError(f"{variable} must use HTTPS and include a host")
        if parsed.username or parsed.password:
            raise ValueError("Provider base URLs must not contain credentials")
        return value.rstrip("/")

    @model_validator(mode="after")
    def validate_model_bindings(self) -> Settings:
        """Resolve compatibility settings without model-ID string inference."""
        if not self.seedream_model_bindings:
            image = self.seedream_default_model
            family = _configured_family(
                SeedreamFamily, "SEEDREAM", image, self.seedream_model_family, _IMAGE_FAMILIES
            )
            self.seedream_model_bindings = [ImageModelBinding(model_id=image, family=family)]

        if not self.seedance_model_bindings:
            video = self.seedance_default_model
            video_family = _configured_family(
                SeedanceFamily, "SEEDANCE", video, self.seedance_model_family, _SEEDANCE_BUILTINS
            )
            self.seedance_model_bindings = [VideoModelBinding(model_id=video, family=video_family)]
            self.seedance_model_bindings.extend(
                VideoModelBinding(model_id=model_id, family=extra_family)
                for model_id, extra_family in _SEEDANCE_ADDITIONAL_MODELS.items()
                if model_id != video
            )

        if not self.seed_understanding_model_bindings:
            model = self.seed_understanding_default_model
            understanding = _configured_family(
                SeedUnderstandingFamily,
                "SEED_UNDERSTANDING",
                model,
                self.seed_understanding_model_family,
                _UNDERSTANDING_FAMILIES,
            )
            self.seed_understanding_model_bindings = [
                UnderstandingModelBinding(model_id=model, family=understanding)
            ]

        for label, bindings, default_model in (
            ("Seedream", self.seedream_model_bindings, self.seedream_default_model),
            ("Seedance", self.seedance_model_bindings, self.seedance_default_model),
            (
                "SeedUnderstanding",
                self.seed_understanding_model_bindings,
                self.seed_understanding_default_model,
            ),
        ):
            ids = [binding.model_id for binding in bindings]
            if len(ids) != len(set(ids)):
                raise ValueError(f"{label} model bindings contain duplicate IDs.")
            if default_model not in ids:
                raise ValueError(
                    f"{label} default model is missing from its bindings. "
                    "Set the default model environment variable to one of the bound IDs."
                )
        if self.artifact_ttl_seconds <= 0:
            raise ValueError("ARTIFACT_TTL_SECONDS must be positive")
        if self.mcp_inline_media_max_bytes <= 0:
            raise ValueError("MCP_INLINE_MEDIA_MAX_BYTES must be positive")
        if self.mcp_http_max_body_bytes <= 0:
            raise ValueError("MCP_HTTP_MAX_BODY_BYTES must be positive")
        if self.mcp_transport == "http":
            _warn_if_http_body_limit_blocks_media_upload(self.mcp_http_max_body_bytes)
        if self.connect_timeout_ms <= 0 or self.request_timeout_ms <= 0:
            raise ValueError("Provider timeouts must be positive")
        for origin in self.allowed_origins:
            parsed = _parse_setting_url(origin, "MCP_ALLOWED_ORIGINS")
            if parsed.scheme not in {"http", "https"} or not parsed.hostname:
                raise ValueError(
                    "MCP_ALLOWED_ORIGINS entries must use HTTP or HTTPS and include a host."
                )
        if self.mcp_auth_mode is AuthMode.API_KEY and not re.fullmatch(
            r"[a-f0-9]{64}", self.mcp_api_key_sha256.get_secret_value()
        ):
            raise ValueError(
                "API key auth requires MCP_API_KEY_SHA256 (64 lowercase hex characters)."
            )
        if (
            self.mcp_transport == "http"
            and self.mcp_auth_mode is AuthMode.API_KEY
            and self.has_modelark
            and any(
                binding.family is SeedanceFamily.SEEDANCE_2_5
                for binding in self.seedance_model_bindings
            )
            and self.state_prune_max_age_days < SEEDANCE_DRAFT_MAX_AGE_DAYS
        ):
            raise ValueError(
                f"STATE_PRUNE_MAX_AGE_DAYS must be at least {SEEDANCE_DRAFT_MAX_AGE_DAYS} "
                "for authenticated HTTP with regular Seedance 2.5, to retain Draft ownership "
                "throughout its promotion window."
            )
        if (
            self.mcp_transport == "http"
            and self.mcp_auth_mode is AuthMode.LOCAL
            and self.mcp_host not in {"127.0.0.1", "::1", "localhost"}
        ):
            raise ValueError("HTTP on a non-loopback host requires MCP_AUTH_MODE=api_key.")
        self.validate_cv_credentials()
        if bool(self.modelark_access_key) != bool(self.modelark_secret_key):
            raise ValueError(
                "BYTEPLUS_MODELARK_ACCESS_KEY and BYTEPLUS_MODELARK_SECRET_KEY must both be set "
                "or both be empty."
            )
        if self.modelark_session_token and not self.has_modelark_openapi:
            raise ValueError(
                "BYTEPLUS_MODELARK_SESSION_TOKEN requires BYTEPLUS_MODELARK_ACCESS_KEY and "
                "BYTEPLUS_MODELARK_SECRET_KEY."
            )
        if self.modelark_asset_verify_callback_url:
            validate_asset_callback_url(
                self.modelark_asset_verify_callback_url,
                "BYTEPLUS_MODELARK_ASSET_VERIFY_CALLBACK_URL",
            )
        if self.modelark_asset_reference_mode == "resolve" and not self.has_modelark_openapi:
            raise ValueError(
                "BYTEPLUS_MODELARK_ASSET_REFERENCE_MODE=resolve requires "
                "BYTEPLUS_MODELARK_ACCESS_KEY and BYTEPLUS_MODELARK_SECRET_KEY."
            )
        if bool(self.tos_access_key) != bool(self.tos_secret_key):
            raise ValueError("TOS_ACCESS_KEY and TOS_SECRET_KEY must both be set or both be empty.")
        if self.tos_access_key and not self.tos_endpoint:
            raise ValueError("TOS_ENDPOINT is required when TOS credentials are set.")
        if bool(self.s3_access_key) != bool(self.s3_secret_key):
            raise ValueError("S3_ACCESS_KEY and S3_SECRET_KEY must both be set or both be empty.")
        if self.s3_access_key and not self.s3_bucket:
            raise ValueError("S3_BUCKET is required when S3 credentials are set.")
        if self.object_storage_backend == "s3" and not self.has_s3:
            raise ValueError(
                "OBJECT_STORAGE_BACKEND=s3 requires S3_ACCESS_KEY, S3_SECRET_KEY, and S3_BUCKET."
            )
        if self.object_storage_backend == "tos" and self.has_s3 and not self.has_tos:
            raise ValueError(
                "OBJECT_STORAGE_BACKEND=tos but TOS credentials are missing while S3 "
                "credentials are set. Set OBJECT_STORAGE_BACKEND=s3 or provide TOS_*."
            )
        if self.artifact_backend == "object_storage" and not self.has_object_storage:
            raise ValueError("ARTIFACT_BACKEND=object_storage requires TOS_* or S3_* credentials.")
        return self


_active_settings: ContextVar[Settings | None] = ContextVar("ark_settings", default=None)


@contextmanager
def use_settings(settings: Settings) -> Iterator[None]:
    """Bind provider defaults to the server executing this call, including in workers."""
    token = _active_settings.set(settings)
    try:
        yield
    finally:
        _active_settings.reset(token)


@lru_cache(maxsize=1)
def _environment_settings() -> Settings:
    """Return cached application settings."""
    try:
        return Settings()
    except ValidationError as exc:
        diagnostics = []
        for error in exc.errors(include_input=False, include_context=False, include_url=False):
            field = ".".join(map(str, error["loc"]))
            diagnostics.append(f"{field}: {error['msg']}" if field else error["msg"])
        raise ValueError("Invalid Ark MCP configuration. " + " ".join(diagnostics)) from None
    except SettingsError:
        raise ValueError(
            "Could not read Ark MCP configuration. Check JSON values and configured settings sources."
        ) from None


class _SettingsProvider:
    """Preserve the cached getter interface while allowing concurrent server calls."""

    cache_clear = staticmethod(_environment_settings.cache_clear)
    cache_info = staticmethod(_environment_settings.cache_info)
    cache_parameters = staticmethod(_environment_settings.cache_parameters)

    def __call__(self) -> Settings:
        return _active_settings.get() or _environment_settings()


get_settings = _SettingsProvider()


def refresh_settings() -> Settings:
    """Force-reload settings from environment (e.g. after config change)."""
    get_settings.cache_clear()
    return get_settings()


def validate() -> None:
    """Validate required environment variables at startup.

    Called by ``make check-env``.  Raises if essential configuration is
    missing or invalid.  Provider credentials are optional (the server
    degrades gracefully by not registering tools for absent credentials),
    but base URLs and model bindings must be syntactically valid.
    """
    settings = get_settings()
    if not settings.modelark_base_url.startswith("https://"):
        raise ValueError("BYTEPLUS_MODELARK_BASE_URL must use HTTPS")
    if not settings.seed_audio_base_url.startswith("https://"):
        raise ValueError("BYTEPLUS_SEED_AUDIO_BASE_URL must use HTTPS")
    if not settings.modelark_openapi_base_url.startswith("https://"):
        raise ValueError("BYTEPLUS_MODELARK_OPENAPI_BASE_URL must use HTTPS")
    if settings.artifact_ttl_seconds <= 0:
        raise ValueError("ARTIFACT_TTL_SECONDS must be positive")
    if settings.mcp_inline_media_max_bytes <= 0:
        raise ValueError("MCP_INLINE_MEDIA_MAX_BYTES must be positive")
