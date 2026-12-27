"""Private asset library service — typed wrappers over ModelArk OpenAPI actions.

Each method maps one documented action (service ``ark``, version
``2024-01-01``) to domain models. Field names follow the BytePlus docs:
https://docs.byteplus.com/en/docs/ModelArk/2333565 (virtual portrait) and
https://docs.byteplus.com/en/docs/ModelArk/2333589 (real-human).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal

from ark_mcp.config.env import get_settings
from ark_mcp.domain.assets import Asset, AssetGroup, AssetUriError, validate_asset_id
from ark_mcp.domain.errors import NormalizedProviderError, ProviderError
from ark_mcp.providers.modelark.openapi import (
    CREATE_ASSET_LIMITER,
    MUTATING_ACTIONS,
    ModelArkOpenApiGateway,
)
from ark_mcp.security.url_policy import is_valid_provider_url

if TYPE_CHECKING:
    from collections.abc import Callable
    from contextlib import AbstractAsyncContextManager

AssetTypeName = Literal["Image", "Video", "Audio"]


def _drop_none(body: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in body.items() if value is not None}


def _invalid_response(action: str) -> ProviderError:
    return ProviderError(
        NormalizedProviderError(
            provider="modelark-openapi",
            operation=action,
            code="INVALID_RESPONSE",
            message="ModelArk returned an invalid asset library response.",
            retryable=False,
            ambiguous_completion=action in MUTATING_ACTIONS,
        )
    )


def _provider_id(value: object, action: str) -> str:
    if isinstance(value, str):
        try:
            return validate_asset_id(value)
        except AssetUriError:
            raise _invalid_response(action) from None
    raise _invalid_response(action)


class AssetService:
    """Service layer for asset groups, assets, and real-person verification."""

    def __init__(
        self,
        gateway: ModelArkOpenApiGateway | None = None,
        *,
        call_slot: Callable[[], AbstractAsyncContextManager[None]] | None = None,
    ) -> None:
        self._gateway = gateway or ModelArkOpenApiGateway()
        self._default_project = get_settings().modelark_project_name
        self._call_slot = call_slot

    async def _call(self, action: str, body: dict[str, Any]) -> dict[str, Any]:
        """Send one action, holding ``call_slot`` only for the request itself."""
        if self._call_slot is None:
            return await self._gateway.call(action, body)
        async with self._call_slot():
            return await self._gateway.call(action, body)

    def _project(self, project_name: str | None) -> str:
        return project_name or self._default_project

    async def close(self) -> None:
        await self._gateway.close()

    async def _list_page[T](
        self,
        action: str,
        decode: Callable[[dict[str, Any]], T],
        filters: dict[str, Any],
        max_results: int,
        next_token: str | None,
        sort_order: str | None,
        project_name: str | None,
    ) -> tuple[list[T], str | None]:
        result = await self._call(
            action,
            _drop_none(
                {
                    "Filter": _drop_none(filters),
                    "MaxResults": max_results,
                    "NextToken": next_token,
                    "SortBy": "CreateTime" if sort_order else None,
                    "SortOrder": sort_order,
                    "ProjectName": self._project(project_name),
                }
            ),
        )
        # Both creation and deletion depend on the difference between
        # an explicitly empty page and a page we could not interpret.
        items, token = result.get("Items"), result.get("NextToken")
        if not isinstance(items, list) or (token is not None and not isinstance(token, str)):
            raise _invalid_response(action)
        page = []
        for item in items:
            if not isinstance(item, dict):
                raise _invalid_response(action)
            _provider_id(item.get("Id"), action)
            if action == "ListAssetGroups" and filters.get("Name"):
                name = item.get("Name")
                if not isinstance(name, str) or not name.strip():
                    raise _invalid_response(action)
            page.append(decode(item))
        return page, token or None

    # --- Asset groups ----------------------------------------------------

    async def create_group(
        self,
        *,
        name: str,
        description: str | None,
        project_name: str | None,
    ) -> str:
        """``CreateAssetGroup`` (virtual portrait / ``AIGC``). Returns the group ID."""
        result = await self._call(
            "CreateAssetGroup",
            _drop_none(
                {
                    "Name": name,
                    "Description": description,
                    "GroupType": "AIGC",
                    "ProjectName": self._project(project_name),
                }
            ),
        )
        return _provider_id(result.get("Id"), "CreateAssetGroup")

    async def get_group(self, group_id: str, project_name: str | None) -> AssetGroup:
        result = await self._call(
            "GetAssetGroup", {"Id": group_id, "ProjectName": self._project(project_name)}
        )
        if result.get("Id") != group_id or (
            result.get("ProjectName") and result["ProjectName"] != self._project(project_name)
        ):
            raise _invalid_response("GetAssetGroup")
        return AssetGroup.from_provider(result)

    async def list_groups(
        self,
        *,
        name: str | None,
        group_ids: list[str] | None,
        group_type: str,
        max_results: int,
        next_token: str | None,
        sort_order: str | None,
        project_name: str | None,
    ) -> tuple[list[AssetGroup], str | None]:
        # The provider rejects a missing Filter (MissingParameter.Filter).
        return await self._list_page(
            "ListAssetGroups",
            AssetGroup.from_provider,
            {"Name": name, "GroupIds": group_ids or None, "GroupType": group_type},
            max_results,
            next_token,
            sort_order,
            project_name,
        )

    async def update_group(
        self,
        group_id: str,
        *,
        name: str | None,
        description: str | None,
        project_name: str | None,
    ) -> None:
        await self._call(
            "UpdateAssetGroup",
            _drop_none(
                {
                    "Id": group_id,
                    "Name": name,
                    "Description": description,
                    "ProjectName": self._project(project_name),
                }
            ),
        )

    async def delete_group(self, group_id: str, project_name: str | None) -> None:
        await self._call(
            "DeleteAssetGroup", {"Id": group_id, "ProjectName": self._project(project_name)}
        )

    # --- Assets ------------------------------------------------------------

    async def create_asset(
        self,
        *,
        group_id: str,
        url: str,
        asset_type: AssetTypeName,
        name: str | None,
        skip_moderation: bool,
        project_name: str | None,
    ) -> str:
        """``CreateAsset`` (asynchronous). Returns the asset ID; poll ``get_asset``."""
        await CREATE_ASSET_LIMITER.wait(get_settings().modelark_asset_create_qpm)
        result = await self._call(
            "CreateAsset",
            _drop_none(
                {
                    "GroupId": group_id,
                    "URL": url,
                    "AssetType": asset_type,
                    "Name": name,
                    "Moderation": {"Strategy": "Skip"} if skip_moderation else None,
                    "ProjectName": self._project(project_name),
                }
            ),
        )
        return _provider_id(result.get("Id"), "CreateAsset")

    async def get_asset(self, asset_id: str, project_name: str | None) -> Asset:
        result = await self._call(
            "GetAsset", {"Id": asset_id, "ProjectName": self._project(project_name)}
        )
        if "Id" not in result:
            result = {**result, "Id": asset_id}
        elif result["Id"] != asset_id:
            raise _invalid_response("GetAsset")
        return Asset.from_provider(result)

    async def list_assets(
        self,
        *,
        group_ids: list[str] | None,
        group_type: str,
        statuses: list[str] | None,
        name: str | None,
        max_results: int,
        next_token: str | None,
        sort_order: str | None,
        project_name: str | None,
    ) -> tuple[list[Asset], str | None]:
        return await self._list_page(
            "ListAssets",
            Asset.from_provider,
            {
                "GroupIds": group_ids or None,
                "GroupType": group_type,
                "Statuses": statuses or None,
                "Name": name,
            },
            max_results,
            next_token,
            sort_order,
            project_name,
        )

    async def update_asset(self, asset_id: str, *, name: str, project_name: str | None) -> None:
        await self._call(
            "UpdateAsset",
            {"Id": asset_id, "Name": name, "ProjectName": self._project(project_name)},
        )

    async def delete_asset(self, asset_id: str, project_name: str | None) -> None:
        await self._call(
            "DeleteAsset", {"Id": asset_id, "ProjectName": self._project(project_name)}
        )

    # --- Real-person verification -----------------------------------------

    async def create_verification_session(
        self, *, callback_url: str, project_name: str | None
    ) -> dict[str, str]:
        """``CreateVisualValidateSession``. Returns ``BytedToken`` and ``H5Link``."""
        result = await self._call(
            "CreateVisualValidateSession",
            {"CallbackURL": callback_url, "ProjectName": self._project(project_name)},
        )
        token, link = result.get("BytedToken"), result.get("H5Link")
        # Every issued token must be usable by ark_asset_verification_result.
        if (
            not isinstance(token, str)
            or not 8 <= len(token) <= 512
            or not token.isprintable()
            or " " in token
            or not isinstance(link, str)
            or not is_valid_provider_url(link)
        ):
            raise _invalid_response("CreateVisualValidateSession")
        return {"byted_token": token, "h5_link": link}

    async def get_verification_result(
        self, *, byted_token: str, project_name: str | None
    ) -> str | None:
        """``GetVisualValidateResult``. Returns the new ``LivenessFace`` group ID, if any."""
        result = await self._call(
            "GetVisualValidateResult",
            {"BytedToken": byted_token, "ProjectName": self._project(project_name)},
        )
        group_id = result.get("GroupId")
        if group_id in (None, ""):
            return None
        group_id = _provider_id(group_id, "GetVisualValidateResult")
        if byted_token in group_id:
            raise _invalid_response("GetVisualValidateResult")
        return group_id
