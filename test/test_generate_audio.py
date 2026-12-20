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


# =========================================================================
# PORTUGUESE (pt_PT / pt_BR) TTS METADATA, ROUTING, DISCOVERY & PRELOAD
# =========================================================================

def test_portuguese_language_metadata():
    from src.generate_audio.languages import (
        KOKORO_VOICE_PREFIX_TO_LANG,
        LANGUAGE_ALIASES,
        LANGUAGE_FLAGS,
        LANGUAGE_NAMES,
    )

    assert LANGUAGE_NAMES["pt"] == "Portuguese"
    assert LANGUAGE_NAMES["por"] == "Portuguese"
    assert LANGUAGE_NAMES["pt_PT"] == "Portuguese (Portugal)"
    assert LANGUAGE_NAMES["pt-PT"] == "Portuguese (Portugal)"
    assert LANGUAGE_NAMES["pt_BR"] == "Portuguese (Brazil)"
    assert LANGUAGE_NAMES["pt-BR"] == "Portuguese (Brazil)"
    assert LANGUAGE_NAMES["p"] == "Portuguese (Brazil)"

    assert LANGUAGE_FLAGS["pt"] == "🇵🇹"
    assert LANGUAGE_FLAGS["por"] == "🇵🇹"
    assert LANGUAGE_FLAGS["pt_PT"] == "🇵🇹"
    assert LANGUAGE_FLAGS["pt-PT"] == "🇵🇹"
    assert LANGUAGE_FLAGS["pt_BR"] == "🇧🇷"
    assert LANGUAGE_FLAGS["pt-BR"] == "🇧🇷"
    assert LANGUAGE_FLAGS["p"] == "🇧🇷"

    for alias in ("p", "por", "pt_pt", "pt-pt", "pt_br", "pt-br"):
        assert LANGUAGE_ALIASES[alias] == "pt"

    assert KOKORO_VOICE_PREFIX_TO_LANG["pf"] == "pt"


def test_portuguese_mms_num2words_and_model_path(tmp_path):
    # Portugal num2words uses European spelling ("dezasseis")
    res_pt = convert_numbers_in_string("Existem 16 alertas", lang="por")
    assert "dezasseis" in res_pt
    assert "16" not in res_pt

    res_pt_pt = convert_numbers_in_string("Existem 16 alertas", lang="pt_PT")
    assert "dezasseis" in res_pt_pt

    # Brazil num2words uses Brazilian spelling ("dezesseis")
    res_pt_br = convert_numbers_in_string("Existem 16 alertas", lang="pt_BR")
    assert "dezesseis" in res_pt_br
    assert "16" not in res_pt_br

    # HF Hub fallback when no local mms-tts-por folder is present
    with patch("os.path.isdir", return_value=False):
        assert resolve_mms_model_path("pt_PT", model_path="/nonexistent/path") == "facebook/mms-tts-por"
        assert resolve_mms_model_path("pt_BR", model_path="/nonexistent/path") == "facebook/mms-tts-por"
        assert resolve_mms_model_path("por", model_path="/nonexistent/path") == "facebook/mms-tts-por"

    # Existing explicit directory is returned directly
    por_dir = tmp_path / "mms-tts-por"
    por_dir.mkdir()
    (por_dir / "config.json").write_text("{}")
    assert resolve_mms_model_path("pt_PT", model_path=str(por_dir)) == str(por_dir)
    assert resolve_mms_model_path("pt_BR", model_path=str(por_dir)) == str(por_dir)


@pytest.mark.parametrize("raw_lang", ["pt", "pt_PT", "pt-PT", "pt_BR", "pt-BR", "p", "por"])
def test_facebook_mms_portuguese_routing(raw_lang):
    with patch("os.path.exists", return_value=True), patch(
        "src.generate_audio.generate_audio.text_to_speech_facebook_mms"
    ) as mock_mms:
        generate_tts_audio(
            "Alerta crítico",
            "/tmp/pt_mms.wav",
            engine=TTSEngine.FACEBOOK_MMS,
            language=raw_lang,
            speed=1.0,
        )
        mock_mms.assert_called_once()
        args, kwargs = mock_mms.call_args
        assert args[1] == "por"
        if raw_lang != "por":
            assert kwargs.get("num2words_lang") == raw_lang
        else:
            assert "num2words_lang" not in kwargs


