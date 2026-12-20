"""
Data contracts and schema definitions for the asterisk_recaller service.

Adheres to Python 3.14 standards using immutable, slotted dataclasses
for high performance and strict type checking.
"""

from __future__ import annotations
from dataclasses import dataclass
import json
import logging
from typing import Any, Mapping


def _extract_channel_strings(items: Any) -> tuple[str, ...]:
    """Extracts unique non-empty channel ID strings from an iterable, preserving order."""
    seen: dict[str, None] = {}
    for item in items:
        if item is None or isinstance(item, (dict, list, tuple, set, bool)):
            continue
        clean = str(item).strip()
        if clean:
            seen[clean] = None
    return tuple(seen.keys())


def parse_asterisk_channels(raw_channels: Any) -> tuple[str, ...]:
    """Robustly parses Calls.asterisk_channels from Piccolo JSONB strings or Python sequences.

    Piccolo/asyncpg raw and select queries frequently yield JSONB columns as raw JSON
    strings (e.g. '["1797778310.0", "1797778310.10"]') rather than decoded lists.
    Avoids float coercion on bare numeric-looking channel IDs so trailing zeros stay intact.
    """
    if raw_channels is None:
        return ()

    if isinstance(raw_channels, (bytes, bytearray)):
        try:
            raw_channels = raw_channels.decode("utf-8")
        except UnicodeDecodeError:
            return ()

    if isinstance(raw_channels, str):
        stripped = raw_channels.strip()
        if not stripped or stripped.lower() == "null":
            return ()
        if stripped[0] in ('[', '{', '"'):
            try:
                parsed = json.loads(stripped)
            except (ValueError, TypeError) as err:
                logging.debug(f"Ignoring malformed asterisk_channels JSON '{stripped[:120]}': {err}")
                return ()
            if isinstance(parsed, list):
                return _extract_channel_strings(parsed)
            if isinstance(parsed, str):
                clean = parsed.strip()
                return (clean,) if clean else ()
            return ()
        return (stripped,)

    if isinstance(raw_channels, (list, tuple, set, frozenset)):
        return _extract_channel_strings(raw_channels)

    return ()


def _clean_optional_channel(raw_channel: Any) -> str | None:
    if raw_channel is None:
        return None
    clean = str(raw_channel).strip()
    return clean or None


def _build_tracked_channels(
    asterisk_chan: str | None, asterisk_channels: tuple[str, ...]
) -> tuple[str, ...]:
    """Returns deduplicated tracked channel IDs with the latest channel probed first."""
    ordered: dict[str, None] = {}
    if asterisk_chan:
        ordered[asterisk_chan] = None
    for chan in reversed(asterisk_channels):
        if chan:
            ordered[chan] = None
    return tuple(ordered.keys())


@dataclass(slots=True, frozen=True)
class RecallItem:
    """
    Represents an unacknowledged primary call candidate eligible for retry.

    Attributes:
        phone: Recipient phone number.
        message: Message to be delivered.
        seconds_to_forget: Configured expiration duration in seconds.
        lang: Optional TTS language override.
        dialplan_lang: Optional explicit Asterisk dialplan prompt language override.
        call_flow: Optional dialplan flow mode override.
        call_id: Optional database identifier of the call record.
        asterisk_chan: Latest originated Asterisk channel ID.
        asterisk_channels: All historical Asterisk channel IDs recorded for the cycle.
    """

    phone: str
    message: str
    seconds_to_forget: int | float = 0
    lang: str | None = None
    dialplan_lang: str | None = None
    call_flow: str | None = None
    call_id: str | int | None = None
    asterisk_chan: str | None = None
    asterisk_channels: tuple[str, ...] = ()

    @property
    def tracked_channels(self) -> tuple[str, ...]:
        """Returns all unique Asterisk channel IDs belonging to this call cycle (latest first)."""
        return _build_tracked_channels(self.asterisk_chan, self.asterisk_channels)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> RecallItem:
        """
        Creates a RecallItem from a dictionary.

        Args:
            data: Key-value mapping containing item fields.

        Returns:
            A validated immutable RecallItem instance.
        """
        lang = data.get("lang")
        dialplan_lang = data.get("dialplan_lang")
        call_flow = data.get("call_flow")
        raw_id = data.get("id")
        return cls(
            phone=str(data.get("phone") or ""),
            message=str(data.get("message") or ""),
            seconds_to_forget=data.get("seconds_to_forget") or 0,
            lang=str(lang).strip() if lang else None,
            dialplan_lang=str(dialplan_lang).strip() if dialplan_lang else None,
            call_flow=str(call_flow).strip() if call_flow else None,
            call_id=raw_id if raw_id not in (None, "") else None,
            asterisk_chan=_clean_optional_channel(data.get("asterisk_chan")),
            asterisk_channels=parse_asterisk_channels(data.get("asterisk_channels")),
        )


