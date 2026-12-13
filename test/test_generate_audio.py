import os
import pytest
from unittest.mock import patch, MagicMock

from src.generate_audio.generate_audio import (
    init_app,
    generate_tts_audio,
    TTS_DISPATCH_STRATEGIES,
    TTSEngine,
    wave_file_exists,
    resolve_engine_for_language,
    scan_installed_languages,
)
from src.generate_audio.constants import (
    GENERATE_AUDIO_APP_ROUTE,
    IS_AUDIO_READY_ENDPOINT,
)
from py_phone_caller_utils.py_phone_caller_voices.facebook_mms import (
    resolve_mms_model_path,
    convert_numbers_in_string,
    text_to_speech_facebook_mms,
)
from py_phone_caller_utils.py_phone_caller_voices.kokoro_tts import (
    resolve_kokoro_model_dir,
)
from py_phone_caller_utils.py_phone_caller_voices.get_kokoro_tts_model import (
    download_kokoro_model_async,
    DEFAULT_VOICES,
)
from py_phone_caller_utils.py_phone_caller_voices.silero_tts import (
    resolve_silero_model_path,
    text_to_speech_silero,
)
from py_phone_caller_utils.py_phone_caller_voices.get_silero_tts_model import (
    download_silero_model_async,
    SILERO_MODELS,
)


@pytest.fixture
async def cli(aiohttp_client):
    app = await init_app()
    return await aiohttp_client(app)


@pytest.mark.asyncio
async def test_make_audio_missing_params(cli):
    resp = await cli.post(f"/{GENERATE_AUDIO_APP_ROUTE}")
    assert resp.status == 400


@pytest.mark.asyncio
async def test_make_audio_cached(cli):
    with patch(
        "src.generate_audio.generate_audio.wave_file_exists",
        return_value=True,
    ):
        resp = await cli.post(
            f"/{GENERATE_AUDIO_APP_ROUTE}?message=Test&msg_chk_sum=chk123"
        )
        assert resp.status == 200
        data = await resp.json()
        assert data == {"status": 200, "cached": True}


@pytest.mark.asyncio
async def test_make_audio_generate_success(cli):
    with patch(
        "src.generate_audio.generate_audio.wave_file_exists",
        return_value=False,
    ), patch("src.generate_audio.generate_audio.generate_tts_audio") as mock_gen:
        resp = await cli.post(
            f"/{GENERATE_AUDIO_APP_ROUTE}?message=Hello&msg_chk_sum=chk456"
        )
        assert resp.status == 200
        data = await resp.json()
        assert data == {"status": 200, "cached": False}
        mock_gen.assert_called_once()


@pytest.mark.asyncio
async def test_make_audio_generate_failure(cli):
    with patch(
        "src.generate_audio.generate_audio.wave_file_exists",
        return_value=False,
    ), patch(
        "src.generate_audio.generate_audio.generate_tts_audio",
        side_effect=RuntimeError("TTS engine crash"),
    ):
        resp = await cli.post(
            f"/{GENERATE_AUDIO_APP_ROUTE}?message=Hello&msg_chk_sum=chk789"
        )
        assert resp.status == 200
        data = await resp.json()
        assert data == {"status": 500, "cached": False}


def test_tts_engine_from_string():
    assert TTSEngine.from_string("facebook_mms") == TTSEngine.FACEBOOK_MMS
    assert TTSEngine.from_string("kokoro_tts") == TTSEngine.KOKORO
    assert TTSEngine.from_string("piper_tts") == TTSEngine.PIPER
    assert TTSEngine.from_string("google_gtts") == TTSEngine.GOOGLE_GTTS
    assert TTSEngine.from_string("aws_polly") == TTSEngine.AWS_POLLY
    assert TTSEngine.from_string("silero_tts") == TTSEngine.SILERO

    with pytest.raises(ValueError, match="Invalid TTS engine"):
        TTSEngine.from_string("invalid_engine_name")


@pytest.mark.asyncio
async def test_is_audio_ready_missing_params(cli):
    resp = await cli.get(f"/{IS_AUDIO_READY_ENDPOINT}")
    assert resp.status == 400


