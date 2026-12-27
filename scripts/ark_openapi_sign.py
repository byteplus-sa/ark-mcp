#!/usr/bin/env python3
"""ModelArk OpenAPI helper for plans/PLAN_MODELARK_ASSET_LIBRARY.md.

Usage: python3 scripts/ark_openapi_sign.py <Action> ['<json body>' | -]
Use "-" for private JSON on stdin. Successful calls emit the response JSON,
which may contain temporary URLs. Send it only to a private destination.
Credentials come from BYTEPLUS_MODELARK_ACCESS_KEY, BYTEPLUS_MODELARK_SECRET_KEY
and optionally BYTEPLUS_MODELARK_SESSION_TOKEN.
HTTPS_PROXY supports HTTP CONNECT proxies. NO_PROXY excludes matching hosts.
"""

import json
import os
import re
import sys
import time
from datetime import UTC, datetime
from http.client import HTTPException
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from urllib.request import (
    HTTPSHandler,
    OpenerDirector,
    ProxyHandler,
    Request,
    getproxies_environment,
    proxy_bypass,
)

if TYPE_CHECKING:
    from ark_mcp.providers.byteplus_openapi import signing
else:
    # Import the pure signer without running ark_mcp's SDK-dependent initializers.
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src/ark_mcp/providers"))
    from byteplus_openapi import signing

    sys.path.pop(0)

HOST = os.environ.get("ARK_OPENAPI_HOST", "ark.ap-southeast-1.byteplusapi.com")
REGION = os.environ.get("ARK_OPENAPI_REGION", "ap-southeast-1")


def _transport() -> OpenerDirector:
    # Install only HTTPS and optional CONNECT. Never follow redirects carrying
    # a signed request, or downgrade a TLS proxy to a plaintext CONNECT.
    opener = OpenerDirector()
    opener.add_handler(HTTPSHandler())
    proxies = getproxies_environment()
    proxy = proxies.get("https") or proxies.get("all")
    if proxy and not proxy_bypass(HOST):
        parsed = urlsplit(proxy if "://" in proxy else f"http://{proxy}")
        if (
            parsed.scheme != "http"
            or not parsed.hostname
            or parsed.path not in ("", "/")
            or parsed.query
            or parsed.fragment
        ):
            raise SystemExit("Unsupported proxy. Use an HTTP CONNECT proxy for HTTPS requests.")
        address = parsed.netloc if parsed.port is not None else f"{parsed.netloc}:80"
        opener.add_handler(ProxyHandler({"https": f"http://{address}"}))
    return opener


def request(action: str, body: dict[str, Any]) -> dict[str, Any]:
    credentials = signing.OpenApiCredentials(
        os.environ["BYTEPLUS_MODELARK_ACCESS_KEY"],
        os.environ["BYTEPLUS_MODELARK_SECRET_KEY"],
        os.environ.get("BYTEPLUS_MODELARK_SESSION_TOKEN", ""),
    )
    if not credentials.access_key_id.strip() or not credentials.secret_access_key.strip():
        raise ValueError
    payload = json.dumps(body, separators=(",", ":"), allow_nan=False).encode()
    query = {"Action": action, "Version": "2024-01-01"}
    headers = signing.sign_request(
        credentials=credentials,
        method="POST",
        host=HOST,
        query=query,
        payload=payload,
        region=REGION,
        service="ark",
        now=datetime.now(UTC),
    )
    # Keep credentials, signed headers and private JSON out of child processes.
    url = f"https://{HOST}/?{signing.canonical_query_string(query)}"
    with _transport().open(Request(url, data=payload, headers=headers), timeout=30) as response:
        if not 200 <= response.status < 300:
            raise ValueError
        data = json.load(response)
    if not isinstance(data, dict) or "Error" in data:
        raise ValueError
    if "Result" not in data and set(data) != {"ResponseMetadata"}:
        raise ValueError
    metadata = data.get("ResponseMetadata", {})
    if not isinstance(metadata, dict) or metadata.get("Error") is not None:
        raise ValueError
    result = data.get("Result")
    # GetAsset can return a terminal failure with HTTP 200.
    if (
        isinstance(result, dict)
        and result.get("Error")
        and (action != "GetAsset" or result.get("Status") != "Failed")
    ):
        raise ValueError
    # Even a success envelope can contain reflected authorization headers.
    rendered = json.dumps(data, allow_nan=False)
    for secret in (
        credentials.access_key_id,
        credentials.secret_access_key,
        credentials.session_token,
    ):
        if secret and json.dumps(secret)[1:-1] in rendered:
            raise ValueError
    return data


