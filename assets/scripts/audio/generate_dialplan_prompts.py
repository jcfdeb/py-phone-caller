#!/usr/bin/env python3
"""
Generate and verify localized Asterisk dialplan voice prompts for py-phone-caller.

Synthesizes all 6 dialplan prompts across all 12 supported UI/dialplan languages:
  - en, es, it, fr, de, ru, zh, hi, he, ar, pt_PT, pt_BR

Outputs:
  - Asterisk-native WAV (8000 Hz, mono, 16-bit signed PCM) and MP3 pairs under:
      assets/generic-audio-for-dialplan/<lang>/<prompt>.{wav,mp3}
  - Optional sync of all WAV assets into the Ansible Asterisk role under:
      deploy/ansible/roles/asterisk_py_phone_caller/files/sounds/<lang>/<prompt>.wav

Original top-level English recordings in assets/generic-audio-for-dialplan/ are
preserved byte-for-byte in assets/generic-audio-for-dialplan/en/ by default unless
--overwrite-existing-en is explicitly provided.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import importlib.util
import json
import logging
import math
import shutil
import struct
import subprocess
import sys
import tempfile
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Sequence

REPO_ROOT = Path(__file__).resolve().parents[3]
UTILS_SRC_DIR = REPO_ROOT / "src" / "py-phone-caller-utils"
if UTILS_SRC_DIR.is_dir() and str(UTILS_SRC_DIR) not in sys.path:
    sys.path.insert(0, str(UTILS_SRC_DIR))

try:
    from py_phone_caller_utils.dialplan_languages import (
        SUPPORTED_DIALPLAN_LANGUAGES,
        normalize_dialplan_language,
    )
except ImportError:
    SUPPORTED_DIALPLAN_LANGUAGES = (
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
    _FALLBACK_CANONICAL_LOOKUP = {
        code.lower(): code for code in SUPPORTED_DIALPLAN_LANGUAGES
    }
    _FALLBACK_CANONICAL_LOOKUP.update({"pt": "pt_PT", "por": "pt_PT", "p": "pt_BR"})

    def normalize_dialplan_language(code: str | None, *, strict: bool = False) -> str | None:
        if code is None:
            return None
        cleaned = str(code).strip().lower().replace("-", "_")
        if not cleaned:
            return None
        if cleaned in _FALLBACK_CANONICAL_LOOKUP:
            return _FALLBACK_CANONICAL_LOOKUP[cleaned]
        if strict:
            raise ValueError(
                f"Unsupported dialplan language '{code}'. "
                f"Supported languages: {', '.join(SUPPORTED_DIALPLAN_LANGUAGES)}"
            )
        return None


logger = logging.getLogger("generate_dialplan_prompts")

DEFAULT_ASSETS_DIR = REPO_ROOT / "assets" / "generic-audio-for-dialplan"
DEFAULT_ANSIBLE_SOUNDS_DIR = (
    REPO_ROOT
    / "deploy"
    / "ansible"
    / "roles"
    / "asterisk_py_phone_caller"
    / "files"
    / "sounds"
)
DEFAULT_MODELS_DIR = REPO_ROOT / "src" / "generate_audio" / "pre_trained_models"

PROMPT_KEYS: tuple[str, ...] = (
    "greeting-message",
    "press-4-for-acknowledgement",
    "acknowledgement-extended",
    "no-other-oncall-contact",
    "escalating-to-next-contact",
    "goodbye-message",
)

ORIGINAL_ENGLISH_PROMPTS: frozenset[str] = frozenset(
    (
        "greeting-message",
        "press-4-for-acknowledgement",
        "acknowledgement-extended",
        "no-other-oncall-contact",
        "escalating-to-next-contact",
    )
)

TARGET_SAMPLE_RATE = 8000
TARGET_CHANNELS = 1
TARGET_SAMPLE_WIDTH = 2  # 16-bit signed linear PCM (pcm_s16le)
MIN_DURATION_SECONDS = 0.4
MIN_RMS_AMPLITUDE = 0.01
MAX_MP3_DURATION_DELTA_SECONDS = 0.30

ENGINE_ALIASES: dict[str, str] = {
    "auto": "auto",
    "google_gtts": "google_gtts",
    "gtts": "google_gtts",
    "edge_tts": "edge_tts",
    "edge-tts": "edge_tts",
    "piper_tts": "piper_tts",
    "piper": "piper_tts",
    "kokoro_tts": "kokoro_tts",
    "kokoro": "kokoro_tts",
    "facebook_mms": "facebook_mms",
    "mms": "facebook_mms",
    "silero_tts": "silero_tts",
    "silero": "silero_tts",
}

CANONICAL_ENGINES: tuple[str, ...] = (
    "auto",
    "piper_tts",
    "kokoro_tts",
    "facebook_mms",
    "silero_tts",
    "google_gtts",
    "edge_tts",
)

GTTS_LANGUAGE_MAP: dict[str, str] = {
    "en": "en",
    "es": "es",
    "it": "it",
    "fr": "fr",
    "de": "de",
    "ru": "ru",
    "zh": "zh",
    "hi": "hi",
    "he": "iw",
    "ar": "ar",
    "pt_PT": "pt",
    "pt_BR": "pt",
}

GTTS_TLD_MAP: dict[str, str] = {
    "pt_PT": "pt",
    "pt_BR": "com.br",
}

EDGE_TTS_VOICE_MAP: dict[str, str] = {
    "en": "en-US-AriaNeural",
    "es": "es-ES-ElviraNeural",
    "it": "it-IT-ElsaNeural",
    "fr": "fr-FR-DeniseNeural",
    "de": "de-DE-KatjaNeural",
    "ru": "ru-RU-SvetlanaNeural",
    "zh": "zh-CN-XiaoxiaoNeural",
    "hi": "hi-IN-SwaraNeural",
    "he": "he-IL-HilaNeural",
    "ar": "ar-SA-ZariyahNeural",
    "pt_PT": "pt-PT-RaquelNeural",
    "pt_BR": "pt-BR-FranciscaNeural",
}

KOKORO_LANGUAGE_VOICE_MAP: dict[str, tuple[str, str]] = {
    "en": ("a", "af_heart"),
    "es": ("e", "ef_dora"),
    "it": ("i", "if_sara"),
    "fr": ("f", "ff_siwis"),
    "zh": ("z", "zf_xiaobei"),
    "hi": ("h", "hf_alpha"),
    "pt_PT": ("p", "pf_dora"),
    "pt_BR": ("p", "pf_dora"),
}

MMS_LANGUAGE_MAP: dict[str, str] = {
    "en": "eng",
    "es": "spa",
    "it": "ita",
    "fr": "fra",
    "de": "deu",
    "ru": "rus",
    "hi": "hin",
    "he": "heb",
    "ar": "ara",
    "pt_PT": "por",
    "pt_BR": "por",
}

SILERO_LANGUAGE_MAP: dict[str, tuple[str, str]] = {
    "en": ("en", "en_0"),
    "es": ("es", "es_0"),
    "fr": ("fr", "fr_0"),
    "de": ("de", "eva_k"),
    "ru": ("ru", "kseniya"),
    "hi": ("indic", "hindi_female"),
}

PIPER_PREFERRED_SUBDIRS: dict[str, tuple[str, ...]] = {
    "en": ("en_US", "en_GB", "en"),
    "es": ("es_ES", "es_MX", "es"),
    "it": ("it_IT", "it"),
    "fr": ("fr_FR", "fr"),
    "de": ("de_DE", "de"),
    "ru": ("ru_RU", "ru"),
    "zh": ("zh_CN", "zh"),
    "hi": ("hi_IN", "hi"),
    "he": ("he_IL", "he"),
    "ar": ("ar_JO", "ar"),
    "pt_PT": ("pt_PT", "pt-PT"),
    "pt_BR": ("pt_BR", "pt-BR"),
}

PROMPT_CATALOG: dict[str, dict[str, str]] = {
    "en": {
        "greeting-message": (
            "Hello. This is an automated monitoring alert call. "
            "Please listen carefully to the following message."
        ),
        "press-4-for-acknowledgement": (
            "To acknowledge this alert, please press 4 after the beep."
        ),
        "acknowledgement-extended": (
            "After the beep, press 4 to acknowledge this alert, press 5 to repeat the "
            "message, or press 6 to escalate to the next on-call contact."
        ),
        "no-other-oncall-contact": (
            "There is no other on-call contact available to escalate this alert."
        ),
        "escalating-to-next-contact": (
            "Escalating this alert to the next on-call contact."
        ),
        "goodbye-message": "Thank you. Goodbye.",
    },
    "es": {
        "greeting-message": (
            "Hola. Esta es una llamada automática de alerta de monitoreo. "
            "Por favor, escuche atentamente el siguiente mensaje."
        ),
        "press-4-for-acknowledgement": (
            "Para confirmar esta alerta, por favor presione 4 después del tono."
        ),
        "acknowledgement-extended": (
            "Después del tono, presione 4 para confirmar esta alerta, presione 5 para "
            "repetir el mensaje, o presione 6 para escalar al siguiente contacto de guardia."
        ),
        "no-other-oncall-contact": (
            "No hay otro contacto de guardia disponible para escalar esta alerta."
        ),
        "escalating-to-next-contact": (
            "Escalando esta alerta al siguiente contacto de guardia."
        ),
        "goodbye-message": "Gracias. Adiós.",
    },
    "it": {
        "greeting-message": (
            "Salve. Questa è una chiamata automatica di allarme di monitoraggio. "
            "Si prega di ascoltare attentamente il messaggio seguente."
        ),
        "press-4-for-acknowledgement": (
            "Per confermare questo allarme, premere 4 dopo il segnale acustico."
        ),
        "acknowledgement-extended": (
            "Dopo il segnale acustico, premere 4 per confermare questo allarme, "
            "premere 5 per ripetere il messaggio, oppure premere 6 per inoltrare al "
            "successivo contatto reperibile."
        ),
        "no-other-oncall-contact": (
            "Non è disponibile alcun altro contatto reperibile a cui inoltrare questo allarme."
        ),
        "escalating-to-next-contact": (
            "Inoltro di questo allarme al successivo contatto reperibile in corso."
        ),
        "goodbye-message": "Grazie. Arrivederci.",
    },
    "fr": {
        "greeting-message": (
            "Bonjour. Ceci est un appel automatique d'alerte de surveillance. "
            "Veuillez écouter attentivement le message suivant."
        ),
        "press-4-for-acknowledgement": (
            "Pour acquitter cette alerte, veuillez appuyer sur la touche 4 après le bip."
        ),
        "acknowledgement-extended": (
            "Après le bip, appuyez sur 4 pour acquitter cette alerte, appuyez sur 5 "
            "pour répéter le message, ou appuyez sur 6 pour escalader vers le contact "
            "d'astreinte suivant."
        ),
        "no-other-oncall-contact": (
            "Aucun autre contact d'astreinte n'est disponible pour escalader cette alerte."
        ),
        "escalating-to-next-contact": (
            "Escalade de cette alerte vers le contact d'astreinte suivant."
        ),
        "goodbye-message": "Merci. Au revoir.",
    },
    "de": {
        "greeting-message": (
            "Hallo. Dies ist ein automatischer Überwachungsalarm-Anruf. "
            "Bitte hören Sie die folgende Nachricht aufmerksam an."
        ),
        "press-4-for-acknowledgement": (
            "Um diesen Alarm zu bestätigen, drücken Sie bitte nach dem Signalton die Taste 4."
        ),
        "acknowledgement-extended": (
            "Drücken Sie nach dem Signalton die Taste 4, um diesen Alarm zu bestätigen, "
            "die Taste 5, um die Nachricht zu wiederholen, oder die Taste 6, um an den "
            "nächsten Bereitschaftskontakt zu eskalieren."
        ),
        "no-other-oncall-contact": (
            "Es ist kein weiterer Bereitschaftskontakt verfügbar, um diesen Alarm zu eskalieren."
        ),
        "escalating-to-next-contact": (
            "Dieser Alarm wird an den nächsten Bereitschaftskontakt eskaliert."
        ),
        "goodbye-message": "Vielen Dank. Auf Wiederhören.",
    },
    "ru": {
        "greeting-message": (
            "Здравствуйте. Это автоматический звонок системы мониторинга. "
            "Пожалуйста, внимательно прослушайте следующее сообщение."
        ),
        "press-4-for-acknowledgement": (
            "Чтобы подтвердить это оповещение, пожалуйста, нажмите 4 после звукового сигнала."
        ),
        "acknowledgement-extended": (
            "После звукового сигнала нажмите 4, чтобы подтвердить оповещение, "
            "нажмите 5, чтобы повторить сообщение, или нажмите 6, чтобы передать вызов "
            "следующему дежурному контакту."
        ),
        "no-other-oncall-contact": (
            "Нет другого доступного дежурного контакта для передачи этого оповещения."
        ),
        "escalating-to-next-contact": (
            "Передаём это оповещение следующему дежурному контакту."
        ),
        "goodbye-message": "Спасибо. До свидания.",
    },
    "zh": {
        "greeting-message": (
            "您好。这是一通自动监控告警电话。请仔细收听以下消息。"
        ),
        "press-4-for-acknowledgement": (
            "要确认此告警，请在提示音后按4。"
        ),
        "acknowledgement-extended": (
            "请在提示音后按4确认此告警，按5重播消息，或按6升级至下一位值班联系人。"
        ),
        "no-other-oncall-contact": (
            "没有其他可用的值班联系人来升级此告警。"
        ),
        "escalating-to-next-contact": (
            "正在将此告警升级至下一位值班联系人。"
        ),
        "goodbye-message": "谢谢。再见。",
    },
    "hi": {
        "greeting-message": (
            "नमस्ते। यह एक स्वचालित मॉनिटरिंग अलर्ट कॉल है। "
            "कृपया निम्नलिखित संदेश ध्यान से सुनें।"
        ),
        "press-4-for-acknowledgement": (
            "इस अलर्ट की पुष्टि करने के लिए, कृपया बीप के बाद 4 दबाएं।"
        ),
        "acknowledgement-extended": (
            "बीप के बाद, इस अलर्ट की पुष्टि करने के लिए 4 दबाएं, संदेश दोहराने के लिए "
            "5 दबाएं, या अगले ऑन-कॉल संपर्क को भेजने के लिए 6 दबाएं।"
        ),
        "no-other-oncall-contact": (
            "इस अलर्ट को आगे भेजने के लिए कोई अन्य ऑन-कॉल संपर्क उपलब्ध नहीं है।"
        ),
        "escalating-to-next-contact": (
            "यह अलर्ट अगले ऑन-कॉल संपर्क को भेजा जा रहा है।"
        ),
        "goodbye-message": "धन्यवाद। अलविदा।",
    },
    "he": {
        "greeting-message": (
            "שלום. זוהי שיחת התראה אוטומטית ממערכת הניטור. "
            "אנא האזינו בתשומת לב להודעה הבאה."
        ),
        "press-4-for-acknowledgement": (
            "כדי לאשר התראה זו, אנא הקישו 4 לאחר הצליל."
        ),
        "acknowledgement-extended": (
            "לאחר הצליל, הקישו 4 לאישור ההתראה, הקישו 5 לשמיעה חוזרת של ההודעה, "
            "או הקישו 6 להעברה אל איש הכוננות הבא."
        ),
        "no-other-oncall-contact": (
            "אין איש כוננות נוסף זמין להעברת התראה זו."
        ),
        "escalating-to-next-contact": (
            "מעביר את ההתראה אל איש הכוננות הבא."
        ),
        "goodbye-message": "תודה. להתראות.",
    },
    "ar": {
        "greeting-message": (
            "مرحباً. هذه مكالمة تنبيه آلية من نظام المراقبة. "
            "يرجى الاستماع بعناية إلى الرسالة التالية."
        ),
        "press-4-for-acknowledgement": (
            "لتأكيد هذا التنبيه، يرجى الضغط على الرقم 4 بعد سماع الصافرة."
        ),
        "acknowledgement-extended": (
            "بعد سماع الصافرة، اضغط على الرقم 4 لتأكيد هذا التنبيه، أو الرقم 5 لإعادة "
            "الرسالة، أو الرقم 6 لتصعيد التنبيه إلى جهة المناوبة التالية."
        ),
        "no-other-oncall-contact": (
            "لا توجد جهة مناوبة أخرى متاحة لتصعيد هذا التنبيه."
        ),
        "escalating-to-next-contact": (
            "جارٍ تصعيد هذا التنبيه إلى جهة المناوبة التالية."
        ),
        "goodbye-message": "شكراً لك. مع السلامة.",
    },
    "pt_PT": {
        "greeting-message": (
            "Olá. Esta é uma chamada automática de alerta de monitorização. "
            "Por favor, ouça atentamente a seguinte mensagem."
        ),
        "press-4-for-acknowledgement": (
            "Para confirmar este alerta, por favor carregue na tecla 4 após o sinal sonoro."
        ),
        "acknowledgement-extended": (
            "Após o sinal sonoro, carregue na tecla 4 para confirmar este alerta, "
            "na tecla 5 para repetir a mensagem, ou na tecla 6 para escalar para o "
            "próximo contacto de prevenção."
        ),
        "no-other-oncall-contact": (
            "Não existe outro contacto de prevenção disponível para escalar este alerta."
        ),
        "escalating-to-next-contact": (
            "A escalar este alerta para o próximo contacto de prevenção."
        ),
        "goodbye-message": "Obrigado. Adeus.",
    },
    "pt_BR": {
        "greeting-message": (
            "Olá. Esta é uma chamada automática de alerta de monitoramento. "
            "Por favor, ouça atentamente a seguinte mensagem."
        ),
        "press-4-for-acknowledgement": (
            "Para confirmar este alerta, por favor pressione 4 após o sinal."
        ),
        "acknowledgement-extended": (
            "Após o sinal, pressione 4 para confirmar este alerta, pressione 5 para "
            "repetir a mensagem, ou pressione 6 para escalar para o próximo contato de plantão."
        ),
        "no-other-oncall-contact": (
            "Não há outro contato de plantão disponível para escalar este alerta."
        ),
        "escalating-to-next-contact": (
            "Escalando este alerta para o próximo contato de plantão."
        ),
        "goodbye-message": "Obrigado. Até logo.",
    },
}


class EngineUnavailableError(RuntimeError):
    """Raised when a requested TTS engine, package, or model is unavailable."""


class AudioVerificationError(RuntimeError):
    """Raised when a generated or bundled audio file fails format or signal checks."""


@dataclass(frozen=True)
class WavMetrics:
    path: Path
    channels: int
    sample_width: int
    sample_rate: int
    frame_count: int
    duration_seconds: float
    rms: float
    peak: float
    file_size: int


def normalize_engine_name(engine: str) -> str:
    cleaned = (engine or "auto").strip().lower()
    if cleaned not in ENGINE_ALIASES:
        valid = ", ".join(CANONICAL_ENGINES)
        raise EngineUnavailableError(
            f"Unsupported TTS engine '{engine}'. Supported engines: {valid} (alias: edge-tts)."
        )
    return ENGINE_ALIASES[cleaned]


def _require_ffmpeg() -> str:
    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise EngineUnavailableError(
            "Required binary 'ffmpeg' was not found on PATH. "
            "Install ffmpeg to convert synthesized audio to 8 kHz mono PCM WAV and MP3."
        )
    return ffmpeg_bin


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


def inspect_wav(path: Path) -> WavMetrics:
    """Read WAV metadata and compute RMS/peak amplitude without external dependencies."""
    if not path.is_file():
        raise AudioVerificationError(f"Missing WAV file: {path}")
    file_size = path.stat().st_size
    if file_size == 0:
        raise AudioVerificationError(f"Empty WAV file: {path}")

    try:
        with wave.open(str(path), "rb") as wav_file:
            channels = wav_file.getnchannels()
            sample_width = wav_file.getsampwidth()
            sample_rate = wav_file.getframerate()
            frame_count = wav_file.getnframes()
            comptype = wav_file.getcomptype()
            raw_frames = wav_file.readframes(frame_count)
    except wave.Error as exc:
        raise AudioVerificationError(f"Invalid WAV file '{path}': {exc}") from exc

    if comptype != "NONE":
        raise AudioVerificationError(
            f"WAV file '{path}' must be uncompressed PCM (NONE), got '{comptype}'."
        )
    if channels != TARGET_CHANNELS:
        raise AudioVerificationError(
            f"WAV file '{path}' must be mono ({TARGET_CHANNELS} ch), got {channels} ch."
        )
    if sample_width != TARGET_SAMPLE_WIDTH:
        raise AudioVerificationError(
            f"WAV file '{path}' must be 16-bit PCM (sampwidth={TARGET_SAMPLE_WIDTH}), "
            f"got sampwidth={sample_width}."
        )
    if sample_rate != TARGET_SAMPLE_RATE:
        raise AudioVerificationError(
            f"WAV file '{path}' must be {TARGET_SAMPLE_RATE} Hz, got {sample_rate} Hz."
        )
    if frame_count <= 0:
        raise AudioVerificationError(f"WAV file '{path}' has zero audio frames.")

    duration_seconds = frame_count / float(sample_rate)
    if duration_seconds < MIN_DURATION_SECONDS:
        raise AudioVerificationError(
            f"WAV file '{path}' is suspiciously short ({duration_seconds:.3f}s < {MIN_DURATION_SECONDS}s)."
        )

    sample_count = len(raw_frames) // 2
    if sample_count == 0:
        raise AudioVerificationError(f"WAV file '{path}' contains no 16-bit PCM samples.")

    samples = struct.unpack(f"<{sample_count}h", raw_frames[: sample_count * 2])
    sum_sq = sum(float(s) * float(s) for s in samples)
    rms = math.sqrt(sum_sq / sample_count) / 32768.0
    peak = max(abs(s) for s in samples) / 32768.0

    if rms < MIN_RMS_AMPLITUDE:
        raise AudioVerificationError(
            f"WAV file '{path}' appears silent or near-silent (rms={rms:.5f} < {MIN_RMS_AMPLITUDE})."
        )

    return WavMetrics(
        path=path,
        channels=channels,
        sample_width=sample_width,
        sample_rate=sample_rate,
        frame_count=frame_count,
        duration_seconds=duration_seconds,
        rms=rms,
        peak=peak,
        file_size=file_size,
    )


def verify_mp3_file(
    path: Path,
    *,
    expected_duration_seconds: float | None = None,
    max_duration_delta_seconds: float = MAX_MP3_DURATION_DELTA_SECONDS,
) -> int:
    """Verify MP3 file decodes cleanly via ffmpeg and matches its paired WAV duration."""
    if not path.is_file():
        raise AudioVerificationError(f"Missing MP3 file: {path}")
    size = path.stat().st_size
    if size < 256:
        raise AudioVerificationError(f"MP3 file '{path}' is too small ({size} bytes).")
    header = path.read_bytes()[:4]
    is_id3 = header[:3] == b"ID3"
    is_mpeg_sync = len(header) >= 2 and header[0] == 0xFF and (header[1] & 0xE0) == 0xE0
    if not (is_id3 or is_mpeg_sync):
        raise AudioVerificationError(
            f"File '{path}' does not start with an ID3 tag or MPEG audio frame sync."
        )

    ffmpeg_bin = shutil.which("ffmpeg")
    if not ffmpeg_bin:
        raise AudioVerificationError(
            "Required binary 'ffmpeg' was not found on PATH to decode and verify MP3 files."
        )

    cmd = [
        ffmpeg_bin,
        "-v",
        "error",
        "-xerror",
        "-i",
        str(path),
        "-f",
        "s16le",
        "-ar",
        str(TARGET_SAMPLE_RATE),
        "-ac",
        str(TARGET_CHANNELS),
        "pipe:1",
    ]
    result = subprocess.run(cmd, capture_output=True, check=False)
    stderr = result.stderr.decode("utf-8", errors="replace").strip()
    if result.returncode != 0 or stderr:
        detail = stderr or f"exit code {result.returncode}"
        raise AudioVerificationError(
            f"MP3 decode failed for '{path}': {detail}"
        )

    bytes_per_second = float(TARGET_SAMPLE_RATE * TARGET_SAMPLE_WIDTH * TARGET_CHANNELS)
    decoded_duration = len(result.stdout) / bytes_per_second
    if decoded_duration < MIN_DURATION_SECONDS:
        raise AudioVerificationError(
            f"MP3 file '{path}' decoded duration is suspiciously short "
            f"({decoded_duration:.3f}s < {MIN_DURATION_SECONDS}s)."
        )

    if expected_duration_seconds is not None:
        delta = abs(decoded_duration - expected_duration_seconds)
        if delta > max_duration_delta_seconds:
            raise AudioVerificationError(
                f"MP3 file '{path}' duration ({decoded_duration:.3f}s) does not match "
                f"paired WAV duration ({expected_duration_seconds:.3f}s; "
                f"delta={delta:.3f}s > {max_duration_delta_seconds:.3f}s)."
            )

    return size


def convert_to_asterisk_wav_and_mp3(
    source_path: Path,
    wav_output: Path,
    mp3_output: Path,
) -> WavMetrics:
    """Convert any synthesized audio source into Asterisk-native WAV + MP3 via ffmpeg."""
    ffmpeg_bin = _require_ffmpeg()
    wav_output.parent.mkdir(parents=True, exist_ok=True)
    mp3_output.parent.mkdir(parents=True, exist_ok=True)

    tmp_wav = wav_output.with_suffix(".tmp.wav")
    tmp_mp3 = mp3_output.with_suffix(".tmp.mp3")
    try:
        wav_cmd = [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            "-i",
            str(source_path),
            "-ar",
            str(TARGET_SAMPLE_RATE),
            "-ac",
            str(TARGET_CHANNELS),
            "-c:a",
            "pcm_s16le",
            str(tmp_wav),
        ]
        subprocess.run(wav_cmd, check=True, capture_output=True, text=True)

        mp3_cmd = [
            ffmpeg_bin,
            "-y",
            "-v",
            "error",
            "-i",
            str(source_path),
            "-ac",
            str(TARGET_CHANNELS),
            "-codec:a",
            "libmp3lame",
            "-q:a",
            "4",
            str(tmp_mp3),
        ]
        subprocess.run(mp3_cmd, check=True, capture_output=True, text=True)

        metrics = inspect_wav(tmp_wav)
        verify_mp3_file(tmp_mp3, expected_duration_seconds=metrics.duration_seconds)

        tmp_wav.replace(wav_output)
        tmp_mp3.replace(mp3_output)
        return metrics
    except subprocess.CalledProcessError as exc:
        stderr = (exc.stderr or "").strip()
        raise RuntimeError(f"ffmpeg conversion failed for '{source_path}': {stderr}") from exc
    finally:
        tmp_wav.unlink(missing_ok=True)
        tmp_mp3.unlink(missing_ok=True)


def _find_piper_model(lang: str, models_dir: Path) -> tuple[Path, Path] | None:
    piper_root = models_dir / "piper_tts"
    if not piper_root.is_dir():
        return None

    candidate_dirs: list[Path] = []
    for subdir_name in PIPER_PREFERRED_SUBDIRS.get(lang, (lang,)):
        candidate = piper_root / subdir_name
        if candidate.is_dir():
            candidate_dirs.append(candidate)

    lang_norm = lang.lower().replace("-", "_")
    for entry in sorted(piper_root.iterdir()):
        if entry.is_dir() and entry not in candidate_dirs:
            lowered_norm = entry.name.lower().replace("-", "_")
            if (
                lowered_norm == lang_norm
                or lowered_norm.startswith(f"{lang_norm}_")
            ):
                candidate_dirs.append(entry)

    for directory in candidate_dirs:
        for onnx_file in sorted(directory.glob("*.onnx")):
            config_file = Path(f"{onnx_file}.json")
            if config_file.is_file():
                return onnx_file, config_file
    return None


def _synthesize_piper_tts(
    text: str,
    lang: str,
    raw_output: Path,
    *,
    models_dir: Path,
    speed: float,
) -> Path:
    if importlib.util.find_spec("piper") is None:
        raise EngineUnavailableError("Engine 'piper_tts' requires the 'piper-tts' package.")
    model_pair = _find_piper_model(lang, models_dir)
    if model_pair is None:
        raise EngineUnavailableError(
            f"No local Piper ONNX model found for language '{lang}' under '{models_dir / 'piper_tts'}'."
        )
    model_path, config_path = model_pair
    from py_phone_caller_utils.py_phone_caller_voices.piper_tts import text_to_speech_piper

    out_wav = raw_output.with_suffix(".wav")
    try:
        text_to_speech_piper(
            text=text,
            model_path=model_path,
            config_path=config_path,
            output_path=out_wav,
            speed=speed,
            target_sample_rate=TARGET_SAMPLE_RATE,
        )
    except EngineUnavailableError:
        raise
    except Exception as exc:
        raise EngineUnavailableError(
            f"piper_tts synthesis failed for language '{lang}': {exc}"
        ) from exc
    return out_wav


def _synthesize_kokoro_tts(
    text: str,
    lang: str,
    raw_output: Path,
    *,
    models_dir: Path,
    speed: float,
) -> Path:
    if importlib.util.find_spec("kokoro") is None:
        raise EngineUnavailableError("Engine 'kokoro_tts' requires the 'kokoro' package.")
    if lang not in KOKORO_LANGUAGE_VOICE_MAP:
        raise EngineUnavailableError(
            f"Engine 'kokoro_tts' does not support language '{lang}'. "
            f"Supported: {', '.join(sorted(KOKORO_LANGUAGE_VOICE_MAP))}."
        )
    kokoro_dir = models_dir / "kokoro_tts"
    kokoro_lang, voice_name = KOKORO_LANGUAGE_VOICE_MAP[lang]
    voice_file = kokoro_dir / "voices" / f"{voice_name}.pt"
    if not (kokoro_dir / "kokoro-v1_0.pth").is_file() or not voice_file.is_file():
        raise EngineUnavailableError(
            f"Local Kokoro model/voice '{voice_file}' not found for language '{lang}'."
        )
    from py_phone_caller_utils.py_phone_caller_voices.kokoro_tts import text_to_speech_kokoro

    out_wav = raw_output.with_suffix(".wav")
    try:
        text_to_speech_kokoro(
            text=text,
            output_path=out_wav,
            voice_name=voice_name,
            lang=kokoro_lang,
            speed=speed,
            model_path=str(kokoro_dir),
            voices_path=str(kokoro_dir / "voices"),
        )
    except Exception as exc:
        raise EngineUnavailableError(
            f"Kokoro TTS failed for language '{lang}': {exc}"
        ) from exc
    return out_wav


def _synthesize_facebook_mms(
    text: str,
    lang: str,
    raw_output: Path,
    *,
    models_dir: Path,
    speed: float,
) -> Path:
    if importlib.util.find_spec("transformers") is None or importlib.util.find_spec("torch") is None:
        raise EngineUnavailableError(
            "Engine 'facebook_mms' requires both 'transformers' and 'torch'."
        )
    iso3 = MMS_LANGUAGE_MAP.get(lang)
    if iso3 is None:
        raise EngineUnavailableError(
            f"Engine 'facebook_mms' does not have a configured model mapping for language '{lang}'."
        )
    local_model_dir = models_dir / "facebook" / f"mms-tts-{iso3}"
    if not local_model_dir.is_dir():
        raise EngineUnavailableError(
            f"Local Facebook MMS model directory not found for '{lang}': '{local_model_dir}'."
        )
    from py_phone_caller_utils.py_phone_caller_voices.facebook_mms import (
        text_to_speech_facebook_mms,
    )

    out_wav = raw_output.with_suffix(".wav")
    try:
        text_to_speech_facebook_mms(
            text=text,
            lang_code=iso3,
            output_path=str(out_wav),
            model_path=str(local_model_dir),
            speed=speed,
            num2words_lang=lang,
        )
    except EngineUnavailableError:
        raise
    except Exception as exc:
        raise EngineUnavailableError(
            f"facebook_mms synthesis failed for language '{lang}': {exc}"
        ) from exc
    return out_wav


def _synthesize_silero_tts(
    text: str,
    lang: str,
    raw_output: Path,
    *,
    models_dir: Path,
    speed: float,
) -> Path:
    if importlib.util.find_spec("torch") is None:
        raise EngineUnavailableError("Engine 'silero_tts' requires 'torch'.")
    if lang not in SILERO_LANGUAGE_MAP:
        raise EngineUnavailableError(
            f"Engine 'silero_tts' does not support language '{lang}'. "
            f"Supported: {', '.join(sorted(SILERO_LANGUAGE_MAP))}."
        )
    silero_lang, speaker = SILERO_LANGUAGE_MAP[lang]
    silero_root = models_dir / "silero_tts"
    from py_phone_caller_utils.py_phone_caller_voices.silero_tts import (
        resolve_silero_model_path,
        text_to_speech_silero,
    )

    resolved_model = resolve_silero_model_path(silero_lang, str(silero_root))
    if not resolved_model or not Path(resolved_model).is_file():
        raise EngineUnavailableError(
            f"Local Silero model checkpoint not found for '{lang}' under '{silero_root}'."
        )

    out_wav = raw_output.with_suffix(".wav")
    try:
        text_to_speech_silero(
            message=text,
            output_path=str(out_wav),
            lang=silero_lang,
            speaker=speaker,
            sample_rate=TARGET_SAMPLE_RATE,
            speed=speed,
            model_path=resolved_model,
        )
    except EngineUnavailableError:
        raise
    except Exception as exc:
        raise EngineUnavailableError(
            f"silero_tts synthesis failed for language '{lang}': {exc}"
        ) from exc
    return out_wav


def _synthesize_google_gtts(
    text: str,
    lang: str,
    raw_output: Path,
    *,
    models_dir: Path,
    speed: float,
) -> Path:
    del models_dir
    if importlib.util.find_spec("gtts") is None:
        raise EngineUnavailableError(
            "Engine 'google_gtts' requires the 'gTTS' package (`pip install gTTS`)."
        )
    gtts_lang = GTTS_LANGUAGE_MAP.get(lang)
    if not gtts_lang:
        raise EngineUnavailableError(f"Engine 'google_gtts' does not map language '{lang}'.")

    from gtts import gTTS

    gtts_tld = GTTS_TLD_MAP.get(lang, "com")
    out_mp3 = raw_output.with_suffix(".mp3")
    try:
        tts = gTTS(text=text, lang=gtts_lang, tld=gtts_tld, slow=speed < 0.85)
        tts.save(str(out_mp3))
    except Exception as exc:
        raise EngineUnavailableError(
            f"google_gtts synthesis failed for language '{lang}' "
            f"(gTTS code '{gtts_lang}', tld '{gtts_tld}'): {exc}"
        ) from exc
    return out_mp3


def _synthesize_edge_tts(
    text: str,
    lang: str,
    raw_output: Path,
    *,
    models_dir: Path,
    speed: float,
) -> Path:
    del models_dir
    if importlib.util.find_spec("edge_tts") is None:
        raise EngineUnavailableError(
            "Engine 'edge_tts' requires the 'edge-tts' package (`pip install edge-tts`)."
        )
    voice = EDGE_TTS_VOICE_MAP.get(lang)
    if not voice:
        raise EngineUnavailableError(f"Engine 'edge_tts' does not map language '{lang}'.")

    import edge_tts

    rate_pct = int(round((speed - 1.0) * 100))
    rate_str = f"{rate_pct:+d}%"
    out_mp3 = raw_output.with_suffix(".mp3")

    async def _run() -> None:
        communicator = edge_tts.Communicate(text=text, voice=voice, rate=rate_str)
        await communicator.save(str(out_mp3))

    try:
        asyncio.run(_run())
    except Exception as exc:
        raise EngineUnavailableError(
            f"edge_tts synthesis failed for language '{lang}' (voice '{voice}'): {exc}"
        ) from exc
    return out_mp3


ENGINE_DISPATCH = {
    "piper_tts": _synthesize_piper_tts,
    "kokoro_tts": _synthesize_kokoro_tts,
    "facebook_mms": _synthesize_facebook_mms,
    "silero_tts": _synthesize_silero_tts,
    "google_gtts": _synthesize_google_gtts,
    "edge_tts": _synthesize_edge_tts,
}

AUTO_ENGINE_ORDER: tuple[str, ...] = (
    "piper_tts",
    "kokoro_tts",
    "silero_tts",
    "facebook_mms",
    "google_gtts",
    "edge_tts",
)

# Per-language --engine auto overrides where generic offline engines would
# produce the wrong regional accent (Kokoro's pf_dora is Brazilian Portuguese,
# and Facebook MMS mms-tts-por is a single region-agnostic Portuguese model).
# Explicit --engine kokoro_tts / --engine facebook_mms calls still honor
# KOKORO_LANGUAGE_VOICE_MAP and MMS_LANGUAGE_MAP.
AUTO_ENGINE_ORDER_OVERRIDES: dict[str, tuple[str, ...]] = {
    "pt_PT": (
        "piper_tts",
        "google_gtts",
        "edge_tts",
    ),
}


def get_auto_engine_order(lang: str) -> tuple[str, ...]:
    """Return the --engine auto candidate chain for a canonical dialplan language."""
    return AUTO_ENGINE_ORDER_OVERRIDES.get(lang, AUTO_ENGINE_ORDER)


def synthesize_raw_audio(
    text: str,
    lang: str,
    engine: str,
    raw_output: Path,
    *,
    models_dir: Path = DEFAULT_MODELS_DIR,
    speed: float = 1.0,
) -> tuple[Path, str]:
    """Synthesize speech using an explicit engine or 'auto' fallback chain."""
    canonical = normalize_engine_name(engine)
    if canonical != "auto":
        handler = ENGINE_DISPATCH[canonical]
        return handler(text, lang, raw_output, models_dir=models_dir, speed=speed), canonical

    errors: list[str] = []
    for candidate in get_auto_engine_order(lang):
        handler = ENGINE_DISPATCH[candidate]
        try:
            produced = handler(text, lang, raw_output, models_dir=models_dir, speed=speed)
            return produced, candidate
        except (EngineUnavailableError, RuntimeError, OSError, ValueError) as exc:
            errors.append(f"{candidate}: {exc}")

    details = "; ".join(errors)
    raise EngineUnavailableError(
        f"No available TTS engine could synthesize language '{lang}'. Tried: {details}"
    )


def parse_selection(
    raw_values: Sequence[str] | None,
    *,
    all_values: Sequence[str],
    kind: str,
    normalize_lang: bool = False,
) -> list[str]:
    if not raw_values:
        return list(all_values)

    tokens: list[str] = []
    for item in raw_values:
        for part in item.split(","):
            cleaned = part.strip()
            if cleaned:
                tokens.append(cleaned)

    if not tokens or any(tok.lower() == "all" for tok in tokens):
        return list(all_values)

    selected: list[str] = []
    for tok in tokens:
        if normalize_lang:
            resolved = normalize_dialplan_language(tok, strict=True)
            assert resolved is not None
            value = resolved
        else:
            if tok not in all_values:
                raise ValueError(
                    f"Unsupported {kind} '{tok}'. Valid options: {', '.join(all_values)}"
                )
            value = tok
        if value not in selected:
            selected.append(value)
    return selected


def sync_to_ansible(
    *,
    languages: Iterable[str],
    prompts: Iterable[str],
    assets_dir: Path,
    ansible_sounds_dir: Path,
    dry_run: bool = False,
) -> int:
    """Copy localized WAV files into Ansible's files/sounds/<lang>/ directories."""
    copied = 0
    for lang in languages:
        target_dir = ansible_sounds_dir / lang
        if not dry_run:
            target_dir.mkdir(parents=True, exist_ok=True)
        for prompt in prompts:
            src_wav = assets_dir / lang / f"{prompt}.wav"
            dst_wav = target_dir / f"{prompt}.wav"
            if not src_wav.is_file():
                raise FileNotFoundError(
                    f"Cannot sync missing WAV asset '{src_wav}' to Ansible sounds directory."
                )
            if dry_run:
                logger.info("[dry-run] sync %s -> %s", src_wav, dst_wav)
            else:
                shutil.copy2(src_wav, dst_wav)
            copied += 1
    return copied