@pytest.mark.asyncio
async def test_is_audio_ready_not_found(cli):
    resp = await cli.get(f"/{IS_AUDIO_READY_ENDPOINT}?msg_chk_sum=notfound")
    assert resp.status == 200
    data = await resp.json()
    assert data["exists"] is False


def test_mms_model_path_resolution(tmp_path):
    # 1. Non-existent path falls back to canonical HF repo id
    resolved = resolve_mms_model_path("fra", model_path="/nonexistent/path")
    assert resolved == "facebook/mms-tts-fra"

    # 2. Existing directory is returned directly
    model_dir = tmp_path / "mms-tts-spa"
    model_dir.mkdir()
    (model_dir / "config.json").write_text("{}")
    resolved_existing = resolve_mms_model_path("spa", model_path=str(model_dir))
    assert resolved_existing == str(model_dir)


def test_convert_numbers_in_string():
    # Spanish
    res_es = convert_numbers_in_string("Hay 2 servidores caídos", lang="es")
    assert "dos" in res_es
    assert "2" not in res_es

    # Italian
    res_it = convert_numbers_in_string("Ci sono 3 allarmi", lang="it")
    assert "tre" in res_it
    assert "3" not in res_it

    # Unknown language code fallback doesn't crash
    res_raw = convert_numbers_in_string("Test 123", lang="unknown_lang")
    assert "Test" in res_raw


def test_facebook_mms_error_propagation(tmp_path):
    out = str(tmp_path / "test.wav")
    with patch(
        "py_phone_caller_utils.py_phone_caller_voices.facebook_mms.create_audio_through_facebook_mms",
        side_effect=RuntimeError("Synthesis error"),
    ):
        with pytest.raises(RuntimeError, match="MMS audio generation failed"):
            text_to_speech_facebook_mms("Test error", "spa", out)


def test_facebook_mms_audio_generation(tmp_path):
    local_mms = os.path.join(
        os.path.dirname(__file__),
        "..",
        "src",
        "generate_audio",
        "pre_trained_models",
        "facebook",
        "mms-tts-spa",
    )
    if not os.path.exists(os.path.join(local_mms, "config.json")):
        pytest.skip("Facebook MMS Spanish model not present locally")

    out_wav = str(tmp_path / "mms_test.wav")
    generate_tts_audio("Prueba de audio", out_wav, engine=TTSEngine.FACEBOOK_MMS)

    assert os.path.exists(out_wav)
    assert os.path.getsize(out_wav) > 0
    assert wave_file_exists(out_wav) is True


@pytest.mark.asyncio
async def test_download_kokoro_model_async_local_dir(tmp_path):
    downloaded_calls = []

    def mock_hf_download(repo_id, filename, local_dir):
        downloaded_calls.append((repo_id, filename, local_dir))
        target = os.path.join(local_dir, filename)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w") as f:
            f.write("mock_content")
        return target

    dest = tmp_path / "kokoro_test_dir"
    with patch(
        "py_phone_caller_utils.py_phone_caller_voices.get_kokoro_tts_model.hf_hub_download",
        side_effect=mock_hf_download,
    ):
        result_dir = await download_kokoro_model_async(
            base_dir=str(dest), voice_names=["ef_dora"]
        )

        assert str(dest) in result_dir
        assert any(c[1] == "config.json" for c in downloaded_calls)
        assert any(c[1] == "kokoro-v1_0.pth" for c in downloaded_calls)
        assert any(c[1] == "voices/ef_dora.pt" for c in downloaded_calls)
        for _, _, local_dir in downloaded_calls:
            assert local_dir == result_dir


def test_kokoro_model_dir_resolution(tmp_path):
    # 1. Existing custom directory with config.json is resolved directly
    kdir = tmp_path / "custom_kokoro_tts"
    kdir.mkdir()
    (kdir / "config.json").write_text("{}")
    assert resolve_kokoro_model_dir(str(kdir)) == str(kdir)

    # 2. Candidate resolution finds the local workspace directory if present
    resolved = resolve_kokoro_model_dir()
    if resolved is not None:
        assert os.path.exists(resolved)
        assert os.path.exists(os.path.join(resolved, "config.json"))


