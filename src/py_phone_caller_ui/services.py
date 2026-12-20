"""
Business logic and services for the py_phone_caller_ui service.

Encapsulates locale resolution and negotiation, admin user bootstrap lifecycle,
and user authentication loaders.
"""

from __future__ import annotations
import asyncio
import logging
import os
from typing import Any, Callable, Iterable, Sequence

from werkzeug.datastructures import Accept

from py_phone_caller_utils.dialplan_languages import (
    DIALPLAN_LANGUAGE_NAMES,
    SUPPORTED_DIALPLAN_LANGUAGES,
)
from py_phone_caller_utils.login.user import User
from py_phone_caller_utils.py_phone_caller_db.db_user import (
    ensure_admin_user_exists,
    load_user_by_id,
    reset_admin_password_if_needed,
)

from py_phone_caller_ui.constants import UI_ADMIN_USER
from py_phone_caller_ui.exceptions import AdminBootstrapError
from py_phone_caller_ui.schemas import (
    AdminBootstrapResult,
    LocaleMeta,
    TextDirection,
)

logger = logging.getLogger(__name__)

SUPPORTED_LOCALES: dict[str, dict[str, str]] = {
    "en": {"name": "English", "flag": "🇬🇧", "dir": "ltr"},
    "es": {"name": "Español", "flag": "🇪🇸", "dir": "ltr"},
    "it": {"name": "Italiano", "flag": "🇮🇹", "dir": "ltr"},
    "de": {"name": "Deutsch", "flag": "🇩🇪", "dir": "ltr"},
    "fr": {"name": "Français", "flag": "🇫🇷", "dir": "ltr"},
    "ru": {"name": "Русский", "flag": "🇷🇺", "dir": "ltr"},
    "zh": {"name": "中文 (Chinese)", "flag": "🇨🇳", "dir": "ltr"},
    "hi": {"name": "हिन्दी (Hindi)", "flag": "🇮🇳", "dir": "ltr"},
    "he": {"name": "עברית (Hebrew)", "flag": "🇮🇱", "dir": "rtl"},
    "ar": {"name": "العربية (Arabic)", "flag": "🇸🇦", "dir": "rtl"},
    "pt_PT": {"name": "Português (Portugal)", "flag": "🇵🇹", "dir": "ltr"},
    "pt_BR": {"name": "Português (Brasil)", "flag": "🇧🇷", "dir": "ltr"},
}

LOCALE_ALIASES: dict[str, str] = {
    "zh_cn": "zh",
    "zh-cn": "zh",
    "zh_hans": "zh",
    "zh-hans": "zh",
    "zh_sg": "zh",
    "zh-sg": "zh",
    "zh_tw": "zh",
    "zh-tw": "zh",
    "hi_in": "hi",
    "hi-in": "hi",
    "es_es": "es",
    "es-es": "es",
    "it_it": "it",
    "it-it": "it",
    "de_de": "de",
    "de-de": "de",
    "fr_fr": "fr",
    "fr-fr": "fr",
    "ru_ru": "ru",
    "ru-ru": "ru",
    "en_us": "en",
    "en-us": "en",
    "en_gb": "en",
    "en-gb": "en",
    "he_il": "he",
    "he-il": "he",
    "ar_sa": "ar",
    "ar-sa": "ar",
    "ar_eg": "ar",
    "ar-eg": "ar",
    "ar_ae": "ar",
    "ar-ae": "ar",
    "pt": "pt_PT",
    "por": "pt_PT",
    "pt_pt": "pt_PT",
    "pt-pt": "pt_PT",
    "pt_br": "pt_BR",
    "pt-br": "pt_BR",
}


def get_dialplan_language_options() -> list[dict[str, str]]:
    """Returns ordered metadata for all supported Asterisk dialplan prompt languages."""
    return [
        {
            "code": code,
            "name": DIALPLAN_LANGUAGE_NAMES.get(code, code.upper()),
            "flag": SUPPORTED_LOCALES.get(code, {}).get("flag", ""),
        }
        for code in SUPPORTED_DIALPLAN_LANGUAGES
    ]