def verify_assets(
    *,
    languages: Sequence[str],
    prompts: Sequence[str],
    assets_dir: Path,
    ansible_sounds_dir: Path | None = None,
) -> list[WavMetrics]:
    """Validate WAV/MP3 assets (and optional Ansible WAV mirror) for all selected items."""
    checked: list[WavMetrics] = []
    errors: list[str] = []

    for lang in languages:
        for prompt in prompts:
            asset_wav = assets_dir / lang / f"{prompt}.wav"
            asset_mp3 = assets_dir / lang / f"{prompt}.mp3"
            try:
                metrics = inspect_wav(asset_wav)
                verify_mp3_file(
                    asset_mp3,
                    expected_duration_seconds=metrics.duration_seconds,
                )
                checked.append(metrics)
            except AudioVerificationError as exc:
                errors.append(str(exc))
                continue

            if ansible_sounds_dir is not None:
                ansible_wav = ansible_sounds_dir / lang / f"{prompt}.wav"
                try:
                    inspect_wav(ansible_wav)
                    if _sha256_file(asset_wav) != _sha256_file(ansible_wav):
                        errors.append(
                            f"Checksum mismatch between '{asset_wav}' and '{ansible_wav}'."
                        )
                except AudioVerificationError as exc:
                    errors.append(str(exc))

    if errors:
        joined = "\n  - ".join(errors)
        raise AudioVerificationError(
            f"Audio verification failed with {len(errors)} error(s):\n  - {joined}"
        )
    return checked