def test_kokoro_tts_audio_generation(tmp_path):
    local_kokoro = os.path.join(
        os.path.dirname(__file__),
        "..",
        "src",
        "generate_audio",
        "pre_trained_models",
        "kokoro_tts",
    )
    if not os.path.exists(os.path.join(local_kokoro, "config.json")):
        pytest.skip("Kokoro model not present locally")

    out_wav = str(tmp_path / "kokoro_test.wav")
    generate_tts_audio("Prueba de audio Kokoro", out_wav, engine=TTSEngine.KOKORO)

    assert os.path.exists(out_wav)
    assert os.path.getsize(out_wav) > 0
    assert wave_file_exists(out_wav) is True


# =========================================================================
# PHASE 3 TESTS: Multi-Language Audio Scoping, Speed & Fallbacks
# =========================================================================

def test_resolve_audio_filename():
    from src.generate_audio.generate_audio import resolve_audio_filename
    # No language -> backward compatibility
    assert resolve_audio_filename("a1b2c3d4") == "a1b2c3d4.wav"
    assert resolve_audio_filename("a1b2c3d4", None) == "a1b2c3d4.wav"
    assert resolve_audio_filename("a1b2c3d4", "") == "a1b2c3d4.wav"
    # With language
    assert resolve_audio_filename("a1b2c3d4", "spa") == "a1b2c3d4_spa.wav"
    assert resolve_audio_filename("a1b2c3d4", "it_IT") == "a1b2c3d4_it_IT.wav"


@pytest.mark.asyncio
async def test_make_audio_language_scoped_and_speed(cli):
    with patch(
        "src.generate_audio.generate_audio.wave_file_exists",
        return_value=False,
    ), patch("src.generate_audio.generate_audio.generate_tts_audio") as mock_gen:
        resp = await cli.post(
            f"/{GENERATE_AUDIO_APP_ROUTE}?message=Hola&msg_chk_sum=scoped123&lang=spa&speed=0.85"
        )
        assert resp.status == 200
        data = await resp.json()
        assert data == {"status": 200, "cached": False}
        mock_gen.assert_called_once()
        args, kwargs = mock_gen.call_args
        assert "scoped123_spa.wav" in args[1]
        assert kwargs.get("language") == "spa"
        assert kwargs.get("speed") == 0.85


@pytest.mark.asyncio
async def test_is_audio_ready_language_scoped(cli):
    with patch(
        "src.generate_audio.generate_audio.wave_file_exists",
        side_effect=lambda p: "scoped123_spa.wav" in p,
    ):
        # Querying with matching lang returns true
        resp_spa = await cli.get(
            f"/{IS_AUDIO_READY_ENDPOINT}?msg_chk_sum=scoped123&lang=spa"
        )
        assert resp_spa.status == 200
        data_spa = await resp_spa.json()
        assert data_spa["exists"] is True

        # Querying with different lang returns false
        resp_eng = await cli.get(
            f"/{IS_AUDIO_READY_ENDPOINT}?msg_chk_sum=scoped123&lang=eng"
        )
        assert resp_eng.status == 200
        data_eng = await resp_eng.json()
        assert data_eng["exists"] is False


def test_missing_model_fallback_piper(monkeypatch):
    from src.generate_audio.constants import PIPER_LANGUAGE_CODE
    from src.generate_audio.generate_audio import text_to_speech_piper_tts

    def exists_side_effect(path):
        if "de_DE" in str(path):
            return False
        return True

    # 1. Default in-process path falls back to configured PIPER_LANGUAGE_CODE
    monkeypatch.delenv("PPC_TTS_SUBPROCESS", raising=False)
    with patch("os.path.exists", side_effect=exists_side_effect), patch(
        "py_phone_caller_utils.py_phone_caller_voices.piper_tts.text_to_speech_piper"
    ) as mock_inproc:
        text_to_speech_piper_tts("Hallo Welt", "/tmp/out.wav", language="de_DE")
        mock_inproc.assert_called_once()
        assert f"{PIPER_LANGUAGE_CODE}.onnx" in mock_inproc.call_args.kwargs["model_path"]

    # 2. Subprocess fallback path (PPC_TTS_SUBPROCESS=1)
    monkeypatch.setenv("PPC_TTS_SUBPROCESS", "1")
    with patch("os.path.exists", side_effect=exists_side_effect), patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(stdout="", returncode=0)
        text_to_speech_piper_tts("Hallo Welt", "/tmp/out.wav", language="de_DE")
        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        expected_model = f"{PIPER_LANGUAGE_CODE}.onnx"
        assert any(expected_model in arg for arg in cmd)


