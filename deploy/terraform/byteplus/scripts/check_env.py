"""Validate private host configuration without executing or printing its values."""

from __future__ import annotations

import math
import os
import re
import stat
import sys
from pathlib import Path

PRODUCT_KEYS = (
    "BYTEPLUS_MODELARK_API_KEY",
    "BYTEPLUS_SEED_SPEECH_API_KEY",
    "BYTEPLUS_CV_API_KEY",
)


def require_private_directory(path: Path, expected_uid: int) -> None:
    metadata = path.lstat()
    if (
        not stat.S_ISDIR(metadata.st_mode)
        or metadata.st_uid != expected_uid
        or stat.S_IMODE(metadata.st_mode) != 0o700
    ):
        raise ValueError("Expected a root-owned directory with mode 0700.")


def open_private(path: Path, expected_uid: int, limit: int, *, single_link: bool = False) -> int:
    descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    try:
        metadata = os.fstat(descriptor)
        if (
            not stat.S_ISREG(metadata.st_mode)
            or stat.S_IMODE(metadata.st_mode) != 0o600
            or metadata.st_uid != expected_uid
            or metadata.st_size > limit
            or (single_link and metadata.st_nlink != 1)
        ):
            raise ValueError("Expected a bounded root-owned regular file with mode 0600.")
    except BaseException:
        os.close(descriptor)
        raise
    return descriptor


def read_private(
    path: Path, expected_uid: int, limit: int = 65536, *, single_link: bool = False
) -> bytes:
    with os.fdopen(
        open_private(path, expected_uid, limit, single_link=single_link), "rb"
    ) as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("Private input exceeds its maximum size.")
    return data


def load_environment(path: Path, *, expected_uid: int = 0) -> dict[str, str]:
    with os.fdopen(open_private(path, expected_uid, 65536), encoding="utf-8") as stream:
        values: dict[str, str] = {}
        for line in stream:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            key, separator, value = line.partition("=")
            if not separator or not re.fullmatch(r"[A-Z][A-Z0-9_]*", key):
                raise ValueError("Use one KEY=value assignment per line.")
            if key in values:
                raise ValueError(f"Duplicate setting: {key}.")
            value = value.strip()
            if len(value) >= 2 and value[0] in "\"'" and value[-1] == value[0]:
                value = value[1:-1]
            if any(character in value for character in "$`"):
                raise ValueError(f"{key} must be a literal value without interpolation.")
            values[key] = value
    return values


def validate_authentication(values: dict[str, str]) -> None:
    if (values.get("MCP_AUTH_MODE") or "api_key") != "api_key":
        raise ValueError("Hosted MCP_AUTH_MODE must be api_key.")
    if not re.fullmatch(r"[a-f0-9]{64}", values.get("MCP_API_KEY_SHA256", "")):
        raise ValueError("MCP_API_KEY_SHA256 must be a lowercase SHA-256 hex digest.")


def validate_environment(values: dict[str, str]) -> None:
    host = values.get("MCP_PUBLIC_HOST", "")
    if not re.fullmatch(r"([a-z0-9]([a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}", host):
        raise ValueError("MCP_PUBLIC_HOST must be a DNS hostname.")
    if host == "example.com" or host.endswith(".example.com"):
        raise ValueError("Replace the example MCP_PUBLIC_HOST.")
    validate_authentication(values)
    if not re.fullmatch(r"[a-fA-F0-9]{64}", values.get("REDIS_PASSWORD", "")):
        raise ValueError("REDIS_PASSWORD must be 64 hex characters generated on the host.")
    if len(values.get("FASTMCP_TASKS_ENCRYPTION_KEY", "")) < 32:
        raise ValueError("FASTMCP_TASKS_ENCRYPTION_KEY must contain at least 32 random characters.")
    for key in (
        "DAILY_BUDGET_USD",
        "RATE_LIMIT_RPM",
        "RATE_LIMIT_BURST",
        "PROVIDER_MAX_CONCURRENCY",
        "PRINCIPAL_MAX_CONCURRENCY",
        "ARTIFACT_TTL_SECONDS",
    ):
        raw = values.get(key, "").strip()
        if key == "ARTIFACT_TTL_SECONDS" and not values.get(key):
            continue  # The runtime supplies the default when no TTL is configured.
        try:
            number = float(raw)
        except ValueError:
            raise ValueError(f"{key} must be positive.") from None
        if not raw.isascii() or not math.isfinite(number) or number <= 0:
            raise ValueError(f"{key} must be positive.")
        # Check the literal too. Float conversion can round away a fractional
        # part and accepts exponents that the server's integer fields reject.
        if key != "DAILY_BUDGET_USD" and not re.fullmatch(r"\+?[0-9](?:_?[0-9])*(?:\.0+)?", raw):
            raise ValueError(f"{key} must be a positive integer.")
    if not any(values.get(key) for key in PRODUCT_KEYS):
        raise ValueError("Configure at least one BytePlus product API key.")


def main() -> int:
    if len(sys.argv) != 2:
        print("Usage: check_env.py /path/to/private/.env", file=sys.stderr)
        return 2
    try:
        validate_environment(load_environment(Path(sys.argv[1])))
    except (OSError, UnicodeError, ValueError) as error:
        message = str(error) if type(error) is ValueError else "Cannot read the private .env file."
        print(message, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
