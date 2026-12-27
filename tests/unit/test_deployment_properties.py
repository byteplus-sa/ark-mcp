"""Offline release, deployment and recovery properties from prior fixes."""

from __future__ import annotations

import json
import os
import subprocess
import tomllib
from itertools import product
from pathlib import Path

import httpx2
import pytest
import respx
import yaml
from scripts.byteplus_deploy.cli import reject_destructive_changes
from scripts.byteplus_deploy.endpoint import DeploymentEndpoint
from scripts.byteplus_deploy.private import (
    PRODUCT_KEYS,
    make_configuration_values,
    replace_provider_keys,
    validator,
)
from scripts.byteplus_deploy.registry import RegistryError, check_image
from scripts.byteplus_deploy.secrets import parse_bundle
from scripts.byteplus_deploy.workspace import ROOT
from scripts.release_checks import read_version, validate_tag

from ark_mcp.config.env import Settings
from tests.unit.test_byteplus_registry import config_blob, image_name, register_image


def test_release_requires_single_matching_root_regardless_of_lock_order(tmp_path: Path) -> None:
    """181a02d. Changing a dependency's version cannot repair or break the root version."""
    module = tmp_path / "src/ark_mcp/__init__.py"
    module.parent.mkdir(parents=True)
    for package, runtime, lock, manifest in product(("0.9.1", "1.0.0"), repeat=4):
        (tmp_path / "pyproject.toml").write_text(f'[project]\nname="ark-mcp"\nversion="{package}"')
        module.write_text(f'__version__="{runtime}"')
        (tmp_path / ".release-please-manifest.json").write_text(json.dumps({".": manifest}))
        root = f'[[package]]\nname="ark-mcp"\nversion="{lock}"\n'
        other = '[[package]]\nname="other"\nversion="0.9.1"\n'
        for content in (root + other, other + root, root * 2, other):
            (tmp_path / "uv.lock").write_text(content)
            if package == runtime == lock == manifest and content in (root + other, other + root):
                assert read_version(tmp_path) == package
                validate_tag(f"v{package}", package)
            else:
                with pytest.raises(ValueError):
                    read_version(tmp_path)


def test_ci_registry_login_is_reserved_for_image_publication() -> None:
    """25317cd, 3c3cb8e, 6318b5a, 0f1f53b, 3c0af89. Check login and runner scope globally."""
    for path in (ROOT / ".github/workflows").glob("*.yml"):
        workflow = yaml.load(path.read_text(), Loader=yaml.BaseLoader)
        for job in workflow["jobs"].values():
            for scope in (workflow, job):
                assert all("runner." not in value for value in scope.get("env", {}).values()), path
            steps = job.get("steps", [])
            login = any(step.get("uses", "").startswith("docker/login-action@") for step in steps)
            push = any(
                step.get("uses", "").startswith("docker/build-push-action@")
                and step.get("with", {}).get("push") == "true"
                for step in steps
            )
            assert login == push, path
            if login:
                assert job["permissions"].get("packages") == "write"
                assert set(workflow["on"]) <= {"workflow_dispatch", "workflow_run"}


@pytest.mark.parametrize("failure", ["mount", "environment", "compose", "none"])
def test_activation_cannot_start_services_after_failed_checks(tmp_path: Path, failure: str) -> None:
    """47e28d0, 6318b5a. No host utility is invoked, only synthetic executables on PATH."""
    log = tmp_path / "steps"
    for tool, step in {
        "id": "printf '0\\n'",
        "python3": 'case "$1" in *prepare_state.py) check mount;; *) check environment;; esac',
        "install": ":",
        "docker": "check compose",
        "systemctl": "check service",
    }.items():
        script = tmp_path / tool
        script.write_text(
            '#!/bin/sh\ncheck() { echo "$1" >> "$LOG"; [ "$1" != "$FAIL" ]; }\n' + step
        )
        script.chmod(0o700)
    result = subprocess.run(
        ["/bin/bash", str(ROOT / "deploy/terraform/byteplus/scripts/activate.sh")],
        env={"PATH": str(tmp_path), "LOG": str(log), "FAIL": failure},
        capture_output=True,
        check=False,
    )
    observed = log.read_text().splitlines()
    assert (result.returncode == 0) == ("service" in observed) == (failure == "none")
    if failure != "none":
        assert observed[-1] == failure