def test_missing_model_fallback_kokoro(monkeypatch):
    from src.generate_audio.generate_audio import text_to_speech_kokoro_tts

    # 1. Default in-process path falls back to default KOKORO_LANG ('e')
    monkeypatch.delenv("PPC_TTS_SUBPROCESS", raising=False)
    with patch("os.path.exists", return_value=True), patch(
        "py_phone_caller_utils.py_phone_caller_voices.kokoro_tts.text_to_speech_kokoro"
    ) as mock_inproc:
        text_to_speech_kokoro_tts("Testing", "/tmp/out.wav", language="xyz", speed=0.9)
        mock_inproc.assert_called_once()
        assert mock_inproc.call_args.kwargs["lang"] == "e"
        assert mock_inproc.call_args.kwargs["speed"] == 0.9

    # 2. Subprocess fallback path (PPC_TTS_SUBPROCESS=1)
    monkeypatch.setenv("PPC_TTS_SUBPROCESS", "1")
    with patch("os.path.exists", return_value=True), patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(stdout="", returncode=0)
        text_to_speech_kokoro_tts("Testing", "/tmp/out.wav", language="xyz", speed=0.9)
        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        assert "--speed" in cmd
        assert "0.9" in cmd
        assert "--lang" in cmd
        idx = cmd.index("--lang")
        assert cmd[idx + 1] == "e"


# =========================================================================
# SILERO TTS TESTS
# =========================================================================

def test_silero_model_path_resolution(tmp_path):
    # 1. Existing file returned directly
    test_pt = tmp_path / "v3_en.pt"
    test_pt.write_text("model_data")
    assert resolve_silero_model_path("en", model_path=str(test_pt)) == str(test_pt)

    # 2. Existing folder with subfolder <p>/<lang>/<filename>
    sub_dir = tmp_path / "silero_dir" / "en"
    sub_dir.mkdir(parents=True)
    sub_pt = sub_dir / "v3_en.pt"
    sub_pt.write_text("sub_model_data")
    assert resolve_silero_model_path("en", model_path=str(tmp_path / "silero_dir")) == str(sub_pt)

    # 3. Direct folder with <p>/v3_en.pt
    direct_dir = tmp_path / "direct_dir"
    direct_dir.mkdir(parents=True)
    direct_pt = direct_dir / "v3_en.pt"
    direct_pt.write_text("direct_model_data")
    assert resolve_silero_model_path("en", model_path=str(direct_dir)) == str(direct_pt)


@pytest.mark.asyncio
async def test_download_silero_model_async_local_dir(tmp_path):
    dest = tmp_path / "silero_models"

    async def mock_download_file(client, url, dest_path):
        dest_path.parent.mkdir(parents=True, exist_ok=True)
        dest_path.write_bytes(b"dummy_silero_model_bytes_" + b"0" * 2000000)
        return True

    with patch(
        "py_phone_caller_utils.py_phone_caller_voices.get_silero_tts_model.download_file",
        side_effect=mock_download_file,
    ):
        result_path = await download_silero_model_async("en", base_dir=str(dest))
        assert os.path.exists(result_path)
        assert result_path.endswith("v3_en.pt")
        assert "en" in result_path


def test_silero_tts_generation_mock(tmp_path):
    import torch
    import numpy as np

    fake_model = MagicMock()
    # 1 second of 8000Hz sine wave as torch tensor
    fake_audio = torch.zeros(8000)
    fake_model.apply_tts.return_value = fake_audio

    model_file = tmp_path / "v3_en.pt"
    model_file.write_text("mock_model")

    out_wav = str(tmp_path / "silero_output.wav")

    with patch("py_phone_caller_utils.py_phone_caller_voices.silero_tts.load_silero_model", return_value=fake_model):
        text_to_speech_silero(
            message="Alert: fire alarm triggered",
            output_path=out_wav,
            lang="en",
            speaker="en_0",
            sample_rate=8000,
            model_path=str(model_file),
        )

    assert os.path.exists(out_wav)
    assert os.path.getsize(out_wav) > 0
    assert wave_file_exists(out_wav) is True
    fake_model.apply_tts.assert_called_once_with(
        text="Alert: fire alarm triggered",
        speaker="en_0",
        sample_rate=8000,
    )


