from __future__ import annotations

import tomllib
from pathlib import Path

import retunnel
from retunnel.client.client import USER_AGENT

ROOT = Path(__file__).resolve().parents[1]


def _project_version() -> str:
    data = tomllib.loads((ROOT / "pyproject.toml").read_text())
    version = data["project"]["version"]
    assert isinstance(version, str)
    return version


def test_the_program_reports_the_version_of_the_package() -> None:
    assert retunnel.__version__ == _project_version()


def test_the_user_agent_carries_it() -> None:
    assert USER_AGENT.startswith(f"retunnel/{_project_version()} ")


def test_the_changelog_starts_with_it() -> None:
    lines = (ROOT / "CHANGELOG.md").read_text().splitlines()
    first = next(line for line in lines if line.startswith("## "))
    assert first.split()[1] == _project_version()
