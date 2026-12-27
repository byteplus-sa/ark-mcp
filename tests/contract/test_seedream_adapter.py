"""Contract tests for the Seedream adapter (image generation).

Tests request building, response parsing, usage extraction, and partial
failure handling against redacted fixture shapes.
"""

from __future__ import annotations

import httpx
import pytest
import respx

from ark_mcp.domain.errors import ProviderError
from ark_mcp.providers.modelark.client import ModelArkGateway
from ark_mcp.providers.modelark.schemas import SeedreamProviderResponse
from ark_mcp.providers.modelark.seedream import SeedreamService

MODELARK_BASE = "https://ark.ap-southeast.bytepluses.com/api/v3"


@pytest.fixture
def service() -> SeedreamService:
    """Create a SeedreamService with a test gateway."""
    gateway = ModelArkGateway(
        api_key="sk-test-key",  # pragma: allowlist secret
        base_url=MODELARK_BASE,
        timeout=10.0,
        connect_timeout=5.0,
    )
    return SeedreamService(gateway=gateway)


class TestSeedreamRequestBuilding:
    """Tests for provider request construction."""

    def test_text_to_image_request(self) -> None:
        request = SeedreamService.build_request(
            model="dola-seedream-5-0-pro-260628",
            prompt="a cat sitting on a mat",
        )
        assert request.model == "dola-seedream-5-0-pro-260628"
        assert request.prompt == "a cat sitting on a mat"
        assert request.image is None
        assert request.stream is False
        assert request.sequential_image_generation is None

    def test_edit_request_with_single_image_url(self) -> None:
        request = SeedreamService.build_request(
            model="dola-seedream-5-0-pro-260628",
            prompt="make it night time",
            images=[{"url": "https://cdn.example.com/input.png"}],
        )
        assert request.image == "https://cdn.example.com/input.png"

    def test_edit_request_with_multiple_images(self) -> None:
        request = SeedreamService.build_request(
            model="seedream-5-0-260128",
            prompt="combine these",
            images=[
                {"url": "https://cdn.example.com/a.png"},
                {"url": "https://cdn.example.com/b.png"},
            ],
        )
        assert isinstance(request.image, list)
        assert len(request.image) == 2

    def test_base64_image_becomes_data_uri(self) -> None:
        request = SeedreamService.build_request(
            model="dola-seedream-5-0-pro-260628",
            prompt="edit this",
            images=[{"kind": "base64", "data": "aV9hbV9hbl9pbWFnZQ==", "mime_type": "image/png"}],
        )
        assert request.image == "data:image/png;base64,aV9hbV9hbl9pbWFnZQ=="

    def test_base64_image_without_mime_defaults_to_png(self) -> None:
        request = SeedreamService.build_request(
            model="dola-seedream-5-0-pro-260628",
            prompt="edit this",
            images=[{"kind": "base64", "data": "aV9hbV9hbl9pbWFnZQ=="}],
        )
        assert request.image == "data:image/png;base64,aV9hbV9hbl9pbWFnZQ=="

    def test_url_image_passed_through_unchanged(self) -> None:
        request = SeedreamService.build_request(
            model="dola-seedream-5-0-pro-260628",
            prompt="edit this",
            images=[{"url": "https://cdn.example.com/input.png"}],
        )
        assert request.image == "https://cdn.example.com/input.png"

    def test_batch_request_derives_sequential(self) -> None:
        request = SeedreamService.build_request(
            model="seedream-5-0-260128",
            prompt="generate 3 variants",
            max_images=3,
        )
        assert request.sequential_image_generation == "auto"
        assert request.sequential_image_generation_options == {"max_images": 3}

    def test_single_image_does_not_set_sequential(self) -> None:
        request = SeedreamService.build_request(
            model="dola-seedream-5-0-pro-260628",
            prompt="single image",
            max_images=1,
        )
        assert request.sequential_image_generation is None

    def test_prompt_optimization(self) -> None:
        request = SeedreamService.build_request(
            model="dola-seedream-5-0-pro-260628",
            prompt="optimized prompt",
            prompt_optimization="fast",
        )
        assert request.optimize_prompt_options == {"mode": "fast"}

    def test_stream_always_false(self) -> None:
        request = SeedreamService.build_request(
            model="seedream-5-0-260128",
            prompt="test",
        )
        assert request.stream is False