def test_generate_tts_audio_silero_dispatch():
    with patch("src.generate_audio.generate_audio.text_to_speech_silero_tts") as mock_silero:
        generate_tts_audio(
            message="Server room over temperature",
            output_path="/tmp/silero_test.wav",
            engine=TTSEngine.SILERO,
            language="en",
            speed=1.0,
        )
        mock_silero.assert_called_once_with(
            "Server room over temperature",
            "/tmp/silero_test.wav",
            language="en",
            speed=1.0,
        )


def test_missing_model_fallback_silero(monkeypatch):
    from src.generate_audio.generate_audio import text_to_speech_silero_tts
    from src.generate_audio.constants import SILERO_LANG

    # 1. Default in-process path falls back to SILERO_LANG and selects 'thorsten' for German
    monkeypatch.delenv("PPC_TTS_SUBPROCESS", raising=False)
    with patch("os.path.exists", return_value=True), patch(
        "py_phone_caller_utils.py_phone_caller_voices.silero_tts.text_to_speech_silero"
    ) as mock_inproc:
        text_to_speech_silero_tts("Alert", "/tmp/silero_fb.wav", language="unsupported_xyz", speed=1.0)
        mock_inproc.assert_called_once()
        assert mock_inproc.call_args.kwargs["lang"] == SILERO_LANG

    with patch("os.path.exists", return_value=True), patch(
        "py_phone_caller_utils.py_phone_caller_voices.silero_tts.text_to_speech_silero"
    ) as mock_de:
        text_to_speech_silero_tts("Achtung", "/tmp/silero_de.wav", language="de", speed=1.0)
        mock_de.assert_called_once()
        assert mock_de.call_args.kwargs["lang"] == "de"
        assert mock_de.call_args.kwargs["speaker"] == "eva_k"

    # 2. Subprocess fallback path (PPC_TTS_SUBPROCESS=1)
    monkeypatch.setenv("PPC_TTS_SUBPROCESS", "1")
    with patch("os.path.exists", return_value=True), patch("subprocess.run") as mock_run:
        mock_run.return_value = MagicMock(stdout="", returncode=0)
        text_to_speech_silero_tts("Alert", "/tmp/silero_fb.wav", language="unsupported_xyz", speed=1.0)
        mock_run.assert_called_once()
        cmd = mock_run.call_args[0][0]
        assert "--lang" in cmd
        idx = cmd.index("--lang")
        assert cmd[idx + 1] == SILERO_LANG


@pytest.mark.asyncio
async def test_get_languages_endpoint(cli):
    resp = await cli.get("/languages")
    assert resp.status == 200
    data = await resp.json()
    assert "active_engine" in data
    assert "default_language" in data
    assert "languages" in data
    assert isinstance(data["languages"], list)
    assert len(data["languages"]) > 0
    assert "installed_models" in data
    default_items = [l for l in data["languages"] if l.get("is_default")]
    assert len(default_items) == 1
    assert default_items[0]["code"] == data["default_language"]


def test_scan_installed_languages_structure():
    result = scan_installed_languages()
    assert result["active_engine"] in ["facebook_mms", "piper_tts", "kokoro_tts", "silero_tts", "google_gtts", "aws_polly"]
    assert isinstance(result["languages"], list)
    assert "installed_models" in result
    assert "facebook_mms" in result["installed_models"]
    assert "piper_tts" in result["installed_models"]
    assert "kokoro_tts" in result["installed_models"]
    assert "silero_tts" in result["installed_models"]


