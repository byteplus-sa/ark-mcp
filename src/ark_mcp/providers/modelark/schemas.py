"""ModelArk provider request/response schemas (Seedream + Seedance).

These DTOs model the raw JSON the ModelArk API expects and returns. They
are internal to the provider layer — tool inputs and domain outputs use
separate Pydantic models so vendor field changes do not leak through.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import (
    AliasChoices,
    BaseModel,
    Field,
    ValidationError,
    ValidationInfo,
    field_validator,
)


def parse_provider_time(raw: int | float | str | None) -> datetime | None:
    """Parse optional provider times defensively, including stringified epoch seconds."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, str):
        try:
            parsed = datetime.fromisoformat(raw)
        except ValueError:
            pass  # It may still be an epoch string.
        else:
            return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
    try:
        return datetime.fromtimestamp(float(raw), tz=UTC)
    except (ValueError, OSError, OverflowError):
        return None


def data_uri_prefix(item: dict[str, Any], *, audio: bool = False) -> str:
    """Use the same default MIME for omitted and explicitly null MIME types."""
    mime = item.get("mime_type") or ("audio/mpeg" if audio else "image/png")
    return f"data:{mime};base64,"


# ---------------------------------------------------------------------------
# Seedream image generation
# ---------------------------------------------------------------------------


class SeedreamProviderRequest(BaseModel):
    """Raw request body for ``POST /images/generations``."""

    model: str
    prompt: str
    image: str | list[str] | None = None
    size: str | None = None
    seed: int | None = None
    sequential_image_generation: str | None = None
    sequential_image_generation_options: dict[str, Any] | None = None
    stream: bool = False
    output_format: str | None = None
    response_format: str | None = None
    watermark: bool | None = None
    optimize_prompt_options: dict[str, str] | None = None
    background: str | None = None
    safety_identifier: str | None = None


class SeedreamImageData(BaseModel):
    """Single image item in a Seedream generation response."""

    url: str | None = None
    b64_json: str | None = None
    output_format: str | None = None
    size: str | None = None
    background: Literal["opaque", "transparent"] | None = None
    index: int | None = None
    revised_prompt: str | None = None


class SeedreamProviderResponse(BaseModel):
    """Raw response from ``POST /images/generations``."""

    created: int | None = None
    data: list[SeedreamImageData] = Field(default_factory=list)
    usage: dict[str, Any] | None = None
    safety_identifier: str | None = None

    @field_validator("usage", mode="before")
    @classmethod
    def _optional_usage(cls, value: object, info: ValidationInfo) -> object:
        # Discard malformed metadata only when there is an image to recover.
        if (
            value is not None
            and not isinstance(value, dict)
            and any(item.url or item.b64_json for item in info.data.get("data", ()))
        ):
            return None
        return value


# ---------------------------------------------------------------------------
# Seedance video task API
# ---------------------------------------------------------------------------


class SeedanceContentItem(BaseModel):
    """Content item for the Seedance task creation request."""

    type: str = Field(..., description="text, image_url, video_url, audio_url, or draft_task")
    text: str | None = None
    image_url: dict[str, str] | str | None = None
    video_url: dict[str, str] | str | None = None
    audio_url: dict[str, str] | str | None = None
    draft_task: dict[str, str] | None = None
    role: str | None = None


class SeedanceCreateProviderRequest(BaseModel):
    """Raw request body for ``POST /contents/generations/tasks``."""

    model: str
    content: list[SeedanceContentItem] = Field(default_factory=list)
    resolution: str | None = None
    ratio: str | None = None
    duration: int | None = None
    omni_reference_task_type: str | None = None
    camera_fixed: bool | None = None
    watermark: bool | None = None
    generate_audio: bool | None = None
    return_last_frame: bool | None = None
    service_tier: str | None = None
    execution_expires_after: int | None = None
    priority: int | None = None
    safety_identifier: str | None = None
    callback_url: str | None = None
    draft: bool | None = None
    output_format: str | None = None


class SeedanceCreateProviderResponse(BaseModel):
    """Response from ``POST /contents/generations/tasks``."""

    id: str = Field(min_length=1)


class GenerationTaskUsage(BaseModel):
    """Usage data in a ModelArk generation task response."""

    completion_tokens: int | None = None
    prompt_tokens: int | None = None
    total_tokens: int | None = None

    @property
    def billable_tokens(self) -> int | None:
        """Use a single completion count, never a conflicting or additive total."""
        count = self.completion_tokens
        if not count or self.total_tokens not in (None, count, count + (self.prompt_tokens or 0)):
            return None
        return count


class GenerationTaskErrorDetail(BaseModel):
    """Error detail in a ModelArk generation task response."""

    code: str = ""
    message: str = ""