@dataclass(slots=True, frozen=True)
class BackupCallItem:
    """
    Represents a persistently unacknowledged call requiring escalation to on-call contacts.

    Attributes:
        call_id: Unique database identifier of the original call.
        phone: Original target phone number.
        message: Alert message to deliver.
        backup_count: Number of previous backup attempts dispatched.
        lang: Optional language override.
        dialplan_lang: Optional explicit Asterisk dialplan prompt language override.
        call_flow: Optional dialplan flow mode override.
        asterisk_chan: Latest originated Asterisk channel ID.
        asterisk_channels: All historical Asterisk channel IDs recorded for the cycle.
    """

    call_id: str | int
    phone: str
    message: str
    backup_count: int = 0
    lang: str | None = None
    dialplan_lang: str | None = None
    call_flow: str | None = None
    asterisk_chan: str | None = None
    asterisk_channels: tuple[str, ...] = ()

    @property
    def tracked_channels(self) -> tuple[str, ...]:
        """Returns all unique Asterisk channel IDs belonging to this call cycle (latest first)."""
        return _build_tracked_channels(self.asterisk_chan, self.asterisk_channels)

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> BackupCallItem:
        """
        Creates a BackupCallItem from a dictionary.

        Args:
            data: Key-value mapping containing backup call fields.

        Returns:
            A validated immutable BackupCallItem instance.
        """
        lang = data.get("lang")
        dialplan_lang = data.get("dialplan_lang")
        call_flow = data.get("call_flow")
        return cls(
            call_id=data.get("id") or "",
            phone=str(data.get("phone") or ""),
            message=str(data.get("message") or ""),
            backup_count=int(data.get("call_backup_callee_number_calls") or 0),
            lang=str(lang).strip() if lang else None,
            dialplan_lang=str(dialplan_lang).strip() if dialplan_lang else None,
            call_flow=str(call_flow).strip() if call_flow else None,
            asterisk_chan=_clean_optional_channel(data.get("asterisk_chan")),
            asterisk_channels=parse_asterisk_channels(data.get("asterisk_channels")),
        )


@dataclass(slots=True, frozen=True)
class OnCallContact:
    """
    Represents an on-call personnel contact entry for escalation calls.

    Attributes:
        phone_number: Contact telephone number.
    """

    phone_number: str

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> OnCallContact:
        """
        Creates an OnCallContact from a dictionary.

        Args:
            data: Key-value mapping containing contact fields.

        Returns:
            A validated immutable OnCallContact instance.
        """
        return cls(phone_number=str(data.get("phone_number") or ""))


@dataclass(slots=True, frozen=True)
class RecallCycleResult:
    """
    Summary outcome of a single recall evaluation cycle.

    Attributes:
        primary_actions: Count of primary recall attempts dispatched.
        backup_actions: Count of backup escalation calls dispatched.
    """

    primary_actions: int = 0
    backup_actions: int = 0

    @property
    def total_actions(self) -> int:
        """Returns the sum of all recall actions performed."""
        return self.primary_actions + self.backup_actions
