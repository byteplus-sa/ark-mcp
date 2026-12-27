"""Generated checks of private assets, moderation and irreversible operation gates."""

from __future__ import annotations

from itertools import permutations, product
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from fastmcp.tools import ToolResult
from pydantic import ValidationError

from ark_mcp.background_jobs import BACKGROUND_TOOL_SPECS
from ark_mcp.domain.assets import AssetUriError, asset_uri, parse_asset_uri
from ark_mcp.domain.errors import NormalizedProviderError, ProviderError
from ark_mcp.providers.modelark.assets import AssetService
from ark_mcp.providers.modelark.moderation_limits import ModerationQueryLimiter
from ark_mcp.providers.modelark.openapi import ModelArkOpenApiGateway
from ark_mcp.tools._asset_models import (
    AssetCreateInput,
    AssetDeleteInput,
    VerificationResultInput,
    VerificationStartInput,
)
from ark_mcp.tools._asset_shared import collect_asset_ids, resolve_subject_group
from ark_mcp.tools.ark_asset_create import ark_asset_create
from ark_mcp.tools.ark_asset_delete import ark_asset_delete
from ark_mcp.tools.ark_asset_verification_result import ark_asset_verification_result
from ark_mcp.tools.ark_asset_verification_start import ark_asset_verification_start
from tests.fixtures.fake_context import FakeContext


def test_asset_scheme_round_trip_and_ordered_deduplication() -> None:
    for prefix, first, suffix in product(
        ("asset://", "AsSeT://"), ("0", "A", "z"), ("", "-_", "a" * 127)
    ):
        identifier = first + suffix
        url = prefix + identifier
        assert parse_asset_uri(url) == identifier
        assert asset_uri(identifier) == "asset://" + identifier
        assert collect_asset_ids(
            [{"url": url}, {"url": "asset://other"}], None, [{"url": asset_uri(identifier)}]
        ) == [identifier, "other"]
        for invalid in ("\n", "\x00", " ", "/", "?", "#", "é"):
            with pytest.raises(AssetUriError):
                parse_asset_uri(url + invalid)
            with pytest.raises(ValidationError):
                AssetDeleteInput(asset_id=url + invalid, confirm=True)


@pytest.mark.parametrize("field", ["confirm", "cascade"])
def test_delete_requires_explicit_boolean_permissions(field: str) -> None:
    for value in (1, 1.0, "true", "yes", "1", None):
        with pytest.raises(ValidationError):
            AssetDeleteInput.model_validate(
                {"group_id": "group", "confirm": True, **{field: value}}
            )


def test_mutations_remain_ambiguous_on_server_failure() -> None:
    """3621aac — a retry could repeat any of these writes."""
    writes = {
        "CreateAsset",
        "CreateAssetGroup",
        "UpdateAsset",
        "UpdateAssetGroup",
        "DeleteAsset",
        "DeleteAssetGroup",
        "CreateVisualValidateSession",
    }
    for action, status in product(
        writes | {"GetAsset", "GetAssetGroup", "ListAssets", "ListAssetGroups"},
        (500, 502, 503, 504),
    ):
        failure = ModelArkOpenApiGateway.normalize_error(httpx.Response(status), action)
        assert failure.ambiguous_completion == (action in writes)
        assert failure.retryable == (action not in writes)


def _stub_calls(monkeypatch: pytest.MonkeyPatch, tool: str, replies: list) -> AsyncMock:
    """Substitute the provider boundary only, preserving adapter and tool behavior."""
    gateway = SimpleNamespace(call=AsyncMock(side_effect=replies))

    async def asset_call(_ctx, operation):
        return await operation(AssetService(gateway))

    monkeypatch.setattr(f"ark_mcp.tools.{tool}.asset_call", asset_call)
    return gateway.call