def test_plan_refusal_is_independent_of_delete_position() -> None:
    """9e23392. Neither ordering of replacement nor surrounding operations permits deletion."""
    cases = (
        ["read"],
        ["no-op"],
        ["create"],
        ["update"],
        ["delete"],
        ["delete", "create"],
        ["create", "delete"],
    )
    for actions in product(cases, repeat=3):
        changes = [
            {"address": str(i), "change": {"actions": action}} for i, action in enumerate(actions)
        ]
        plan = {"resource_changes": changes}
        if any("delete" in action for action in actions):
            with pytest.raises(ValueError):
                reject_destructive_changes(plan)
        else:
            assert [r["address"] for r in reject_destructive_changes(plan)] == [
                str(i) for i, action in enumerate(actions) if action in (["create"], ["update"])
            ]


@respx.mock
def test_hosted_image_requires_one_compatible_mode_and_platform() -> None:
    """f526b17. Platform, authentication mode count, and mode value are independent gates."""
    for system, cpu, modes in product(
        ("linux", "windows"),
        ("amd64", "arm64"),
        ((), ("local",), ("api_key",), ("api_key", "api_key"), ("jwt", "api_key")),
    ):
        env = ["OTHER=ok", *(f"MCP_AUTH_MODE={mode}" for mode in modes)]
        image = image_name(
            register_image(config_blob(os=system, architecture=cpu, config={"Env": env}))
        )
        if (system, cpu, modes) == ("linux", "amd64", ("api_key",)):
            check_image(image)
        else:
            with pytest.raises(RegistryError):
                check_image(image)


def test_probe_pins_only_the_verified_https_origin_and_preserves_request() -> None:
    """6318b5a, f526b17. Bind a POST to the approved IP without changing the HTTP or TLS identity."""
    host, ip = "mcp.team.test", "203.0.113.20"
    endpoint = DeploymentEndpoint.from_outputs(
        {"public_ip": ip, "public_hostname": host, "mcp_url": f"https://{host}/mcp"}, host
    )
    for scheme, name, port in product(("http", "https"), (host, "other.team.test"), (443, 8443)):
        request = httpx2.Request("POST", f"{scheme}://{name}:{port}/mcp?mode=test", content=b"ping")
        if (scheme, name, port) == ("https", host, 443):
            bound = endpoint.bind(request)
            assert bound.url.host == ip and bound.headers["host"] == host
            assert bound.extensions["sni_hostname"] == host
            assert bound.method == "POST" and bound.read() == b"ping"
            assert bound.url.query == request.url.query
        else:
            with pytest.raises(ValueError):
                endpoint.bind(request)


def test_provider_rotation_replaces_all_product_subsets_and_nothing_else() -> None:
    """9e23392. All seven nonempty product sets are idempotent and last-write-wins."""
    keys = sorted(PRODUCT_KEYS)
    payload = b"UNRELATED=keep\n" + b"".join(f"{key}=old\n".encode() for key in keys)
    previous = payload
    for bits in product((False, True), repeat=len(keys)):
        if not any(bits):
            continue
        values = {key: "synthetic" for key, active in zip(keys, bits, strict=True) if active}
        update = parse_bundle(json.dumps(values))
        current = replace_provider_keys(previous, update)
        assert (
            replace_provider_keys(current, update)
            == current
            == replace_provider_keys(payload, update)
        )
        assert dict(line.split("=", 1) for line in current.decode().splitlines()) == {
            "UNRELATED": "keep",
            **update,
        }
        previous = current