class LocaleService:
    """Service responsible for resolving and negotiating i18n locales."""

    def __init__(
        self,
        supported_locales: dict[str, dict[str, str]] | None = None,
        aliases: dict[str, str] | None = None,
        default_locale: str = "en",
    ) -> None:
        """
        Initializes the LocaleService.

        Args:
            supported_locales: Mapping of locale codes to display dictionaries.
            aliases: Mapping of regional codes to canonical locale codes.
            default_locale: Fallback locale when no match is found.
        """
        self.supported_locales = supported_locales or SUPPORTED_LOCALES
        self.aliases = aliases or LOCALE_ALIASES
        self.default_locale = default_locale

    def resolve_locale(self, code: str | None) -> str | None:
        """
        Resolves a standard or regional language code to a supported UI locale,
        preserving canonical mixed-case codes such as ``pt_PT`` and ``pt_BR``.

        Args:
            code: Candidate language string (e.g. 'en-US', 'pt-BR', 'pt', 'es_ES', 'it').

        Returns:
            Canonical locale code if supported, else None.
        """
        if not code:
            return None

        normalized = code.strip().lower().replace("-", "_")
        if not normalized:
            return None

        lower_supported = {k.lower(): k for k in self.supported_locales}
        lower_aliases = {k.lower().replace("-", "_"): v for k, v in self.aliases.items()}

        if normalized in lower_supported:
            return lower_supported[normalized]

        if normalized in lower_aliases:
            target = lower_aliases[normalized]
            return lower_supported.get(target.lower(), target)

        parts = [p for p in normalized.split("_") if p]
        if len(parts) >= 2:
            # Evaluate primary + region before primary-only fallback so script-tagged
            # or extended BCP-47 tags such as 'pt-Latn-BR' or 'pt-Latn-BR-u-ca-gregory'
            # resolve to 'pt_BR' instead of collapsing to 'pt_PT'.
            for subtag in parts[1:]:
                if len(subtag) == 1:
                    # Stop before BCP-47 extension / private-use singletons (e.g. -u-, -x-).
                    break
                region_candidate = f"{parts[0]}_{subtag}"
                if region_candidate in lower_supported:
                    return lower_supported[region_candidate]
                if region_candidate in lower_aliases:
                    target = lower_aliases[region_candidate]
                    return lower_supported.get(target.lower(), target)

        if parts:
            prefix = parts[0]
            if prefix in lower_supported:
                return lower_supported[prefix]
            if prefix in lower_aliases:
                target = lower_aliases[prefix]
                return lower_supported.get(target.lower(), target)

        return None

    def _match_accept_languages(
        self,
        accept_languages: Iterable[tuple[str, float]],
    ) -> str | None:
        """
        Matches an RFC 9110 ``Accept-Language`` sequence of ``(tag, quality)`` pairs
        against supported locales in descending quality order (preserving client order
        on ties) via :meth:`resolve_locale`.

        Evaluating each full BCP-47 tag directly ensures script- and region-qualified
        tags such as ``pt-Latn-BR`` resolve to ``pt_BR`` before bare-language fallback,
        and preserves ``q``-value precedence across regional and non-regional tags.
        """
        entries = list(accept_languages)
        if not entries:
            return None

        excluded_locales: set[str] = set()
        for tag, quality in entries:
            if quality <= 0 and tag != "*":
                resolved = self.resolve_locale(tag)
                if resolved:
                    excluded_locales.add(resolved)

        ordered = sorted(
            enumerate(entries),
            key=lambda item: (-float(item[1][1]), item[0]),
        )

        for _, (tag, quality) in ordered:
            if quality <= 0:
                continue
            cleaned_tag = tag.strip()
            if not cleaned_tag:
                continue
            if cleaned_tag == "*":
                if self.default_locale not in excluded_locales:
                    return self.default_locale
                for loc in self.supported_locales:
                    if loc not in excluded_locales:
                        return loc
                continue
            resolved = self.resolve_locale(cleaned_tag)
            if resolved:
                return resolved

        return None

    def negotiate_locale(
        self,
        session_locale: str | None,
        cookie_locale: str | None,
        header_matcher: Callable[[Sequence[str]], str | None] | None = None,
        accept_languages: Iterable[tuple[str, float]] | None = None,
    ) -> str:
        """
        Negotiates active UI locale using persistent priority cascade:
        1. Session preference
        2. Cookie preference
        3. Browser Accept-Language header best match
        4. Default fallback ('en')

        Args:
            session_locale: Value stored in Flask session, if any.
            cookie_locale: Value stored in HTTP cookie, if any.
            header_matcher: Callable taking candidate list and returning best match.
            accept_languages: Parsed ``Accept-Language`` sequence of ``(tag, quality)``
                pairs (such as Werkzeug's ``request.accept_languages``).

        Returns:
            The negotiated locale string.
        """
        if session_locale:
            resolved = self.resolve_locale(session_locale)
            if resolved:
                return resolved

        if cookie_locale:
            resolved = self.resolve_locale(cookie_locale)
            if resolved:
                return resolved

        if accept_languages is not None:
            matched = self._match_accept_languages(accept_languages)
            if matched:
                return matched
            return self.default_locale

        if header_matcher:
            accept_owner = getattr(header_matcher, "__self__", None)
            if isinstance(accept_owner, Accept):
                matched = self._match_accept_languages(accept_owner)
                if matched:
                    return matched
                return self.default_locale

            candidates = list(self.supported_locales.keys()) + list(self.aliases.keys())
            best = header_matcher(candidates)
            if best:
                resolved = self.resolve_locale(best)
                if resolved:
                    return resolved

        return self.default_locale


