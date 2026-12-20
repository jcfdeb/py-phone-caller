import logging
import os
import argparse

from gtts import gTTS
from gtts.lang import tts_langs
from pydub import AudioSegment

from py_phone_caller_utils.config import settings
from py_phone_caller_utils.dialplan_languages import normalize_dialplan_language

logging.basicConfig(
    format=settings.logs.log_formatter, level=settings.logs.log_level, force=True
)

SERVING_AUDIO_FOLDER = settings.generate_audio.serving_audio_folder
GCLOUD_TTS_LANGUAGE_CODE = settings.generate_audio.gcloud_tts_language_code


def mp3_to_wave(an_audio_file):
    """
    Converts an MP3 audio file to a WAV file with 8000 Hz sample rate and mono channel.

    This function loads the specified MP3 file, exports it as a WAV file, and applies the required audio parameters.

    Args:
        an_audio_file (str): The base filename (without extension) of the audio file to convert.

    Returns:
        None
    """
    sound = AudioSegment.from_mp3(f"{an_audio_file}.mp3")
    sound.export(
        f"{an_audio_file}.wav", format="wav", parameters=["-ar", "8000", "-ac", "1"]
    )


_GTTS_LANG_MAP = {
    "pt": ("pt", "pt"),
    "por": ("pt", "pt"),
    "pt_pt": ("pt", "pt"),
    "pt-pt": ("pt", "pt"),
    "pt_br": ("pt", "com.br"),
    "pt-br": ("pt", "com.br"),
    "p": ("pt", "com.br"),
    "he": ("iw", "com"),
    "he_il": ("iw", "com"),
    "heb": ("iw", "com"),
    "zh": ("zh-CN", "com"),
    "zh_cn": ("zh-CN", "com"),
    "cmn": ("zh-CN", "com"),
    "cmn_cn": ("zh-CN", "com"),
    "z": ("zh-CN", "com"),
    "eng": ("en", "com"),
    "en_us": ("en", "com"),
    "en_gb": ("en", "co.uk"),
    "spa": ("es", "com"),
    "es_es": ("es", "es"),
    "es_mx": ("es", "com.mx"),
    "ita": ("it", "com"),
    "it_it": ("it", "com"),
    "fra": ("fr", "com"),
    "fr_fr": ("fr", "com"),
    "deu": ("de", "com"),
    "de_de": ("de", "com"),
    "rus": ("ru", "com"),
    "ru_ru": ("ru", "com"),
    "hin": ("hi", "com"),
    "hi_in": ("hi", "com"),
    "ara": ("ar", "com"),
    "arb": ("ar", "com"),
}


_SUPPORTED_GTTS_LANGS_LOWER = {
    code.lower(): code for code in tts_langs()
}


def _lookup_gtts_candidate(code):
    cleaned = str(code).strip().lower()
    if not cleaned:
        return None
    if cleaned in _GTTS_LANG_MAP:
        return _GTTS_LANG_MAP[cleaned]
    underscored = cleaned.replace("-", "_")
    if underscored in _GTTS_LANG_MAP:
        return _GTTS_LANG_MAP[underscored]
    if cleaned in _SUPPORTED_GTTS_LANGS_LOWER:
        return _SUPPORTED_GTTS_LANGS_LOWER[cleaned], "com"
    hyphenated = cleaned.replace("_", "-")
    if hyphenated in _SUPPORTED_GTTS_LANGS_LOWER:
        return _SUPPORTED_GTTS_LANGS_LOWER[hyphenated], "com"
    return None


def resolve_gtts_params(lang=None):
    """
    Resolves a requested language code into a ``(gtts_lang, tld)`` tuple for ``gTTS``.

    European Portuguese (``pt_PT`` / ``pt-PT`` / ``pt`` / ``por``) maps to
    ``("pt", "pt")`` while Brazilian Portuguese (``pt_BR`` / ``pt-BR`` / ``p``)
    maps to ``("pt", "com.br")``. Unrecognized or gTTS-unsupported codes are
    normalized through ``normalize_dialplan_language`` / primary subtag lookup
    before falling back to ``GCLOUD_TTS_LANGUAGE_CODE``.
    """
    default_pair = _lookup_gtts_candidate(GCLOUD_TTS_LANGUAGE_CODE) or (
        GCLOUD_TTS_LANGUAGE_CODE,
        "com",
    )
    if not lang:
        return default_pair
    cleaned = str(lang).strip().lower()
    if not cleaned:
        return default_pair

    direct = _lookup_gtts_candidate(cleaned)
    if direct is not None:
        return direct

    canonical = normalize_dialplan_language(cleaned)
    if canonical is not None:
        mapped = _lookup_gtts_candidate(canonical)
        if mapped is not None:
            return mapped

    if "-" in cleaned or "_" in cleaned:
        primary = cleaned.replace("_", "-").split("-", 1)[0]
        primary_match = _lookup_gtts_candidate(primary)
        if primary_match is not None:
            return primary_match

    logging.warning(
        "gTTS language code '%s' is not supported; falling back to default '%s'",
        lang,
        default_pair[0],
    )
    return default_pair


def create_audio_file(message_text, file_name, lang=None):
    """
    Creates an audio file from the provided text using Google Text-to-Speech (gTTS).

    This function generates an MP3 file from the text, converts it to a WAV file with the required parameters,
    and saves it to the serving audio folder if it does not already exist.

    Args:
        message_text (str): The text to convert to speech.
        file_name (str): The base filename (without extension) for the audio file.
        lang (str, optional): Optional language code override (e.g., ``"pt_PT"``, ``"pt_BR"``).

    Returns:
        None
    """

    if not os.path.exists(f"{SERVING_AUDIO_FOLDER}/{file_name}.wav"):
        os.makedirs(SERVING_AUDIO_FOLDER, exist_ok=True)
        name_of_file = f"{SERVING_AUDIO_FOLDER}/{file_name}"

        def audio_creation():
            """
            Generates an MP3 file from the provided text using Google Text-to-Speech and converts it to WAV format.

            This function saves the MP3 file, converts it to a WAV file with the required parameters, and logs the operation.

            Returns:
                None
            """
            gtts_lang, gtts_tld = resolve_gtts_params(lang)
            if gtts_tld != "com":
                tts = gTTS(message_text, lang=gtts_lang, tld=gtts_tld)
            else:
                tts = gTTS(message_text, lang=gtts_lang)
            tts.save(f"{name_of_file}.mp3")
            mp3_to_wave(f"{name_of_file}")
            logging.info(f'Audio content written to file "{file_name}.wav"')

        try:
            audio_creation()
        except Exception as e:
            print(f"Unable to create the audio file {e}")

    else:
        logging.info(f'Audio file "{file_name}.wav" already exist...')


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate an audio file from text.")
    parser.add_argument(
        "message", type=str, help="The text message to convert to audio"
    )
    parser.add_argument(
        "filename", type=str, help="The output filename (without extension)"
    )

    args = parser.parse_args()

    create_audio_file(args.message, args.filename)
