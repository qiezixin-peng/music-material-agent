import importlib.util
from pathlib import Path

import pytest

SCRIPT_PATH = Path(__file__).resolve().parents[1] / "scripts" / "bump_version.py"
SPEC = importlib.util.spec_from_file_location("music_material_version_bump", SCRIPT_PATH)
assert SPEC is not None and SPEC.loader is not None
VERSIONING = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(VERSIONING)
bump_semver = VERSIONING.bump_semver
update_project_version = VERSIONING.update_project_version


@pytest.mark.parametrize(
    ("part", "expected"),
    [("patch", "1.2.4"), ("minor", "1.3.0"), ("major", "2.0.0")],
)
def test_bump_semver(part: str, expected: str) -> None:
    assert bump_semver("1.2.3", part) == expected


def test_update_project_version_keeps_sources_synchronized(tmp_path: Path) -> None:
    package = tmp_path / "src" / "music_material_agent"
    package.mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nversion = "0.1.0"\n', encoding="utf-8"
    )
    (package / "__init__.py").write_text(
        '__version__ = "0.1.0"\n', encoding="utf-8"
    )

    assert update_project_version(tmp_path) == ("0.1.0", "0.1.1")
    assert 'version = "0.1.1"' in (tmp_path / "pyproject.toml").read_text(encoding="utf-8")
    assert '__version__ = "0.1.1"' in (package / "__init__.py").read_text(encoding="utf-8")
