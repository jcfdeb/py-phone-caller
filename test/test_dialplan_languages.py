"""
Unit tests for shared dialplan language normalization, layered precedence
resolution, configuration defaults, Piccolo table columns, and schema repair.
"""

from __future__ import annotations

import hashlib
import importlib.util
import json
import math
from pathlib import Path
import shutil
import struct
import sys
from unittest.mock import AsyncMock, patch
import wave

import pytest
from dynaconf import Dynaconf

import py_phone_caller_utils
from py_phone_caller_utils.config import CONFIG_DIR, settings
from py_phone_caller_utils.dialplan_languages import (
    DEFAULT_DIALPLAN_LANGUAGE,
    DIALPLAN_LANGUAGE_NAMES,
    SUPPORTED_DIALPLAN_LANGUAGES,
    normalize_dialplan_language,
    parse_explicit_dialplan_language,
    resolve_dialplan_language,
)
from py_phone_caller_utils.py_phone_caller_db.py_phone_caller_piccolo_app.tables import (
    Calls,
    ScheduledCalls,
)


def test_supported_dialplan_languages_and_reexports():
    assert SUPPORTED_DIALPLAN_LANGUAGES == (
        "en",
        "es",
        "it",
        "fr",
        "de",
        "ru",
        "zh",
        "hi",
        "he",
        "ar",
        "pt_PT",
        "pt_BR",
    )
    assert DIALPLAN_LANGUAGE_NAMES["pt_PT"] == "Português (Portugal)"
    assert DIALPLAN_LANGUAGE_NAMES["pt_BR"] == "Português (Brasil)"
    assert DEFAULT_DIALPLAN_LANGUAGE == "en"
    assert py_phone_caller_utils.SUPPORTED_DIALPLAN_LANGUAGES == SUPPORTED_DIALPLAN_LANGUAGES
    assert py_phone_caller_utils.DEFAULT_DIALPLAN_LANGUAGE == "en"
    assert py_phone_caller_utils.normalize_dialplan_language is normalize_dialplan_language
    assert py_phone_caller_utils.parse_explicit_dialplan_language is parse_explicit_dialplan_language
    assert py_phone_caller_utils.resolve_dialplan_language is resolve_dialplan_language


def test_parse_explicit_dialplan_language():
    assert parse_explicit_dialplan_language(None) is None
    assert parse_explicit_dialplan_language("") is None
    assert parse_explicit_dialplan_language("   ") is None
    assert parse_explicit_dialplan_language("fr") == "fr"
    assert parse_explicit_dialplan_language(" it_IT ") == "it"
    assert parse_explicit_dialplan_language("spa") == "es"
    assert parse_explicit_dialplan_language("he_IL") == "he"
    assert parse_explicit_dialplan_language("arb") == "ar"
    assert parse_explicit_dialplan_language("pt_PT") == "pt_PT"
    assert parse_explicit_dialplan_language("pt-PT") == "pt_PT"
    assert parse_explicit_dialplan_language("pt") == "pt_PT"
    assert parse_explicit_dialplan_language("por") == "pt_PT"
    assert parse_explicit_dialplan_language("pt_BR") == "pt_BR"
    assert parse_explicit_dialplan_language("pt-BR") == "pt_BR"
    assert parse_explicit_dialplan_language("p") == "pt_BR"
    for invalid in ("klingon", "nl", "br", 123, ["en"]):
        with pytest.raises(ValueError, match="Unsupported dialplan language"):
            parse_explicit_dialplan_language(invalid)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # Canonical 10 codes & casing/whitespace variants
        ("en", "en"),
        ("EN", "en"),
        (" es ", "es"),
        ("it", "it"),
        ("fr", "fr"),
        ("de", "de"),
        ("ru", "ru"),
        ("zh", "zh"),
        ("hi", "hi"),
        ("he", "he"),
        ("ar", "ar"),
        # ISO-639-2/3 and deprecated codes
        ("eng", "en"),
        ("spa", "es"),
        ("ita", "it"),
        ("fra", "fr"),
        ("fre", "fr"),
        ("deu", "de"),
        ("ger", "de"),
        ("rus", "ru"),
        ("zho", "zh"),
        ("chi", "zh"),
        ("cmn", "zh"),
        ("hin", "hi"),
        ("heb", "he"),
        ("iw", "he"),
        ("ara", "ar"),
        ("arb", "ar"),
        # Kokoro / Silero / MMS shorthands
        ("a", "en"),
        ("b", "en"),
        ("e", "es"),
        ("i", "it"),
        ("f", "fr"),
        ("z", "zh"),
        ("h", "hi"),
        ("indic", "hi"),
        # Regional / Piper / BCP-47 locale tags
        ("en_US", "en"),
        ("EN_us", "en"),
        ("en-GB", "en"),
        ("es_ES", "es"),
        ("es-MX", "es"),
        ("es-419", "es"),
        ("es-CL", "es"),
        ("it_IT", "it"),
        ("fr-CA", "fr"),
        ("de_DE", "de"),
        ("de-CH", "de"),
        ("ru_RU", "ru"),
        ("zh_CN", "zh"),
        ("zh-Hans-CN", "zh"),
        ("cmn-CN", "zh"),
        ("cmn_Hant_TW", "zh"),
        ("hi_IN", "hi"),
        ("he_IL", "he"),
        ("iw-IL", "he"),
        ("ar_JO", "ar"),
        ("ar-SA", "ar"),
        ("arb-EG", "ar"),
        # Full language names
        ("English", "en"),
        ("Español", "es"),
        ("italiano", "it"),
        ("français", "fr"),
        ("Deutsch", "de"),
        ("Russian", "ru"),
        ("Mandarin", "zh"),
        ("Hindi", "hi"),
        ("Hebrew", "he"),
        ("Arabic", "ar"),
        # Portuguese (Portugal — canonical pt_PT & regionless defaults)
        ("pt_PT", "pt_PT"),
        ("pt-PT", "pt_PT"),
        ("pt_pt", "pt_PT"),
        ("pt-pt", "pt_PT"),
        (" PT_pt ", "pt_PT"),
        ("pt", "pt_PT"),
        ("PT", "pt_PT"),
        ("por", "pt_PT"),
        ("Portuguese", "pt_PT"),
        ("portugues", "pt_PT"),
        ("português", "pt_PT"),
        ("pt_EU", "pt_PT"),
        ("pt-eu", "pt_PT"),
        ("pt-Latn-PT", "pt_PT"),
        ("pt-AO", "pt_PT"),
        ("pt-MZ", "pt_PT"),
        # Portuguese (Brazil — canonical pt_BR & Kokoro shorthand 'p')
        ("pt_BR", "pt_BR"),
        ("pt-BR", "pt_BR"),
        ("pt_br", "pt_BR"),
        ("pt-br", "pt_BR"),
        (" PT-br ", "pt_BR"),
        ("p", "pt_BR"),
        ("P", "pt_BR"),
        ("brazilian", "pt_BR"),
        ("Portuguese (Brazil)", "pt_BR"),
        ("pt-Latn-BR", "pt_BR"),
        ("pt_Latn_BR", "pt_BR"),
        ("por-BR", "pt_BR"),
    ],
)
def test_normalize_dialplan_language_aliases(raw: str, expected: str):
    assert normalize_dialplan_language(raw) == expected
    assert normalize_dialplan_language(raw, strict=True) == expected