def test_scan_installed_languages_openalert_landscape(tmp_path):
    # Replicate openalert directory structure exactly
    kokoro_dir = tmp_path / "kokoro_tts"
    kokoro_dir.mkdir(parents=True)
    (kokoro_dir / "config.json").write_text("{}")
    (kokoro_dir / "kokoro-v1_0.pth").write_text("model_data")
    (kokoro_dir / "voices").mkdir()  # empty voices directory

    silero_dir = tmp_path / "silero_tts" / "en"
    silero_dir.mkdir(parents=True)
    (silero_dir / "v3_en.pt").write_text("silero_en_data")

    with patch("src.generate_audio.generate_audio.TTS_ENGINE", TTSEngine.KOKORO):
        result = scan_installed_languages(base_models_dir=str(tmp_path))

        assert result["active_engine"] == "kokoro_tts"
        assert result["default_language"] == "e"

        lang_codes = [l["code"] for l in result["languages"]]
        # Both Spanish (e) from Kokoro and English (en) from Silero must be present!
        assert "e" in lang_codes
        assert "en" in lang_codes

        default_l = next(l for l in result["languages"] if l["code"] == "e")
        assert default_l["is_default"] is True
        assert default_l["engine"] == "kokoro_tts"

        silero_l = next(l for l in result["languages"] if l["code"] == "en")
        assert silero_l["is_default"] is False
        assert silero_l["engine"] == "silero_tts"
        assert silero_l["ready"] is True

        # Test cross-engine dynamic resolution:
        # Requesting "e" or "es" maps to active engine KOKORO
        resolved_es = resolve_engine_for_language("e", base_models_dir=str(tmp_path))
        assert resolved_es == TTSEngine.KOKORO

        # Requesting "en" dynamically resolves to SILERO because silero has v3_en.pt
        resolved_en = resolve_engine_for_language("en", base_models_dir=str(tmp_path))
        assert resolved_en == TTSEngine.SILERO


def test_cross_engine_audio_generation_dispatch(tmp_path):
    with patch(
        "src.generate_audio.generate_audio.TTS_ENGINE", TTSEngine.KOKORO
    ), patch(
        "src.generate_audio.generate_audio.resolve_engine_for_language",
        return_value=TTSEngine.SILERO,
    ), patch(
        "src.generate_audio.generate_audio.text_to_speech_silero_tts"
    ) as mock_silero:
        generate_tts_audio(
            message="English alert notification",
            output_path=str(tmp_path / "test_en.wav"),
            language="en",
            speed=1.0,
        )
        mock_silero.assert_called_once()


def test_tts_dispatch_strategies_mapping():
    for engine in TTSEngine:
        assert engine in TTS_DISPATCH_STRATEGIES
        assert callable(TTS_DISPATCH_STRATEGIES[engine])


def test_generate_tts_audio_unsupported_engine():
    with pytest.raises(ValueError, match="Unsupported TTS engine"):
        generate_tts_audio("hello", "/tmp/dummy.wav", engine="invalid_engine")


def test_generate_tts_audio_piper_and_polly_dispatch():
    with patch("src.generate_audio.generate_audio.text_to_speech_piper_tts") as mock_piper:
        generate_tts_audio("Testing piper", "/tmp/p.wav", engine=TTSEngine.PIPER, language="it", speed=1.2)
        mock_piper.assert_called_once_with("Testing piper", "/tmp/p.wav", language="it", speed=1.2)

    with patch("src.generate_audio.generate_audio.aws_polly_text_to_wave") as mock_polly:
        generate_tts_audio("Testing polly", "/tmp/polly.wav", engine=TTSEngine.AWS_POLLY)
        mock_polly.assert_called_once_with("Testing polly", "/tmp/polly.wav")


def test_dutch_language_metadata():
    from src.generate_audio.languages import LANGUAGE_FLAGS, LANGUAGE_NAMES

    assert LANGUAGE_NAMES["nld"] == "Dutch"
    assert LANGUAGE_NAMES["nl"] == "Dutch"
    assert LANGUAGE_FLAGS["nld"] == "🇳🇱"
    assert LANGUAGE_FLAGS["nl"] == "🇳🇱"


@pytest.mark.asyncio
async def test_make_audio_deduplicates_concurrent_requests(cli):
    import asyncio
    import time

    generated = {"ready": False, "calls": 0}

    def fake_exists(_path):
        return generated["ready"]

    def fake_gen(*_args, **_kwargs):
        generated["calls"] += 1
        time.sleep(0.15)
        generated["ready"] = True

    with patch(
        "src.generate_audio.generate_audio.wave_file_exists",
        side_effect=fake_exists,
    ), patch(
        "src.generate_audio.generate_audio.generate_tts_audio",
        side_effect=fake_gen,
    ):
        r1, r2 = await asyncio.gather(
            cli.post(f"/{GENERATE_AUDIO_APP_ROUTE}?message=Concurrent&msg_chk_sum=dedup999&lang=it_IT"),
            cli.post(f"/{GENERATE_AUDIO_APP_ROUTE}?message=Concurrent&msg_chk_sum=dedup999&lang=it_IT"),
        )
        d1 = await r1.json()
        d2 = await r2.json()
        assert generated["calls"] == 1
        assert sorted([d1["cached"], d2["cached"]]) == [False, True]


