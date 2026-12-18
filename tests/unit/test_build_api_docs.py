import importlib.util
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build_api_docs.py"
spec = importlib.util.spec_from_file_location("build_api_docs", SCRIPT)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def executable(path: Path, source: str) -> Path:
    path.write_text("#!/bin/sh\nset -eu\n" + source)
    path.chmod(0o755)
    return path


def test_build_publishes_only_versioned_releases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable(tmp_path / "gh", "printf '%s\\n' v1.2.3 v2.0.0-rc.1 invalid\n")
    executable(tmp_path / "git", "printf '%s\\n' \"schema for $2\"\n")
    redocly = executable(tmp_path / "redocly", 'cp "$2" "$5"\n')
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")
    output = tmp_path / "site"

    module.build(output, redocly, "owner/project")

    assert (output / "v1.2.3" / "index.html").read_text() == (
        "schema for refs/tags/v1.2.3:src/orchestrator/api/maintenance-api.yaml\n"
    )
    assert (output / "v2.0.0-rc.1" / "index.html").exists()
    index = (output / "index.html").read_text()
    assert '<a href="v1.2.3/">v1.2.3</a>' in index
    assert '<a href="v2.0.0-rc.1/">v2.0.0-rc.1</a>' in index
    assert "invalid" not in index


def test_build_rejects_an_empty_release_list(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    executable(tmp_path / "gh", "printf '%s\\n' invalid\n")
    monkeypatch.setenv("PATH", f"{tmp_path}:/usr/bin:/bin")

    with pytest.raises(ValueError, match="No published versions"):
        module.build(tmp_path / "site", tmp_path / "redocly", "owner/project")
