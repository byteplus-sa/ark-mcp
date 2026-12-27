"""Exercise the real OmniHuman smoke CLI with offline HTTP responses."""

import io
import json
import sys

import httpx
import pytest
import respx
from scripts import smoke_omnihuman


@pytest.fixture(autouse=True)
def smoke_args(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "smoke_omnihuman",
            "--image",
            "https://example.org/face.jpg",
            "--audio",
            "https://example.org/voice.wav",
        ],
    )
    monkeypatch.setenv("BYTEPLUS_MODELARK_ACCESS_KEY", "unrelated-ark-access")
    monkeypatch.setenv("BYTEPLUS_MODELARK_SECRET_KEY", "unrelated-ark-secret")


@pytest.mark.parametrize("signed", [False, True])
@pytest.mark.parametrize("cancel", [False, True])
def test_smoke_uses_one_auth_path_and_redacts_output(
    signed: bool, cancel: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    if signed:
        monkeypatch.setenv("BYTEPLUS_OMNIHUMAN_ENABLED", "true")
        monkeypatch.setenv("BYTEPLUS_CV_ACCESS_KEY", "synthetic-access")
        monkeypatch.setenv("BYTEPLUS_CV_SECRET_KEY", "synthetic-secret")
        monkeypatch.setenv("BYTEPLUS_CV_SESSION_TOKEN", "synthetic-session")
        host = "https://cv.byteplusapi.com/"
        submit = host + "?Action=CVSync2AsyncSubmitTask&Version=2024-06-06"
        action = "CVCancelTask" if cancel else "CVSync2AsyncGetResult"
        follow = host + f"?Action={action}&Version=2024-06-06"
    else:
        # Existing direct bearer smoke calls work without enabling MCP registration.
        monkeypatch.setenv("BYTEPLUS_CV_API_KEY", "synthetic-bearer")
        host = "https://openapi.cv.bytepluses.com/api/common/v3/"
        submit = host + "submit_task_v2"
        follow = host + ("cancel_task" if cancel else "get_result_v2")
    if cancel:
        sys.argv.append("--cancel")
    with respx.mock() as router:
        router.post(submit).respond(200, json={"code": 10000, "data": {"task_id": "demo-task"}})
        output = {"status": "done", "video_url": "https://example.org/out?sig=private"}
        router.post(follow).respond(200, json={"code": 10000, "data": output})
        assert smoke_omnihuman.main() == 0
        assert len(router.calls) == 2
        for call in router.calls:
            auth = call.request.headers["authorization"]
            assert "unrelated-ark" not in auth
            if signed:
                assert auth.startswith("HMAC-SHA256 Credential=synthetic-access/")
                assert call.request.headers["x-security-token"] == "synthetic-session"
            else:
                assert auth == "Bearer synthetic-bearer"
    captured = capsys.readouterr()
    assert "demo-task" in captured.out
    assert ("canceled=True" if cancel else "status=succeeded") in captured.out
    assert not any(
        marker in captured.out + captured.err
        for marker in ("private", "synthetic-", "unrelated-ark")
    )


@pytest.mark.parametrize(
    "keys",
    [
        (),
        ("ACCESS_KEY",),
        ("SESSION_TOKEN",),
        ("ACCESS_KEY", "SECRET_KEY"),
        ("API_KEY", "ACCESS_KEY", "SECRET_KEY"),
    ],
)
def test_missing_disabled_or_ambiguous_credentials_never_submit(
    keys: tuple[str, ...], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for key in keys:
        monkeypatch.setenv(f"BYTEPLUS_CV_{key}", "synthetic-private")
    with respx.mock() as router:
        assert smoke_omnihuman.main() == 2
        assert len(router.calls) == 0
    captured = capsys.readouterr()
    assert "synthetic-private" not in captured.err + captured.out


def test_malformed_reference_never_reaches_provider_or_console(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BYTEPLUS_CV_API_KEY", "synthetic-bearer")
    sys.argv[2] = "http://example.org/face.jpg?signature=private"
    with respx.mock() as router:
        assert smoke_omnihuman.main() == 2
        assert not router.calls
    captured = capsys.readouterr()
    assert "private" not in captured.err + captured.out


def test_bearer_rejection_never_retries_or_echoes_the_error(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BYTEPLUS_CV_API_KEY", "synthetic-bearer")
    with respx.mock() as router:
        router.post().respond(403, json={"code": 50001, "message": "private-diagnostics"})
        assert smoke_omnihuman.main() == 1
        assert len(router.calls) == 1
    captured = capsys.readouterr()
    assert "50001" in captured.err
    assert "private-diagnostics" not in captured.out + captured.err


@pytest.mark.parametrize(("flag", "value"), [("--interval", "0"), ("--timeout", "-1")])
def test_invalid_polling_options_do_not_create_paid_tasks(
    monkeypatch: pytest.MonkeyPatch, flag: str, value: str
) -> None:
    monkeypatch.setenv("BYTEPLUS_CV_API_KEY", "synthetic-bearer")
    sys.argv.extend([flag, value])
    with respx.mock() as router:
        assert smoke_omnihuman.main() == 2
        assert not router.calls


def test_declined_cancellation_preserves_the_handle_and_exits_unsuccessfully(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BYTEPLUS_CV_API_KEY", "synthetic-bearer")
    sys.argv.append("--cancel")
    with respx.mock() as router:
        router.post().mock(
            side_effect=[
                httpx.Response(200, json={"code": 10000, "data": {"task_id": "demo-task"}}),
                httpx.Response(400, json={"code": 50217, "message": "Already running"}),
            ]
        )
        assert smoke_omnihuman.main() == 1
        assert len(router.calls) == 2
    out = capsys.readouterr().out
    assert "canceled=False" in out and "demo-task" in out


def test_private_media_urls_stay_on_stdin_and_out_of_diagnostics(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("BYTEPLUS_CV_API_KEY", "synthetic-bearer")
    image, audio = (f"https://example.org/{name}?sig=private" for name in ("face", "voice"))
    sys.argv[2] = sys.argv[4] = "-"
    monkeypatch.setattr(sys, "stdin", io.StringIO(f"{image}\n{audio}\n"))
    with respx.mock() as router:
        router.post().respond(401, json={"code": 50400, "message": "Denied"})
        assert smoke_omnihuman.main() == 1
        assert len(router.calls) == 1
        body = json.loads(router.calls[0].request.content)
        assert body["image_urls"] == [image] and body["audio_url"] == audio
    captured = capsys.readouterr()
    assert "private" not in captured.out + captured.err
