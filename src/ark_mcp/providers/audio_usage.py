"""Optional duration metadata must not invalidate a completed provider result."""

from typing import Annotated

from pydantic import Field, ValidatorFunctionWrapHandler, WrapValidator


def _optional_duration(value: object, validate: ValidatorFunctionWrapHandler) -> object:
    # Numeric strings occur in ASR additions. Never interpret a boolean as 1 ms.
    if isinstance(value, bool):
        return None
    try:
        return validate(value)
    except (ValueError, OverflowError):
        return None


DurationMs = Annotated[int | None, Field(ge=0, le=2**53), WrapValidator(_optional_duration)]
DurationSeconds = Annotated[
    float | None, Field(ge=0, allow_inf_nan=False), WrapValidator(_optional_duration)
]