def test_host_admits_only_runtime_compatible_integer_limits(tmp_path: Path) -> None:
    """47e28d0. A hosted preflight must reject settings that prevent server startup."""
    checker = validator()
    payload, _ = make_configuration_values(
        {"BYTEPLUS_MODELARK_API_KEY": "synthetic"},  # pragma: allowlist secret
        "mcp.team.test",
    )
    path = tmp_path / "host-settings"
    path.write_bytes(payload)
    path.chmod(0o600)
    values = checker.load_environment(path, expected_uid=os.getuid())
    limits = (
        "RATE_LIMIT_RPM",
        "RATE_LIMIT_BURST",
        "PROVIDER_MAX_CONCURRENCY",
        "PRINCIPAL_MAX_CONCURRENCY",
        "ARTIFACT_TTL_SECONDS",
    )
    accepted = ("1", "01", "+11", "42.0", "1_000")
    rejected = (" ", "1e2", "1.000000000000000001", "0", "-1", "nan", "inf", "1.5")
    for key, raw in product(limits, accepted + rejected):
        supplied = {key: raw}
        if raw in accepted:
            checker.validate_environment({**values, **supplied})
            Settings(_env_file=None, **supplied)
        else:
            with pytest.raises(ValueError):
                checker.validate_environment({**values, **supplied})


def test_declarative_launch_includes_every_runtime_dependency_with_its_bounds() -> None:
    """0e657b4 and c8e7232. A transitive install cannot guarantee the required version."""
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]
    declared = json.loads((ROOT / "fastmcp.json").read_text())["environment"]
    assert declared["python"] == project["requires-python"]
    assert sorted(declared["dependencies"]) == sorted(project["dependencies"])


@pytest.mark.asyncio
async def test_smoke_success_requires_retrievable_media_and_complete_variations(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from types import SimpleNamespace
    from unittest.mock import AsyncMock

    import truststore

    from ark_mcp.domain.artifacts import ArtifactRef
    from ark_mcp.domain.models import VariationResult, VariationSummary

    monkeypatch.syspath_prepend(str(ROOT / "scripts"))
    monkeypatch.setattr(truststore, "inject_into_ssl", lambda: None)
    from scripts import live_smoke_test as single
    from scripts import live_smoke_test_variations as multiple

    for script in (single, multiple):
        monkeypatch.setattr(script, "ARTIFACTS_DIR", tmp_path)
    for kind, mime, ext in (("image", "image/png", ".png"), ("audio", "audio/wav", ".wav")):
        stored = SimpleNamespace(media_type=kind, mime_type=mime, data=b"media")
        store = SimpleNamespace(get=AsyncMock(return_value=stored))
        assert await single.verify_artifacts({kind: "real-id"}, store)
        for status in ("skipped", "failed", "timeout", "succeeded"):
            assert not await single.verify_artifacts({kind: status}, store)
        for field, wrong in (("data", b""), ("media_type", "video")):
            with monkeypatch.context() as patch:
                patch.setattr(stored, field, wrong)
                assert not await single.verify_artifacts({kind: "real-id"}, store)
        items = [
            VariationResult(
                index=i,
                seed=i + 42,
                artifact=ArtifactRef(
                    id=str(i),
                    uri=f"seed-media://artifacts/{i}",
                    media_type=kind,
                    mime_type=mime,
                    created_at="2026-12-26T00:00:00Z",
                ),
            )
            for i in range(3)
        ]
        for group in (items, items[:2], [items[0]] * 3, [*items[:2], VariationResult(index=2)]):
            summary = VariationSummary(total=3, succeeded=3, failed=0, variations=group)
            ctx = SimpleNamespace(call=AsyncMock(return_value=SimpleNamespace(summary=summary)))
            if kind == "audio":
                success = await multiple.test_audio_variations(ctx, store)
            else:
                success, _ = await multiple.test_image_variations(ctx, store)
            assert success is (group is items)
        assert len(list(tmp_path.glob(f"variation_{kind}_*{ext}"))) == 3
