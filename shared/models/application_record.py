"""ApplicationRecord dataclass tracking each job application sent."""

import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Literal, Optional

from shared.models.delivery_status import DELIVERY_STATUSES, DeliveryStatus, DeliveryStatusType
from shared.models.exceptions import DeserializationError

logger = logging.getLogger(__name__)

AppStatusType = Literal[
    "sent", "replied", "interview_scheduled", "rejected", "ghosted", "withdrawn"
]
_VALID_STATUSES = {
    "sent", "replied", "interview_scheduled", "rejected", "ghosted", "withdrawn"
}
_REQUIRED_FIELDS = ("application_id", "user_id", "job_id", "resume_variant_id")
# 0.3.x records have no delivery_status. These application statuses can only be
# reached after the email went out, so such a record was delivered.
_SENT_STATUSES = frozenset({"sent", "replied", "interview_scheduled", "rejected", "ghosted"})


def _check_member(name: str, value: object, allowed) -> None:
    # The isinstance test keeps an unhashable value (a list) a ValueError.
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"{name} must be one of {sorted(allowed)}, got {value!r}")


def _parse_dt(val: Optional[str]) -> Optional[datetime]:
    if val is None:
        return None
    return datetime.fromisoformat(val)


def _iso(val: Optional[datetime]) -> Optional[str]:
    return val.isoformat() if val else None


def _to_uuid(data: dict, key: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(data[key]))
    except (ValueError, AttributeError) as exc:
        raise DeserializationError(
            f"Invalid {key}: {data.get(key)!r}", {"error": str(exc)}
        ) from exc


def _to_optional_uuid(data: dict, key: str) -> Optional[uuid.UUID]:
    if data.get(key) is None:
        return None
    return _to_uuid(data, key)