@pytest.mark.parametrize("kind", ["AIGC", "LivenessFace"])
async def test_deletion_needs_a_complete_empty_membership_check(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    """Never infer emptiness from missing rows, malformed pages, or a continuation."""
    group = {"Id": "group", "GroupType": kind}
    for replies in (
        [{"Id": "group"}, {"Items": []}],
        [{"Id": "other", "GroupType": kind}, {"Items": []}],
        [{**group, "ProjectName": "different"}, {"Items": []}],
        [group, {}],
        [group, {"Items": [None]}],
        [group, {"Items": "unknown"}],
        [group, {"Items": [], "NextToken": "more"}, {"Items": [{"Id": "child"}]}],
    ):
        call = _stub_calls(monkeypatch, "ark_asset_delete", [*replies, {}])
        try:
            result = await ark_asset_delete(
                AssetDeleteInput(group_id="group", confirm=True, project_name="p"), FakeContext()
            )
        except ValueError as exc:
            assert "asset_group_scan_incomplete" in str(exc)
        else:
            assert isinstance(result, ToolResult) and result.is_error
        assert all(args.args[0] != "DeleteAssetGroup" for args in call.call_args_list)


async def test_exact_subject_resolution_is_independent_of_order_and_page_boundaries() -> None:
    """3621aac — examine every page before accepting an exact name."""
    exact = {"Id": "one", "Name": "Hero", "GroupType": "AIGC"}
    similar = {"Id": "two", "Name": "Hero 2", "GroupType": "AIGC"}
    for third_id, final_name in (("three", "Hero"), ("three", "Heroine"), ("one", "Hero")):
        third = {"Id": third_id, "Name": final_name, "GroupType": "AIGC"}
        for items in permutations([exact, similar, third]):
            for split in (0, 1, 2, 3):
                replies = [
                    {"Items": list(items[:split]), "NextToken": "more"},
                    {"Items": list(items[split:])},
                ]
                gateway = SimpleNamespace(call=AsyncMock(side_effect=replies))
                lookup = resolve_subject_group(
                    AssetService(gateway),
                    subject="Hero",
                    description=None,
                    project_name="p",
                    create_if_missing=True,
                )
                if final_name == "Hero" and third_id != "one":
                    with pytest.raises(ValueError, match="ambiguous_asset_group"):
                        await lookup
                else:
                    group, created = await lookup
                    assert (group.group_id, created) == ("one", False)
                assert all(
                    call.args[0] == "ListAssetGroups" for call in gateway.call.call_args_list
                )


async def test_subject_lookup_cannot_reuse_another_project_or_group_type() -> None:
    for metadata in ({"ProjectName": "other"}, {"GroupType": "LivenessFace"}):
        group = {"Id": "group", "Name": "Hero", "GroupType": "AIGC", **metadata}
        gateway = SimpleNamespace(call=AsyncMock(return_value={"Items": [group]}))
        with pytest.raises(ValueError, match="asset_group_scan_incomplete"):
            await resolve_subject_group(
                AssetService(gateway),
                subject="Hero",
                description=None,
                project_name="p",
                create_if_missing=True,
            )
        gateway.call.assert_awaited_once()


async def test_ambiguous_creation_retains_sibling_results_without_claiming_group_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("ark_mcp.providers.modelark.assets.CREATE_ASSET_LIMITER.wait", AsyncMock())
    for invalid, sibling in product((None, 123, "id\n", "../bad"), (False, True)):
        uploads = [{"Id": invalid}] + ([{"Id": "ok"}] if sibling else [])
        call = _stub_calls(
            monkeypatch, "ark_asset_create", [{"Items": []}, {"Id": "group"}, *uploads]
        )
        result = await ark_asset_create(
            AssetCreateInput(
                subject="Hero",
                sources=[{"url": "https://cdn.example.com/a.png"}] * len(uploads),
                wait_until_active=False,
            ),
            FakeContext(),
        )
        assert result.group_created and not result.group_created_empty
        assert "ambiguous_completion=True" in result.items[0].error
        assert [item.asset_id for item in result.items] == ([None, "ok"] if sibling else [None])
        assert sum(c.args[0] == "CreateAsset" for c in call.call_args_list) == len(uploads)


@pytest.mark.parametrize(
    ("key", "invalid"),
    [
        ("BytedToken", [None, 12345678, {}, "", "short", " " * 10, "token-123\n", "x" * 513]),
        (
            "H5Link",
            [
                None,
                ["link"],
                "http://h5.example",
                "https://user@h5.example",
                "https://127.1",
                "https://h5.example/\n",
            ],
        ),
    ],
)
async def test_invalid_verification_session_is_ambiguous(key: str, invalid: list) -> None:
    for value in invalid:
        session = {"BytedToken": "synthetic", "H5Link": "https://h5.example/verify", key: value}
        gateway = SimpleNamespace(call=AsyncMock(return_value=session))
        with pytest.raises(ProviderError) as error:
            await AssetService(gateway).create_verification_session(
                callback_url="https://app.example/done", project_name="p"
            )
        assert error.value.code == "INVALID_RESPONSE"
        assert error.value.ambiguous_completion and not error.value.retryable
        assert "synthetic" not in str(error.value)


async def test_liveness_preserves_link_and_places_language_in_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for suffix, expected in (
        ("#section", "?lng=zh#section"),
        ("?x=a%2Fb&flng=1#lng=", "?x=a%2Fb&flng=1&lng=zh#lng="),
        ("?lng=en&sig=%2f#done", "?lng=en&sig=%2f#done"),
    ):
        base = "https://h5.example/verify"
        session = {"BytedToken": "synthetic", "H5Link": base + suffix}
        _stub_calls(monkeypatch, "ark_asset_verification_start", [session])
        result = await ark_asset_verification_start(
            VerificationStartInput(callback_url="https://app.example:8443/done", language="zh"),
            FakeContext(),
        )
        assert result.h5_link == base + expected
        assert VerificationResultInput(verification_token=result.verification_token)


async def test_invalid_liveness_redirect_never_creates_a_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    call = _stub_calls(monkeypatch, "ark_asset_verification_start", [])
    for url in ("https://me@app.example", "https://app.example:bad", "https://app.example/\n"):
        with pytest.raises(ValueError, match="HTTPS"):
            await ark_asset_verification_start(
                VerificationStartInput(callback_url=url), FakeContext()
            )
    call.assert_not_awaited()


async def test_verification_token_is_never_returned_as_a_group_id() -> None:
    for group in ("synthetic", "group-synthetic"):
        gateway = SimpleNamespace(call=AsyncMock(return_value={"GroupId": group}))
        with pytest.raises(ProviderError) as error:
            await AssetService(gateway).get_verification_result(
                byted_token="synthetic", project_name="p"
            )
        assert error.value.code == "INVALID_RESPONSE"
        assert "synthetic" not in str(error.value)


async def test_verification_status_requires_a_valid_group(monkeypatch: pytest.MonkeyPatch) -> None:
    """82cde37 — unopened tokens are pending, permission failures are errors."""
    for status, wait in product((401, 403, 404), (0, 1)):
        error = ProviderError(
            NormalizedProviderError(
                provider="modelark-openapi",
                operation="GetVisualValidateResult",
                message="Unavailable",
                retryable=False,
                http_status=status,
            )
        )
        _stub_calls(monkeypatch, "ark_asset_verification_result", [error])
        result = await ark_asset_verification_result(
            VerificationResultInput(verification_token="synthetic", wait_seconds=wait),
            FakeContext(),
        )
        if status == 404:
            assert result.status == "pending" and result.group_id is None
        else:
            assert isinstance(result, ToolResult) and result.is_error
    for invalid, wait in product((False, {}, ["group"], "group\n", "invalid id"), (0, 1)):
        _stub_calls(monkeypatch, "ark_asset_verification_result", [{"GroupId": invalid}])
        result = await ark_asset_verification_result(
            VerificationResultInput(verification_token="synthetic", wait_seconds=wait),
            FakeContext(),
        )
        assert isinstance(result, ToolResult) and result.is_error


async def test_moderation_rolling_window_accounts_for_every_zero_delay() -> None:
    """2814db6 — compare fractional minute boundaries to an independent admission model."""
    for origin in (0.1, 0.3, 1.3, 31.6, 999999.25):
        clock = SimpleNamespace(now=origin)
        limiter = ModerationQueryLimiter(clock=lambda clock=clock: clock.now)
        expiries = []
        for elapsed in (0, 59.99, 60, 60.01, 120):
            now = clock.now = origin + elapsed
            for _ in range(13):
                expiries = [deadline for deadline in expiries if deadline > now]
                if len(expiries) < 10:
                    expiries.append(now + 60)
                    assert await limiter.try_reserve() == 0
                else:
                    assert await limiter.try_reserve() == pytest.approx(min(expiries) - now)


def test_foreground_only_asset_and_moderation_operations_never_enqueue() -> None:
    """62a7078 — account-wide lookup and destructive actions cannot be replayed as jobs."""
    for tool in (
        "ark_moderation_get",
        "ark_asset_delete",
        "ark_asset_update",
        "ark_asset_group_ensure",
        "ark_asset_verification_start",
    ):
        assert tool not in BACKGROUND_TOOL_SPECS


async def test_incomplete_filtered_group_cannot_trigger_duplicate_creation() -> None:
    for partial in ({}, {"Name": ""}, {"Name": " "}, {"Name": 12}):
        item = {"Id": "group", "GroupType": "AIGC", **partial}
        gateway = SimpleNamespace(call=AsyncMock(return_value={"Items": [item]}))
        with pytest.raises(ProviderError) as exc:
            await resolve_subject_group(
                AssetService(gateway),
                subject="Hero",
                description=None,
                project_name="p",
                create_if_missing=True,
            )
        assert exc.value.code == "INVALID_RESPONSE"
        assert [call.args[0] for call in gateway.call.call_args_list] == ["ListAssetGroups"]
