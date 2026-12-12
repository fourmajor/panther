"""Smoke test: the retired legacy image-generator import path is gone."""
import json
from pathlib import Path

import pytest

from panther_journal import asset_generation


def test_legacy_image_checkpoint_is_refused_without_import(tmp_path, monkeypatch):
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "home"))
    folder = tmp_path / "job"
    folder.mkdir()
    (folder / "generation-started.json").write_text(json.dumps({"schemaVersion": 1, "startedAt": 0}))
    source = tmp_path / "home" / "generated_images" / "out.png"
    source.parent.mkdir(parents=True)
    source.write_bytes(b"not imported")
    (folder / "generation-result.json").write_text(json.dumps({"outputPath": str(source), "model": "x"}))
    with pytest.raises(Exception, match="cannot be imported"):
        asset_generation.generate({"jobId": "a" * 64, "type": "image", "prompt": "p"}, folder, lambda: None)
    assert not (folder / "image.png").exists()
    assert not hasattr(asset_generation, "recover_legacy")
    text = Path(asset_generation.__file__).read_text().lower()
    assert "codex" not in text and "codex_home" not in text