class GenerationTaskResponse(BaseModel):
    """Full task object from the ModelArk generation task retrieve/list APIs.

    Seedance outputs live in the ``content`` object under ``video_url``
    and ``last_frame_url``.
    """

    id: str
    model: str = ""
    status: str = ""
    created_at: int | str | None = None
    updated_at: int | str | None = None
    error: GenerationTaskErrorDetail | None = None
    content: dict[str, Any] | None = None
    usage: GenerationTaskUsage | None = None
    # Generation settings (may be top-level or inside content).
    seed: int | None = None
    resolution: str | None = None
    ratio: str | None = None
    duration: int | str | None = None
    omni_reference_task_type: str | None = None
    framespersecond: int | None = None
    service_tier: str | None = None
    execution_expires_after: int | None = None
    generate_audio: bool | None = None
    return_last_frame: bool | None = None
    draft: bool | None = None
    priority: int | None = None

    @field_validator("usage", mode="before")
    @classmethod
    def _optional_usage(cls, value: object) -> GenerationTaskUsage | None:
        # A malformed counter must neither hide a paid video nor discount its reservation.
        if value is None:
            return None
        try:
            usage = GenerationTaskUsage.model_validate(value, strict=True)
        except ValidationError:
            return None
        counts = usage.completion_tokens, usage.prompt_tokens, usage.total_tokens
        return usage if all(n is None or 0 <= n <= 2**53 for n in counts) else None

    @property
    def video_url(self) -> str | None:
        """Extract the video URL from the content object."""
        return self._content_url("video_url")

    @property
    def last_frame_url(self) -> str | None:
        """Extract the last frame URL from the content object."""
        return self._content_url("last_frame_url")

    def _content_url(self, key: str) -> str | None:
        if not isinstance(self.content, dict):
            return None
        url = self.content.get(key)
        if isinstance(url, str):
            return url
        if isinstance(url, dict):
            nested = url.get("url")
            return nested if isinstance(nested, str) else None
        return None


class GenerationTaskListResponse(BaseModel):
    """Response from ``GET /contents/generations/tasks``."""

    data: list[GenerationTaskResponse] = Field(
        default_factory=list,
        validation_alias=AliasChoices("data", "items"),
    )
    total: int = 0
    has_more: bool | None = None


# ---------------------------------------------------------------------------
# Chat Completions (Seed 2.1 multimodal understanding)
# ---------------------------------------------------------------------------


class ChatContentPart(BaseModel):
    """A single content part in a chat completion message."""

    type: str
    text: str | None = None
    image_url: dict[str, str] | None = None
    video_url: dict[str, str] | None = None
    input_audio: dict[str, str] | None = None


class ChatMessage(BaseModel):
    """A message in a chat completion conversation."""

    role: str
    content: str | list[ChatContentPart]


class ChatThinkingConfig(BaseModel):
    """Thinking/reasoning configuration for deep-thinking models."""

    type: Literal["enabled", "disabled", "auto"] = "enabled"


class ChatCompletionProviderRequest(BaseModel):
    """Raw request body for ``POST /chat/completions``."""

    model: str
    messages: list[ChatMessage]
    temperature: float | None = None
    max_tokens: int | None = None
    top_p: float | None = None
    repetition_penalty: float | None = None
    reasoning_effort: str | None = None
    thinking: ChatThinkingConfig | None = None
    response_format: dict[str, Any] | None = None
    service_tier: str | None = None
    stream: bool = False


class ChatCompletionTokensDetails(BaseModel):
    """Breakdown of completion tokens, when the provider reports it."""

    reasoning_tokens: int | None = None


class ChatPromptTokensDetails(BaseModel):
    """Audio and cache counts overlap and are both included in prompt_tokens."""

    audio_tokens: int | None = None
    cached_tokens: int = 0
    audio_cached_tokens: int = 0


class ChatUsage(BaseModel):
    """Token usage in a chat completion response."""

    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    completion_tokens_details: ChatCompletionTokensDetails | None = None
    prompt_tokens_details: ChatPromptTokensDetails | None = None

    @field_validator("prompt_tokens_details", mode="before")
    @classmethod
    def _optional_breakdown(cls, value: object) -> ChatPromptTokensDetails | None:
        # Bad optional pricing metadata must not discard a completed, billed answer.
        try:
            return ChatPromptTokensDetails.model_validate(value, strict=True)
        except ValidationError:
            return None

    @property
    def has_reliable_totals(self) -> bool:
        return (
            {"prompt_tokens", "completion_tokens"} <= self.model_fields_set
            and 0 < self.prompt_tokens <= 2**53
            and 0 <= self.completion_tokens <= 2**53
            and (
                "total_tokens" not in self.model_fields_set
                or self.total_tokens == self.prompt_tokens + self.completion_tokens
            )
        )


class ChatChoiceMessage(BaseModel):
    """The assistant message in a chat completion choice."""

    role: str = "assistant"
    content: str | None = None
    reasoning_content: str | None = None
    tool_calls: list[dict[str, Any]] | None = None


class ChatChoice(BaseModel):
    """A single choice in a chat completion response."""

    index: int = 0
    message: ChatChoiceMessage = Field(default_factory=ChatChoiceMessage)
    finish_reason: str | None = None


class ChatCompletionProviderResponse(BaseModel):
    """Raw response from ``POST /chat/completions``."""

    id: str | None = None
    model: str | None = None
    choices: list[ChatChoice] = Field(default_factory=list)
    usage: ChatUsage | None = None