@pytest.mark.parametrize(
    ("raw_lang", "expected_sixteen", "expected_nineteen"),
    [
        ("pt_BR", "dezesseis", "dezenove"),
        ("pt-BR", "dezesseis", "dezenove"),
        ("p", "dezesseis", "dezenove"),
        ("pt-Latn-BR", "dezesseis", "dezenove"),
        ("pt_PT", "dezasseis", "dezanove"),
        ("pt-PT", "dezasseis", "dezanove"),
        ("pt", "dezasseis", "dezanove"),
        ("por", "dezasseis", "dezanove"),
    ],
)
def test_facebook_mms_portuguese_end_to_end_num2words(
    raw_lang, expected_sixteen, expected_nineteen
):
    """Full generate_tts_audio -> _handle_facebook_mms -> text_to_speech_facebook_mms
    pipeline preserves regional PT-PT vs PT-BR number spelling while targeting mms-tts-por."""
    with patch("os.path.exists", return_value=True), patch(
        "py_phone_caller_utils.py_phone_caller_voices.facebook_mms.create_audio_through_facebook_mms"
    ) as mock_synth:
        generate_tts_audio(
            "Existem 16 alertas e 19 erros",
            "/tmp/pt_mms_e2e.wav",
            engine=TTSEngine.FACEBOOK_MMS,
            language=raw_lang,
            speed=1.0,
        )
        mock_synth.assert_called_once()
        resolved_model_path, converted_text, out_path = mock_synth.call_args.args
        assert "mms-tts-por" in resolved_model_path
        assert expected_sixteen in converted_text
        assert expected_nineteen in converted_text
        assert "16" not in converted_text
        assert "19" not in converted_text
        assert out_path == "/tmp/pt_mms_e2e.wav"


@pytest.mark.parametrize(
    ("raw_lang", "expected_model"),
    [
        ("pt", "pt_PT"),
        ("por", "pt_PT"),
        ("pt_PT", "pt_PT"),
        ("pt-PT", "pt_PT"),
        ("pt_pt", "pt_PT"),
        ("pt_BR", "pt_BR"),
        ("pt-BR", "pt_BR"),
        ("pt_br", "pt_BR"),
        ("p", "pt_BR"),
    ],
)
def test_piper_portuguese_routing(monkeypatch, raw_lang, expected_model):
    from src.generate_audio.generate_audio import text_to_speech_piper_tts

    monkeypatch.delenv("PPC_TTS_SUBPROCESS", raising=False)
    with patch("os.path.exists", return_value=True), patch(
        "py_phone_caller_utils.py_phone_caller_voices.piper_tts.text_to_speech_piper"
    ) as mock_inproc:
        text_to_speech_piper_tts("Alerta de monitorização", "/tmp/pt_piper.wav", language=raw_lang)
        mock_inproc.assert_called_once()
        assert mock_inproc.call_args.kwargs["model_path"].endswith(f"{expected_model}.onnx")


@pytest.mark.parametrize("raw_lang", ["p", "pt", "pt_BR", "pt-BR", "pt_PT", "pt-PT", "por"])
def test_kokoro_portuguese_routing(monkeypatch, raw_lang):
    from src.generate_audio.generate_audio import text_to_speech_kokoro_tts

    monkeypatch.delenv("PPC_TTS_SUBPROCESS", raising=False)
    with patch("os.path.exists", return_value=True), patch(
        "py_phone_caller_utils.py_phone_caller_voices.kokoro_tts.text_to_speech_kokoro"
    ) as mock_inproc:
        text_to_speech_kokoro_tts("Alerta de monitoramento", "/tmp/pt_kokoro.wav", language=raw_lang)
        mock_inproc.assert_called_once()
        assert mock_inproc.call_args.kwargs["lang"] == "p"
        assert mock_inproc.call_args.kwargs["voice_name"] == "pf_dora"