@pytest.mark.parametrize("empty_value", [None, "", "   ", "\t\n"])
def test_normalize_dialplan_language_empty_returns_none(empty_value):
    assert normalize_dialplan_language(empty_value, strict=False) is None
    assert normalize_dialplan_language(empty_value, strict=True) is None


@pytest.mark.parametrize(
    "unsupported",
    [
        "nl",
        "nl_NL",
        "nld",
        "ja",
        "jpn",
        "j",
        "br",
        "klingon",
        "en-klingon",
        "en_US_extra_bad",
        "123",
        123,
    ],
)
def test_normalize_dialplan_language_unrecognized_and_strict(unsupported):
    assert normalize_dialplan_language(unsupported, strict=False) is None
    with pytest.raises(ValueError, match="Unsupported dialplan language"):
        normalize_dialplan_language(unsupported, strict=True)


def test_resolve_dialplan_language_precedence():
    # 1. Explicit dialplan_lang wins over tts_lang and default_lang
    assert resolve_dialplan_language("fr", "spa", "it") == "fr"
    assert resolve_dialplan_language("en_US", "spa", "es") == "en"
    assert resolve_dialplan_language("arb", "it_IT", "de") == "ar"
    assert resolve_dialplan_language("pt_PT", "pt_BR", "en") == "pt_PT"
    assert resolve_dialplan_language("pt-BR", "por", "pt_PT") == "pt_BR"

    # 2. Empty/None dialplan_lang falls through to tts_lang
    assert resolve_dialplan_language(None, "spa", "it") == "es"
    assert resolve_dialplan_language("", "it_IT", "fr") == "it"
    assert resolve_dialplan_language("   ", "cmn", "de") == "zh"
    assert resolve_dialplan_language(None, "heb", "en") == "he"
    assert resolve_dialplan_language(None, "arb", "en") == "ar"
    assert resolve_dialplan_language(None, "e", "en") == "es"
    assert resolve_dialplan_language(None, "pt_BR", "en") == "pt_BR"
    assert resolve_dialplan_language(None, "por", "en") == "pt_PT"
    assert resolve_dialplan_language(None, "pt", "en") == "pt_PT"
    assert resolve_dialplan_language(None, "p", "en") == "pt_BR"

    # 3. Unsupported TTS language (e.g. nl, ja, jpn) falls through to default_lang
    assert resolve_dialplan_language(None, "nl", "de") == "de"
    assert resolve_dialplan_language(None, "ja", "ru_RU") == "ru"
    assert resolve_dialplan_language(None, "jpn", configured_default="es") == "es"

    # 4. Missing dialplan_lang and tts_lang inherits configured default
    assert resolve_dialplan_language(None, None, "it") == "it"
    assert resolve_dialplan_language(configured_default="he_IL") == "he"

    # 5. Hard fallback to 'en' when everything is empty or unrecognized
    assert resolve_dialplan_language() == "en"
    assert resolve_dialplan_language(None, None, None) == "en"
    assert resolve_dialplan_language(None, "nl", "unknown") == "en"


@pytest.mark.parametrize("bad_override", ["klingon", "nl", "ja", "br", "en-invalid", 99])
def test_resolve_dialplan_language_raises_on_invalid_explicit_override(bad_override):
    with pytest.raises(ValueError, match="Unsupported dialplan language"):
        resolve_dialplan_language(dialplan_lang=bad_override, tts_lang="es", default_lang="it")


def test_settings_default_and_dynaconf_env_override(monkeypatch):
    assert settings.asterisk_call.dialplan_language == "en"

    monkeypatch.setenv("DYNACONF_ASTERISK_CALL__DIALPLAN_LANGUAGE", "es")
    reloaded = Dynaconf(
        envvar_prefix="DYNACONF",
        settings_files=[CONFIG_DIR / "settings.toml"],
        environments=False,
        merge_enabled=True,
    )
    assert reloaded.asterisk_call.dialplan_language == "es"


def test_piccolo_tables_define_dialplan_lang_column():
    for table_cls in (Calls, ScheduledCalls):
        assert hasattr(table_cls, "dialplan_lang")
        col = table_cls.dialplan_lang
        assert col._meta.db_column_name == "dialplan_lang"
        assert col.length == 16
        assert col.default == ""


