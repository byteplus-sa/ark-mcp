"""Live model pricing from the ModelArk pricing catalog.

The catalog action ``ListModelChargeItems`` (service ``ark``, version
``2024-01-01``) returns each foundation model's final unit prices for the
calling account, with discounts applied. It is a control-plane action, so it
needs the AK/SK-signed gateway; a data-plane Bearer API key is rejected.

Configured model IDs carry a trailing version date (``dreamina-seedance-2-5-260628``)
while the catalog is keyed by the base name (``dreamina-seedance-2-5``).
"""

from __future__ import annotations

import asyncio
import re
import time
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING, Any

from ark_mcp.config.env import Settings, get_settings
from ark_mcp.config.model_capabilities import SEED_AUDIO_1_5_MODEL
from ark_mcp.domain.pricing import ChargeItem, ModelPricing
from ark_mcp.observability.logger import info as log_info
from ark_mcp.observability.logger import warning as log_warning
from ark_mcp.providers.byteplus_openapi.signing import OpenApiCredentials
from ark_mcp.providers.modelark.openapi import ModelArkOpenApiGateway

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Iterator, Mapping

_VERSION_SUFFIX = re.compile(r"-\d{6,8}$")
_PAGE_SIZE = 100
_MAX_PAGES = 10
_MIN_REFRESH_INTERVAL_SECONDS = 60.0


def catalog_name(model_id: str) -> str:
    """Return the pricing catalog name for a configured model ID (version date stripped)."""
    return _VERSION_SUFFIX.sub("", model_id)


def parse_model_pricing(item: Mapping[str, Any]) -> ModelPricing:
    """Convert one ``ListModelChargeItems`` item to a :class:`ModelPricing`."""

    charge_items = [
        ChargeItem(
            charge_type=str(raw["Type"]),
            price=raw["Price"],
            list_price=raw.get("OriginalPrice", raw["Price"]),
            unit=str(raw.get("UnitCode", "")),
        )
        for raw in item.get("ChargeItems") or []
        if "Type" in raw and "Price" in raw
    ]
    name = str(item["FoundationModelName"])
    return ModelPricing(
        catalog_name=name,
        display_name=str(item.get("DisplayName") or name),
        available=item.get("State") == "Available",
        charge_items=charge_items,
    )


class PricingService:
    """Fetches model pricing from the ModelArk catalog."""

    def __init__(
        self,
        gateway: ModelArkOpenApiGateway | None = None,
        *,
        settings: Settings | None = None,
    ) -> None:
        resolved = settings or get_settings()
        self._gateway = gateway or ModelArkOpenApiGateway(
            credentials=OpenApiCredentials(
                access_key_id=resolved.modelark_access_key,
                secret_access_key=resolved.modelark_secret_key,
                session_token=resolved.modelark_session_token,
            ),
            region=resolved.modelark_region,
            base_url=resolved.modelark_openapi_base_url,
            timeout=min(resolved.request_timeout_ms / 1000, 60.0),
            connect_timeout=resolved.connect_timeout_ms / 1000,
        )

    async def close(self) -> None:
        await self._gateway.close()

    async def fetch(self, catalog_names: Iterable[str]) -> dict[str, ModelPricing]:
        """Return pricing keyed by catalog name for the models the catalog knows."""
        names = sorted(set(catalog_names))
        if not names:
            return {}
        prices: dict[str, ModelPricing] = {}
        expected: int | None = None
        for page_number in range(1, _MAX_PAGES + 1):
            result = await self._gateway.call(
                "ListModelChargeItems",
                {
                    "Fields": ["Base", "Price"],
                    "Filter": {"FoundationModelNames": names},
                    "PageNumber": page_number,
                    "PageSize": _PAGE_SIZE,
                },
            )
            items = result.get("Items")
            count = result.get("TotalCount")
            if items is None and count in (0, "0"):
                items = []
            if not isinstance(items, list):
                raise ValueError("Invalid price catalog page.")
            if count is not None:
                if not str(count).isascii() or not str(count).isdigit():
                    raise ValueError("Invalid price catalog count.")
                if expected is not None and int(count) != expected:
                    raise ValueError("Price catalog changed during refresh.")
                expected = int(count)
            for item in items:
                pricing = parse_model_pricing(item)
                if pricing.catalog_name in prices:
                    raise ValueError("Repeated model in price catalog.")
                prices[pricing.catalog_name] = pricing
            if expected is None and len(items) < _PAGE_SIZE:
                return prices
            if len(prices) == expected:
                return prices
            if not items or (expected is not None and len(prices) > expected):
                break
        raise ValueError("Incomplete price catalog refresh.")


