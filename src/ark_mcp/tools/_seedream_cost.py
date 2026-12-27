"""Seedream request pricing, shared by previews, admission and settlement.

https://ai.byteplus.com/ark/region:ap-southeast-1/docs/model-pricing.md
https://ai.byteplus.com/ark/region:ap-southeast-1/docs/image-generation-api.md
"""

from __future__ import annotations

from collections.abc import Callable
from decimal import Decimal
from typing import TYPE_CHECKING, Literal

from ark_mcp.config.model_capabilities import (
    SEEDREAM_5_5_2K_MAX_PIXELS,
    SEEDREAM_5_5_MAX_OUTPUT_PIXELS,
    ImageCapabilities,
    ModelFamily,
    image_size_dimensions,
)
from ark_mcp.observability.logger import info as log_info
from ark_mcp.providers.modelark.pricing import get_price_book
from ark_mcp.providers.modelark.schemas import SeedreamProviderResponse
from ark_mcp.tools._cost import COST_PER_IMAGE, ceil_usd, cost_context

if TYPE_CHECKING:
    from ark_mcp.tools.seedream_generate_image import SeedreamGenerateInput

_V55 = "dola-seedream-5-5-261028"
_PRO = "dola-seedream-5-0-pro-260628"
_V55_SMALL_MAX = 2_601_123
_PRO_SMALL_MAX = 2_610_000
_FLAT = {
    # The image API examples and price card use different Lite IDs. Never
    # rewrite the configured model or merge two account catalog entries.
    "seedream-5-0-260128": 0.035,
    "seedream-5-0-lite-260128": 0.035,
    "seedream-4-5-251128": 0.040,
    "seedream-4-0-250828": 0.030,
}


class SeedreamBudget:
    """Keep a single snapshot of the account rates for all variations of a request."""

    def __init__(self, request: SeedreamGenerateInput, caps: ImageCapabilities) -> None:
        self._model = caps.model_id
        self._family = caps.family
        self._references = len(request.images or ())
        self._outputs = request.max_images or 1
        self._size = request.size
        pricing = get_price_book().lookup(caps.model_id)
        self._prices = {
            item.charge_type: item.price_per_piece
            for item in (pricing.charge_items if pricing else ())
            if item.price_per_piece is not None
        }
        self.per_request, self.source = self._cost(request.size, self._outputs)
        # Each variation reserves independently, including micro-dollar rounding.
        with cost_context():
            self.total = float(Decimal(str(self.per_request)) * request.variations)
        if not request.dry_run:
            log_info(
                "cost_estimate",
                product="image",
                variations=self._outputs * request.variations,
                estimated_cost_usd=self.total,
                price_source="live" if self.source == "catalog" else self.source,
            )

    def _cost(self, size: str | None, outputs: int) -> tuple[float, Literal["catalog", "builtin"]]:
        dimensions = image_size_dimensions(size)
        # Both tiered models default to 2K. Named tiers use their square examples.
        pixels = (
            dimensions[0] * dimensions[1]
            if dimensions
            else {"1K": 1024**2, "1.5K": 1536**2}.get(size or "", 2048**2)
        )
        if self._family is ModelFamily.SEEDREAM_5_5 and pixels > SEEDREAM_5_5_2K_MAX_PIXELS:
            # No UHD catalog unit. Retain the documented high-resolution override.
            return (79 * outputs + 8 * self._references) / 1000, "builtin"

        source: Literal["catalog", "builtin"] = "builtin"

        def piece(default: float, *types: str) -> Decimal:
            nonlocal source
            for unit in types:
                if unit in self._prices:
                    source = "catalog"
                    return Decimal(str(self._prices[unit]))
            return Decimal(str(default))

        with cost_context():
            inputs = Decimal(0)
            if self._model in (_V55, _PRO):
                pro = self._model == _PRO
                paid = max(0, self._references - int(pro))
                if paid:
                    inputs = paid * piece(0.003 if pro else 0.008, "ToIPrompt")
                if pixels <= (_PRO_SMALL_MAX if pro else _V55_SMALL_MAX):
                    output = piece(0.045 if pro else 0.020, "ToICompletion")
                else:
                    output = piece(0.090 if pro else 0.035, "ToILargeCompletion")
            elif self._model in _FLAT:
                output = piece(
                    _FLAT[self._model],
                    "I2ICompletion" if self._references else "T2ICompletion",
                    "ToICompletion",
                )
            else:
                units: tuple[str, ...] = ("ToICompletion", "T2ICompletion", "I2ICompletion")
                # An opaque endpoint can have an explicit large-image rate
                # without sharing the public model's reference-image fees.
                if (self._family is ModelFamily.SEEDREAM_5_5 and pixels > _V55_SMALL_MAX) or (
                    self._family is ModelFamily.SEEDREAM_PRO and pixels > _PRO_SMALL_MAX
                ):
                    units = ("ToILargeCompletion", *units)
                output = piece(COST_PER_IMAGE, *units)
            return ceil_usd(inputs + outputs * output), source

    def settle(self, response: SeedreamProviderResponse, record: Callable[[float], None]) -> None:
        """Keep the reservation unless provider usage agrees with successful outputs."""
        usage = response.usage or {}
        count = usage.get("generated_images")
        if type(count) is not int or not 0 <= count <= self._outputs:
            return
        images = [item for item in response.data if item.url or item.b64_json]
        if count != len(images):
            return
        if self._model in (_V55, _PRO):
            reported = usage.get("input_images", self._references)
            if type(reported) is not int or reported != self._references:
                return
            if images:
                size = images[0].size
                dimensions = image_size_dimensions(size)
                if dimensions is None:
                    return
                width, height = dimensions
                limit = (
                    SEEDREAM_5_5_MAX_OUTPUT_PIXELS
                    if self._model == _V55
                    else SEEDREAM_5_5_2K_MAX_PIXELS
                )
                if not 921_600 <= width * height <= limit or not 1 / 16 <= width / height <= 16:
                    return
                record(self._cost(size, count)[0])
                return
        if count != self._outputs:
            record(self._cost(self._size, count)[0])