@pytest.mark.asyncio
async def test_repair_existing_schema_adds_dialplan_lang_idempotently():
    from caller_register.migrations import repair_existing_schema

    executed_ddl: list[str] = []

    async def capture_ddl(sql: str):
        executed_ddl.append(sql)

    with patch("caller_register.migrations.DB.run_ddl", new_callable=AsyncMock, side_effect=capture_ddl):
        assert await repair_existing_schema() is True
        assert await repair_existing_schema() is True

    calls_ddls = [s for s in executed_ddl if "ALTER TABLE calls" in s]
    sched_ddls = [s for s in executed_ddl if "ALTER TABLE scheduled_calls" in s]

    assert len(calls_ddls) == 2
    assert len(sched_ddls) == 2
    for ddl in calls_ddls:
        assert "ADD COLUMN IF NOT EXISTS dialplan_lang varchar(16) DEFAULT '' NOT NULL" in ddl
    for ddl in sched_ddls:
        assert "ADD COLUMN IF NOT EXISTS dialplan_lang varchar(16) DEFAULT '' NOT NULL" in ddl


REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS_AUDIO_DIR = REPO_ROOT / "assets" / "generic-audio-for-dialplan"
ANSIBLE_SOUNDS_DIR = (
    REPO_ROOT
    / "deploy"
    / "ansible"
    / "roles"
    / "asterisk_py_phone_caller"
    / "files"
    / "sounds"
)
GENERATOR_SCRIPT_PATH = (
    REPO_ROOT / "assets" / "scripts" / "audio" / "generate_dialplan_prompts.py"
)

EXPECTED_PROMPT_KEYS = (
    "greeting-message",
    "press-4-for-acknowledgement",
    "acknowledgement-extended",
    "no-other-oncall-contact",
    "escalating-to-next-contact",
    "goodbye-message",
)

ORIGINAL_ENGLISH_PROMPTS = (
    "greeting-message",
    "press-4-for-acknowledgement",
    "acknowledgement-extended",
    "no-other-oncall-contact",
    "escalating-to-next-contact",
)


