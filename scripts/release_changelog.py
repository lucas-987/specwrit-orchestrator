import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path

VERSION = re.compile(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)")
HEADING = re.compile(r"(?m)^## \[(v\d+\.\d+\.\d+)\] - \d{4}-\d{2}-\d{2}\s*$")


def checked_version(value: str) -> str:
    if VERSION.fullmatch(value) is None:
        raise ValueError("Version must have the form v1.2.3")
    return value


def prepare(version: str) -> None:
    checked_version(version)
    changelog = Path("CHANGELOG.md")
    current = changelog.read_text()
    if not current.startswith("# Changelog\n"):
        raise ValueError("Changelog header is missing")
    if any(match.group(1) == version for match in HEADING.finditer(current)):
        raise ValueError("Version is already in the changelog")
    output = subprocess.run(
        ["git-cliff", "--unreleased", "--tag", version, "--strip", "header"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    if not HEADING.match(output):
        raise ValueError("Generated release heading is missing")
    pyproject = Path("pyproject.toml")
    original = pyproject.read_text()
    current_version = tomllib.loads(original)["project"]["version"]
    before, count = re.subn(
        r'(?m)^version = "' + re.escape(current_version) + r'"$',
        f'version = "{version[1:]}"',
        original,
        count=1,
    )
    if count != 1 or tomllib.loads(before)["project"]["version"] != version[1:]:
        raise ValueError("Could not update the project version")
    previous = current.removeprefix("# Changelog\n").lstrip()
    changelog.write_text("# Changelog\n\n" + output + "\n\n" + previous)
    pyproject.write_text(before)


def notes(version: str) -> str:
    checked_version(version)
    if tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"] != version[1:]:
        raise ValueError("Project version does not match release")
    content = Path("CHANGELOG.md").read_text()
    headings = list(HEADING.finditer(content))
    if not headings or headings[0].group(1) != version:
        raise ValueError("Latest changelog version does not match release")
    end = headings[1].start() if len(headings) > 1 else len(content)
    return content[headings[0].start():end].strip() + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=("prepare", "notes"))
    parser.add_argument("version")
    args = parser.parse_args()
    try:
        if args.action == "prepare":
            prepare(args.version)
        else:
            sys.stdout.write(notes(args.version))
    except (ValueError, KeyError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    main()
