"""Contract tests for the AK/SK-signed ModelArk OpenAPI gateway (asset library)."""

from __future__ import annotations

import json

import httpx
import pytest
import respx

from ark_mcp.domain.errors import ProviderError
from ark_mcp.providers.byteplus_openapi.signing import OpenApiCredentials
from ark_mcp.providers.modelark.openapi import ModelArkOpenApiGateway
from ark_mcp.tools._errors import provider_error_result

BASE = "https://ark-openapi.test.example.com"


def _gateway(token: str = "") -> ModelArkOpenApiGateway:
    return ModelArkOpenApiGateway(
        credentials=OpenApiCredentials(
            "AKLTtest", "secret-test", token
        ),  # pragma: allowlist secret
        region="ap-southeast-1",
        base_url=BASE,
        timeout=5,
        connect_timeout=5,
    )


def _envelope(action: str, *, result: dict | None = None, error: dict | None = None) -> dict:
    metadata: dict = {"RequestId": "req-body-1", "Action": action, "Version": "2024-01-01"}
    if error is not None:
        metadata["Error"] = error
    body: dict = {"ResponseMetadata": metadata}
    if result is not None:
        body["Result"] = result
    return body


@respx.mock
async def test_call_signs_request_and_unwraps_result() -> None:
    route = respx.post(f"{BASE}/").mock(
        return_value=httpx.Response(200, json=_envelope("CreateAsset", result={"Id": "asset-1"}))
    )
    gateway = _gateway(token="sts-token")  # pragma: allowlist secret
    try:
        result = await gateway.call("CreateAsset", {"GroupId": "group-1", "URL": "https://x/a.png"})
    finally:
        await gateway.close()

    assert result == {"Id": "asset-1"}
    request = route.calls.last.request
    assert request.url.params["Action"] == "CreateAsset"
    assert request.url.params["Version"] == "2024-01-01"
    assert request.headers["Authorization"].startswith("HMAC-SHA256 Credential=AKLTtest/")
    assert "/ap-southeast-1/ark/request" in request.headers["Authorization"]
    assert request.headers["X-Security-Token"] == "sts-token"  # pragma: allowlist secret
    assert json.loads(request.content) == {"GroupId": "group-1", "URL": "https://x/a.png"}


@respx.mock
async def test_auth_error_is_not_retryable_and_explains_credentials() -> None:
    respx.post(f"{BASE}/").mock(
        return_value=httpx.Response(
            401,
            json=_envelope(
                "ListAssetGroups",
                error={"CodeN": 100009, "Code": "InvalidAccessKey", "Message": "invalid key"},
            ),
            headers={"X-Tt-Logid": "log-1"},
        )
    )
    gateway = _gateway()
    with pytest.raises(ProviderError) as info:
        await gateway.call("ListAssetGroups", {"Filter": {"GroupType": "AIGC"}})
    await gateway.close()

    error = info.value.error
    assert error.provider == "modelark-openapi"
    assert error.code == "InvalidAccessKey"
    assert error.retryable is False
    assert error.request_id == "req-body-1"
    assert "BYTEPLUS_MODELARK_ACCESS_KEY" in error.message


@respx.mock
async def test_metadata_error_with_http_200_still_raises() -> None:
    respx.post(f"{BASE}/").mock(
        return_value=httpx.Response(
            200,
            json=_envelope(
                "ListAssetGroups",
                error={"Code": "MissingParameter.Filter", "Message": "Filter is required"},
            ),
        )
    )
    gateway = _gateway()
    with pytest.raises(ProviderError) as info:
        await gateway.call("ListAssetGroups", {})
    await gateway.close()
    assert info.value.error.code == "MissingParameter.Filter"


@respx.mock
async def test_create_asset_5xx_is_ambiguous_but_reads_are_retryable() -> None:
    respx.post(f"{BASE}/").mock(return_value=httpx.Response(503, json={}))
    gateway = _gateway()
    with pytest.raises(ProviderError) as create_info:
        await gateway.call("CreateAsset", {})
    with pytest.raises(ProviderError) as get_info:
        await gateway.call("GetAsset", {"Id": "asset-1"})
    await gateway.close()

    assert create_info.value.error.ambiguous_completion is True
    assert create_info.value.error.retryable is False
    assert get_info.value.error.retryable is True
    assert get_info.value.error.ambiguous_completion is False


@pytest.mark.parametrize("action", ["DeleteAsset", "DeleteAssetGroup"])
@respx.mock
async def test_delete_5xx_is_ambiguous(action: str) -> None:
    route = respx.post(f"{BASE}/").mock(return_value=httpx.Response(503, json={}))
    gateway = _gateway()
    try:
        with pytest.raises(ProviderError) as info:
            await gateway.call(action, {"Id": "test-id", "ProjectName": "default"})
    finally:
        await gateway.close()

    assert info.value.error.ambiguous_completion is True
    assert info.value.error.retryable is False
    assert route.call_count == 1
    result = provider_error_result(info.value)
    assert "ambiguous_completion=True" in result.content[0].text
    assert "retryable=False" in result.content[0].text
    assert "inspect the resource" in result.content[0].text


