import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]


def workflow(name: str) -> dict:
    return yaml.load((ROOT / ".github/workflows" / name).read_text(), Loader=yaml.BaseLoader)


def test_publisher_validates_exact_tag_commit_before_writing() -> None:
    publisher = workflow("publish-release.yml")
    assert set(publisher["on"]) == {"workflow_dispatch"}
    assert publisher["permissions"] == {"contents": "read"}
    resolve = publisher["jobs"]["resolve"]
    assert resolve["permissions"] == {"contents": "write"}
    assert resolve["if"] == "github.ref == 'refs/heads/main'"
    assert "git merge-base --is-ancestor" in resolve["steps"][-1]["run"]
    assert "isDraft" in resolve["steps"][-1]["run"]
    validate = publisher["jobs"]["validate"]
    assert validate["uses"] == "./.github/workflows/ci.yml"
    assert validate["with"]["ref"] == "${{ needs.resolve.outputs.sha }}"
    assert validate["permissions"] == {"contents": "read"}
    publish = publisher["jobs"]["publish"]
    assert set(publish["needs"]) == {"resolve", "validate", "security"}
    assert publisher["jobs"]["security"]["with"]["ref"] == "${{ needs.resolve.outputs.sha }}"
    assert publish["steps"][0]["with"]["ref"] == "${{ needs.resolve.outputs.sha }}"
    assert "--draft=false" in publish["steps"][-1]["run"]


def test_ci_can_validate_release_prs_and_exact_release_commits() -> None:
    ci = workflow("ci.yml")
    assert "workflow_dispatch" in ci["on"]
    assert ci["on"]["workflow_call"]["inputs"]["ref"]["required"] == "true"
    assert ci["permissions"] == {"contents": "read"}
    for job in ci["jobs"].values():
        assert job.get("permissions", ci["permissions"]) == {"contents": "read"}
        checkout = job["steps"][0]
        assert checkout["with"]["ref"] == "${{ inputs.ref || github.sha }}"
        assert checkout["with"]["persist-credentials"] == "false"
    assert ci["jobs"]["container"]["needs"] == "quality"
    for job in ci["jobs"].values():
        assert all("docker/login-action@" not in step.get("uses", "") for step in job["steps"])


def test_edge_publisher_uses_successful_default_branch_pushes_only() -> None:
    edge = workflow("publish-edge.yml")
    assert edge["on"] == {"workflow_run": {"workflows": ["CI"], "types": ["completed"]}}
    assert edge["permissions"] == {}
    publish = edge["jobs"]["publish"]
    assert publish["permissions"] == {"contents": "read", "packages": "write"}
    assert "workflow_run.conclusion == 'success'" in publish["if"]
    assert "workflow_run.event == 'push'" in publish["if"]
    assert "workflow_run.head_repository.full_name == github.repository" in publish["if"]
    assert "workflow_run.head_branch == github.event.repository.default_branch" in publish["if"]
    checkout = publish["steps"][0]
    assert checkout["with"]["ref"] == "${{ github.event.workflow_run.head_sha }}"
    assert checkout["with"]["persist-credentials"] == "false"
    build = next(step for step in publish["steps"] if step.get("id") == "image")
    assert ":sha-${{ github.event.workflow_run.head_sha }}" in build["with"]["tags"]
    assert ":edge" not in build["with"]["tags"]
    assert ":latest" not in build["with"]["tags"]
    promote = publish["steps"][-1]
    assert promote["env"]["IMAGE_DIGEST"] == "${{ steps.image.outputs.digest }}"
    assert promote["run"].index('"$tip" != "$VALIDATED_SHA"') < promote["run"].index(
        'docker buildx imagetools create --tag "$image:edge"'
    )


def test_bot_generated_events_have_explicit_workflow_dispatches() -> None:
    release = workflow("release-please.yml")["jobs"]["release"]
    assert release["permissions"]["actions"] == "write"
    commands = "\n".join(step.get("run", "") for step in release["steps"])
    assert 'gh workflow run ci.yml --ref "$branch"' in commands
    assert 'gh workflow run codeql.yml --ref "$branch"' in commands
    assert 'gh workflow run publish-release.yml --ref main -f tag="$RELEASE_TAG"' in commands


def test_python_releases_update_only_root_lockfile_package() -> None:
    config = json.loads((ROOT / "release-please-config.json").read_text())["packages"]["."]
    assert config["release-type"] == "python"
    assert config.get("release-as") in {None, "0.2.0"}
    assert config["draft"] is True
    assert config["force-tag-creation"] is True
    assert config["include-component-in-tag"] is False
    assert config["extra-files"] == [
        {
            "type": "toml",
            "path": "uv.lock",
            "jsonpath": "$.package[?(@.name.value=='ark-mcp')].version",
        }
    ]