class PriceBook:
    """In-process snapshot of catalog prices with a freshness window."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._prices: dict[str, ModelPricing] = {}
        self._fetched_at: float | None = None
        self._max_age_seconds = 0.0

    def update(self, prices: Mapping[str, ModelPricing], *, max_age_seconds: float) -> None:
        """Replace the snapshot; entries are ignored once older than ``max_age_seconds``."""
        self._prices = dict(prices)
        self._fetched_at = self._clock()
        self._max_age_seconds = max_age_seconds

    def is_fresh(self) -> bool:
        """Whether a snapshot exists and has not outlived its freshness window."""
        if self._fetched_at is None:
            return False
        return self._clock() - self._fetched_at <= self._max_age_seconds

    def lookup(self, model_id: str | None) -> ModelPricing | None:
        """Return fresh pricing for a configured model ID, or None."""
        if model_id is None or not self.is_fresh():
            return None
        return self._prices.get(catalog_name(model_id))

    def clear(self) -> None:
        """Drop the snapshot."""
        self._prices = {}
        self._fetched_at = None


_PRICE_BOOK = PriceBook()
_server_book: ContextVar[PriceBook | None] = ContextVar("ark_prices", default=None)


@contextmanager
def use_price_book(book: PriceBook) -> Iterator[None]:
    """Keep account-specific snapshots isolated across concurrent servers and workers."""
    token = _server_book.set(book)
    try:
        yield
    finally:
        _server_book.reset(token)


def get_price_book() -> PriceBook:
    """Return the active server snapshot, or the standalone default outside a server."""
    return _server_book.get() or _PRICE_BOOK


def configured_model_ids(settings: Settings | None = None) -> list[str]:
    """Return configured bindings and built-in ModelArk audio models once each."""
    resolved = settings or get_settings()
    binding_groups = (
        resolved.seedream_model_bindings,
        resolved.seedance_model_bindings,
        resolved.seed_understanding_model_bindings,
    )
    model_ids = [binding.model_id for bindings in binding_groups for binding in bindings]
    model_ids.append(resolved.seed_audio_understanding_model)
    if resolved.has_modelark:
        model_ids.append(SEED_AUDIO_1_5_MODEL)
    return list(dict.fromkeys(model_ids))


def _refresh_interval(settings: Settings) -> float:
    return max(float(settings.modelark_pricing_refresh_seconds), _MIN_REFRESH_INTERVAL_SECONDS)


def live_pricing_enabled(settings: Settings | None = None) -> bool:
    """Whether live pricing is configured: AK/SK present and refresh not disabled."""
    resolved = settings or get_settings()
    return resolved.has_modelark_openapi and resolved.modelark_pricing_refresh_seconds > 0


async def refresh_price_book(
    *,
    settings: Settings | None = None,
    service: PricingService | None = None,
    price_book: PriceBook | None = None,
) -> bool:
    """Refresh the price book from the catalog; return False (keeping old data) on failure."""
    resolved = settings or get_settings()
    book = price_book or get_price_book()
    owned = service is None
    pricing_service = service or PricingService(settings=resolved)
    try:
        prices = await pricing_service.fetch(
            catalog_name(model_id) for model_id in configured_model_ids(resolved)
        )
    except Exception as exc:
        log_warning("pricing_refresh_failed", error_type=type(exc).__name__)
        return False
    finally:
        if owned:
            await pricing_service.close()
    book.update(prices, max_age_seconds=_refresh_interval(resolved) * 2)
    log_info("pricing_refreshed", models=len(prices))
    return True


async def ensure_fresh_price_book() -> bool:
    """Refresh the price book when live pricing is enabled and the snapshot is stale."""
    if not live_pricing_enabled():
        return False
    if get_price_book().is_fresh():
        return True
    return await refresh_price_book()


async def run_price_refresher(settings: Settings) -> None:
    """Refresh the price book now and then every refresh interval, until cancelled."""
    interval = _refresh_interval(settings)
    while True:
        await refresh_price_book(settings=settings)
        await asyncio.sleep(interval)