class TestSeedreamResponseParsing:
    """Tests for provider response parsing."""

    @respx.mock
    async def test_single_url_response(self, service: SeedreamService) -> None:
        respx.post(f"{MODELARK_BASE}/images/generations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "created": 1721400000,
                    "data": [{"url": "https://cdn.example.com/out.png", "index": 0}],
                    "usage": {"prompt_tokens": 10, "total_tokens": 20},
                },
                headers={"X-Request-Id": "req-1"},
            )
        )
        request = SeedreamService.build_request(model="test-model", prompt="cat")
        response, request_id = await service.generate(request)
        assert request_id == "req-1"
        assert response.created == 1721400000
        assert len(response.data) == 1
        assert response.data[0].url == "https://cdn.example.com/out.png"

    @respx.mock
    async def test_b64_json_response(self, service: SeedreamService) -> None:
        respx.post(f"{MODELARK_BASE}/images/generations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "created": 1721400000,
                    "data": [{"b64_json": "aV9hbV9hbl9pbWFnZQ==", "index": 0}],
                },
            )
        )
        request = SeedreamService.build_request(model="test-model", prompt="cat")
        response, _ = await service.generate(request)
        assert response.data[0].b64_json == "aV9hbV9hbl9pbWFnZQ=="

    @respx.mock
    async def test_batch_response(self, service: SeedreamService) -> None:
        respx.post(f"{MODELARK_BASE}/images/generations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "created": 1721400000,
                    "data": [
                        {"url": "https://cdn.example.com/1.png", "index": 0},
                        {"url": "https://cdn.example.com/2.png", "index": 1},
                        {"url": "https://cdn.example.com/3.png", "index": 2},
                    ],
                },
            )
        )
        request = SeedreamService.build_request(
            model="seedream-5-0-260128", prompt="batch", max_images=3
        )
        response, _ = await service.generate(request)
        assert len(response.data) == 3

    @respx.mock
    async def test_partial_failure_no_output(self, service: SeedreamService) -> None:
        respx.post(f"{MODELARK_BASE}/images/generations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "created": 1721400000,
                    "data": [
                        {"url": "https://cdn.example.com/ok.png", "index": 0},
                        {"index": 1},  # no url or b64_json
                    ],
                },
            )
        )
        request = SeedreamService.build_request(
            model="seedream-5-0-260128", prompt="batch", max_images=2
        )
        response, _ = await service.generate(request)
        errors = SeedreamService.extract_item_errors(response)
        assert len(errors) == 1
        assert errors[0].index == 1
        assert errors[0].code == "NO_OUTPUT"

    @respx.mock
    async def test_usage_extraction(self, service: SeedreamService) -> None:
        respx.post(f"{MODELARK_BASE}/images/generations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "created": 1721400000,
                    "data": [{"url": "https://cdn.example.com/img.png"}],
                    "usage": {"prompt_tokens": 15, "completion_tokens": 30, "total_tokens": 45},
                },
            )
        )
        request = SeedreamService.build_request(model="test", prompt="cat")
        response, _ = await service.generate(request)
        usage = SeedreamService.extract_usage(response)
        assert usage.prompt_tokens == 15
        assert usage.completion_tokens == 30
        assert usage.total_tokens == 45

    @pytest.mark.parametrize("bad", [True, False, -1, 0.5, 2**53 + 1, "invalid", {}, []])
    def test_invalid_usage_counts_are_isolated_from_valid_image_metadata(self, bad: object) -> None:
        valid = {
            "prompt_tokens": 0,
            "completion_tokens": 19,
            "total_tokens": 19,
            "input_images": 2,
            "generated_images": 1,
            "output_tokens": 19,
        }
        for field in valid:
            reported = {**valid, field: bad}
            response = SeedreamProviderResponse.model_validate(
                {
                    "usage": reported,
                    "data": [{"url": "https://example.org/image.png", "size": "1K"}],
                }
            )
            usage = SeedreamService.extract_usage(response)
            metadata = SeedreamService.extract_generation_metadata(response)
            assert usage.model_dump() == {**valid, field: None}
            assert metadata.usage == usage
            assert metadata.images[0].size == "1K"
            assert response.usage is not None and response.usage[field] == bad
            assert type(response.usage[field]) is type(bad)

    def test_compatible_numeric_counts_do_not_change_raw_billing_inputs(self) -> None:
        reported = {
            "input_images": "0",
            "generated_images": "2",
            "total_tokens": "42.0",
            "output_tokens": 42.0,
        }
        response = SeedreamProviderResponse.model_validate({"usage": reported})
        usage = SeedreamService.extract_usage(response)
        assert (
            usage.input_images,
            usage.generated_images,
            usage.total_tokens,
            usage.output_tokens,
        ) == (0, 2, 42, 42)
        assert response.usage == reported

    @respx.mock
    @pytest.mark.parametrize("usage", ["invalid", [], True])
    async def test_non_object_usage_cannot_discard_a_successful_batch(
        self, service: SeedreamService, usage: object
    ) -> None:
        images = [{"url": "https://example.org/1.png"}, {}, {"b64_json": "YWJj"}]
        endpoint = respx.post(f"{MODELARK_BASE}/images/generations").respond(
            200, json={"data": images, "usage": usage}, headers={"X-Request-Id": "req-batch"}
        )
        response, request_id = await service.generate(
            service.build_request(model="test", prompt="Lamp", max_images=3)
        )
        assert endpoint.call_count == 1 and request_id == "req-batch"
        assert (
            response.usage is None and service.extract_generation_metadata(response).usage is None
        )
        assert response.data[0].url == images[0]["url"] and response.data[2].b64_json == "YWJj"
        assert [error.index for error in service.extract_item_errors(response)] == [1]

    @respx.mock
    async def test_invalid_usage_without_any_output_remains_ambiguous(
        self, service: SeedreamService
    ) -> None:
        respx.post(f"{MODELARK_BASE}/images/generations").respond(
            200, json={"data": [{}], "usage": ["invalid"]}
        )
        with pytest.raises(ProviderError) as exc:
            await service.generate(service.build_request(model="test", prompt="Lamp"))
        assert exc.value.code == "INVALID_RESPONSE" and exc.value.ambiguous_completion

    @respx.mock
    async def test_created_at_format(self, service: SeedreamService) -> None:
        respx.post(f"{MODELARK_BASE}/images/generations").mock(
            return_value=httpx.Response(
                200,
                json={
                    "created": 1721400000,
                    "data": [{"url": "https://cdn.example.com/img.png"}],
                },
            )
        )
        request = SeedreamService.build_request(model="test", prompt="cat")
        response, _ = await service.generate(request)
        created = SeedreamService.get_created_at(response)
        assert "2024" in created or "2025" in created or "2026" in created


