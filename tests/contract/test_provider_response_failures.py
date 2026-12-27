"""A malformed success body may contain partial prompts, media or transcripts."""

import json

import httpx
import pytest

from ark_mcp.providers.base import BaseHttpGateway
from ark_mcp.providers.modelark.client import ModelArkGateway
from ark_mcp.providers.seed_speech.client import SeedSpeechGateway
from ark_mcp.providers.vision_cv.client import VisionCvGateway

_PRIVATE = "private-output"


@pytest.mark.parametrize("gateway", [ModelArkGateway, SeedSpeechGateway, VisionCvGateway])
@pytest.mark.parametrize(
    "body",
    [
        b'{"text":"private-output',
        b'{"error":true,"data":"private-output"}',
        b'{"error":{"code":"Rejected"},"data":"private-output"}',
        json.dumps({"code": {"secret": _PRIVATE}}).encode(),
        b'{"message":"private-output"}',
    ],
)
def test_malformed_success_never_falls_back_to_raw_body(
    gateway: type[BaseHttpGateway], body: bytes
) -> None:
    error = gateway.normalize_error(httpx.Response(200, content=body), "generate_audio")
    assert _PRIVATE not in error.error.model_dump_json()


@pytest.mark.parametrize("gateway", [ModelArkGateway, SeedSpeechGateway])
@pytest.mark.parametrize(
    "body",
    [
        b'{"text":"sensitive',
        b'{"code":{"field":"sensitive"}}',
        b'{"error":{"code":"Unavailable"},"data":"sensitive"}',
        b"https://example.org/result?signature=sensitive",
        b"Bearer sensitive",
        b"Error\nsensitive",
        pytest.param(b"Response " * 200 + b"sensitive", id="oversized-text"),
    ],
)
def test_failure_does_not_render_an_untrusted_body(
    gateway: type[BaseHttpGateway], body: bytes
) -> None:
    error = gateway.normalize_error(httpx.Response(503, content=body), "generate_audio")
    assert "sensitive" not in error.error.model_dump_json()
    assert error.http_status == 503 and error.ambiguous_completion


@pytest.mark.parametrize("gateway", [ModelArkGateway, SeedSpeechGateway])
@pytest.mark.parametrize("field", ["code", "message", "plaintext"])
def test_error_fields_never_echo_request_authentication(
    gateway: type[BaseHttpGateway], field: str, capsys: pytest.CaptureFixture[str]
) -> None:
    marker = "sensitive"
    headers = (
        {"Authorization": f"Bearer {marker}"}
        if gateway is ModelArkGateway
        else {"X-Api-Key": marker}
    )
    request = httpx.Request("POST", "https://example.org", headers=headers)
    diagnostic = {"X-Request-Id": marker, "X-Tt-Logid": marker}
    if field == "plaintext":
        response = httpx.Response(401, request=request, headers=diagnostic, text=marker)
    else:
        body = {"code": "Unauthorized", "message": "Denied", field: marker}
        response = httpx.Response(401, request=request, headers=diagnostic, json=body)
    error = gateway.normalize_error(response, "generate_audio")
    assert marker not in error.error.model_dump_json()
    assert marker not in capsys.readouterr().err
    assert error.http_status == 401 and not error.retryable
    if field == "message":
        assert error.code == "Unauthorized"


@pytest.mark.parametrize("gateway", [ModelArkGateway, SeedSpeechGateway, VisionCvGateway])
@pytest.mark.parametrize(
    "reference",
    [
        "hTTps://storage.example.test/file?signature=private-output",
        r"https:\/\/storage.example.test\/file?signature=private-output",
        "tos://bucket/private-output",
        "data:audio/wav;base64,private-output",
    ],
)
def test_error_fields_do_not_expose_media_references(
    gateway: type[BaseHttpGateway], reference: str, capsys: pytest.CaptureFixture[str]
) -> None:
    response = httpx.Response(
        403,
        headers={"X-Request-Id": reference, "X-Tt-Logid": reference},
        json={"code": 403, "message": f"Media access denied for {reference}"},
    )
    error = gateway.normalize_error(response, "generate_audio")
    assert error.http_status == 403
    assert "Media access denied" in error.message
    assert error.request_id is None
    assert _PRIVATE not in error.error.model_dump_json()
    assert _PRIVATE not in capsys.readouterr().err