@dataclass
class ApplicationRecord:
    """Mutable record tracking a single job application.

    Args:
        application_id: Unique UUID for this application.
        user_id: Identifier of the applicant.
        job_id: UUID of the job applied to.
        resume_variant_id: UUID of the resume variant used.
        cover_letter_id: Optional UUID of the cover letter used.
        status: Current application status.
        sent_at: Timestamp when the application was sent.
        last_activity_at: Timestamp of the most recent activity.
        thread_id: Email thread identifier for tracking replies.
        email_subject: Subject line of the application email.
        reply_count: Number of replies received.
        notes: Optional free-text notes.
        provider_email_id: Email id assigned by the mail provider (Postbox).
        delivery_status: Where the email is in the delivery path (DeliveryStatus).
            When omitted (None), it follows ``status``: SENT for a status that
            is only reached after the email went out ("sent", "replied", ...),
            SENDING otherwise. This is the rule used for 0.3.x rows too. A
            caller that reserves a row before sending passes SENDING explicitly.
        delivery_error: Provider error message when delivery failed.
        delivered_at: When the provider reported the email as sent.
        idempotency_key: Key sent with the provider request to make retries safe.
        draft_id: Optional UUID of the draft this application was sent from.

    Raises:
        DeserializationError: If from_dict() receives invalid data.
    """

    application_id: uuid.UUID
    user_id: str
    job_id: uuid.UUID
    resume_variant_id: uuid.UUID
    cover_letter_id: Optional[uuid.UUID] = None
    status: AppStatusType = "sent"
    sent_at: datetime = field(
        default_factory=lambda: datetime.now(timezone.utc)
    )
    last_activity_at: Optional[datetime] = None
    thread_id: Optional[str] = None
    email_subject: Optional[str] = None
    reply_count: int = 0
    notes: Optional[str] = None
    provider_email_id: Optional[str] = None
    # None means "derive from status" (see __post_init__), so a record built
    # the 0.3 way (status="sent", no delivery info) is not left at SENDING.
    delivery_status: Optional[DeliveryStatusType] = None
    delivery_error: Optional[str] = None
    delivered_at: Optional[datetime] = None
    idempotency_key: Optional[str] = None
    draft_id: Optional[uuid.UUID] = None

    def __post_init__(self) -> None:
        # Only the type is checked here (validate() checks the values), so a
        # list raises ValueError rather than a TypeError from the set lookup.
        for name in ("status", "delivery_status"):
            value = getattr(self, name)
            if value is not None and not isinstance(value, str):
                raise ValueError(f"{name} must be a string, got {value!r}")
        if self.delivery_status is None:
            self.delivery_status = _delivery_for_status(self.status)

    def get_days_since_sent(self) -> int:
        """Calculate the number of days since the application was sent.

        Returns:
            Integer number of days from sent_at to now (UTC).
        """
        now = datetime.now(timezone.utc)
        sent = self.sent_at
        if sent.tzinfo is None:
            sent = sent.replace(tzinfo=timezone.utc)
        return (now - sent).days

    def validate(self) -> None:
        """Validate field constraints.

        Raises:
            ValueError: If any field violates its constraint.
        """
        for field_name, value in (
            ("application_id", self.application_id),
            ("job_id", self.job_id),
            ("resume_variant_id", self.resume_variant_id),
        ):
            if not isinstance(value, uuid.UUID):
                raise ValueError(f"{field_name} must be a UUID, got {type(value)}")
        if self.draft_id is not None and not isinstance(self.draft_id, uuid.UUID):
            raise ValueError(f"draft_id must be a UUID or None, got {type(self.draft_id)}")
        if not self.user_id:
            raise ValueError("user_id must be a non-empty string")
        _check_member("status", self.status, _VALID_STATUSES)
        _check_member("delivery_status", self.delivery_status, DELIVERY_STATUSES)

    def to_dict(self) -> dict:
        """Serialize to a JSON-compatible dictionary.

        Returns:
            Dictionary with all fields; UUIDs and datetimes as strings.
        """
        sent_at = self.sent_at
        if sent_at.tzinfo is None:
            sent_at = sent_at.replace(tzinfo=timezone.utc)
        return {
            "application_id": str(self.application_id),
            "user_id": self.user_id,
            "job_id": str(self.job_id),
            "resume_variant_id": str(self.resume_variant_id),
            "cover_letter_id": str(self.cover_letter_id) if self.cover_letter_id else None,
            "status": self.status,
            "sent_at": sent_at.isoformat(),
            "last_activity_at": _iso(self.last_activity_at),
            "thread_id": self.thread_id,
            "email_subject": self.email_subject,
            "reply_count": self.reply_count,
            "notes": self.notes,
            "provider_email_id": self.provider_email_id,
            "delivery_status": getattr(self.delivery_status, "value", self.delivery_status),
            "delivery_error": self.delivery_error,
            "delivered_at": _iso(self.delivered_at),
            "idempotency_key": self.idempotency_key,
            "draft_id": str(self.draft_id) if self.draft_id else None,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "ApplicationRecord":
        """Deserialize from a dictionary.

        Args:
            data: Dictionary containing application record fields.

        Returns:
            A new ApplicationRecord instance.

        Raises:
            DeserializationError: If required fields are missing or invalid.
        """
        missing = [k for k in _REQUIRED_FIELDS if not data.get(k)]
        if missing:
            raise DeserializationError(
                f"Missing required fields: {missing}", {"data": data}
            )
        _check_choices(data)
        try:
            return cls(**_constructor_kwargs(data))
        except DeserializationError:
            raise
        except Exception as exc:
            raise DeserializationError(
                f"Failed to construct ApplicationRecord: {exc}", {"data": data}
            ) from exc


def _check_choices(data: dict) -> None:
    """Reject a status or delivery_status outside the allowed values.

    None (or a missing key) is allowed for both and takes the default. A value
    that is not a string, such as a list, is rejected here so that it raises
    DeserializationError rather than a TypeError from the set lookup.
    """
    for name, allowed in (("status", _VALID_STATUSES), ("delivery_status", DELIVERY_STATUSES)):
        value = data.get(name)
        if value is None or value == "":
            continue
        if not isinstance(value, str) or value not in allowed:
            raise DeserializationError(
                f"Invalid {name}: {value!r}", {"allowed": sorted(allowed)}
            )


def _delivery_for_status(status: Optional[str]) -> str:
    """SENT when ``status`` is only reached after the email went out, else SENDING."""
    if (status or "sent") in _SENT_STATUSES:
        return DeliveryStatus.SENT.value
    return DeliveryStatus.SENDING.value


def _delivery_status_from(data: dict) -> str:
    """The stored delivery_status, or one inferred from the application status.

    A record written before 0.4.0 has no delivery_status. If its application
    status shows the email went out, it is SENT. Loading it as QUEUED would make
    a caller treat a delivered email as not yet sent and could send it again.
    Anything else (withdrawn) loads as SENDING, the not-yet-accepted state. A
    missing or null status counts as "sent", the status default. A stored value
    that is not a DeliveryStatus string is ignored the same way, so a bad row
    cannot break a scan such as the daily count (from_dict still rejects it).
    """
    stored = data.get("delivery_status")
    if isinstance(stored, str) and stored in DELIVERY_STATUSES:
        return stored
    return _delivery_for_status(data.get("status"))


def _constructor_kwargs(data: dict) -> dict:
    """Map a serialized application dict to ApplicationRecord arguments."""
    sent_raw = data.get("sent_at")
    return {
        "application_id": _to_uuid(data, "application_id"),
        "user_id": data["user_id"],
        "job_id": _to_uuid(data, "job_id"),
        "resume_variant_id": _to_uuid(data, "resume_variant_id"),
        "cover_letter_id": _to_optional_uuid(data, "cover_letter_id"),
        "status": data.get("status") or "sent",
        "sent_at": _parse_dt(sent_raw) if sent_raw else datetime.now(timezone.utc),
        "last_activity_at": _parse_dt(data.get("last_activity_at")),
        "thread_id": data.get("thread_id"),
        "email_subject": data.get("email_subject"),
        "reply_count": data.get("reply_count", 0),
        "notes": data.get("notes"),
        "provider_email_id": data.get("provider_email_id"),
        "delivery_status": _delivery_status_from(data),
        "delivery_error": data.get("delivery_error"),
        "delivered_at": _parse_dt(data.get("delivered_at")),
        "idempotency_key": data.get("idempotency_key"),
        "draft_id": _to_optional_uuid(data, "draft_id"),
    }