class TestSeedreamErrorPropagation:
    """Tests for error propagation through the Seedream adapter."""

    @respx.mock
    async def test_provider_error_raised(self, service: SeedreamService) -> None:
        respx.post(f"{MODELARK_BASE}/images/generations").mock(
            return_value=httpx.Response(
                400,
                json={"error": {"code": "INVALID_PARAM", "message": "bad model"}},
            )
        )
        request = SeedreamService.build_request(model="bad", prompt="cat")
        with pytest.raises(ProviderError) as exc_info:
            await service.generate(request)
        assert exc_info.value.http_status == 400
        assert exc_info.value.code == "INVALID_PARAM"

    @respx.mock
    async def test_timeout_raises_ambiguous(self, service: SeedreamService) -> None:
        respx.post(f"{MODELARK_BASE}/images/generations").mock(
            side_effect=httpx.TimeoutException("timed out")
        )
        request = SeedreamService.build_request(model="test", prompt="cat")
        with pytest.raises(ProviderError) as exc_info:
            await service.generate(request)
        assert exc_info.value.code == "TIMEOUT"
        assert exc_info.value.ambiguous_completion is True

    @respx.mock
    async def test_connection_error_raises(self, service: SeedreamService) -> None:
        respx.post(f"{MODELARK_BASE}/images/generations").mock(
            side_effect=httpx.ConnectError("refused")
        )
        request = SeedreamService.build_request(model="test", prompt="cat")
        with pytest.raises(ProviderError) as exc_info:
            await service.generate(request)
        assert exc_info.value.code == "CONNECTION_ERROR"

    @respx.mock
    async def test_non_json_success_body_raises_invalid_response(
        self, service: SeedreamService
    ) -> None:
        respx.post(f"{MODELARK_BASE}/images/generations").mock(
            return_value=httpx.Response(200, content=b"not json")
        )
        request = SeedreamService.build_request(model="test", prompt="cat")
        with pytest.raises(ProviderError) as exc_info:
            await service.generate(request)
        assert exc_info.value.code == "INVALID_RESPONSE"
        assert exc_info.value.http_status == 200
