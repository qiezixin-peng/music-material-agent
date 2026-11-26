from __future__ import annotations

import argparse
from pathlib import Path
import re


PROJECT_VERSION = re.compile(r'(?m)^version = "(\d+)\.(\d+)\.(\d+)"\s*$')
PACKAGE_VERSION = re.compile(r'(?m)^__version__ = "(\d+)\.(\d+)\.(\d+)"\s*$')
UV_LOCK_PACKAGE_VERSION = re.compile(
    r'(?m)(^\[\[package\]\]\r?\nname = "music-material-agent"\r?\nversion = ")(\d+\.\d+\.\d+)(")'
)


def bump_semver(version: str, part: str = "patch") -> str:
    major, minor, patch = (int(value) for value in version.split("."))
    if part == "major":
        return f"{major + 1}.0.0"
    if part == "minor":
        return f"{major}.{minor + 1}.0"
    if part == "patch":
        return f"{major}.{minor}.{patch + 1}"
    raise ValueError(f"Unsupported version part: {part}")


def update_project_version(root: Path, part: str = "patch") -> tuple[str, str]:
    pyproject_path = root / "pyproject.toml"
    package_path = root / "src" / "music_material_agent" / "__init__.py"
    pyproject = pyproject_path.read_text(encoding="utf-8")
    package = package_path.read_text(encoding="utf-8")
    project_match = PROJECT_VERSION.search(pyproject)
    package_match = PACKAGE_VERSION.search(package)
    if project_match is None or package_match is None:
        raise RuntimeError("Could not find both project and package semantic versions")
    current = ".".join(project_match.groups())
    package_current = ".".join(package_match.groups())
    if current != package_current:
        raise RuntimeError(
            f"Version sources disagree: pyproject={current}, package={package_current}"
        )
    next_version = bump_semver(current, part)
    pyproject_path.write_text(
        PROJECT_VERSION.sub(f'version = "{next_version}"', pyproject, count=1),
        encoding="utf-8",
    )
    package_path.write_text(
        PACKAGE_VERSION.sub(f'__version__ = "{next_version}"', package, count=1),
        encoding="utf-8",
    )
    uv_lock_path = root / "uv.lock"
    if uv_lock_path.is_file():
        with uv_lock_path.open("r", encoding="utf-8", newline="") as handle:
            uv_lock = handle.read()
        updated_lock, replacements = UV_LOCK_PACKAGE_VERSION.subn(
            rf"\g<1>{next_version}\g<3>", uv_lock, count=1
        )
        if replacements != 1:
            raise RuntimeError("Could not find music-material-agent version in uv.lock")
        with uv_lock_path.open("w", encoding="utf-8", newline="") as handle:
            handle.write(updated_lock)
    return current, next_version


def main() -> None:
    parser = argparse.ArgumentParser(description="Advance the project semantic version")
    parser.add_argument("--part", choices=("patch", "minor", "major"), default="patch")
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[1],
        help="Repository root (defaults to this script's parent repository)",
    )
    args = parser.parse_args()
    current, next_version = update_project_version(args.root.resolve(), args.part)
    print(f"{current} -> {next_version}")


if __name__ == "__main__":
    main()