@pytest.mark.parametrize("action", ["CreateAsset", "DeleteAssetGroup", "GetAsset"])
@respx.mock
async def test_response_loss_distinguishes_mutations_from_reads(action: str) -> None:
    route = respx.post(f"{BASE}/").mock(side_effect=httpx.ReadError("response lost"))
    gateway = _gateway()
    try:
        with pytest.raises(ProviderError) as info:
            await gateway.call(action, {"Id": "test-id", "ProjectName": "default"})
    finally:
        await gateway.close()

    mutation = action != "GetAsset"
    assert info.value.error.retryable is not mutation
    assert info.value.error.ambiguous_completion is (True if mutation else None)
    assert route.call_count == 1


@respx.mock
async def test_throttle_code_is_retryable() -> None:
    respx.post(f"{BASE}/").mock(
        return_value=httpx.Response(
            429,
            json=_envelope(
                "CreateAsset", error={"Code": "RequestLimitExceeded", "Message": "slow down"}
            ),
            headers={"Retry-After": "2"},
        )
    )
    gateway = _gateway()
    with pytest.raises(ProviderError) as info:
        await gateway.call("CreateAsset", {})
    await gateway.close()
    assert info.value.error.retryable is True
    assert info.value.error.ambiguous_completion is False
    assert info.value.error.retry_after_seconds == 2.0


@pytest.mark.parametrize("source", ["access", "token", "signature", "media"])
@respx.mock
async def test_openapi_errors_keep_signed_material_out_of_diagnostics(
    source: str, capsys: pytest.CaptureFixture[str]
) -> None:
    def rejected(request: httpx.Request) -> httpx.Response:
        auth = request.headers["Authorization"]
        marker = {
            "access": auth.partition("Credential=")[2].partition("/")[0],
            "token": request.headers["X-Security-Token"],
            "signature": auth.partition("Signature=")[2],
            "media": "https://storage.example.test/private?signature=private-output",
        }[source]
        seen.append(marker)
        body = _envelope("GetAsset", error={"Code": marker, "Message": f"Denied {marker}"})
        body["ResponseMetadata"]["RequestId"] = marker
        return httpx.Response(403, json=body, headers={"X-Tt-Logid": marker})

    seen: list[str] = []
    respx.post(f"{BASE}/").mock(side_effect=rejected)
    gateway = _gateway(token="synthetic-session")
    try:
        with pytest.raises(ProviderError) as caught:
            await gateway.call("GetAsset", {})
    finally:
        await gateway.close()
    error = caught.value
    assert seen and seen[0]
    assert error.http_status == 403 and not error.retryable
    assert error.request_id is None and error.code is None
    assert seen[0] not in error.error.model_dump_json()
    assert seen[0] not in capsys.readouterr().err


@pytest.mark.parametrize(
    "status,body",
    [
        (200, {}),
        (200, {"Result": "unreadable"}),
        (200, {"ResponseMetadata": {"Error": {"unexpected": True}}}),
        (200, {"Result": {}, "ResponseMetadata": {"Action": "GetAsset"}}),
        (200, {"Result": {}, "ResponseMetadata": {"Error": {"Message": {"field": "value"}}}}),
        (200, {"ResponseMetadata": {"RequestId": " "}}),
        (200, {"Result": {"Error": {"Code": "Rejected"}}}),
        (200, _envelope("GetAsset", error={"Code": "Throttling"})),
        (302, _envelope("DeleteAsset", error={"Code": "Throttling"})),
        (302, {"Result": {}}),
    ],
)
@respx.mock
async def test_delete_does_not_confirm_an_unrecognized_response(status: int, body: dict) -> None:
    route = respx.post(f"{BASE}/").respond(status, json=body)
    gateway = _gateway()
    try:
        with pytest.raises(ProviderError) as caught:
            await gateway.call("DeleteAsset", {"Id": "asset-1"})
    finally:
        await gateway.close()
    assert route.call_count == 1
    assert caught.value.ambiguous_completion and not caught.value.safe_to_retry


@pytest.mark.parametrize("action", ["DeleteAssetGroup", "UpdateAsset"])
@respx.mock
async def test_openapi_accepts_metadata_only_acknowledgement(action: str) -> None:
    respx.post(f"{BASE}/").respond(200, json=_envelope(action))
    gateway = _gateway()
    try:
        assert await gateway.call(action, {"Id": "test-id"}) == {}
    finally:
        await gateway.close()


@respx.mock
async def test_verification_errors_cannot_echo_the_submitted_token(
    capsys: pytest.CaptureFixture[str],
) -> None:
    marker = "private-session-marker"
    action = "GetVisualValidateResult"
    body = _envelope(action, error={"Code": marker, "Message": f"Unknown {marker}"})
    body["ResponseMetadata"]["RequestId"] = marker
    respx.post(f"{BASE}/").respond(404, json=body, headers={"X-Tt-Logid": marker})
    gateway = _gateway()
    try:
        with pytest.raises(ProviderError) as caught:
            await gateway.call(action, {"BytedToken": marker})
    finally:
        await gateway.close()
    assert caught.value.http_status == 404
    assert marker not in caught.value.error.model_dump_json()
    assert marker not in capsys.readouterr().err
