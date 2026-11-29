"""The pins in pyproject.toml are the versions these tests ran with."""

import pathlib
import tomllib
from importlib import metadata

PYPROJECT = pathlib.Path(__file__).resolve().parents[1] / "pyproject.toml"


def _pins(requirements):
    pins = {}
    for requirement in requirements:
        name, _, version = requirement.partition("==")
        assert version, f"{requirement!r} is not pinned with =="
        pins[name.strip()] = version.strip()
    return pins


def test_every_dependency_is_pinned_to_the_installed_version():
    project = tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))
    pins = _pins(project["project"]["dependencies"])
    pins.update(_pins(project["project"]["optional-dependencies"]["dev"]))
    assert set(pins) >= {"bittensor", "bittensor-core", "pydantic", "pytest"}
    for name, version in pins.items():
        assert metadata.version(name) == version, name
    for requirement in project["build-system"]["requires"]:
        assert "==" in requirement
    assert project["project"]["requires-python"] == ">=3.12,<3.13"
