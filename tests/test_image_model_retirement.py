"""Unit tests for gpt-image-1 retirement across image request and worker paths."""

import base64
import importlib.util
import json
import sys
from io import BytesIO
from pathlib import Path

import pytest
from PIL import Image

from panther_journal import asset_generation as cli_asset_generation

ROOT = Path(__file__).parents[1]


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _tiny_png_b64():
    buf = BytesIO()
    Image.new("RGB", (4, 4), color=(10, 20, 30)).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


def _make_store(tmp_path):
    tools_dir = str(ROOT / "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    from dev_server import Store

    store = Store(tmp_path / "dev.sqlite")
    store.create_game(
        {
            "id": "test-game",
            "name": "Test Game",
            "purpose": "test",
            "visualStyle": "illustrated-fantasy",
            "players": [],
            "characters": [],
            "memberships": [],
        }
    )
    return store


def test_hosted_media_api_rejects_gpt_image_1(monkeypatch):
    lambda_dir = str(ROOT / "infra/lambda/media-api")
    monkeypatch.syspath_prepend(lambda_dir)
    hosted = _load_module("hosted_asset_generation", ROOT / "infra/lambda/media-api/asset_generation.py")
    assert hosted.MODELS == {"gpt-image-2"}
    with pytest.raises(ValueError, match="Choose a supported model"):
        hosted.submit(
            {
                "gameId": "test-game",
                "type": "image",
                "prompt": "A lantern on a stone wall",
                "operationId": "a" * 32,
                "model": "gpt-image-1",
            }
        )


def test_local_submit_rejects_gpt_image_1_and_falls_back_from_retired_default(tmp_path):
    store = _make_store(tmp_path)
    import dev_asset_generation

    assert dev_asset_generation.IMAGE_MODELS == ("gpt-image-2",)

    with pytest.raises(ValueError, match="Choose an available model"):
        dev_asset_generation.submit(
            store,
            {
                "gameId": "test-game",
                "type": "image",
                "prompt": "A lantern on a stone wall",
                "operationId": "1" * 32,
                "model": "gpt-image-1",
            },
        )

    accepted = dev_asset_generation.submit(
        store,
        {
            "gameId": "test-game",
            "type": "image",
            "prompt": "A lantern on a stone wall",
            "operationId": "2" * 32,
            "model": "gpt-image-2",
        },
    )
    assert accepted["model"] == "gpt-image-2"

    store.put("service", "images", {"status": "RUNNING", "model": "gpt-image-1", "falAvailable": False})
    omitted = dev_asset_generation.submit(
        store,
        {
            "gameId": "test-game",
            "type": "image",
            "prompt": "A wooden bridge in fog",
            "operationId": "3" * 32,
        },
    )
    assert omitted["model"] == "gpt-image-2"

    with pytest.raises(ValueError, match="Choose an available model"):
        dev_asset_generation.submit(
            store,
            {
                "gameId": "test-game",
                "type": "image",
                "prompt": "A wooden bridge in fog",
                "operationId": "4" * 32,
                "model": "gpt-image-1",
            },
        )


def test_cli_worker_blocks_fresh_gpt_image_1_but_publishes_retained_response(tmp_path):
    class FailingClient:
        class images:
            @staticmethod
            def generate(**_kwargs):
                raise AssertionError("OpenAI images.generate must not be called")

    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir(mode=0o700)
    fresh_job = {
        "jobId": "a" * 64,
        "type": "image",
        "prompt": "A compass rose",
        "name": "Compass Rose",
        "model": "gpt-image-1",
    }
    with pytest.raises(ValueError, match="Unsupported selected image model"):
        cli_asset_generation.generate(fresh_job, fresh_dir, lambda: None, client=FailingClient())

    retained_dir = tmp_path / "retained"
    retained_dir.mkdir(mode=0o700)
    (retained_dir / "image-response.json").write_text(
        json.dumps({"data": [{"b64_json": _tiny_png_b64()}]})
    )
    output = cli_asset_generation.generate(
        fresh_job, retained_dir, lambda: None, client=FailingClient()
    )
    assert output == retained_dir / "image.png"
    assert output.is_file()


def test_dev_image_worker_blocks_fresh_gpt_image_1_but_publishes_retained_response(tmp_path):
    store = _make_store(tmp_path)
    import dev_image_worker

    class FailingClient:
        class images:
            @staticmethod
            def generate(**_kwargs):
                raise AssertionError("OpenAI images.generate must not be called")

    work_dir = tmp_path / "work"
    work_dir.mkdir(mode=0o700)

    fresh_id = "b" * 64
    store.put(
        "asset-generation",
        fresh_id,
        {
            "jobId": fresh_id,
            "gameId": "test-game",
            "type": "image",
            "mediaType": "image",
            "prompt": "A compass rose",
            "name": "Compass Rose",
            "model": "gpt-image-1",
            "status": "QUEUED",
            "generationAuthorized": True,
        },
        "test-game",
    )
    assert dev_image_worker.process(store, fresh_id, work_dir, FailingClient(), "gpt-image-2") is False
    updated = store.get("asset-generation", fresh_id)
    assert updated["status"] == "ATTENTION"
    error_files = list((work_dir / fresh_id).glob("worker-error-*.json"))
    assert len(error_files) == 1
    assert json.loads(error_files[0].read_text())["message"] == "Unsupported selected image model"

    retained_id = "c" * 64
    store.put(
        "asset-generation",
        retained_id,
        {
            "jobId": retained_id,
            "gameId": "test-game",
            "type": "image",
            "mediaType": "image",
            "prompt": "A compass rose",
            "name": "Compass Rose",
            "model": "gpt-image-1",
            "status": "QUEUED",
            "generationAuthorized": True,
        },
        "test-game",
    )
    retained_dir = work_dir / retained_id
    retained_dir.mkdir(mode=0o700)
    (retained_dir / "request.json").write_text(
        json.dumps({"model": "gpt-image-1", "prompt": "A compass rose", "size": "1024x1024", "quality": "medium"})
    )
    (retained_dir / "provider-response.json").write_text(
        json.dumps({"model": "gpt-image-1", "data": [{"b64_json": _tiny_png_b64()}]})
    )
    assert dev_image_worker.process(store, retained_id, work_dir, FailingClient(), "gpt-image-2") is True
    published = store.get("asset-generation", retained_id)
    assert published["status"] == "PUBLISHED"
    assert published["model"] == "gpt-image-1"