def probe(url: str, group_name: str) -> None:
    """Create one AIGC group and image. Never save responses or delete resources."""
    parsed = urlsplit(url)
    if parsed.scheme != "https" or not parsed.hostname or parsed.username is not None:
        raise ValueError
    project = os.environ.get("BYTEPLUS_MODELARK_PROJECT_NAME") or "default"

    def call(action: str, **fields: Any) -> dict[str, Any]:
        print(action, flush=True)
        result = request(action, {"ProjectName": project, **fields}).get("Result")
        if not isinstance(result, dict):
            raise ValueError
        return result

    def identifier(result: dict[str, Any]) -> str:
        value = result.get("Id")
        if not isinstance(value, str) or not re.fullmatch(
            r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", value
        ):
            raise ValueError
        return value

    page = call("ListAssetGroups", Filter={"GroupType": "AIGC"}, MaxResults=1)
    token = page.get("NextToken")
    if not isinstance(page.get("Items"), list) or (
        token is not None and not isinstance(token, str)
    ):
        raise ValueError
    for item in page["Items"]:
        if not isinstance(item, dict):
            raise ValueError
        identifier(item)
    group_id = identifier(
        call(
            "CreateAssetGroup",
            Name=group_name,
            GroupType="AIGC",
            Description="ark-mcp asset library probe (synthetic character)",
        )
    )
    print(f"group: {group_id}")
    asset_id = identifier(
        call("CreateAsset", GroupId=group_id, URL=url, AssetType="Image", Name="probe-image")
    )
    print(f"asset: {asset_id}")
    for attempt in range(36):
        if attempt:
            time.sleep(5)
        asset = call("GetAsset", Id=asset_id)
        if asset.get("Id", asset_id) != asset_id or asset.get("GroupId", group_id) != group_id:
            raise ValueError
        status = asset.get("Status")
        if status in ("Active", "Failed"):
            print(
                f"RESULT group={group_id} asset={asset_id} status={status} uri=asset://{asset_id}"
            )
            if status == "Failed":
                raise SystemExit(1)
            return
        if status != "Processing":
            raise ValueError
    raise SystemExit("Asset was still processing after 36 polls.")


def main() -> None:
    if len(sys.argv) not in (2, 3):
        raise SystemExit("Usage: ark_openapi_sign.py <Action> [<json body> | -]")
    try:
        action = sys.argv[1]
        if action == "--asset-probe":
            url, group_name = sys.stdin.read().split("\0", 1)
            probe(url, group_name)
            return
        body = sys.argv[2] if len(sys.argv) == 3 else "{}"
        data = json.loads(sys.stdin.read() if body == "-" else body)
        if not isinstance(data, dict):
            raise ValueError
        response = request(action, data)
        result = response.get("Result")
        if action == "GetAsset" and isinstance(result, dict) and result.get("Status") == "Failed":
            raise SystemExit("Asset processing failed.")
        print(json.dumps(response, allow_nan=False))
    except (KeyError, ValueError, OSError, HTTPException, RecursionError):
        # Provider bodies and transport exceptions can contain signed request data.
        raise SystemExit(
            "OpenAPI call failed. Check configuration and verify any creation before retrying."
        ) from None


if __name__ == "__main__":
    main()