def test_kokoro_cjk_readiness_reflects_installed_deps(tmp_path):
    from src.generate_audio.discovery import _kokoro_lang_deps_ready

    kokoro_dir = tmp_path / "kokoro_tts"
    voices_dir = kokoro_dir / "voices"
    voices_dir.mkdir(parents=True)
    (kokoro_dir / "config.json").write_text("{}")
    (kokoro_dir / "kokoro-v1_0.pth").write_text("model_data")
    (voices_dir / "jf_alpha.pt").write_text("ja")
    (voices_dir / "zf_xiaobei.pt").write_text("zh")
    (voices_dir / "pf_dora.pt").write_text("pt")

    # Missing CJK packages -> ja and zh are reported ready=False, pt stays ready=True
    with patch("src.generate_audio.discovery.importlib.util.find_spec", return_value=None):
        assert _kokoro_lang_deps_ready("ja") is False
        assert _kokoro_lang_deps_ready("zh") is False
        assert _kokoro_lang_deps_ready("pt") is True
        with patch("src.generate_audio.generate_audio.TTS_ENGINE", TTSEngine.PIPER):
            res = scan_installed_languages(base_models_dir=str(tmp_path))
            by_code = {l["code"]: l for l in res["languages"]}
            assert by_code["ja"]["ready"] is False
            assert by_code["zh"]["ready"] is False
            assert by_code["pt"]["ready"] is True

    # Installed CJK packages -> ja and zh report ready=True
    with patch("src.generate_audio.discovery.importlib.util.find_spec", return_value=object()):
        assert _kokoro_lang_deps_ready("ja") is True
        assert _kokoro_lang_deps_ready("zh") is True
        with patch("src.generate_audio.generate_audio.TTS_ENGINE", TTSEngine.PIPER):
            res = scan_installed_languages(base_models_dir=str(tmp_path))
            by_code = {l["code"]: l for l in res["languages"]}
            assert by_code["ja"]["ready"] is True
            assert by_code["zh"]["ready"] is True


@pytest.mark.asyncio
async def test_generate_audio_openapi_spec_and_root_catalog(cli):
    resp_spec = await cli.get("/docs/swagger.json")
    assert resp_spec.status == 200
    spec = await resp_spec.json()
    assert spec["openapi"] == "3.0.3"
    assert spec["info"]["title"] == "generate_audio"
    assert isinstance(spec["paths"], dict)
    assert f"/{GENERATE_AUDIO_APP_ROUTE}" in spec["paths"]
    assert f"/{IS_AUDIO_READY_ENDPOINT}" in spec["paths"]
    assert "/languages" in spec["paths"]

    resp_root = await cli.get("/")
    assert resp_root.status == 200
    catalog = await resp_root.json()
    assert catalog["service"] == "generate_audio"
    assert catalog["openapi_spec"] == "/docs/swagger.json"


def test_silero_number_normalization():
    import re
    from py_phone_caller_utils.py_phone_caller_voices.silero_tts import (
        normalize_numbers_for_silero,
    )

    dtmf_out = normalize_numbers_for_silero("To acknowledge press 4, repeat 5, escalate 6", "en")
    dtmf_lower = dtmf_out.lower()
    assert "four" in dtmf_lower
    assert "five" in dtmf_lower
    assert "six" in dtmf_lower
    assert not re.search(r"\d", dtmf_out)

    ip_out = normalize_numbers_for_silero("Node 10.0.18.1 exceeded 42.5 degrees", "en")
    ip_lower = ip_out.lower()
    assert "ten" in ip_lower
    assert "eighteen" in ip_lower
    assert "forty-two" in ip_lower
    assert not re.search(r"\d", ip_out)