def generate_prompts(
    *,
    languages: Sequence[str],
    prompts: Sequence[str],
    engine: str = "auto",
    assets_dir: Path = DEFAULT_ASSETS_DIR,
    ansible_sounds_dir: Path = DEFAULT_ANSIBLE_SOUNDS_DIR,
    models_dir: Path = DEFAULT_MODELS_DIR,
    speed: float = 1.0,
    preserve_existing_en: bool = True,
    sync_ansible: bool = False,
    dry_run: bool = False,
) -> dict[str, int]:
    """Generate (or preserve for original EN) WAV + MP3 prompt pairs."""
    canonical_engine = normalize_engine_name(engine)
    if not dry_run:
        _require_ffmpeg()

    preserved_count = 0
    generated_count = 0

    with tempfile.TemporaryDirectory(prefix="ppc_dialplan_tts_") as tmp_dir_str:
        tmp_dir = Path(tmp_dir_str)
        for lang in languages:
            lang_dir = assets_dir / lang
            if not dry_run:
                lang_dir.mkdir(parents=True, exist_ok=True)

            for prompt in prompts:
                text = PROMPT_CATALOG[lang][prompt]
                out_wav = lang_dir / f"{prompt}.wav"
                out_mp3 = lang_dir / f"{prompt}.mp3"

                top_wav = assets_dir / f"{prompt}.wav"
                top_mp3 = assets_dir / f"{prompt}.mp3"
                can_preserve_en = (
                    lang == "en"
                    and preserve_existing_en
                    and prompt in ORIGINAL_ENGLISH_PROMPTS
                    and top_wav.is_file()
                    and top_mp3.is_file()
                )

                if can_preserve_en:
                    if dry_run:
                        logger.info(
                            "[dry-run] preserve original EN %s -> %s", top_wav, out_wav
                        )
                    else:
                        shutil.copy2(top_wav, out_wav)
                        shutil.copy2(top_mp3, out_mp3)
                        preserved_metrics = inspect_wav(out_wav)
                        verify_mp3_file(
                            out_mp3,
                            expected_duration_seconds=preserved_metrics.duration_seconds,
                        )
                        logger.info("Preserved original EN recording: %s/%s", lang, prompt)
                    preserved_count += 1
                    continue

                if dry_run:
                    logger.info(
                        "[dry-run] synthesize (%s) %s/%s: %s",
                        canonical_engine,
                        lang,
                        prompt,
                        text,
                    )
                    generated_count += 1
                    continue

                raw_base = tmp_dir / f"{lang}_{prompt}"
                raw_audio, used_engine = synthesize_raw_audio(
                    text=text,
                    lang=lang,
                    engine=canonical_engine,
                    raw_output=raw_base,
                    models_dir=models_dir,
                    speed=speed,
                )
                metrics = convert_to_asterisk_wav_and_mp3(raw_audio, out_wav, out_mp3)
                logger.info(
                    "Generated %s/%s via %s (%.2fs, rms=%.3f)",
                    lang,
                    prompt,
                    used_engine,
                    metrics.duration_seconds,
                    metrics.rms,
                )
                generated_count += 1

    synced_count = 0
    if sync_ansible:
        synced_count = sync_to_ansible(
            languages=languages,
            prompts=prompts,
            assets_dir=assets_dir,
            ansible_sounds_dir=ansible_sounds_dir,
            dry_run=dry_run,
        )

    return {
        "preserved": preserved_count,
        "generated": generated_count,
        "synced": synced_count,
    }


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Generate and verify localized Asterisk dialplan voice prompts "
            "(8 kHz mono 16-bit PCM WAV + MP3) across all 12 supported languages."
        )
    )
    parser.add_argument(
        "--languages",
        nargs="+",
        default=["all"],
        help=(
            "Language codes to process (space- or comma-separated), or 'all'. "
            f"Supported: {', '.join(SUPPORTED_DIALPLAN_LANGUAGES)}."
        ),
    )
    parser.add_argument(
        "--prompts",
        nargs="+",
        default=["all"],
        help=(
            "Prompt keys to process (space- or comma-separated), or 'all'. "
            f"Supported: {', '.join(PROMPT_KEYS)}."
        ),
    )
    parser.add_argument(
        "--engine",
        default="auto",
        help=(
            "TTS engine to use: auto, piper_tts, kokoro_tts, facebook_mms, "
            "silero_tts, google_gtts, edge_tts (alias: edge-tts). Default: auto."
        ),
    )
    parser.add_argument(
        "--speed",
        type=float,
        default=1.0,
        help="Speech speed multiplier for engines that support it (default: 1.0).",
    )
    parser.add_argument(
        "--assets-dir",
        type=Path,
        default=DEFAULT_ASSETS_DIR,
        help=f"Output assets directory (default: {DEFAULT_ASSETS_DIR}).",
    )
    parser.add_argument(
        "--ansible-sounds-dir",
        type=Path,
        default=None,
        help=(
            f"Ansible role sounds directory (default: {DEFAULT_ANSIBLE_SOUNDS_DIR} "
            "when syncing or verifying the default assets directory)."
        ),
    )
    parser.add_argument(
        "--models-dir",
        type=Path,
        default=DEFAULT_MODELS_DIR,
        help=f"Local pre-trained models root directory (default: {DEFAULT_MODELS_DIR}).",
    )
    parser.add_argument(
        "--overwrite-existing-en",
        action="store_true",
        help=(
            "Synthesize all 6 English prompts instead of preserving the 5 original "
            "top-level English recordings in en/."
        ),
    )
    parser.add_argument(
        "--sync-ansible",
        action="store_true",
        help="Sync localized .wav files into the Ansible role's files/sounds/<lang>/ directories.",
    )
    parser.add_argument(
        "--verify",
        action="store_true",
        help=(
            "Verify WAV headers (8000 Hz, mono, 16-bit PCM, non-silent) and MP3 files. "
            "When passed alone (without --generate), only runs verification."
        ),
    )
    parser.add_argument(
        "--generate",
        action="store_true",
        help="Run generation even when --verify is also specified.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print planned actions without writing files.",
    )
    parser.add_argument(
        "--list-catalog",
        action="store_true",
        help="Print the localized prompt text catalog as JSON and exit.",
    )
    parser.add_argument(
        "--verbose",
        "-v",
        action="store_true",
        help="Enable verbose debug logging.",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s: %(message)s",
    )

    try:
        languages = parse_selection(
            args.languages,
            all_values=SUPPORTED_DIALPLAN_LANGUAGES,
            kind="language",
            normalize_lang=True,
        )
        prompts = parse_selection(
            args.prompts,
            all_values=PROMPT_KEYS,
            kind="prompt",
            normalize_lang=False,
        )
    except ValueError as exc:
        logger.error("%s", exc)
        return 2

    if args.list_catalog:
        subset = {
            lang: {prompt: PROMPT_CATALOG[lang][prompt] for prompt in prompts}
            for lang in languages
        }
        print(json.dumps(subset, ensure_ascii=False, indent=2))
        return 0

    verify_only = args.verify and not args.generate
    ansible_dir_explicit = args.ansible_sounds_dir is not None
    effective_ansible_dir = (
        args.ansible_sounds_dir if ansible_dir_explicit else DEFAULT_ANSIBLE_SOUNDS_DIR
    )
    using_default_assets_dir = args.assets_dir.resolve() == DEFAULT_ASSETS_DIR.resolve()

    if not verify_only:
        try:
            summary = generate_prompts(
                languages=languages,
                prompts=prompts,
                engine=args.engine,
                assets_dir=args.assets_dir,
                ansible_sounds_dir=effective_ansible_dir,
                models_dir=args.models_dir,
                speed=args.speed,
                preserve_existing_en=not args.overwrite_existing_en,
                sync_ansible=args.sync_ansible,
                dry_run=args.dry_run,
            )
            logger.info(
                "Generation complete: generated=%d, preserved=%d, synced=%d",
                summary["generated"],
                summary["preserved"],
                summary["synced"],
            )
        except (EngineUnavailableError, AudioVerificationError, FileNotFoundError, RuntimeError) as exc:
            logger.error("%s", exc)
            return 1
    elif args.sync_ansible:
        try:
            synced = sync_to_ansible(
                languages=languages,
                prompts=prompts,
                assets_dir=args.assets_dir,
                ansible_sounds_dir=effective_ansible_dir,
                dry_run=args.dry_run,
            )
            logger.info("Synced %d WAV file(s) to %s", synced, effective_ansible_dir)
        except FileNotFoundError as exc:
            logger.error("%s", exc)
            return 1

    if args.verify and not args.dry_run:
        if args.sync_ansible or ansible_dir_explicit:
            check_ansible_dir = effective_ansible_dir
        elif using_default_assets_dir and effective_ansible_dir.is_dir():
            check_ansible_dir = effective_ansible_dir
        else:
            check_ansible_dir = None
        try:
            metrics = verify_assets(
                languages=languages,
                prompts=prompts,
                assets_dir=args.assets_dir,
                ansible_sounds_dir=check_ansible_dir,
            )
            logger.info(
                "Verification PASSED for %d WAV+MP3 pair(s) (8000 Hz, mono, 16-bit PCM, non-silent)%s.",
                len(metrics),
                " + Ansible sync mirror" if check_ansible_dir else "",
            )
        except AudioVerificationError as exc:
            logger.error("%s", exc)
            return 1

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
