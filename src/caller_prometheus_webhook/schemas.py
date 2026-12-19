"""
Data schemas and contracts for the caller_prometheus_webhook service.

Adheres to Python 3.14 standards using modern immutable slotted dataclasses
for high performance and strict type checking.
"""

from __future__ import annotations
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Mapping, Sequence

from py_phone_caller_utils.dialplan_languages import parse_explicit_dialplan_language


class NotificationMode(StrEnum):
    """Supported alert notification dispatch modes."""

    CALL_ONLY = "call_only"
    SMS_ONLY = "sms_only"
    SMS_BEFORE_CALL = "sms_before_call"
    CALL_AND_SMS = "call_and_sms"


@dataclass(slots=True, frozen=True)
class PrometheusAlert:
    """
    Represents an alert item from Prometheus Alertmanager.

    Attributes:
        status: Alert state (e.g. 'firing', 'resolved').
        description: Extracted human-readable description summary.
        labels: Key-value metadata labels.
        annotations: Alert annotations dictionary.
    """

    status: str
    description: str
    labels: Mapping[str, str] = field(default_factory=dict)
    annotations: Mapping[str, str] = field(default_factory=dict)

    @property
    def is_firing(self) -> bool:
        """Indicates if the alert is actively firing."""
        return self.status.lower() == "firing"

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> PrometheusAlert:
        """
        Parses an alert entry from an Alertmanager payload.

        Args:
            data: Key-value dictionary representing one alert.

        Returns:
            Validated immutable PrometheusAlert instance.
        """
        status = str(data.get("status") or "")
        annotations = data.get("annotations") or {}
        labels = data.get("labels") or {}
        description = str(annotations.get("description") or "No data")

        return cls(
            status=status,
            description=description,
            labels=labels,
            annotations=annotations,
        )


@dataclass(slots=True, frozen=True)
class WebhookPayload:
    """
    Payload envelope received from Alertmanager webhook triggers.

    Attributes:
        alerts: Sequence of parsed PrometheusAlert instances.
        receiver: Target Alertmanager receiver name.
        call_flow: Optional alerting call flow override ('basic' or 'advanced').
        lang: Optional TTS language code override.
        dialplan_lang: Optional explicit Asterisk dialplan prompt language override.
    """

    alerts: Sequence[PrometheusAlert]
    receiver: str = ""
    call_flow: str | None = None
    lang: str | None = None
    dialplan_lang: str | None = None

    @property
    def firing_descriptions(self) -> list[str]:
        """Returns the description of the first firing alert if present."""
        for alert in self.alerts:
            if alert.is_firing:
                return [alert.description]
        return []

    @property
    def all_firing_descriptions(self) -> list[str]:
        """Returns the descriptions of all firing alerts in the payload."""
        return [alert.description for alert in self.alerts if alert.is_firing]

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> WebhookPayload:
        """
        Constructs a WebhookPayload from raw incoming JSON.

        Args:
            data: Inbound JSON payload dictionary.

        Returns:
            Validated WebhookPayload instance.
        """
        raw_alerts = data.get("alerts") or []
        parsed_alerts = [
            PrometheusAlert.from_dict(a) for a in raw_alerts if isinstance(a, dict)
        ]
        raw_flow = data.get("call_flow")
        if not raw_flow:
            for alert in parsed_alerts:
                if alert.is_firing:
                    raw_flow = alert.labels.get("call_flow") or alert.annotations.get("call_flow")
                    if raw_flow:
                        break
        call_flow = str(raw_flow).strip().lower() if raw_flow else None

        raw_lang = data.get("lang") or data.get("language")
        if not raw_lang:
            for alert in parsed_alerts:
                if alert.is_firing:
                    raw_lang = (
                        alert.labels.get("lang")
                        or alert.labels.get("language")
                        or alert.annotations.get("lang")
                        or alert.annotations.get("language")
                    )
                    if raw_lang:
                        break
        lang = str(raw_lang).strip() if raw_lang else None

        raw_dialplan_lang = data.get("dialplan_lang")
        if raw_dialplan_lang is None or (isinstance(raw_dialplan_lang, str) and not raw_dialplan_lang.strip()):
            for alert in parsed_alerts:
                if alert.is_firing:
                    candidate = alert.labels.get("dialplan_lang") or alert.annotations.get("dialplan_lang")
                    if candidate is not None and (not isinstance(candidate, str) or candidate.strip()):
                        raw_dialplan_lang = candidate
                        break
        dialplan_lang = parse_explicit_dialplan_language(raw_dialplan_lang)

        return cls(
            alerts=parsed_alerts,
            receiver=str(data.get("receiver") or ""),
            call_flow=call_flow,
            lang=lang,
            dialplan_lang=dialplan_lang,
        )


@dataclass(slots=True, frozen=True)
class DispatchItem:
    """
    Queue item representing an alert message and target phone number.

    Attributes:
        message: Alert notification prompt.
        receiver: Target telephone number.
        mode: Dispatched notification mode.
    """

    message: str
    receiver: str
    mode: NotificationMode | str
