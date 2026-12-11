"""Check that the development environment matches the manifest."""

import json
from pathlib import Path
import tomllib

ROOT = Path(__file__).parents[1]


def test_requirements_match_pyproject() -> None:
    """The dev environment installs exactly the manifest's requirements."""
    manifest = json.loads(
        (ROOT / "custom_components/froeling_connect/manifest.json").read_text()
    )
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text())

    assert sorted(pyproject["project"]["dependencies"]) == sorted(
        manifest["requirements"]
    )
    assert pyproject["project"]["version"] == manifest["version"]
