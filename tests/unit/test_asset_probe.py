"""Offline smoke checks for the standalone ModelArk asset probe."""

from __future__ import annotations

import base64
import io
import json
import runpy
import secrets
import ssl
import subprocess
import sys
from pathlib import Path
from typing import cast
from unittest.mock import MagicMock
from urllib.parse import urlunsplit

import pytest

_SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
_URL = "https://media.example.com/image.png?token=private-marker&part=2"


class Response(io.BytesIO):
    reason = "mock"

    def __init__(self, data: object, status: int = 200):
        super().__init__(json.dumps(data).encode())
        self.status = status


@pytest.fixture
def transport(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    for key in ("https_proxy", "HTTPS_PROXY", "all_proxy", "ALL_PROXY", "no_proxy", "NO_PROXY"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.delenv("BYTEPLUS_MODELARK_PROJECT_NAME", raising=False)
    monkeypatch.delenv("ARK_OPENAPI_HOST", raising=False)
    monkeypatch.delenv("ARK_OPENAPI_REGION", raising=False)
    for key in ("ACCESS_KEY", "SECRET_KEY", "SESSION_TOKEN"):
        monkeypatch.setenv(f"BYTEPLUS_MODELARK_{key}", f"synthetic-{key}")
    monkeypatch.setattr("time.sleep", lambda _: None)
    connection = MagicMock()
    monkeypatch.setattr("http.client.HTTPSConnection", MagicMock(return_value=connection))
    return connection


def run(monkeypatch: pytest.MonkeyPatch, action: str, *args: str, stdin: str = "") -> None:
    script = str(_SCRIPTS / "ark_openapi_sign.py")
    monkeypatch.setattr(sys, "argv", [script, action, *args])
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    runpy.run_path(script, run_name="__main__")


@pytest.mark.parametrize("args", [("-",), ('{"Id":"asset-test"}',), ()])
def test_signer_preserves_body_formats_and_sts(
    transport: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    args: tuple[str, ...],
) -> None:
    monkeypatch.setenv("ARK_OPENAPI_HOST", "ark.test.invalid")
    monkeypatch.setenv("ARK_OPENAPI_REGION", "test-region")
    response = {"Result": {"Id": "asset-test"}}
    transport.getresponse.return_value = Response(response)
    run(monkeypatch, "GetAsset", *args, stdin='{"Id":"asset-test"}')
    method, path, body, headers = transport.request.call_args.args
    assert method == "POST" and path == "/?Action=GetAsset&Version=2024-01-01"
    assert json.loads(body) == (response["Result"] if args else {})
    assert headers["Host"] == "ark.test.invalid"
    assert "/test-region/ark/request" in headers["Authorization"]
    assert "x-security-token" in headers["Authorization"]
    assert headers["X-Security-Token"] == "synthetic-SESSION_TOKEN"
    assert json.loads(capsys.readouterr().out) == response


@pytest.mark.parametrize(
    "variable,bypass",
    [
        ("HTTPS_PROXY", ""),
        ("https_proxy", ".byteplusapi.com"),
        ("ALL_PROXY", "*"),
        ("all_proxy", ""),
    ],
)
def test_https_proxy_uses_only_connect_and_honors_bypass(
    transport: MagicMock, monkeypatch: pytest.MonkeyPatch, variable: str, bypass: str
) -> None:
    import http.client

    login = f"probe:{secrets.token_hex(16)}"
    proxy = urlunsplit(("http", f"{login}@proxy.invalid:3128", "", "", ""))
    monkeypatch.setenv(variable, proxy)
    monkeypatch.setenv("NO_PROXY", bypass)
    transport.getresponse.return_value = Response({"Result": {"Items": []}})
    run(monkeypatch, "ListAssetGroups")
    connection = cast("MagicMock", http.client.HTTPSConnection).call_args
    host = "ark.ap-southeast-1.byteplusapi.com"
    assert connection.args[0] == (host if bypass else "proxy.invalid:3128")
    tls = connection.kwargs["context"]
    assert tls.check_hostname and tls.verify_mode == ssl.CERT_REQUIRED
    if bypass:
        transport.set_tunnel.assert_not_called()
    else:
        assert transport.set_tunnel.call_args.args == (host,)
        tunnel = transport.set_tunnel.call_args.kwargs["headers"]
        assert list(tunnel) == ["Proxy-Authorization"]
        assert tunnel["Proxy-Authorization"].startswith("Basic ")
        assert base64.b64decode(tunnel["Proxy-Authorization"][6:]).decode() == login
    headers = transport.request.call_args.args[3]
    assert "Proxy-Authorization" not in headers and headers["Host"] == host


def test_unsupported_proxy_never_falls_back_to_a_direct_request(
    transport: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "https://private-marker@proxy.invalid:8443")
    with pytest.raises(SystemExit) as stopped:
        run(monkeypatch, "ListAssetGroups")
    assert "private-marker" not in str(stopped.value)
    transport.request.assert_not_called()


@pytest.mark.parametrize(
    "data",
    [
        {"Message": _URL},
        {"Result": {"Status": "Failed", "Error": {"Message": _URL}}},
        {"ResponseMetadata": {"Error": {"Message": _URL}}},
        {"Result": {"Header": "synthetic-SESSION_TOKEN"}},
    ],
)
def test_signer_withholds_unexpected_or_sensitive_replies(
    transport: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    data: dict[str, object],
) -> None:
    transport.getresponse.return_value = Response(data)
    with pytest.raises(SystemExit) as stopped:
        run(monkeypatch, "GetAsset")
    assert not capsys.readouterr().out
    assert "private-marker" not in str(stopped.value) and "synthetic-" not in str(stopped.value)


@pytest.mark.parametrize("items", [[], [{"Id": "group-old", "Name": "private-marker"}]])
def test_probe_accepts_empty_accounts_and_keeps_provider_data_private(
    transport: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    items: list[dict[str, str]],
) -> None:
    project, name = 'project"\\name', 'private-marker"\\name'
    monkeypatch.setenv("BYTEPLUS_MODELARK_PROJECT_NAME", project)
    transport.getresponse.side_effect = [
        Response({"Result": result})
        for result in (
            {"Items": items},
            {"Id": "group-test"},
            {"Id": "asset-test"},
            {"Status": "Processing"},
            {"Status": "Active", "URL": _URL},
        )
    ]
    run(monkeypatch, "--asset-probe", stdin=f"{_URL}\0{name}")
    calls = [json.loads(call.args[2]) for call in transport.request.call_args_list]
    assert len(calls) == 5 and all(call["ProjectName"] == project for call in calls)
    assert calls[1]["Name"] == name and calls[2]["URL"] == _URL
    assert calls[3] == calls[4] == {"Id": "asset-test", "ProjectName": project}
    output = capsys.readouterr()
    assert "status=Active uri=asset://asset-test" in output.out
    assert "private-marker" not in output.out + output.err


@pytest.mark.parametrize(
    "failure",
    [
        OSError(_URL),
        Response({"Result": {"Items": []}}, 307),
        Response({"Result": {"URL": _URL}}, 403),
        Response({"ResponseMetadata": {"Error": {"Message": _URL}}, "Result": {"Items": []}}),
        Response({"Result": {"Items": None}}),
        Response({"Result": {"Items": [None]}}),
        Response({"Result": {"Items": [], "Error": {"Message": _URL}}}),
        Response({"Result": {"Items": [], "debug": "synthetic-SESSION_TOKEN"}}),
    ],
)
def test_probe_fails_closed_before_writes_and_hides_errors(
    transport: MagicMock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure: object,
) -> None:
    transport.getresponse.side_effect = [failure]
    with pytest.raises(SystemExit) as stopped:
        run(monkeypatch, "--asset-probe", stdin=f"{_URL}\0test")
    assert transport.request.call_count == 1
    assert json.loads(transport.request.call_args.args[2])["ProjectName"] == "default"
    output = capsys.readouterr()
    message = output.out + output.err + str(stopped.value)
    assert "private-marker" not in message and "synthetic-" not in message


@pytest.mark.parametrize("status, polls", [("Failed", 1), ("Processing", 36)])
def test_probe_never_reports_failure_or_timeout_as_success(
    transport: MagicMock, monkeypatch: pytest.MonkeyPatch, status: str, polls: int
) -> None:
    replies = [{"Items": []}, {"Id": "group-test"}, {"Id": "asset-test"}]
    transport.getresponse.side_effect = [
        Response({"Result": result}) for result in replies + [{"Status": status}] * polls
    ]
    with pytest.raises(SystemExit) as stopped:
        run(monkeypatch, "--asset-probe", stdin=f"{_URL}\0test")
    assert stopped.value.code not in (0, None)
    assert transport.request.call_count == 3 + polls
    assert all("Action=GetAsset&" in call.args[1] for call in transport.request.call_args_list[3:])


@pytest.mark.parametrize("stdin", [True, False])
def test_shell_forwards_private_input_outside_python_argv(tmp_path: Path, stdin: bool) -> None:
    # Capture the child argument boundary without a provider, dependencies or keys.
    child = tmp_path / "python3"
    child.write_text('#!/bin/sh\nprintf "%s\\0" "$@"\n/bin/cat\n')
    child.chmod(0o700)
    probe = subprocess.run(
        ["/bin/bash", str(_SCRIPTS / "asset_library_probe.sh"), "-" if stdin else _URL, "group"],
        input=_URL if stdin else "",
        text=True,
        capture_output=True,
        check=True,
        env={"PATH": str(tmp_path), "TMPDIR": str(tmp_path)},
    )
    args, url, group = probe.stdout.rsplit("\0", 2)
    assert (url, group) == (_URL, "group")
    assert _URL not in args + probe.stderr and "group" not in args
    assert list(tmp_path.iterdir()) == [child]
