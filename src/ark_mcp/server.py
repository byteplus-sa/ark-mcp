"""FastMCP server factory and module-level deployment entrypoint.

Tools are registered from the static catalog in ``tools/_catalog.py``; the
background-job contract is ``specs/SPEC_BACKGROUND_JOBS.md``. Runtime resources
are created once by the FastMCP lifespan; importing this module only assembles
the declarative server surface.
"""

from __future__ import annotations

import asyncio
import contextlib
import os
import subprocess  # nosec B404
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from functools import lru_cache, wraps
from inspect import signature
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

from fastmcp import Context, FastMCP
from fastmcp.resources import ResourceContent, ResourceResult
from fastmcp.utilities.tasks import TaskConfig
from prometheus_client import CONTENT_TYPE_LATEST, generate_latest
from starlette.middleware import Middleware
from starlette.responses import JSONResponse, Response

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from fastmcp.server.auth import AuthProvider
    from pydantic import BaseModel
    from starlette.requests import Request

    from ark_mcp.providers.base import BaseHttpGateway

from ark_mcp.background_jobs import (
    background_tool_spec,
)
from ark_mcp.config.env import (
    AuthMode,
    Settings,
    get_settings,
    resolve_env_file,
    use_settings,
)
from ark_mcp.observability.logger import info as log_info
from ark_mcp.observability.logger import set_level
from ark_mcp.observability.logger import warning as log_warning
from ark_mcp.observability.metrics import (
    MetricsMiddleware,
    instrument_tool_execution,
)
from ark_mcp.providers.modelark.pricing import PriceBook, use_price_book
from ark_mcp.runtime import (
    RuntimeFactory,
    RuntimeState,
    build_lifespan,
    create_runtime_services,
    get_principal,
    get_runtime,
)
from ark_mcp.security.http_auth import (
    build_auth_provider,
    component_auth,
)
from ark_mcp.security.http_middleware import (
    RateLimitMiddleware,
    RequestBodyLimitMiddleware,
)
from ark_mcp.security.tasks import TenantTasksExtension, guard_task_execution
from ark_mcp.tools._catalog import (
    CATALOG,
    CatalogEntry,
    resolve_tool_definition,
)
from ark_mcp.tools._moderation_validation import ModerationInputPrivacyMiddleware

SERVER_INSTRUCTIONS = (
    "BytePlus multimodal generation server: Seedance video, Seedream images, Seed Audio, "
    "OmniHuman avatar video, Seed multimodal and audio understanding, Speech-to-Text, "
    "and a private asset library. Call ark_list_models first: `model` accepts only the exact "
    "configured IDs it returns, and it lists per-model limits and which optional services "
    "are enabled. Run long-running tools through ark_job_submit and ark_job_get; this is the "
    "default path because most clients do not support MCP tasks, and native task "
    "augmentation also works. Poll Seedance tasks with gen_task_get and OmniHuman tasks with "
    "omnihuman_get_task; never resubmit a create tool to poll. "
    "Generated media is persisted as seed-media:// resources; reference private assets as "
    "asset://<asset_id> in Seedance."
)
_BACKGROUND_TASK_POLL_INTERVAL = timedelta(seconds=2)


def _task_config(tool_name: str) -> TaskConfig | None:
    spec = background_tool_spec(tool_name)
    if spec is None:
        return None
    return TaskConfig(mode=spec.mode, poll_interval=_BACKGROUND_TASK_POLL_INTERVAL)


def _task_handler[**P, R](
    entry: CatalogEntry, handler: Callable[P, Awaitable[R]], settings: Settings, prices: PriceBook
) -> Callable[P, Awaitable[R]]:
    if entry.background == "required":
        handler = guard_task_execution(handler)
    if entry.background:
        handler = instrument_tool_execution(handler, tool_name=entry.name)

    @wraps(handler)
    async def bound(*args: P.args, **kwargs: P.kwargs) -> R:
        with use_settings(settings), use_price_book(prices):
            return await handler(*args, **kwargs)

    bound.__dict__["__signature__"] = signature(handler, eval_str=True)
    return bound


