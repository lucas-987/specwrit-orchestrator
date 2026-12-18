import importlib.util
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "release_changelog.py"
spec = importlib.util.spec_from_file_location("release_changelog", SCRIPT)
assert spec is not None and spec.loader is not None
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)
notes = module.notes
prepare = module.prepare


def test_prepare_preserves_earlier_curated_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    Path("CHANGELOG.md").write_text("# Changelog\n\n## [v0.1.0] - 2026-01-01\n\n- Curated note.\n")
    Path("pyproject.toml").write_text('[project]\nversion = "0.1.0"\n')
    monkeypatch.setattr(
        subprocess, "run", lambda *args, **kwargs: SimpleNamespace(
            stdout="## [v0.2.0] - 2026-02-01\n\n- Added feature.\n"
        )
    )

    prepare("v0.2.0")

    assert Path("CHANGELOG.md").read_text() == (
        "# Changelog\n\n## [v0.2.0] - 2026-02-01\n\n- Added feature.\n\n"
        "## [v0.1.0] - 2026-01-01\n\n- Curated note.\n"
    )
    assert Path("pyproject.toml").read_text() == '[project]\nversion = "0.2.0"\n'
    assert notes("v0.2.0") == "## [v0.2.0] - 2026-02-01\n\n- Added feature.\n"


@pytest.mark.parametrize("version", ["0.1.0", "v01.1.0", "v0.1.0-rc.1", "v0.1.0\n"])
def test_prepare_rejects_invalid_versions(version: str) -> None:
    with pytest.raises(ValueError, match="Version must"):
        prepare(version)


def test_notes_rejects_version_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    Path("pyproject.toml").write_text('[project]\nversion = "0.1.0"\n')
    Path("CHANGELOG.md").write_text("# Changelog\n\n## [v0.1.0] - 2026-01-01\n")

    with pytest.raises(ValueError, match="Project version"):
        notes("v0.2.0")
