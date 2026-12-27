"""Contract tests for the BytePlus Vision AI OmniHuman 2.0 adapter.

All responses are sanitized fixtures. No real provider request is made.
"""

from __future__ import annotations

import json
import secrets
from datetime import UTC, datetime
from itertools import product

import httpx
import pytest
import respx
from pydantic import ValidationError

from ark_mcp.config.env import Settings, use_settings
from ark_mcp.domain.errors import ProviderError
from ark_mcp.providers.byteplus_openapi.signing import OpenApiCredentials, sign_request
from ark_mcp.providers.vision_cv.client import VisionCvGateway
from ark_mcp.providers.vision_cv.omnihuman import OmniHumanService
from ark_mcp.providers.vision_cv.schemas import OmniHumanSubmitRequest

BASE_URL = "https://openapi.cv.example.com"
SUBMIT = f"{BASE_URL}/api/common/v3/submit_task_v2"
GET_RESULT = f"{BASE_URL}/api/common/v3/get_result_v2"
CANCEL = f"{BASE_URL}/api/common/v3/cancel_task"
REQ_KEY = "realman_avatar_picture_omni20_cv"
API_KEY = "test-cv-key"  # pragma: allowlist secret
SIGNED_BASE = "https://cv.byteplusapi.com/"
CV_ACCESS, CV_SECRET, CV_SESSION = "test-vision-access", "test-vision-secret", "test-vision-sts"


@pytest.fixture
def service() -> OmniHumanService:
    return OmniHumanService(
        gateway=VisionCvGateway(
            api_key=API_KEY, base_url=BASE_URL, timeout=10.0, connect_timeout=5.0
        )
    )


def submit_request(**overrides: object) -> OmniHumanSubmitRequest:
    fields: dict[str, object] = {
        "image_url": "https://media.example.com/face.png",
        "audio_url": "https://media.example.com/voice.mp3",
    }
    fields.update(overrides)
    return OmniHumanSubmitRequest.model_validate(fields)


def envelope(code: int = 10000, message: str = "Success", data: object = None) -> dict[str, object]:
    return {
        "code": code,
        "data": data,
        "message": message,
        "request_id": "req-1",
        "status": code,
        "time_elapsed": "10ms",
    }


def signed_settings(session: str = CV_SESSION) -> Settings:
    return Settings(
        _env_file=None,
        BYTEPLUS_OMNIHUMAN_ENABLED=True,
        BYTEPLUS_CV_ACCESS_KEY=CV_ACCESS,
        BYTEPLUS_CV_SECRET_KEY=CV_SECRET,
        BYTEPLUS_CV_SESSION_TOKEN=session,
        BYTEPLUS_CV_BASE_URL=BASE_URL,
    )