def test_google_gtts_portuguese_routing_and_discovery(tmp_path):
    from py_phone_caller_utils.py_phone_caller_voices import google_gtts
    from src.generate_audio.discovery import _build_google_active_langs

    active = _build_google_active_langs({}, "en")
    codes = [item["code"] for item in active]
    assert len(codes) == 12
    assert "pt_PT" in codes
    assert "pt_BR" in codes

    assert google_gtts.resolve_gtts_params("pt_PT") == ("pt", "pt")
    assert google_gtts.resolve_gtts_params("pt-PT") == ("pt", "pt")
    assert google_gtts.resolve_gtts_params("pt") == ("pt", "pt")
    assert google_gtts.resolve_gtts_params("pt_BR") == ("pt", "com.br")
    assert google_gtts.resolve_gtts_params("pt-BR") == ("pt", "com.br")

    # Backward-compatible 2-arg call when language is None
    with patch("src.generate_audio.generate_audio.create_audio_file") as mock_gtts:
        generate_tts_audio("Hello", "/tmp/chk_none.wav", engine=TTSEngine.GOOGLE_GTTS)
        mock_gtts.assert_called_once_with("Hello", "chk_none")

    # Regional language forwarded when explicitly passed
    with patch("src.generate_audio.generate_audio.create_audio_file") as mock_gtts:
        generate_tts_audio("Olá", "/tmp/chk_br.wav", engine=TTSEngine.GOOGLE_GTTS, language="pt_BR")
        mock_gtts.assert_called_once_with("Olá", "chk_br", lang="pt_BR")

    # End-to-end gTTS constructor call checks tld="pt" vs tld="com.br"
    with patch.object(google_gtts, "SERVING_AUDIO_FOLDER", str(tmp_path)), patch.object(
        google_gtts, "gTTS"
    ) as mock_cls, patch.object(google_gtts, "mp3_to_wave"):
        google_gtts.create_audio_file("Olá Portugal", "msg_pt", lang="pt_PT")
        mock_cls.assert_called_once_with("Olá Portugal", lang="pt", tld="pt")

        mock_cls.reset_mock()
        google_gtts.create_audio_file("Olá Brasil", "msg_br", lang="pt_BR")
        mock_cls.assert_called_once_with("Olá Brasil", lang="pt", tld="com.br")


@pytest.mark.parametrize(
    ("raw_lang", "expected_lang", "expected_tld"),
    [
        ("e", "es", "com"),
        ("a", "en", "com"),
        ("es-419", "es", "com"),
        ("ar-SA", "ar", "com"),
        ("de-AT", "de", "com"),
        ("zh-Hans-CN", "zh-CN", "com"),
        ("he-IL", "iw", "com"),
        ("nl-NL", "nl", "com"),
        ("pt-Latn-BR", "pt", "com.br"),
        ("pt-AO", "pt", "pt"),
        ("klingon", None, "com"),  # falls back to GCLOUD_TTS_LANGUAGE_CODE
    ],
)
def test_google_gtts_legacy_and_unsupported_codes_end_to_end(
    tmp_path, raw_lang, expected_lang, expected_tld
):
    """Full generate_tts_audio -> _handle_google_gtts -> create_audio_file -> real gTTS()
    validation ensures legacy aliases and unsupported codes never raise 'Language not supported'."""
    from gtts import gTTS as real_gtts
    from py_phone_caller_utils.py_phone_caller_voices import google_gtts

    expected_effective_lang = expected_lang or google_gtts.GCLOUD_TTS_LANGUAGE_CODE
    assert google_gtts.resolve_gtts_params(raw_lang) == (expected_effective_lang, expected_tld)

    created_instances = []

    def fake_save(self, path):
        created_instances.append((self.lang, self.tld, path))

    with patch.object(google_gtts, "SERVING_AUDIO_FOLDER", str(tmp_path)), patch.object(
        real_gtts, "save", fake_save
    ), patch.object(google_gtts, "mp3_to_wave") as mock_mp3:
        out_wav = str(tmp_path / f"gtts_{raw_lang.replace('-', '_')}.wav")
        generate_tts_audio(
            "Alert test message",
            out_wav,
            engine=TTSEngine.GOOGLE_GTTS,
            language=raw_lang,
        )
        assert len(created_instances) == 1
        actual_lang, actual_tld, _mp3_path = created_instances[0]
        assert actual_lang == expected_effective_lang
        assert actual_tld == expected_tld
        mock_mp3.assert_called_once()