def _load_generator_module():
    module_name = "generate_dialplan_prompts"
    if module_name in sys.modules:
        return sys.modules[module_name]
    spec = importlib.util.spec_from_file_location(module_name, GENERATOR_SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_bundled_72_wav_and_mp3_assets_and_ansible_mirror():
    """Verify all 72 WAV/MP3 assets exist, match 8 kHz mono 16-bit PCM, and sync to Ansible."""
    generator = _load_generator_module()
    assert generator.PROMPT_KEYS == EXPECTED_PROMPT_KEYS

    checked_wav_hashes: dict[tuple[str, str], str] = {}
    for lang in SUPPORTED_DIALPLAN_LANGUAGES:
        for prompt in EXPECTED_PROMPT_KEYS:
            asset_wav = ASSETS_AUDIO_DIR / lang / f"{prompt}.wav"
            asset_mp3 = ASSETS_AUDIO_DIR / lang / f"{prompt}.mp3"
            ansible_wav = ANSIBLE_SOUNDS_DIR / lang / f"{prompt}.wav"

            assert asset_wav.is_file(), f"Missing WAV asset: {asset_wav}"
            assert asset_mp3.is_file(), f"Missing MP3 asset: {asset_mp3}"
            assert ansible_wav.is_file(), f"Missing Ansible WAV asset: {ansible_wav}"

            # Validate WAV headers directly with stdlib wave module
            with wave.open(str(asset_wav), "rb") as wav_file:
                assert wav_file.getnchannels() == 1, f"{asset_wav} must be mono"
                assert wav_file.getsampwidth() == 2, f"{asset_wav} must be 16-bit PCM"
                assert wav_file.getframerate() == 8000, f"{asset_wav} must be 8000 Hz"
                assert wav_file.getcomptype() == "NONE", f"{asset_wav} must be uncompressed PCM"
                assert wav_file.getnframes() > 0, f"{asset_wav} has zero frames"

            # Validate non-silent speech signal and MP3 decode/duration via generator helpers
            metrics = generator.inspect_wav(asset_wav)
            assert metrics.duration_seconds >= 0.4
            assert metrics.rms >= 0.01
            assert (
                generator.verify_mp3_file(
                    asset_mp3,
                    expected_duration_seconds=metrics.duration_seconds,
                )
                >= 256
            )

            # Ansible sounds/<lang>/*.wav must be byte-identical to assets/<lang>/*.wav
            asset_hash = _sha256(asset_wav)
            assert _sha256(ansible_wav) == asset_hash, (
                f"Ansible mirror mismatch for {lang}/{prompt}.wav"
            )
            checked_wav_hashes[(lang, prompt)] = asset_hash

    assert len(checked_wav_hashes) == 72
    # Every (lang, prompt) file must be distinct (no mislabeled duplicates across languages)
    assert len(set(checked_wav_hashes.values())) == 72


def test_original_english_recordings_preserved_byte_for_byte():
    """Original top-level English prompts must remain preserved inside en/ and Ansible en/."""
    for prompt in ORIGINAL_ENGLISH_PROMPTS:
        top_wav = ASSETS_AUDIO_DIR / f"{prompt}.wav"
        top_mp3 = ASSETS_AUDIO_DIR / f"{prompt}.mp3"
        en_wav = ASSETS_AUDIO_DIR / "en" / f"{prompt}.wav"
        en_mp3 = ASSETS_AUDIO_DIR / "en" / f"{prompt}.mp3"
        ansible_en_wav = ANSIBLE_SOUNDS_DIR / "en" / f"{prompt}.wav"

        assert top_wav.is_file()
        assert top_mp3.is_file()
        assert _sha256(en_wav) == _sha256(top_wav)
        assert _sha256(en_mp3) == _sha256(top_mp3)
        assert _sha256(ansible_en_wav) == _sha256(top_wav)


def test_prompt_catalog_covers_all_12_languages_and_6_prompts():
    generator = _load_generator_module()
    assert tuple(generator.PROMPT_CATALOG.keys()) == SUPPORTED_DIALPLAN_LANGUAGES
    for lang in SUPPORTED_DIALPLAN_LANGUAGES:
        prompts = generator.PROMPT_CATALOG[lang]
        assert tuple(prompts.keys()) == EXPECTED_PROMPT_KEYS
        for prompt_key, text in prompts.items():
            assert isinstance(text, str) and text.strip(), f"Empty text for {lang}/{prompt_key}"
        assert "4" in prompts["press-4-for-acknowledgement"]
        for digit in ("4", "5", "6"):
            assert digit in prompts["acknowledgement-extended"]

    # Regional Portuguese vocabulary distinction
    assert "monitorização" in generator.PROMPT_CATALOG["pt_PT"]["greeting-message"]
    assert "carregue na tecla 4" in generator.PROMPT_CATALOG["pt_PT"]["press-4-for-acknowledgement"]
    assert "contacto de prevenção" in generator.PROMPT_CATALOG["pt_PT"]["acknowledgement-extended"]
    assert "Adeus" in generator.PROMPT_CATALOG["pt_PT"]["goodbye-message"]

    assert "monitoramento" in generator.PROMPT_CATALOG["pt_BR"]["greeting-message"]
    assert "pressione 4" in generator.PROMPT_CATALOG["pt_BR"]["press-4-for-acknowledgement"]
    assert "contato de plantão" in generator.PROMPT_CATALOG["pt_BR"]["acknowledgement-extended"]
    assert "Até logo" in generator.PROMPT_CATALOG["pt_BR"]["goodbye-message"]

    # Engine mappings for pt_PT and pt_BR
    assert generator.GTTS_LANGUAGE_MAP["pt_PT"] == "pt"
    assert generator.GTTS_LANGUAGE_MAP["pt_BR"] == "pt"
    assert generator.GTTS_TLD_MAP["pt_PT"] == "pt"
    assert generator.GTTS_TLD_MAP["pt_BR"] == "com.br"
    assert generator.EDGE_TTS_VOICE_MAP["pt_PT"] == "pt-PT-RaquelNeural"
    assert generator.EDGE_TTS_VOICE_MAP["pt_BR"] == "pt-BR-FranciscaNeural"
    assert "pt_PT" in generator.PIPER_PREFERRED_SUBDIRS["pt_PT"]
    assert "pt_BR" in generator.PIPER_PREFERRED_SUBDIRS["pt_BR"]
    assert "pt" not in generator.PIPER_PREFERRED_SUBDIRS["pt_PT"]
    assert "pt" not in generator.PIPER_PREFERRED_SUBDIRS["pt_BR"]
    assert generator.KOKORO_LANGUAGE_VOICE_MAP["pt_PT"] == ("p", "pf_dora")
    assert generator.KOKORO_LANGUAGE_VOICE_MAP["pt_BR"] == ("p", "pf_dora")
    assert generator.MMS_LANGUAGE_MAP["pt_PT"] == "por"
    assert generator.MMS_LANGUAGE_MAP["pt_BR"] == "por"
    assert "kokoro_tts" not in generator.get_auto_engine_order("pt_PT")
    assert "facebook_mms" not in generator.get_auto_engine_order("pt_PT")
    assert generator.get_auto_engine_order("pt_PT") == ("piper_tts", "google_gtts", "edge_tts")
    assert generator.get_auto_engine_order("pt_BR") == generator.AUTO_ENGINE_ORDER


def test_generator_portuguese_gtts_tld_and_piper_lookup(tmp_path, monkeypatch):
    generator = _load_generator_module()

    captured: list[tuple[str, str, str, bool]] = []

    class _FakeGTTS:
        def __init__(self, *, text: str, lang: str, tld: str = "com", slow: bool = False):
            captured.append((text, lang, tld, slow))

        def save(self, out_path: str) -> None:
            Path(out_path).write_bytes(b"ID3" + b"\x00" * 300)

    monkeypatch.setattr("gtts.gTTS", _FakeGTTS)
    generator._synthesize_google_gtts(
        "Olá.", "pt_PT", tmp_path / "pt_pt_raw", models_dir=tmp_path, speed=1.0
    )
    generator._synthesize_google_gtts(
        "Olá.", "pt_BR", tmp_path / "pt_br_raw", models_dir=tmp_path, speed=1.0
    )
    assert captured == [
        ("Olá.", "pt", "pt", False),
        ("Olá.", "pt", "com.br", False),
    ]

    # Case-insensitive Piper subdir lookup for pt_PT and pt_BR
    models_dir = tmp_path / "models"
    pt_pt_dir = models_dir / "piper_tts" / "pt_pt"
    pt_br_dir = models_dir / "piper_tts" / "pt_BR"
    pt_pt_dir.mkdir(parents=True)
    pt_br_dir.mkdir(parents=True)
    (pt_pt_dir / "pt_PT-tugao-medium.onnx").write_bytes(b"onnx")
    (pt_pt_dir / "pt_PT-tugao-medium.onnx.json").write_text("{}", encoding="utf-8")
    (pt_br_dir / "pt_BR-faber-medium.onnx").write_bytes(b"onnx")
    (pt_br_dir / "pt_BR-faber-medium.onnx.json").write_text("{}", encoding="utf-8")

    found_pt = generator._find_piper_model("pt_PT", models_dir)
    found_br = generator._find_piper_model("pt_BR", models_dir)
    assert found_pt is not None and found_pt[0].name == "pt_PT-tugao-medium.onnx"
    assert found_br is not None and found_br[0].name == "pt_BR-faber-medium.onnx"


def test_generator_piper_lookup_excludes_ambiguous_pt_for_regional_codes(tmp_path):
    generator = _load_generator_module()
    models_dir = tmp_path / "models"

    # Ambiguous generic 'pt' Piper directory must NOT satisfy pt_PT or pt_BR
    ambiguous_pt_dir = models_dir / "piper_tts" / "pt"
    ambiguous_pt_dir.mkdir(parents=True)
    (ambiguous_pt_dir / "pt-generic.onnx").write_bytes(b"onnx")
    (ambiguous_pt_dir / "pt-generic.onnx.json").write_text("{}", encoding="utf-8")

    assert generator._find_piper_model("pt_PT", models_dir) is None
    assert generator._find_piper_model("pt_BR", models_dir) is None

    # Adding pt_BR satisfies pt_BR only (not pt_PT)
    pt_br_dir = models_dir / "piper_tts" / "pt-br"
    pt_br_dir.mkdir(parents=True)
    (pt_br_dir / "pt_BR-faber-medium.onnx").write_bytes(b"onnx")
    (pt_br_dir / "pt_BR-faber-medium.onnx.json").write_text("{}", encoding="utf-8")

    assert generator._find_piper_model("pt_PT", models_dir) is None
    found_br = generator._find_piper_model("pt_BR", models_dir)
    assert found_br is not None and found_br[0].name == "pt_BR-faber-medium.onnx"

    # Adding hyphenated pt-pt satisfies pt_PT only
    pt_pt_dir = models_dir / "piper_tts" / "pt-pt"
    pt_pt_dir.mkdir(parents=True)
    (pt_pt_dir / "pt_PT-tugao-medium.onnx").write_bytes(b"onnx")
    (pt_pt_dir / "pt_PT-tugao-medium.onnx.json").write_text("{}", encoding="utf-8")

    found_pt = generator._find_piper_model("pt_PT", models_dir)
    assert found_pt is not None and found_pt[0].name == "pt_PT-tugao-medium.onnx"

    # Non-regional languages (e.g. 'it') still fall back to their base subdir
    it_dir = models_dir / "piper_tts" / "it"
    it_dir.mkdir(parents=True)
    (it_dir / "it_IT-riccardo-x_low.onnx").write_bytes(b"onnx")
    (it_dir / "it_IT-riccardo-x_low.onnx.json").write_text("{}", encoding="utf-8")
    found_it = generator._find_piper_model("it", models_dir)
    assert found_it is not None and found_it[0].name == "it_IT-riccardo-x_low.onnx"


def test_generator_auto_engine_selection_for_pt_pt_and_pt_br(tmp_path, monkeypatch):
    generator = _load_generator_module()
    models_dir = tmp_path / "models"

    # Populate ambiguous Piper 'pt', Kokoro pf_dora, and MMS 'por' — NO regional pt_PT/pt_BR Piper
    ambiguous_pt_dir = models_dir / "piper_tts" / "pt"
    ambiguous_pt_dir.mkdir(parents=True)
    (ambiguous_pt_dir / "pt-generic.onnx").write_bytes(b"onnx")
    (ambiguous_pt_dir / "pt-generic.onnx.json").write_text("{}", encoding="utf-8")

    kokoro_voices_dir = models_dir / "kokoro_tts" / "voices"
    kokoro_voices_dir.mkdir(parents=True)
    (models_dir / "kokoro_tts" / "kokoro-v1_0.pth").write_bytes(b"pth")
    (kokoro_voices_dir / "pf_dora.pt").write_bytes(b"voice")

    (models_dir / "facebook" / "mms-tts-por").mkdir(parents=True)

    kokoro_calls: list[tuple[str, str]] = []
    gtts_calls: list[tuple[str, str]] = []
    piper_calls: list[str] = []

    def _fake_kokoro(text, output_path, voice_name, lang, speed, model_path, voices_path):
        del text, speed, model_path, voices_path
        kokoro_calls.append((lang, voice_name))
        Path(output_path).write_bytes(b"RIFF" + b"\x00" * 64)

    class _FakeGTTS:
        def __init__(self, *, text: str, lang: str, tld: str = "com", slow: bool = False):
            del text, slow
            gtts_calls.append((lang, tld))

        def save(self, out_path: str) -> None:
            Path(out_path).write_bytes(b"ID3" + b"\x00" * 300)

    def _fake_piper(text, model_path, config_path, output_path, speed, target_sample_rate):
        del text, config_path, speed, target_sample_rate
        piper_calls.append(Path(model_path).name)
        Path(output_path).write_bytes(b"RIFF" + b"\x00" * 64)

    monkeypatch.setattr(
        "py_phone_caller_utils.py_phone_caller_voices.kokoro_tts.text_to_speech_kokoro",
        _fake_kokoro,
    )
    monkeypatch.setattr("gtts.gTTS", _FakeGTTS)
    monkeypatch.setattr(
        "py_phone_caller_utils.py_phone_caller_voices.piper_tts.text_to_speech_piper",
        _fake_piper,
    )

    # 1. pt_PT + auto with missing pt_PT Piper and available Kokoro -> selects google_gtts (tld="pt")
    _, used_pt_pt = generator.synthesize_raw_audio(
        "Olá.", "pt_PT", "auto", tmp_path / "pt_pt_auto", models_dir=models_dir
    )
    assert used_pt_pt == "google_gtts"
    assert gtts_calls == [("pt", "pt")]
    assert kokoro_calls == []
    assert piper_calls == []

    # 2. pt_BR + auto with missing pt_BR Piper and available Kokoro -> selects kokoro_tts (pf_dora)
    _, used_pt_br = generator.synthesize_raw_audio(
        "Olá.", "pt_BR", "auto", tmp_path / "pt_br_auto", models_dir=models_dir
    )
    assert used_pt_br == "kokoro_tts"
    assert kokoro_calls == [("p", "pf_dora")]
    assert piper_calls == []

    # 3. Explicit --engine kokoro_tts for pt_PT still works as specified
    _, used_explicit_kokoro = generator.synthesize_raw_audio(
        "Olá.", "pt_PT", "kokoro_tts", tmp_path / "pt_pt_kokoro", models_dir=models_dir
    )
    assert used_explicit_kokoro == "kokoro_tts"
    assert kokoro_calls == [("p", "pf_dora"), ("p", "pf_dora")]

    # 4. pt_PT + auto when google_gtts and edge_tts are unavailable must fail rather than pick Kokoro
    def _fail_unavailable(*_args, **_kwargs):
        raise generator.EngineUnavailableError("unavailable in test")

    monkeypatch.setitem(generator.ENGINE_DISPATCH, "google_gtts", _fail_unavailable)
    monkeypatch.setitem(generator.ENGINE_DISPATCH, "edge_tts", _fail_unavailable)
    with pytest.raises(generator.EngineUnavailableError, match="pt_PT"):
        generator.synthesize_raw_audio(
            "Olá.", "pt_PT", "auto", tmp_path / "pt_pt_fail", models_dir=models_dir
        )
    assert len(kokoro_calls) == 2  # Kokoro was never called by auto for pt_PT

    # 5. Adding a genuine regional pt_PT Piper model makes auto select piper_tts first
    pt_pt_dir = models_dir / "piper_tts" / "pt_PT"
    pt_pt_dir.mkdir(parents=True)
    (pt_pt_dir / "pt_PT-tugao-medium.onnx").write_bytes(b"onnx")
    (pt_pt_dir / "pt_PT-tugao-medium.onnx.json").write_text("{}", encoding="utf-8")

    _, used_pt_pt_piper = generator.synthesize_raw_audio(
        "Olá.", "pt_PT", "auto", tmp_path / "pt_pt_piper", models_dir=models_dir
    )
    assert used_pt_pt_piper == "piper_tts"
    assert piper_calls == ["pt_PT-tugao-medium.onnx"]


def test_generator_cli_verify_and_list_catalog(capsys):
    generator = _load_generator_module()
    assert generator.main(["--verify"]) == 0

    assert (
        generator.main(
            ["--list-catalog", "--languages", "spa,he_IL,pt,pt-BR", "--prompts", "goodbye-message"]
        )
        == 0
    )
    payload = json.loads(capsys.readouterr().out)
    assert set(payload.keys()) == {"es", "he", "pt_PT", "pt_BR"}
    assert set(payload["es"].keys()) == {"goodbye-message"}
    assert set(payload["he"].keys()) == {"goodbye-message"}
    assert payload["pt_PT"]["goodbye-message"] == "Obrigado. Adeus."
    assert payload["pt_BR"]["goodbye-message"] == "Obrigado. Até logo."


def test_generator_explicit_failure_on_unavailable_engine_or_model(tmp_path):
    generator = _load_generator_module()

    with pytest.raises(generator.EngineUnavailableError, match="Unsupported TTS engine"):
        generator.normalize_engine_name("nonexistent_tts")

    empty_models = tmp_path / "models"
    empty_models.mkdir()
    with pytest.raises(generator.EngineUnavailableError, match="No local Piper ONNX model"):
        generator.synthesize_raw_audio(
            "Hello.",
            "ar",
            "piper_tts",
            tmp_path / "out",
            models_dir=empty_models,
        )

    rc = generator.main(
        [
            "--languages",
            "ar",
            "--prompts",
            "goodbye-message",
            "--engine",
            "piper_tts",
            "--models-dir",
            str(empty_models),
            "--assets-dir",
            str(tmp_path / "assets"),
        ]
    )
    assert rc == 1


def test_inspect_wav_rejects_silent_and_wrong_sample_rate(tmp_path):
    generator = _load_generator_module()

    silent_wav = tmp_path / "silent.wav"
    with wave.open(str(silent_wav), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(8000)
        wav_file.writeframes(struct.pack("<8000h", *([0] * 8000)))
    with pytest.raises(generator.AudioVerificationError, match="silent"):
        generator.inspect_wav(silent_wav)

    bad_sr_wav = tmp_path / "bad_sr.wav"
    with wave.open(str(bad_sr_wav), "wb") as wav_file:
        wav_file.setnchannels(1)
        wav_file.setsampwidth(2)
        wav_file.setframerate(16000)
        wav_file.writeframes(struct.pack("<16000h", *([5000] * 16000)))
    with pytest.raises(generator.AudioVerificationError, match="8000 Hz"):
        generator.inspect_wav(bad_sr_wav)


def _write_tone_wav(
    path: Path,
    *,
    sample_rate: int = 8000,
    channels: int = 1,
    duration_seconds: float = 1.2,
    freq_hz: float = 440.0,
    amplitude: int = 12000,
) -> Path:
    """Create a synthetic non-silent PCM WAV tone for offline tests."""
    path.parent.mkdir(parents=True, exist_ok=True)
    frame_count = int(sample_rate * duration_seconds)
    samples: list[int] = []
    for idx in range(frame_count):
        val = int(amplitude * math.sin(2.0 * math.pi * freq_hz * idx / sample_rate))
        samples.extend([val] * channels)
    with wave.open(str(path), "wb") as wav_file:
        wav_file.setnchannels(channels)
        wav_file.setsampwidth(2)
        wav_file.setframerate(sample_rate)
        wav_file.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return path


def _make_valid_bundle_pair(
    generator,
    tmp_path: Path,
    *,
    lang: str = "zh",
    prompt: str = "goodbye-message",
    duration_seconds: float = 1.8,
    freq_hz: float = 440.0,
) -> tuple[Path, Path]:
    """Create a valid isolated assets_dir + synced ansible_dir pair under tmp_path."""
    assets_dir = tmp_path / "assets"
    ansible_dir = tmp_path / "ansible_sounds"
    raw_wav = _write_tone_wav(
        tmp_path / f"raw_{lang}_{prompt}.wav",
        sample_rate=16000,
        channels=1,
        duration_seconds=duration_seconds,
        freq_hz=freq_hz,
    )
    generator.convert_to_asterisk_wav_and_mp3(
        raw_wav,
        assets_dir / lang / f"{prompt}.wav",
        assets_dir / lang / f"{prompt}.mp3",
    )
    generator.sync_to_ansible(
        languages=[lang],
        prompts=[prompt],
        assets_dir=assets_dir,
        ansible_sounds_dir=ansible_dir,
    )
    return assets_dir, ansible_dir


def test_verify_custom_assets_dir_does_not_compare_default_ansible_mirror(tmp_path):
    """Custom --assets-dir without --ansible-sounds-dir must not silently check repo mirror."""
    generator = _load_generator_module()
    assets_dir, _ = _make_valid_bundle_pair(generator, tmp_path)

    # Custom assets differ from repo Ansible mirror, so comparing against default mirror would fail.
    rc = generator.main(
        [
            "--verify",
            "--languages",
            "zh",
            "--prompts",
            "goodbye-message",
            "--assets-dir",
            str(assets_dir),
        ]
    )
    assert rc == 0


def test_verify_assets_and_cli_fail_on_ansible_sha_mismatch(tmp_path):
    generator = _load_generator_module()
    assets_dir, ansible_dir = _make_valid_bundle_pair(generator, tmp_path)

    # Replace Ansible mirror WAV with a different valid 8 kHz mono WAV
    _write_tone_wav(
        ansible_dir / "zh" / "goodbye-message.wav",
        sample_rate=8000,
        channels=1,
        duration_seconds=1.8,
        freq_hz=880.0,
    )

    with pytest.raises(generator.AudioVerificationError, match="Checksum mismatch"):
        generator.verify_assets(
            languages=["zh"],
            prompts=["goodbye-message"],
            assets_dir=assets_dir,
            ansible_sounds_dir=ansible_dir,
        )

    rc = generator.main(
        [
            "--verify",
            "--languages",
            "zh",
            "--prompts",
            "goodbye-message",
            "--assets-dir",
            str(assets_dir),
            "--ansible-sounds-dir",
            str(ansible_dir),
        ]
    )
    assert rc == 1


def test_verify_assets_and_cli_fail_on_missing_mp3(tmp_path):
    generator = _load_generator_module()
    assets_dir, ansible_dir = _make_valid_bundle_pair(generator, tmp_path)
    (assets_dir / "zh" / "goodbye-message.mp3").unlink()

    with pytest.raises(generator.AudioVerificationError, match="Missing MP3"):
        generator.verify_assets(
            languages=["zh"],
            prompts=["goodbye-message"],
            assets_dir=assets_dir,
            ansible_sounds_dir=ansible_dir,
        )

    rc = generator.main(
        [
            "--verify",
            "--languages",
            "zh",
            "--prompts",
            "goodbye-message",
            "--assets-dir",
            str(assets_dir),
            "--ansible-sounds-dir",
            str(ansible_dir),
        ]
    )
    assert rc == 1


def test_verify_assets_and_cli_fail_on_stereo_wav(tmp_path):
    generator = _load_generator_module()
    assets_dir, ansible_dir = _make_valid_bundle_pair(generator, tmp_path)

    stereo_wav = _write_tone_wav(
        assets_dir / "zh" / "goodbye-message.wav",
        sample_rate=8000,
        channels=2,
        duration_seconds=1.8,
    )
    shutil.copy2(stereo_wav, ansible_dir / "zh" / "goodbye-message.wav")

    with pytest.raises(generator.AudioVerificationError, match="mono"):
        generator.verify_assets(
            languages=["zh"],
            prompts=["goodbye-message"],
            assets_dir=assets_dir,
            ansible_sounds_dir=ansible_dir,
        )

    rc = generator.main(
        [
            "--verify",
            "--languages",
            "zh",
            "--prompts",
            "goodbye-message",
            "--assets-dir",
            str(assets_dir),
            "--ansible-sounds-dir",
            str(ansible_dir),
        ]
    )
    assert rc == 1


def test_verify_assets_and_cli_fail_on_truncated_corrupted_and_mismatched_mp3(tmp_path):
    generator = _load_generator_module()
    assets_dir, ansible_dir = _make_valid_bundle_pair(
        generator, tmp_path, duration_seconds=2.0
    )
    mp3_path = assets_dir / "zh" / "goodbye-message.mp3"
    original_mp3 = mp3_path.read_bytes()

    # 1) Truncated MP3 (first 1 KB only, matching reviewer reproducer)
    mp3_path.write_bytes(original_mp3[:1024])
    with pytest.raises(generator.AudioVerificationError, match="duration|decode"):
        generator.verify_assets(
            languages=["zh"],
            prompts=["goodbye-message"],
            assets_dir=assets_dir,
            ansible_sounds_dir=ansible_dir,
        )
    assert (
        generator.main(
            [
                "--verify",
                "--languages",
                "zh",
                "--prompts",
                "goodbye-message",
                "--assets-dir",
                str(assets_dir),
                "--ansible-sounds-dir",
                str(ansible_dir),
            ]
        )
        == 1
    )

    # 2) Valid-duration-by-itself (~0.6s) MP3 that does not match its 2.0s WAV pair
    short_raw = _write_tone_wav(tmp_path / "short.wav", duration_seconds=0.6)
    generator.convert_to_asterisk_wav_and_mp3(
        short_raw,
        tmp_path / "short_out.wav",
        mp3_path,
    )
    with pytest.raises(generator.AudioVerificationError, match="does not match paired WAV duration"):
        generator.verify_assets(
            languages=["zh"],
            prompts=["goodbye-message"],
            assets_dir=assets_dir,
            ansible_sounds_dir=ansible_dir,
        )

    # 3) Corrupted payload following valid header bytes
    mp3_path.write_bytes(original_mp3[:128] + b"\x00\xff\x13\x37" * 512)
    with pytest.raises(generator.AudioVerificationError, match="MP3 decode failed"):
        generator.verify_assets(
            languages=["zh"],
            prompts=["goodbye-message"],
            assets_dir=assets_dir,
            ansible_sounds_dir=ansible_dir,
        )


def test_sync_to_ansible_copies_files_and_raises_on_missing_source(tmp_path):
    generator = _load_generator_module()
    assets_dir = tmp_path / "assets"
    ansible_dir = tmp_path / "ansible_sounds"

    src_wav = _write_tone_wav(assets_dir / "es" / "goodbye-message.wav")
    copied = generator.sync_to_ansible(
        languages=["es"],
        prompts=["goodbye-message"],
        assets_dir=assets_dir,
        ansible_sounds_dir=ansible_dir,
    )
    assert copied == 1
    dst_wav = ansible_dir / "es" / "goodbye-message.wav"
    assert dst_wav.is_file()
    assert _sha256(dst_wav) == _sha256(src_wav)

    with pytest.raises(FileNotFoundError, match="Cannot sync missing WAV asset"):
        generator.sync_to_ansible(
            languages=["es"],
            prompts=["greeting-message"],
            assets_dir=assets_dir,
            ansible_sounds_dir=ansible_dir,
        )


def test_generate_prompts_stub_engine_and_english_preservation(tmp_path, monkeypatch):
    generator = _load_generator_module()
    assets_dir = tmp_path / "assets"
    ansible_dir = tmp_path / "ansible_sounds"

    # Seed an original top-level English prompt pair with a distinct frequency (660 Hz)
    orig_raw = _write_tone_wav(
        tmp_path / "orig_en_greeting.wav",
        sample_rate=16000,
        channels=1,
        duration_seconds=1.1,
        freq_hz=660.0,
    )
    generator.convert_to_asterisk_wav_and_mp3(
        orig_raw,
        assets_dir / "greeting-message.wav",
        assets_dir / "greeting-message.mp3",
    )
    orig_wav_sha = _sha256(assets_dir / "greeting-message.wav")
    orig_mp3_sha = _sha256(assets_dir / "greeting-message.mp3")

    calls: list[tuple[str, str]] = []

    def _stub_engine(text, lang, raw_output, *, models_dir, speed):
        del models_dir, speed
        calls.append((lang, text))
        # Produce a 16 kHz stereo WAV so ffmpeg resampling & downmixing are exercised too
        return _write_tone_wav(
            raw_output.with_suffix(".wav"),
            sample_rate=16000,
            channels=2,
            duration_seconds=1.0,
            freq_hz=440.0,
        )

    monkeypatch.setitem(generator.ENGINE_DISPATCH, "google_gtts", _stub_engine)

    # 1) Default preserve_existing_en=True preserves greeting-message and synthesizes goodbye-message
    summary = generator.generate_prompts(
        languages=["en"],
        prompts=["greeting-message", "goodbye-message"],
        engine="google_gtts",
        assets_dir=assets_dir,
        ansible_sounds_dir=ansible_dir,
        preserve_existing_en=True,
        sync_ansible=True,
    )
    assert summary == {"preserved": 1, "generated": 1, "synced": 2}
    assert len(calls) == 1
    assert calls[0][0] == "en"
    assert calls[0][1] == generator.PROMPT_CATALOG["en"]["goodbye-message"]

    # Preserved English original must be byte-identical to top-level original
    assert _sha256(assets_dir / "en" / "greeting-message.wav") == orig_wav_sha
    assert _sha256(assets_dir / "en" / "greeting-message.mp3") == orig_mp3_sha
    assert _sha256(ansible_dir / "en" / "greeting-message.wav") == orig_wav_sha

    # Synthesized goodbye-message must pass full WAV + MP3 + Ansible verification
    verified = generator.verify_assets(
        languages=["en"],
        prompts=["greeting-message", "goodbye-message"],
        assets_dir=assets_dir,
        ansible_sounds_dir=ansible_dir,
    )
    assert len(verified) == 2
    assert all(m.sample_rate == 8000 and m.channels == 1 and m.sample_width == 2 for m in verified)

    # 2) Passing --overwrite-existing-en via CLI forces synthesis of greeting-message
    calls.clear()
    rc = generator.main(
        [
            "--languages",
            "en",
            "--prompts",
            "greeting-message",
            "--engine",
            "google_gtts",
            "--assets-dir",
            str(assets_dir),
            "--ansible-sounds-dir",
            str(ansible_dir),
            "--overwrite-existing-en",
            "--sync-ansible",
            "--generate",
            "--verify",
        ]
    )
    assert rc == 0
    assert len(calls) == 1
    assert calls[0][1] == generator.PROMPT_CATALOG["en"]["greeting-message"]
    assert _sha256(assets_dir / "en" / "greeting-message.wav") != orig_wav_sha
    assert _sha256(ansible_dir / "en" / "greeting-message.wav") == _sha256(
        assets_dir / "en" / "greeting-message.wav"
    )


def test_auto_engine_falls_back_on_runtime_failure(tmp_path, monkeypatch):
    generator = _load_generator_module()

    def _failing_piper(*args, **kwargs):
        raise RuntimeError("simulated piper runtime crash")

    def _working_kokoro(text, lang, raw_output, *, models_dir, speed):
        del text, lang, models_dir, speed
        return _write_tone_wav(raw_output.with_suffix(".wav"), duration_seconds=0.8)

    monkeypatch.setitem(generator.ENGINE_DISPATCH, "piper_tts", _failing_piper)
    monkeypatch.setitem(generator.ENGINE_DISPATCH, "kokoro_tts", _working_kokoro)

    produced, used_engine = generator.synthesize_raw_audio(
        "Hello.",
        "en",
        "auto",
        tmp_path / "fallback_raw",
    )
    assert used_engine == "kokoro_tts"
    assert produced.is_file()
