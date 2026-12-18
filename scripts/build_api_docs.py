import argparse
import os
import re
import subprocess
import tempfile
from pathlib import Path

VERSION = re.compile(
    r"v(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(-[0-9A-Za-z.-]+)?(\+[0-9A-Za-z.-]+)?"
)
TEMPLATE = Path(__file__).with_name("api_docs_index.html")


def build(output: Path, redocly: Path, repository: str) -> None:
    releases = subprocess.run(
        [
            "gh",
            "api",
            "--paginate",
            f"repos/{repository}/releases?per_page=100",
            "--jq",
            ".[] | select(.draft == false) | .tag_name",
        ],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.splitlines()
    versions = [version for version in releases if VERSION.fullmatch(version)]
    if not versions:
        raise ValueError("No published versions found")

    output.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as temporary:
        schema = Path(temporary) / "openapi.yaml"
        for version in versions:
            schema.write_text(
                subprocess.run(
                    [
                        "git",
                        "show",
                        f"refs/tags/{version}:src/orchestrator/api/maintenance-api.yaml",
                    ],
                    check=True,
                    capture_output=True,
                    text=True,
                ).stdout
            )
            target = output / version / "index.html"
            target.parent.mkdir(parents=True, exist_ok=True)
            subprocess.run(
                [
                    str(redocly),
                    "build-docs",
                    str(schema),
                    "--inlineBundle",
                    "--output",
                    str(target),
                ],
                check=True,
            )

    links = "\n".join(f'      <li><a href="{version}/">{version}</a></li>' for version in versions)
    (output / "index.html").write_text(TEMPLATE.read_text().replace("{versions}", links))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("output", type=Path)
    parser.add_argument("redocly", type=Path)
    args = parser.parse_args()
    build(args.output, args.redocly, os.environ["GITHUB_REPOSITORY"])


if __name__ == "__main__":
    main()