@lru_cache(maxsize=len(CATALOG))
def _output_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Cache static schemas only. Each server gets its own mutable copy."""
    return model.model_json_schema()


def register_tools(server: FastMCP, settings: Settings, *, prices: PriceBook | None = None) -> None:
    """Register every catalog tool whose settings gate passes."""
    prices = prices or PriceBook()
    skipped: list[str] = []
    for entry in CATALOG:
        if not entry.gate(settings):
            skipped.append(entry.name)
            continue
        definition = resolve_tool_definition(entry)
        scopes = (entry.scope,) if entry.scope else ()
        server.tool(
            name=entry.name,
            annotations={**definition.annotations},
            output_schema=deepcopy(_output_schema(definition.output_model)),
            task=_task_config(entry.name),
            auth=component_auth(settings, *scopes),
        )(_task_handler(entry, definition.handler, settings, prices))
    if skipped:
        log_info(
            "tools_skipped", tools=skipped, reason="provider not configured or feature disabled"
        )


async def _probe_providers(settings: Settings) -> dict[str, str]:
    from ark_mcp.providers.modelark.client import ModelArkGateway
    from ark_mcp.providers.seed_speech.asr_http import SeedSpeechAsrHttpGateway
    from ark_mcp.providers.seed_speech.client import SeedSpeechGateway
    from ark_mcp.providers.vision_cv.client import VisionCvGateway

    async def probe(name: str, gateway: BaseHttpGateway) -> tuple[str, str]:
        try:
            ok = await gateway.health_check(
                timeout_seconds=settings.readiness_provider_timeout_seconds
            )
            return name, "reachable" if ok else "unreachable"
        finally:
            await gateway.close()

    with use_settings(settings):
        enabled = (
            ("modelark", ModelArkGateway, settings.has_modelark),
            ("seed_audio", SeedSpeechGateway, settings.has_seed_audio),
            ("stt", SeedSpeechAsrHttpGateway, settings.has_stt),
            ("vision_cv", VisionCvGateway, settings.has_omnihuman),
        )
        return dict(
            await asyncio.gather(
                *(probe(name, factory()) for name, factory, active in enabled if active)
            )
        )


class HardenedFastMCP(FastMCP):
    """FastMCP subclass that applies ASGI body and rate-limit middleware for HTTP."""

    def __init__(
        self,
        *args: Any,
        app_settings: Settings | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, **kwargs)
        self._app_settings = app_settings

    def http_app(self, *args: Any, **kwargs: Any) -> Any:
        if self._app_settings is not None and self._app_settings.mcp_transport == "http":
            asgi_middleware = [
                Middleware(
                    RequestBodyLimitMiddleware,
                    max_bytes=self._app_settings.mcp_http_max_body_bytes,
                ),
            ]
            if self._app_settings.rate_limit_rpm > 0:
                asgi_middleware.append(
                    Middleware(
                        RateLimitMiddleware,
                        rpm=self._app_settings.rate_limit_rpm,
                        burst=(
                            self._app_settings.rate_limit_burst or self._app_settings.rate_limit_rpm
                        ),
                        trust_proxy_headers=self._app_settings.rate_limit_trust_proxy_headers,
                    )
                )
            asgi_middleware.extend(kwargs.get("middleware") or [])
            kwargs["middleware"] = asgi_middleware
        return super().http_app(*args, **kwargs)


def _disabled_http_guardrails(settings: Settings) -> list[str]:
    if settings.mcp_transport != "http" or settings.mcp_auth_mode is AuthMode.LOCAL:
        return []
    disabled = []
    if not settings.daily_budget_usd:
        disabled.append("DAILY_BUDGET_USD")
    if settings.rate_limit_rpm <= 0:
        disabled.append("RATE_LIMIT_RPM")
    return disabled


def _background_local_export_status(settings: Settings) -> str:
    if settings.mcp_transport != "stdio":
        return "disabled (stdio only)"
    roots = settings.output_root_paths
    if not roots:
        return "not configured (set OUTPUT_ROOTS; background jobs cannot use client MCP roots)"
    for root in roots:
        if "\0" in root:
            continue
        try:
            absolute = Path(root).expanduser().is_absolute()
        except (RuntimeError, ValueError):
            continue
        if absolute:
            return "configured; needs request preflight"
    return "not configured (OUTPUT_ROOTS has no usable absolute roots)"


def _seedream_default_family(settings: Settings) -> str:
    return next(
        binding.family.value
        for binding in settings.seedream_model_bindings
        if binding.model_id == settings.seedream_default_model
    )


def create_server(
    settings: Settings | None = None,
    *,
    runtime_factory: RuntimeFactory = create_runtime_services,
    auth_provider: AuthProvider | None = None,
) -> FastMCP:
    """Build an isolated server with a once-per-server runtime lifespan."""
    resolved_settings = settings or get_settings()
    set_level(resolved_settings.log_level)
    runtime_state = RuntimeState()
    server: FastMCP = HardenedFastMCP(
        "Ark Seed Multimodal",
        instructions=SERVER_INSTRUCTIONS,
        auth=auth_provider or build_auth_provider(resolved_settings),
        lifespan=build_lifespan(resolved_settings, runtime_factory, runtime_state),
        middleware=[MetricsMiddleware(tool_names=frozenset(entry.name for entry in CATALOG))],
        app_settings=resolved_settings,
    )
    if resolved_settings.has_modelark_moderation:
        server.add_middleware(ModerationInputPrivacyMiddleware())
    server.add_extension(TenantTasksExtension(resolved_settings))

    @server.resource(
        "seed-media://artifacts/{artifact_id}",
        auth=component_auth(resolved_settings, "artifacts:read"),
    )
    async def get_artifact(artifact_id: str, ctx: Context) -> ResourceResult:
        """Return persisted media after canonical ID and ownership checks."""
        try:
            parsed_artifact_id = UUID(artifact_id, version=4)
        except (ValueError, AttributeError) as exc:
            raise ValueError(f"Invalid artifact ID format: '{artifact_id}'") from exc
        if str(parsed_artifact_id) != artifact_id:
            raise ValueError(f"Invalid artifact ID format: '{artifact_id}'")

        runtime = get_runtime(ctx)
        artifact = await runtime.artifact_store.get(
            artifact_id,
            auth=get_principal(ctx),
        )
        log_info(
            "artifact_served",
            artifact_id=artifact_id,
            media_type=artifact.media_type,
            mime_type=artifact.mime_type,
            bytes=len(artifact.data),
        )
        return ResourceResult(
            contents=[ResourceContent(content=artifact.data, mime_type=artifact.mime_type)],
            meta={"artifact_id": artifact_id, "media_type": artifact.media_type},
        )

    @server.resource("seed-health://status")
    async def health_status() -> str:
        """Return credential-free configuration diagnostics, not authorization or readiness."""
        stamp = _build_stamp()
        return (
            "Ark Seed MCP Server\n"
            f"Build: {stamp}\n"
            "Status: healthy\n"
            "Diagnostics: configuration only; provider authorization is not checked; "
            "filesystem readiness is not checked\n"
            f"ModelArk configured: {resolved_settings.has_modelark}\n"
            f"Seedream default model: {resolved_settings.seedream_default_model}\n"
            f"Seedream default family: {_seedream_default_family(resolved_settings)}\n"
            f"Asset library configured: {resolved_settings.has_modelark_openapi}\n"
            f"Moderation lookup configured: {resolved_settings.has_modelark_moderation}\n"
            f"Seed Audio configured: {resolved_settings.has_seed_audio_generation}\n"
            f"OmniHuman configured: {resolved_settings.has_omnihuman}\n"
            f"TOS configured: {resolved_settings.has_tos}\n"
            f"S3 configured: {resolved_settings.has_s3}\n"
            f"Object storage backend: {resolved_settings.object_storage_backend}\n"
            f"STT configured: {resolved_settings.has_stt}\n"
            f"Artifact backend: {resolved_settings.artifact_backend}\n"
            f"Transport: {resolved_settings.mcp_transport}\n"
            f"Background-job local export: {_background_local_export_status(resolved_settings)}\n"
        )

    @server.custom_route("/health", methods=["GET"])
    async def health(_request: Request) -> JSONResponse:
        return JSONResponse({"status": "healthy"})

    @server.custom_route("/ready", methods=["GET"])
    async def ready(_request: Request) -> JSONResponse:
        runtime = runtime_state.runtime
        if runtime is None:
            return JSONResponse({"status": "not_ready"}, status_code=503)
        try:
            await runtime.ownership_store.ping()
            artifact_root = Path(runtime.settings.artifact_dir).expanduser().resolve()
            if not artifact_root.is_dir() or not os.access(artifact_root, os.W_OK):
                raise RuntimeError("Artifact storage is not writable.")
        except Exception:
            return JSONResponse({"status": "not_ready"}, status_code=503)

        if not resolved_settings.readiness_check_providers:
            return JSONResponse({"status": "ready"})

        providers = await _probe_providers(resolved_settings)
        all_reachable = all(v == "reachable" for v in providers.values())
        if all_reachable:
            return JSONResponse({"status": "ready", "providers": providers})
        return JSONResponse(
            {"status": "degraded", "providers": providers},
            status_code=503,
        )

    @server.custom_route("/metrics", methods=["GET"])
    async def metrics(_request: Request) -> Response:
        return Response(generate_latest(), media_type=CONTENT_TYPE_LATEST)

    register_tools(server, resolved_settings, prices=runtime_state.price_book)
    if not any(
        (
            resolved_settings.has_modelark,
            resolved_settings.has_modelark_openapi,
            resolved_settings.has_seed_audio,
            resolved_settings.has_stt,
            resolved_settings.has_omnihuman,
        )
    ):
        log_warning(
            "no_provider_credentials_configured",
            detail=(
                "No provider credentials resolved, so only the always-on job and "
                "artifact tools are registered and ark_job_capabilities returns no "
                "targets. The env file is read relative to the server's working "
                "directory; set ARK_MCP_ENV_FILE to an absolute path, or launch the "
                "server with its working directory at the repository root."
            ),
            env_file=resolve_env_file(),
            cwd=str(Path.cwd()),
        )
    disabled_guardrails = _disabled_http_guardrails(resolved_settings)
    if disabled_guardrails:
        log_warning(
            "http_guardrails_disabled",
            disabled=disabled_guardrails,
            detail="Set DAILY_BUDGET_USD and RATE_LIMIT_RPM for shared HTTP; see docs/self-hosting.md.",
        )
    log_info(
        "server_ready",
        transport=resolved_settings.mcp_transport,
        auth_mode=resolved_settings.mcp_auth_mode.value,
        modelark_configured=resolved_settings.has_modelark,
        seed_audio_configured=resolved_settings.has_seed_audio_generation,
        stt_configured=resolved_settings.has_stt,
        omnihuman_configured=resolved_settings.has_omnihuman,
        object_storage_backend=resolved_settings.object_storage_backend,
        artifact_backend=resolved_settings.artifact_backend,
        log_level=resolved_settings.log_level,
    )
    return server


mcp: FastMCP = create_server()


def _build_stamp() -> str:
    """Return a short build-identity stamp (git SHA + import time)."""
    sha = _git_sha()
    installed = datetime.now(UTC).isoformat()
    if sha:
        return f"git:{sha} installed:{installed}"
    return f"installed:{installed}"


def _git_sha() -> str | None:
    """Return the short (7-char) git SHA of HEAD, or None on failure."""
    with contextlib.suppress(Exception):
        result = subprocess.run(  # nosec B603, B607
            ["git", "rev-parse", "--short=7", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            cwd=Path(__file__).resolve().parent.parent,
        )
        if result.returncode == 0:
            return result.stdout.strip()
    return None
