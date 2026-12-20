from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from src.generate_audio import discovery, preloading
from src.generate_audio.enums import TTSEngine
from py_phone_caller_utils.py_phone_caller_voices import get_silero_tts_model


@pytest.fixture(autouse=True)
def block_download_requests():
    with patch.object(httpx.AsyncClient, "request", side_effect=AssertionError("Unexpected network request")), patch.object(
        httpx.AsyncClient, "stream", side_effect=AssertionError("Unexpected model download")
    ):
        yield


@pytest.mark.asyncio
@pytest.mark.parametrize("active_engine", [TTSEngine.PIPER, TTSEngine.SILERO])
async def test_configured_russian_preload_is_discoverable(tmp_path, active_engine):
    english_dir = tmp_path / "silero_tts" / "en"
    english_dir.mkdir(parents=True)
    (english_dir / "v3_en.pt").write_bytes(b"fixture model")
    piper_dir = tmp_path / "piper_tts" / "it_IT"
    piper_dir.mkdir(parents=True)
    (piper_dir / "it_IT.onnx").write_bytes(b"fixture model")
    (piper_dir / "it_IT.onnx.json").write_text("{}")

    async def download_model(language, base_dir):
        model = tmp_path / "silero_tts" / language / get_silero_tts_model.SILERO_MODELS[language]["filename"]
        model.parent.mkdir(parents=True, exist_ok=True)
        model.write_bytes(b"fixture model, not used for synthesis")
        return str(model)

    with patch.object(preloading, "PRE_TRAINED_MODELS_FOLDER", str(tmp_path)), patch.object(
        preloading, "PIPER_LANGUAGE_CODE", "it_IT"
    ), patch.object(preloading, "SILERO_LANG", "en"), patch.object(
        preloading, "_get_current_tts_engine", return_value=active_engine
    ), patch.object(preloading, "settings", SimpleNamespace(get=lambda *args: {
        "preload": {"silero_tts": ["en", "ru"]}
    })), patch.object(
        get_silero_tts_model, "download_silero_model_async", side_effect=download_model
    ) as download:
        await preloading.ensure_models_present()
        download.assert_awaited_once_with("ru", str(tmp_path))
        await preloading.ensure_models_present()
        download.assert_awaited_once_with("ru", str(tmp_path))

    with patch.object(discovery, "_get_current_tts_engine", return_value=active_engine):
        catalogue = discovery.scan_installed_languages(str(tmp_path))
        russian = next(item for item in catalogue["languages"] if item["code"] == "ru")
        assert russian["name"] == "Russian"
        assert russian["flag"] == "🇷🇺"
        assert russian["engine"] == "silero_tts"
        assert russian["ready"] is True
        assert discovery.resolve_engine_for_language("ru", str(tmp_path)) == TTSEngine.SILERO


@pytest.mark.asyncio
@pytest.mark.parametrize("layout", ["nested", "flat"])
async def test_existing_russian_v4_model_is_not_downloaded_again(tmp_path, layout):
    model_dir = tmp_path / "silero_tts"
    if layout == "nested":
        model_dir /= "ru"
    model_dir.mkdir(parents=True)
    (model_dir / "v4_ru.pt").write_bytes(b"fixture model")

    with patch.object(preloading, "SILERO_LANG", "ru"), patch.object(
        get_silero_tts_model, "download_silero_model_async"
    ) as download:
        await preloading._ensure_silero_models(str(tmp_path), {"silero_tts": ["ru"]})
        download.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("preload_config", [{}, {"silero_tts": []}])
async def test_unselected_secondary_engines_are_not_preloaded(tmp_path, preload_config):
    preloaders = {engine: AsyncMock() for engine in preloading._PRELOAD_STRATEGIES}
    with patch.object(preloading, "_PRELOAD_STRATEGIES", preloaders), patch.object(
        preloading, "PRE_TRAINED_MODELS_FOLDER", str(tmp_path)
    ), patch.object(preloading, "_get_current_tts_engine", return_value=TTSEngine.PIPER), patch.object(
        preloading, "settings", SimpleNamespace(get=lambda *args: {"preload": preload_config})
    ):
        await preloading.ensure_models_present()

    preloaders[TTSEngine.PIPER].assert_awaited_once_with(str(tmp_path), preload_config)
    for engine, preloader in preloaders.items():
        if engine != TTSEngine.PIPER:
            preloader.assert_not_awaited()


@pytest.mark.asyncio
async def test_failed_primary_preload_does_not_block_configured_russian(tmp_path, caplog):
    piper = AsyncMock(side_effect=RuntimeError("fixture download failure"))
    silero = AsyncMock()
    config = {"silero_tts": ["ru"]}
    with patch.object(preloading, "_PRELOAD_STRATEGIES", {
        TTSEngine.PIPER: piper, TTSEngine.SILERO: silero
    }), patch.object(preloading, "PRE_TRAINED_MODELS_FOLDER", str(tmp_path)), patch.object(
        preloading, "_get_current_tts_engine", return_value=TTSEngine.PIPER
    ), patch.object(preloading, "settings", SimpleNamespace(get=lambda *args: {"preload": config})):
        await preloading.ensure_models_present()

    piper.assert_awaited_once_with(str(tmp_path), config)
    silero.assert_awaited_once_with(str(tmp_path), config)
    assert "fixture download failure" in caplog.text


@pytest.mark.asyncio
async def test_failed_russian_download_does_not_advertise_missing_model(tmp_path, caplog):
    english_dir = tmp_path / "silero_tts" / "en"
    english_dir.mkdir(parents=True)
    (english_dir / "v3_en.pt").write_bytes(b"fixture model")

    with patch.object(preloading, "SILERO_LANG", "en"), patch.object(
        get_silero_tts_model, "download_silero_model_async", side_effect=RuntimeError("fixture download failure")
    ) as download:
        await preloading._ensure_silero_models(str(tmp_path), {"silero_tts": ["en", "ru"]})
        download.assert_awaited_once_with("ru", str(tmp_path))

    with patch.object(discovery, "_get_current_tts_engine", return_value=TTSEngine.PIPER):
        catalogue = discovery.scan_installed_languages(str(tmp_path))
    assert not any(item["code"] == "ru" for item in catalogue["languages"])
    assert "Could not preload Silero TTS model 'ru': fixture download failure" in caplog.text