from __future__ import annotations

import json
import tomllib
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[2]


def test_declarative_seedream_inspector_dependencies_match_project_requirements() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    configuration = json.loads((ROOT / "fastmcp.json").read_text())
    requirements = {
        Requirement(value).name.lower(): value for value in project["project"]["dependencies"]
    }
    for name in ("pyvips", "pyvips-binary"):
        assert requirements[name] in configuration["environment"]["dependencies"]