class TestVisionAuthentication:
    def test_every_credential_combination_is_unambiguous_and_service_specific(self) -> None:
        for bearer, access, secret, session in product(
            ("", API_KEY), ("", CV_ACCESS), ("", CV_SECRET), ("", CV_SESSION)
        ):
            fields = {
                "BYTEPLUS_CV_API_KEY": bearer,
                "BYTEPLUS_CV_ACCESS_KEY": access,
                "BYTEPLUS_CV_SECRET_KEY": secret,
                "BYTEPLUS_CV_SESSION_TOKEN": session,
                "BYTEPLUS_MODELARK_ACCESS_KEY": "unrelated-ak",
                "BYTEPLUS_MODELARK_SECRET_KEY": secrets.token_hex(16),
            }
            if any((access, secret, session)) and (bearer or not (access and secret)):
                with pytest.raises(ValidationError) as exc:
                    Settings(_env_file=None, **fields)
                assert all(value not in str(exc.value) for value in fields.values() if value)
                continue
            for enabled in (True, False):
                settings = Settings(_env_file=None, BYTEPLUS_OMNIHUMAN_ENABLED=enabled, **fields)
                assert settings.has_omnihuman is (enabled and bool(bearer or (access and secret)))
                if access:
                    assert all(
                        value not in repr(settings) for value in (access, secret, session) if value
                    )
                    if not enabled:
                        with use_settings(settings), pytest.raises(ValueError):
                            VisionCvGateway()

    @pytest.mark.parametrize("session", [" ", "sts\nOther: value", "bad\x00token", "é"])
    def test_rejects_unsafe_session_headers(self, session: str) -> None:
        with pytest.raises(ValidationError):
            signed_settings(session)

    @respx.mock
    @pytest.mark.parametrize("session", ["", CV_SESSION])
    async def test_signs_exact_bytes_once_per_action_on_the_official_host(
        self, session: str
    ) -> None:
        with use_settings(signed_settings(session)):
            service = OmniHumanService(
                gateway=VisionCvGateway(base_url="https://override.example.com")
            )
        route = respx.post(SIGNED_BASE).mock(
            side_effect=[
                httpx.Response(200, json=envelope(data={"task_id": "t-1"})),
                httpx.Response(200, json=envelope(data={"status": "generating"})),
                httpx.Response(400, json=envelope(code=50217)),
            ]
        )
        request = submit_request(prompt="A wave — then a smile")
        try:
            submission = await service.create(request)
            assert submission.task_id == "t-1"
            assert (await service.get(submission.task_id)).status == "running"
            assert (await service.cancel(submission.task_id)).canceled is False
        finally:
            await service.close()

        lookup = {"req_key": REQ_KEY, "task_id": submission.task_id}
        actions = [
            ("CVSync2AsyncSubmitTask", request.to_payload(REQ_KEY)),
            ("CVSync2AsyncGetResult", lookup),
            ("CVCancelTask", lookup),
        ]
        for call, (action, body) in zip(route.calls, actions, strict=True):
            sent = call.request
            assert sent.url == httpx.URL(f"{SIGNED_BASE}?Action={action}&Version=2024-06-06")
            assert json.loads(sent.content) == body
            expected = sign_request(
                credentials=OpenApiCredentials(CV_ACCESS, CV_SECRET, session),
                method="POST",
                host="cv.byteplusapi.com",
                query=dict(sent.url.params),
                payload=sent.content,
                region="ap-singapore-1",
                service="cv",
                now=datetime.strptime(sent.headers["X-Date"], "%Y%m%dT%H%M%SZ").replace(tzinfo=UTC),
            )
            assert all(sent.headers[name] == value for name, value in expected.items())
            assert ("X-Security-Token" in sent.headers) is bool(session)

    @respx.mock
    @pytest.mark.parametrize("status", [200, 307, 401, 502])
    async def test_no_mutation_replay_or_credential_echo(
        self, status: int, capsys: pytest.CaptureFixture[str]
    ) -> None:
        with use_settings(signed_settings()):
            service = OmniHumanService()
        body = {
            **envelope(code=50400, message=f"Denied: {CV_ACCESS} {CV_SESSION}"),
            "request_id": CV_SECRET,
        }
        route = respx.post(SIGNED_BASE).mock(
            return_value=httpx.Response(
                status,
                headers={"Location": BASE_URL, "x-tt-logid": CV_SESSION},
                content=json.dumps(body).encode()
                if status == 401
                else f"<html>{CV_SESSION}".encode(),
            )
        )
        try:
            with pytest.raises(ProviderError) as exc:
                await service.create(submit_request())
        finally:
            await service.close()
        error = exc.value.error
        assert route.call_count == 1
        assert error.retryable is False
        assert error.ambiguous_completion is (status != 401)
        assert error.code == {401: "50400", 502: "HTTP_502"}.get(status, "INVALID_RESPONSE")
        diagnostics = error.model_dump_json() + capsys.readouterr().err
        assert all(key not in diagnostics for key in (CV_ACCESS, CV_SECRET, CV_SESSION))

    @respx.mock
    async def test_signed_poll_keeps_terminal_rejection_without_echoing_raw_body(self) -> None:
        with use_settings(signed_settings()):
            service = OmniHumanService()
        body = envelope(code=50501, message=NESTED_INVALID_AUDIO)
        body["request_id"] = "https://media.example.com/?sig=untrusted"
        respx.post(SIGNED_BASE).respond(500, json=body, headers={"x-tt-logid": "request-7"})
        try:
            result = await service.get("t-1")
        finally:
            await service.close()
        assert result.status == "failed"
        assert result.request_id == "request-7"
        assert "HTTP 400" in (result.error_message or "")
        assert "gateway_code" not in result.model_dump_json()

    @pytest.mark.parametrize("field", ["request_id", "log_id", "task_id", "video_url"])
    @respx.mock
    async def test_signed_reply_cannot_echo_request_signature(
        self, field: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        def echo(request: httpx.Request) -> httpx.Response:
            signature = request.headers["Authorization"].partition("Signature=")[2]
            if field == "task_id":
                return httpx.Response(200, json=envelope(data={"task_id": signature}))
            if field == "video_url":
                data = {"status": "done", "video_url": f"https://out.example.com/v?sig={signature}"}
                return httpx.Response(200, json=envelope(data=data))
            body = envelope(code=50400, message=signature)
            body["request_id"] = signature if field == "request_id" else None
            headers = {"X-Tt-Logid": signature} if field == "log_id" else {}
            return httpx.Response(401, json=body, headers=headers)

        route = respx.post(SIGNED_BASE).mock(side_effect=echo)
        with use_settings(signed_settings()):
            service = OmniHumanService()
        try:
            with pytest.raises(ProviderError) as caught:
                if field == "task_id":
                    await service.create(submit_request())
                else:
                    await service.get("t-1")
        finally:
            await service.close()
        error = caught.value.error
        assert route.call_count == 1 and not error.retryable
        assert error.ambiguous_completion is (field == "task_id")
        assert error.code == ("50400" if field in {"request_id", "log_id"} else "INVALID_RESPONSE")
        signature = route.calls.last.request.headers["Authorization"].partition("Signature=")[2]
        assert signature and signature not in error.model_dump_json() + capsys.readouterr().err

    def test_gateway_normalization_filters_bearer_echoes(self) -> None:
        request = httpx.Request("POST", SUBMIT, headers={"Authorization": f"Bearer {API_KEY}"})
        body = envelope(code=50400, message=f"Rejected {API_KEY}")
        body["request_id"] = API_KEY
        response = httpx.Response(401, request=request, json=body, headers={"X-Tt-Logid": API_KEY})
        error = VisionCvGateway.normalize_error(response, "omnihuman_create_task")
        assert error.code == "50400"
        assert API_KEY not in error.error.model_dump_json()

    @respx.mock
    async def test_bearer_denial_never_switches_credentials(
        self, service: OmniHumanService
    ) -> None:
        route = respx.post(SUBMIT).respond(
            401, json=envelope(code=50400, message=f"Bearer {API_KEY}")
        )
        with pytest.raises(ProviderError) as exc:
            await service.create(submit_request())
        assert exc.value.error.code == "50400"
        assert API_KEY not in exc.value.error.message
        assert route.call_count == 1

    @respx.mock
    async def test_echoed_media_link_is_not_a_task_id(self, service: OmniHumanService) -> None:
        url = "https://media.example.com/video?sig=private-output"
        respx.post(SUBMIT).respond(200, json=envelope(data={"task_id": url}))
        with pytest.raises(ProviderError) as caught:
            await service.create(submit_request())
        assert caught.value.ambiguous_completion and not caught.value.safe_to_retry
        assert "private-output" not in caught.value.error.model_dump_json()


class TestSubmit:
    @respx.mock
    async def test_sends_exact_path_headers_and_body(
        self, service: OmniHumanService, capsys: pytest.CaptureFixture[str]
    ) -> None:
        route = respx.post(SUBMIT).mock(
            return_value=httpx.Response(200, json=envelope(data={"task_id": "t-1"}))
        )

        submission = await service.create(
            submit_request(prompt="She waves", enable_watermark=False)
        )

        sent = route.calls.last.request
        assert sent.headers["Authorization"] == f"Bearer {API_KEY}"
        assert sent.headers["Content-Type"] == "application/json"
        assert json.loads(sent.content) == {
            "req_key": REQ_KEY,
            "prompt": "She waves",
            "audio_url": "https://media.example.com/voice.mp3",
            "image_urls": ["https://media.example.com/face.png"],
            "enable_watermark": False,
        }
        assert submission.task_id == "t-1"
        assert submission.request_id == "req-1"
        assert API_KEY not in capsys.readouterr().err

    @respx.mock
    async def test_omits_prompt_when_absent(self, service: OmniHumanService) -> None:
        route = respx.post(SUBMIT).mock(
            return_value=httpx.Response(200, json=envelope(data={"task_id": "t-1"}))
        )

        await service.create(submit_request())

        body = json.loads(route.calls.last.request.content)
        assert "prompt" not in body
        assert body["enable_watermark"] is True

    @respx.mock
    async def test_business_error_with_http_200_raises(self, service: OmniHumanService) -> None:
        respx.post(SUBMIT).mock(
            return_value=httpx.Response(
                200, json=envelope(code=50215, message="Input invalid for this service.")
            )
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.create(submit_request())

        error = exc_info.value.error
        assert error.provider == "byteplus-vision-cv"
        assert error.code == "50215"
        assert error.request_id == "req-1"
        assert error.retryable is False
        assert "Input invalid" in error.message

    @respx.mock
    @pytest.mark.parametrize("code", [50429, 50430])
    async def test_rate_limit_codes_are_retryable(
        self, service: OmniHumanService, code: int
    ) -> None:
        respx.post(SUBMIT).mock(
            return_value=httpx.Response(429, json=envelope(code=code, message="limit"))
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.create(submit_request())

        assert exc_info.value.error.retryable is True
        assert exc_info.value.error.ambiguous_completion is not True

    @respx.mock
    async def test_content_filter_is_not_retryable(self, service: OmniHumanService) -> None:
        respx.post(SUBMIT).mock(
            return_value=httpx.Response(
                500, json=envelope(code=50510, message="Algovproxy Risk Error")
            )
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.create(submit_request())

        error = exc_info.value.error
        assert error.code == "50510"
        assert error.retryable is False
        assert error.ambiguous_completion is False

    @respx.mock
    @pytest.mark.parametrize("code", [50500, 50501])
    async def test_internal_error_on_submit_is_ambiguous_and_not_retryable(
        self, service: OmniHumanService, code: int
    ) -> None:
        respx.post(SUBMIT).mock(
            return_value=httpx.Response(500, json=envelope(code=code, message="Internal Error"))
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.create(submit_request())

        assert exc_info.value.error.retryable is False
        assert exc_info.value.error.ambiguous_completion is True

    @respx.mock
    async def test_timeout_is_ambiguous(self, service: OmniHumanService) -> None:
        respx.post(SUBMIT).mock(side_effect=httpx.ReadTimeout("slow"))

        with pytest.raises(ProviderError) as exc_info:
            await service.create(submit_request())

        error = exc_info.value.error
        assert error.code == "TIMEOUT"
        assert error.ambiguous_completion is True
        assert error.retryable is False

    @respx.mock
    async def test_missing_task_id_raises_invalid_response(self, service: OmniHumanService) -> None:
        respx.post(SUBMIT).mock(return_value=httpx.Response(200, json=envelope(data={})))

        with pytest.raises(ProviderError) as exc_info:
            await service.create(submit_request())

        assert exc_info.value.error.code == "INVALID_RESPONSE"
        assert exc_info.value.error.ambiguous_completion is True

    @respx.mock
    async def test_non_json_success_raises_invalid_response(
        self, service: OmniHumanService
    ) -> None:
        respx.post(SUBMIT).mock(return_value=httpx.Response(200, text="<html>"))

        with pytest.raises(ProviderError) as exc_info:
            await service.create(submit_request())

        assert exc_info.value.error.code == "INVALID_RESPONSE"

    @respx.mock
    async def test_error_message_redacts_urls(self, service: OmniHumanService) -> None:
        respx.post(SUBMIT).mock(
            return_value=httpx.Response(
                200,
                json=envelope(code=50215, message="bad https://media.example.com/face.png?sig=x"),
            )
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.create(submit_request())

        assert "media.example.com" not in exc_info.value.error.message
        assert "[REDACTED_URL]" in exc_info.value.error.message

    @respx.mock
    async def test_error_message_drops_echoed_response_body_and_is_bounded(
        self, service: OmniHumanService
    ) -> None:
        echoed = (
            "Download Url Error.: download image url failed: wrong status code: 404, "
            "body: <!doctype html><html><body>" + "x" * 5000 + "</body></html>"
        )
        respx.post(SUBMIT).mock(
            return_value=httpx.Response(400, json=envelope(code=50220, message=echoed))
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.create(submit_request())

        message = exc_info.value.error.message
        assert "<html>" not in message
        assert "xxxx" not in message
        assert message.startswith("Download Url Error.: download image url failed")
        assert len(message) <= 600

    @respx.mock
    async def test_long_plain_message_is_truncated(self, service: OmniHumanService) -> None:
        respx.post(SUBMIT).mock(
            return_value=httpx.Response(200, json=envelope(code=50215, message="y" * 1000))
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.create(submit_request())

        assert len(exc_info.value.error.message) <= 600


NESTED_INVALID_AUDIO = (
    'Internal RPC Error: : [{"gateway_code":10001,"gateway_msg":"RPC Internal Error",'
    '"req_key":"avatar_far2_create_video","algo_code":10001,"algo_msg":"Ark API POST '
    '/contents/generations/tasks failed with HTTP 400: {\\"error\\":{\\"code\\":'
    '\\"InvalidParameter\\",\\"message\\":\\"The parameter `content[2]` specified in the '
    "request is not valid: the parameter audio duration (seconds) specified in the request must "
    "be greater than or equal to 4 for model dreamina-seedance-2-0-mini in r2v. Request id: "
    '0217921124561908\\",\\"param\\":\\"content[2]\\",\\"type\\":\\"BadRequest\\"}}"}]'
)
NESTED_INTERNAL_SERVER_ERROR = (
    'Internal RPC Error: : [{"algo_msg":"Ark API POST /contents/generations/tasks failed with '
    'HTTP 503: {\\"error\\":{\\"code\\":\\"ServiceUnavailable\\",'
    '\\"message\\":\\"try later\\"}}"}]'
)


class TestNestedProviderFailures:
    """The provider reports processing failures as HTTP 500 / 50501 wrapping an inner error."""

    @respx.mock
    async def test_get_reports_inner_rejection_as_a_failed_task_with_the_real_reason(
        self, service: OmniHumanService
    ) -> None:
        respx.post(GET_RESULT).mock(
            return_value=httpx.Response(
                500, json=envelope(code=50501, message=NESTED_INVALID_AUDIO)
            )
        )

        result = await service.get("t-1")

        assert result.status == "failed"
        assert result.error_code == "InvalidParameter"
        assert result.error_message is not None
        assert "audio duration" in result.error_message
        assert "greater than or equal to 4" in result.error_message
        assert "gateway_code" not in result.error_message
        assert len(result.error_message) <= 600

    @respx.mock
    async def test_get_failed_result_also_applies_to_http_200_envelopes(
        self, service: OmniHumanService
    ) -> None:
        respx.post(GET_RESULT).mock(
            return_value=httpx.Response(
                200,
                json=envelope(code=50501, message=NESTED_INVALID_AUDIO, data={"status": "done"}),
            )
        )

        result = await service.get("t-1")

        assert result.status == "failed"
        assert "greater than or equal to 4" in (result.error_message or "")

    @respx.mock
    async def test_get_still_raises_retryable_for_a_genuine_internal_error(
        self, service: OmniHumanService
    ) -> None:
        respx.post(GET_RESULT).mock(
            return_value=httpx.Response(
                500, json=envelope(code=50501, message="Internal RPC Error")
            )
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.get("t-1")

        assert exc_info.value.error.retryable is True

    @respx.mock
    async def test_get_still_raises_retryable_when_the_inner_error_is_a_server_error(
        self, service: OmniHumanService
    ) -> None:
        respx.post(GET_RESULT).mock(
            return_value=httpx.Response(
                500, json=envelope(code=50501, message=NESTED_INTERNAL_SERVER_ERROR)
            )
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.get("t-1")

        assert exc_info.value.error.retryable is True

    @respx.mock
    async def test_submit_inner_rejection_is_not_retryable_nor_ambiguous_and_keeps_the_reason(
        self, service: OmniHumanService
    ) -> None:
        respx.post(SUBMIT).mock(
            return_value=httpx.Response(
                500, json=envelope(code=50501, message=NESTED_INVALID_AUDIO)
            )
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.create(submit_request())

        error = exc_info.value.error
        assert error.retryable is False
        assert error.ambiguous_completion is False
        assert "greater than or equal to 4" in error.message
        assert error.message.startswith("InvalidParameter")

    @respx.mock
    async def test_long_unrecognised_messages_keep_their_diagnostic_tail_within_the_bound(
        self, service: OmniHumanService
    ) -> None:
        message = "Algorithm failure: " + "step ok; " * 40 + "ROOT CAUSE: bitrate unsupported"
        respx.post(SUBMIT).mock(
            return_value=httpx.Response(200, json=envelope(code=50215, message=message))
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.create(submit_request())

        assert "ROOT CAUSE: bitrate unsupported" in exc_info.value.error.message


class TestSubmitRequestValidation:
    def test_rejects_non_https_media(self) -> None:
        with pytest.raises(ValidationError):
            submit_request(image_url="http://media.example.com/face.png")
        with pytest.raises(ValidationError):
            submit_request(audio_url="file:///tmp/voice.mp3")

    def test_blank_prompt_becomes_none(self) -> None:
        assert submit_request(prompt="   ").prompt is None

    def test_overlong_prompt_rejected(self) -> None:
        with pytest.raises(ValidationError):
            submit_request(prompt="x" * 2001)


class TestGet:
    @respx.mock
    @pytest.mark.parametrize(
        ("provider_status", "expected"),
        [
            ("in_queue", "queued"),
            ("generating", "running"),
            ("not_found", "not_found"),
            ("expired", "expired"),
            ("canceled", "canceled"),
        ],
    )
    async def test_non_terminal_and_terminal_status_mapping(
        self, service: OmniHumanService, provider_status: str, expected: str
    ) -> None:
        route = respx.post(GET_RESULT).mock(
            return_value=httpx.Response(200, json=envelope(data={"status": provider_status}))
        )

        result = await service.get("t-1")

        assert json.loads(route.calls.last.request.content) == {
            "req_key": REQ_KEY,
            "task_id": "t-1",
        }
        assert result.status == expected
        assert result.video_url is None

    @respx.mock
    async def test_done_returns_video_url_and_expiry(self, service: OmniHumanService) -> None:
        respx.post(GET_RESULT).mock(
            return_value=httpx.Response(
                200,
                json=envelope(
                    data={"status": "done", "video_url": "https://out.example.com/v.mp4"}
                ),
            )
        )

        result = await service.get("t-1")

        assert result.status == "succeeded"
        assert str(result.video_url) == "https://out.example.com/v.mp4"
        assert result.video_url_expires_at is not None

    @respx.mock
    async def test_done_without_video_url_is_invalid_response(
        self, service: OmniHumanService
    ) -> None:
        respx.post(GET_RESULT).mock(
            return_value=httpx.Response(200, json=envelope(data={"status": "done"}))
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.get("t-1")

        assert exc_info.value.error.code == "INVALID_RESPONSE"

    @respx.mock
    @pytest.mark.parametrize(
        "url",
        [
            "file:///output",
            "http://out.example.com/video",
            "https:///video",
            "https://user@out.example.com/video",
            "https://out.example.com:8080/video",
            "https://[broken/video",
            "https://out.example.com/video\n",
            "https://out.example.com\\video",
            "https://localhost/video",
            "https://127.0.0.1/video",
            "https://127.1/video",
            "https://0x7f000001/video",
            "https://[::1]/video",
        ],
    )
    async def test_invalid_output_links_cannot_escape_as_success_or_diagnostics(
        self, service: OmniHumanService, url: str, capsys: pytest.CaptureFixture[str]
    ) -> None:
        data = {"status": "done", "video_url": f"{url}?signature=private-value"}
        respx.post(GET_RESULT).respond(200, json=envelope(data=data))

        with pytest.raises(ProviderError) as exc:
            await service.get("t-1")

        error = exc.value.error
        assert error.code == "INVALID_RESPONSE" and not error.retryable
        assert error.request_id == "req-1"
        assert "private-value" not in error.model_dump_json() + capsys.readouterr().err

    @respx.mock
    async def test_done_with_business_failure_is_failed_result(
        self, service: OmniHumanService
    ) -> None:
        respx.post(GET_RESULT).mock(
            return_value=httpx.Response(
                200,
                json=envelope(code=50510, message="Risk", data={"status": "done"}),
            )
        )

        result = await service.get("t-1")

        assert result.status == "failed"
        assert result.error_code == "50510"
        assert result.error_message == "Risk"

    @respx.mock
    async def test_unknown_status_is_invalid_response(self, service: OmniHumanService) -> None:
        respx.post(GET_RESULT).mock(
            return_value=httpx.Response(200, json=envelope(data={"status": "mystery"}))
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.get("t-1")

        assert exc_info.value.error.code == "INVALID_RESPONSE"

    @respx.mock
    async def test_access_denied_raises(self, service: OmniHumanService) -> None:
        respx.post(GET_RESULT).mock(
            return_value=httpx.Response(
                403, json=envelope(code=50400, message="Access Denied: Access Denied")
            )
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.get("t-1")

        assert exc_info.value.error.code == "50400"
        assert exc_info.value.error.http_status == 403

    @respx.mock
    async def test_internal_error_on_get_is_retryable(self, service: OmniHumanService) -> None:
        respx.post(GET_RESULT).mock(
            return_value=httpx.Response(500, json=envelope(code=50500, message="Internal Error"))
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.get("t-1")

        assert exc_info.value.error.retryable is True
        assert exc_info.value.error.ambiguous_completion is not True

    @respx.mock
    async def test_timeout_is_retryable_not_ambiguous(self, service: OmniHumanService) -> None:
        respx.post(GET_RESULT).mock(side_effect=httpx.ReadTimeout("slow"))

        with pytest.raises(ProviderError) as exc_info:
            await service.get("t-1")

        assert exc_info.value.error.retryable is True
        assert exc_info.value.error.ambiguous_completion is False


class TestCancel:
    @respx.mock
    async def test_cancel_success(self, service: OmniHumanService) -> None:
        route = respx.post(CANCEL).mock(
            return_value=httpx.Response(
                200, json=envelope(data={"req_key": REQ_KEY, "task_id": "t-1"})
            )
        )

        result = await service.cancel("t-1")

        assert json.loads(route.calls.last.request.content) == {
            "req_key": REQ_KEY,
            "task_id": "t-1",
        }
        assert result.canceled is True
        assert result.message is None

    @respx.mock
    @pytest.mark.parametrize("status", [200, 400])
    async def test_already_started_is_typed_result_not_exception(
        self, service: OmniHumanService, status: int
    ) -> None:
        respx.post(CANCEL).mock(
            return_value=httpx.Response(
                status,
                json=envelope(code=50217, message="Cancel not allow: task already been executed"),
            )
        )

        result = await service.cancel("t-1")

        assert result.canceled is False
        assert result.message is not None
        assert "already" in result.message

    @respx.mock
    async def test_other_failures_raise(self, service: OmniHumanService) -> None:
        respx.post(CANCEL).mock(
            return_value=httpx.Response(200, json=envelope(code=50400, message="Access Denied"))
        )

        with pytest.raises(ProviderError) as exc_info:
            await service.cancel("t-1")

        assert exc_info.value.error.code == "50400"

    @respx.mock
    async def test_timeout_is_ambiguous(self, service: OmniHumanService) -> None:
        respx.post(CANCEL).mock(side_effect=httpx.ReadTimeout("slow"))

        with pytest.raises(ProviderError) as exc_info:
            await service.cancel("t-1")

        assert exc_info.value.error.ambiguous_completion is True