class AdminBootstrapService:
    """Handles startup verification, creation, and password reset of the admin user."""

    def __init__(self, admin_user: str = UI_ADMIN_USER) -> None:
        self.admin_user = admin_user

    async def _setup_admin_async(self) -> bool:
        """Executes database async creation or password reset."""
        created_admin_password = await ensure_admin_user_exists(self.admin_user)
        if created_admin_password is None:
            await reset_admin_password_if_needed(self.admin_user)
            return False
        return True

    def bootstrap(self) -> AdminBootstrapResult:
        """
        Executes admin user initialization if not already executed in this process.

        Returns:
            AdminBootstrapResult indicating state.
        """
        is_reseted = os.environ.get("UI_ADMIN_PASSWORD_RESETED")
        logger.debug(f"Checking admin user setup. UI_ADMIN_PASSWORD_RESETED: {is_reseted}")

        if is_reseted:
            return AdminBootstrapResult(
                admin_user=self.admin_user,
                already_initialized=True,
                created=False,
            )

        try:
            logger.debug("Performing admin user setup...")
            created = asyncio.run(self._setup_admin_async())
            os.environ["UI_ADMIN_PASSWORD_RESETED"] = "True"
            logger.debug("Admin user setup completed successfully.")
            return AdminBootstrapResult(
                admin_user=self.admin_user,
                already_initialized=False,
                created=created,
            )
        except Exception as err:
            logger.error(f"Failed to setup admin user: {err}", exc_info=True)
            return AdminBootstrapResult(
                admin_user=self.admin_user,
                already_initialized=False,
                created=False,
                error=str(err),
            )


class UserAuthenticationService:
    """User loading service for Flask-Login."""

    def __init__(self, loader_fn: Callable[[str], dict[str, Any] | None] | None = None) -> None:
        self.loader_fn = loader_fn or load_user_by_id

    def load_user(self, user_id: str) -> User | None:
        """
        Loads a User domain instance by ID from the database and session context.

        Args:
            user_id: Unique string identifier of the user.

        Returns:
            User instance if found and valid, otherwise None.
        """
        loaded_user = self.loader_fn(user_id)
        if loaded_user is None:
            return None

        roles: list[str] = []
        try:
            from flask import has_request_context, session
            if has_request_context():
                roles = session.get("roles", [])
        except Exception:
            roles = []

        return User(
            username=loaded_user.get("email"),
            roles=roles,
            email=loaded_user.get("email"),
            id=str(user_id),
        )