def test_aws_polly_portuguese_routing_and_discovery():
    from py_phone_caller_utils.py_phone_caller_voices import aws_polly
    from py_phone_caller_utils.py_phone_caller_voices.aws_polly import (
        AWS_POLLY_VOICE,
        resolve_polly_voice,
    )
    from src.generate_audio.discovery import _build_polly_active_langs

    active = _build_polly_active_langs({}, "en-US")
    codes = [item["code"] for item in active]
    assert len(codes) == 12
    assert "pt-PT" in codes
    assert "pt-BR" in codes

    # Portuguese variants route to Ines (PT-PT) and Camila (PT-BR)
    assert resolve_polly_voice("pt-PT") == "Ines"
    assert resolve_polly_voice("pt_PT") == "Ines"
    assert resolve_polly_voice("pt") == "Ines"
    assert resolve_polly_voice("por") == "Ines"
    assert resolve_polly_voice("pt-AO") == "Ines"
    assert resolve_polly_voice("pt-BR") == "Camila"
    assert resolve_polly_voice("pt_BR") == "Camila"
    assert resolve_polly_voice("p") == "Camila"
    assert resolve_polly_voice("pt-Latn-BR") == "Camila"

    # Non-Portuguese languages preserve the operator's configured AWS_POLLY_VOICE
    for non_pt in (None, "", "es", "es-ES", "en", "en-US", "it", "fr", "de", "ru", "klingon"):
        assert resolve_polly_voice(non_pt) == AWS_POLLY_VOICE

    with patch("src.generate_audio.generate_audio.aws_polly_text_to_wave") as mock_polly:
        generate_tts_audio("Olá Portugal", "/tmp/polly_pt.wav", engine=TTSEngine.AWS_POLLY, language="pt_PT")
        mock_polly.assert_called_once_with("Olá Portugal", "/tmp/polly_pt.wav", voice_id="Ines")

    with patch("src.generate_audio.generate_audio.aws_polly_text_to_wave") as mock_polly:
        generate_tts_audio("Olá Brasil", "/tmp/polly_br.wav", engine=TTSEngine.AWS_POLLY, language="pt-BR")
        mock_polly.assert_called_once_with("Olá Brasil", "/tmp/polly_br.wav", voice_id="Camila")

    # Non-Portuguese language keeps 2-arg call so configured AWS_POLLY_VOICE is preserved
    with patch("src.generate_audio.generate_audio.aws_polly_text_to_wave") as mock_polly:
        generate_tts_audio("Hola alerta", "/tmp/polly_es.wav", engine=TTSEngine.AWS_POLLY, language="es")
        mock_polly.assert_called_once_with("Hola alerta", "/tmp/polly_es.wav")

    # Full pipeline check against aws_polly.text_to_pcm verifies actual VoiceId passed to Polly
    with patch.object(aws_polly, "text_to_pcm", return_value=None) as mock_pcm:
        generate_tts_audio("Hola alerta", "/tmp/polly_es_e2e.wav", engine=TTSEngine.AWS_POLLY, language="es")
        assert mock_pcm.call_args.kwargs["voice_id"] == AWS_POLLY_VOICE

        mock_pcm.reset_mock()
        generate_tts_audio("Alert", "/tmp/polly_none_e2e.wav", engine=TTSEngine.AWS_POLLY)
        assert mock_pcm.call_args.kwargs["voice_id"] == AWS_POLLY_VOICE

        mock_pcm.reset_mock()
        generate_tts_audio("Olá Portugal", "/tmp/polly_pt_e2e.wav", engine=TTSEngine.AWS_POLLY, language="pt_PT")
        assert mock_pcm.call_args.kwargs["voice_id"] == "Ines"

        mock_pcm.reset_mock()
        generate_tts_audio("Olá Brasil", "/tmp/polly_br_e2e.wav", engine=TTSEngine.AWS_POLLY, language="pt_BR")
        assert mock_pcm.call_args.kwargs["voice_id"] == "Camila"


def test_settings_preload_includes_portuguese_models():
    from py_phone_caller_utils.config import settings

    preload = settings.generate_audio.preload
    assert "por" in preload.facebook_mms
    assert "pt_PT" in preload.piper_tts
    assert "pt_BR" in preload.piper_tts
