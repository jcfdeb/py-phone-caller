"""
Shared dialplan language definitions, alias normalization, and resolution logic.

Supports the 12 languages used across py-phone-caller's Asterisk dialplan voice
prompts and UI locales:
``en``, ``es``, ``it``, ``fr``, ``de``, ``ru``, ``zh``, ``hi``, ``he``, ``ar``,
``pt_PT``, ``pt_BR``.
"""

from __future__ import annotations

import re

SUPPORTED_DIALPLAN_LANGUAGES: tuple[str, ...] = (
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

SUPPORTED_DIALPLAN_LANGUAGES_SET: frozenset[str] = frozenset(
    SUPPORTED_DIALPLAN_LANGUAGES
)

DEFAULT_DIALPLAN_LANGUAGE: str = "en"

DIALPLAN_LANGUAGE_NAMES: dict[str, str] = {
    "en": "English",
    "es": "Español",
    "it": "Italiano",
    "fr": "Français",
    "de": "Deutsch",
    "ru": "Русский",
    "zh": "中文 (Chinese)",
    "hi": "हिन्दी (Hindi)",
    "he": "עברית (Hebrew)",
    "ar": "العربية (Arabic)",
    "pt_PT": "Português (Portugal)",
    "pt_BR": "Português (Brasil)",
}

# Maps lowercase ISO-639-1/2/3 codes, TTS engine shorthands (Kokoro, MMS,
# Piper, Silero, AWS Polly, gTTS), regional tags, and language names to
# canonical dialplan language codes (ISO-639-1 or POSIX regional codes).
DIALPLAN_LANGUAGE_ALIASES: dict[str, str] = {
    # English
    "en": "en",
    "eng": "en",
    "a": "en",
    "b": "en",
    "english": "en",
    "en_us": "en",
    "en-us": "en",
    "en_gb": "en",
    "en-gb": "en",
    "en_au": "en",
    "en-au": "en",
    "en_ca": "en",
    "en-ca": "en",
    "en_in": "en",
    "en-in": "en",
    "en_ie": "en",
    "en-ie": "en",
    "en_nz": "en",
    "en-nz": "en",
    # Spanish
    "es": "es",
    "spa": "es",
    "e": "es",
    "spanish": "es",
    "espanol": "es",
    "español": "es",
    "es_es": "es",
    "es-es": "es",
    "es_mx": "es",
    "es-mx": "es",
    "es_ar": "es",
    "es-ar": "es",
    "es_co": "es",
    "es-co": "es",
    "es_us": "es",
    "es-us": "es",
    "es_419": "es",
    "es-419": "es",
    # Italian
    "it": "it",
    "ita": "it",
    "i": "it",
    "italian": "it",
    "italiano": "it",
    "it_it": "it",
    "it-it": "it",
    "it_ch": "it",
    "it-ch": "it",
    # French
    "fr": "fr",
    "fra": "fr",
    "fre": "fr",
    "f": "fr",
    "french": "fr",
    "francais": "fr",
    "français": "fr",
    "fr_fr": "fr",
    "fr-fr": "fr",
    "fr_ca": "fr",
    "fr-ca": "fr",
    "fr_be": "fr",
    "fr-be": "fr",
    "fr_ch": "fr",
    "fr-ch": "fr",
    # German
    "de": "de",
    "deu": "de",
    "ger": "de",
    "german": "de",
    "deutsch": "de",
    "de_de": "de",
    "de-de": "de",
    "de_at": "de",
    "de-at": "de",
    "de_ch": "de",
    "de-ch": "de",
    # Russian
    "ru": "ru",
    "rus": "ru",
    "russian": "ru",
    "ru_ru": "ru",
    "ru-ru": "ru",
    # Chinese (Mandarin)
    "zh": "zh",
    "zho": "zh",
    "chi": "zh",
    "cmn": "zh",
    "z": "zh",
    "chinese": "zh",
    "mandarin": "zh",
    "zh_cn": "zh",
    "zh-cn": "zh",
    "zh_tw": "zh",
    "zh-tw": "zh",
    "zh_sg": "zh",
    "zh-sg": "zh",
    "zh_hk": "zh",
    "zh-hk": "zh",
    "zh_hans": "zh",
    "zh-hans": "zh",
    "zh_hant": "zh",
    "zh-hant": "zh",
    "cmn_cn": "zh",
    "cmn-cn": "zh",
    "cmn_hans": "zh",
    "cmn-hans": "zh",
    "cmn_tw": "zh",
    "cmn-tw": "zh",
    # Hindi
    "hi": "hi",
    "hin": "hi",
    "h": "hi",
    "indic": "hi",
    "hindi": "hi",
    "hi_in": "hi",
    "hi-in": "hi",
    # Hebrew (includes deprecated ISO-639-1 'iw')
    "he": "he",
    "heb": "he",
    "iw": "he",
    "hebrew": "he",
    "he_il": "he",
    "he-il": "he",
    "iw_il": "he",
    "iw-il": "he",
    # Arabic (includes Standard Arabic ISO-639-3 'arb')
    "ar": "ar",
    "ara": "ar",
    "arb": "ar",
    "arabic": "ar",
    "ar_sa": "ar",
    "ar-sa": "ar",
    "ar_eg": "ar",
    "ar-eg": "ar",
    "ar_ae": "ar",
    "ar-ae": "ar",
    "ar_jo": "ar",
    "ar-jo": "ar",
    "ar_ma": "ar",
    "ar-ma": "ar",
    "ar_lb": "ar",
    "ar-lb": "ar",
    "ar_iq": "ar",
    "ar-iq": "ar",
    "ar_sy": "ar",
    "ar-sy": "ar",
    "ar_tn": "ar",
    "ar-tn": "ar",
    "ar_dz": "ar",
    "ar-dz": "ar",
    "ar_kw": "ar",
    "ar-kw": "ar",
    "ar_qa": "ar",
    "ar-qa": "ar",
    "ar_bh": "ar",
    "ar-bh": "ar",
    "ar_om": "ar",
    "ar-om": "ar",
    "ar_ye": "ar",
    "ar-ye": "ar",
    "ar_ps": "ar",
    "ar-ps": "ar",
    "ar_ly": "ar",
    "ar-ly": "ar",
    "ar_sd": "ar",
    "ar-sd": "ar",
    # Portuguese (Portugal — default for regionless 'pt' / 'por')
    "pt": "pt_PT",
    "por": "pt_PT",
    "portuguese": "pt_PT",
    "portugues": "pt_PT",
    "português": "pt_PT",
    "pt_pt": "pt_PT",
    "pt-pt": "pt_PT",
    "pt_eu": "pt_PT",
    "pt-eu": "pt_PT",
    "por_pt": "pt_PT",
    "por-pt": "pt_PT",
    "portuguese (portugal)": "pt_PT",
    "português (portugal)": "pt_PT",
    "european portuguese": "pt_PT",
    # Portuguese (Brazil)
    "pt_br": "pt_BR",
    "pt-br": "pt_BR",
    "por_br": "pt_BR",
    "por-br": "pt_BR",
    "p": "pt_BR",
    "brazilian": "pt_BR",
    "brazilian portuguese": "pt_BR",
    "portuguese (brazil)": "pt_BR",
    "português (brasil)": "pt_BR",
}

# Matches structured BCP-47 / POSIX locale tags such as:
#   es-CL, en_US, zh-Hans-CN, cmn_Hant_TW, es-419, arb-SA
_LOCALE_TAG_RE = re.compile(
    r"^(?P<primary>[a-z]{2,3})(?:[_-](?P<script>[a-z]{4}))?(?:[_-](?P<region>[a-z]{2}|\d{3}))?$"
)


def normalize_dialplan_language(
    code: str | None, *, strict: bool = False
) -> str | None:
    """Normalizes an ISO, regional, or TTS language code to a supported dialplan code.

    Args:
        code: Candidate language code (e.g., ``"spa"``, ``"it_IT"``, ``"e"``,
            ``"cmn"``, ``"heb"``, ``"arb"``, ``"en_US"``, ``"pt_PT"``,
            ``"pt_BR"``, ``"por"``, ``"p"``).
        strict: When ``True``, raises ``ValueError`` for non-empty unrecognized
            values instead of returning ``None``.

    Returns:
        Canonical code from ``SUPPORTED_DIALPLAN_LANGUAGES``, or
        ``None`` if ``code`` is empty/``None`` (or unrecognized when ``strict=False``).

    Raises:
        ValueError: If ``strict=True`` and ``code`` is a non-empty unrecognized value.
    """
    if code is None:
        return None

    if not isinstance(code, str):
        if strict:
            supported = ", ".join(SUPPORTED_DIALPLAN_LANGUAGES)
            raise ValueError(
                f"Unsupported dialplan language {code!r}. Supported languages: {supported}"
            )
        return None

    cleaned = code.strip().lower()
    if not cleaned:
        return None

    if cleaned in SUPPORTED_DIALPLAN_LANGUAGES_SET:
        return cleaned

    direct = DIALPLAN_LANGUAGE_ALIASES.get(cleaned)
    if direct is not None:
        return direct

    underscore_form = cleaned.replace("-", "_")
    aliased = DIALPLAN_LANGUAGE_ALIASES.get(underscore_form)
    if aliased is not None:
        return aliased

    match = _LOCALE_TAG_RE.match(cleaned)
    if match:
        primary = match.group("primary")
        region = match.group("region")
        if region:
            regional_alias = DIALPLAN_LANGUAGE_ALIASES.get(f"{primary}_{region}")
            if regional_alias is not None:
                return regional_alias
        if primary in SUPPORTED_DIALPLAN_LANGUAGES_SET:
            return primary
        primary_alias = DIALPLAN_LANGUAGE_ALIASES.get(primary)
        if primary_alias is not None:
            return primary_alias

    if strict:
        supported = ", ".join(SUPPORTED_DIALPLAN_LANGUAGES)
        raise ValueError(
            f"Unsupported dialplan language {code!r}. Supported languages: {supported}"
        )

    return None


def parse_explicit_dialplan_language(code: object) -> str | None:
    """Validates and normalizes an explicit per-call ``dialplan_lang`` override.

    Returns ``None`` when ``code`` is ``None`` or a blank/whitespace string;
    otherwise strictly normalizes ``code`` to one of
    ``SUPPORTED_DIALPLAN_LANGUAGES``.

    Args:
        code: Raw explicit ``dialplan_lang`` value from an API, form, or payload.

    Returns:
        Canonical ISO-639-1 code from ``SUPPORTED_DIALPLAN_LANGUAGES``, or
        ``None`` if no explicit value was provided.

    Raises:
        ValueError: If ``code`` is non-empty and not a recognized dialplan language.
    """
    if code is None:
        return None
    if isinstance(code, str) and not code.strip():
        return None
    return normalize_dialplan_language(code, strict=True)  # type: ignore[arg-type]


def resolve_dialplan_language(
    dialplan_lang: str | None = None,
    tts_lang: str | None = None,
    default_lang: str | None = DEFAULT_DIALPLAN_LANGUAGE,
    *,
    configured_default: str | None = None,
) -> str:
    """Resolves the effective Asterisk dialplan language using layered precedence.

    Precedence order:
        1. Explicit ``dialplan_lang`` (normalized strictly; raises ``ValueError``
           if provided and unrecognized).
        2. Per-call ``tts_lang`` (best-effort normalized; falls through if not
           one of the 12 supported dialplan languages).
        3. Configured global default (``configured_default`` when passed, else
           ``default_lang``; best-effort normalized).
        4. Hard fallback to ``"en"``.

    Args:
        dialplan_lang: Explicit per-call dialplan language override.
        tts_lang: Per-call TTS language parameter (e.g. ``"spa"``, ``"it_IT"``).
        default_lang: Global configured default from ``[asterisk_call].dialplan_language``.
        configured_default: Optional keyword alias for ``default_lang``.

    Returns:
        Canonical ISO-639-1 code from ``SUPPORTED_DIALPLAN_LANGUAGES``.

    Raises:
        ValueError: If ``dialplan_lang`` is explicitly provided and unrecognized.
    """
    explicit = parse_explicit_dialplan_language(dialplan_lang)
    if explicit is not None:
        return explicit

    tts_resolved = normalize_dialplan_language(tts_lang, strict=False)
    if tts_resolved is not None:
        return tts_resolved

    effective_default = (
        configured_default if configured_default is not None else default_lang
    )
    default_resolved = normalize_dialplan_language(effective_default, strict=False)
    if default_resolved is not None:
        return default_resolved

    return DEFAULT_DIALPLAN_LANGUAGE


__all__ = [
    "DEFAULT_DIALPLAN_LANGUAGE",
    "DIALPLAN_LANGUAGE_ALIASES",
    "DIALPLAN_LANGUAGE_NAMES",
    "SUPPORTED_DIALPLAN_LANGUAGES",
    "SUPPORTED_DIALPLAN_LANGUAGES_SET",
    "normalize_dialplan_language",
    "parse_explicit_dialplan_language",
    "resolve_dialplan_language",
]
