"""CoverLetterRecord dataclass representing a cover letter for one variant."""

import uuid
import copy
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Optional

from shared.models.exceptions import DeserializationError

CoverLetterStatusType = Literal["pending", "approved", "rejected"]
CoverLetterSourceType = Literal["ai", "user_edited"]

_VALID_STATUSES = {"pending", "approved", "rejected"}
_VALID_SOURCES = {"ai", "user_edited"}
_UUID_FIELDS = ("cover_letter_id", "job_id", "variant_id")
_DATETIME_FIELDS = ("created_at", "updated_at", "approved_at")
_REQUIRED_FIELDS = ("cover_letter_id", "user_id", "job_id", "variant_id", "content_text")


def _parse_dt(val: Optional[str]) -> Optional[datetime]:
    if val is None:
        return None
    return datetime.fromisoformat(val)


def _iso(val: Optional[datetime]) -> Optional[str]:
    return val.isoformat() if val else None


def _check_member(name: str, value: object, allowed: set) -> None:
    # The isinstance test keeps an unhashable value (a list) a ValueError.
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"{name} must be one of {sorted(allowed)}, got {value!r}")


def _check_choices(data: dict) -> None:
    """Reject an empty user_id, or a status or source outside the allowed values.

    A null or empty status or source takes the default (the ApplicationRecord
    rule). A value that is not a string is rejected here, so it raises
    DeserializationError, not a TypeError.
    """
    user_id = data.get("user_id")
    if not user_id or not isinstance(user_id, str):
        raise DeserializationError("user_id must be a non-empty string", {"data": data})
    for name, allowed in (("status", _VALID_STATUSES), ("source", _VALID_SOURCES)):
        value = data.get(name)
        if value is None or value == "":
            continue
        if not isinstance(value, str) or value not in allowed:
            raise DeserializationError(
                f"Invalid {name}: {data.get(name)!r}", {"allowed": sorted(allowed)}
            )


@dataclass
class CoverLetterRecord:
    """Mutable record of a cover letter written for one resume variant.

    Args:
        cover_letter_id: Unique UUID for this cover letter.
        user_id: Identifier of the user who owns it.
        job_id: UUID of the job it is written for.
        variant_id: UUID of the resume variant it accompanies.
        content_text: Plain-text body of the letter.
        file_key: Object-store key of the rendered PDF, once rendered.
        status: Approval state: pending, approved or rejected.
        source: "ai" when generated, "user_edited" after the user changed it.
        check_result: Fabrication check output. ``check_result["mode"]`` records
            the check mode (enforce, warn or off) the letter was produced under.
        prompt_version: Version string of the AI prompt used.
        created_at: When the letter was created.
        updated_at: When the letter was last changed.
        approved_at: When the user approved it.

    Raises:
        DeserializationError: If from_dict() receives invalid data.
    """

    cover_letter_id: uuid.UUID
    user_id: str
    job_id: uuid.UUID
    variant_id: uuid.UUID
    content_text: str
    file_key: Optional[str] = None
    status: CoverLetterStatusType = "pending"
    source: CoverLetterSourceType = "ai"
    check_result: dict = field(default_factory=dict)
    prompt_version: str = ""
    created_at: Optional[datetime] = None
    updated_at: Optional[datetime] = None
    approved_at: Optional[datetime] = None

    def is_approved(self) -> bool:
        """Return True when the user has approved this cover letter."""
        return self.status == "approved"

    def validate(self) -> None:
        """Validate field constraints.

        Raises:
            ValueError: If any field violates its constraint.
        """
        for name in _UUID_FIELDS:
            value = getattr(self, name)
            if not isinstance(value, uuid.UUID):
                raise ValueError(f"{name} must be a UUID, got {type(value)}")
        if not self.user_id:
            raise ValueError("user_id must be a non-empty string")
        _check_member("status", self.status, _VALID_STATUSES)
        _check_member("source", self.source, _VALID_SOURCES)
        if not isinstance(self.check_result, dict):
            raise ValueError(f"check_result must be a dict, got {type(self.check_result)}")

    def to_dict(self) -> dict:
        """Serialize to a JSON-compatible dictionary.

        Returns:
            Dictionary with all fields; UUIDs and datetimes as strings.
        """
        data = {name: str(getattr(self, name)) for name in _UUID_FIELDS}
        data.update({name: _iso(getattr(self, name)) for name in _DATETIME_FIELDS})
        data.update(
            {
                "user_id": self.user_id,
                "content_text": self.content_text,
                "file_key": self.file_key,
                "status": self.status,
                "source": self.source,
                "check_result": copy.deepcopy(self.check_result),
                "prompt_version": self.prompt_version,
            }
        )
        return data

    @classmethod
    def from_dict(cls, data: dict) -> "CoverLetterRecord":
        """Deserialize from a dictionary.

        Args:
            data: Dictionary containing cover letter fields.

        Returns:
            A new CoverLetterRecord instance.

        Raises:
            DeserializationError: If required fields are missing or invalid.
        """
        missing = [k for k in _REQUIRED_FIELDS if data.get(k) is None]
        if missing:
            raise DeserializationError(f"Missing required fields: {missing}", {"data": data})
        _check_choices(data)
        try:
            kwargs = {name: uuid.UUID(str(data[name])) for name in _UUID_FIELDS}
            kwargs.update({name: _parse_dt(data.get(name)) for name in _DATETIME_FIELDS})
            return cls(
                user_id=data["user_id"],
                content_text=data["content_text"],
                file_key=data.get("file_key"),
                status=data.get("status") or "pending",
                source=data.get("source") or "ai",
                check_result=copy.deepcopy(data.get("check_result") or {}),
                prompt_version=data.get("prompt_version") or "",
                **kwargs,
            )
        except Exception as exc:
            raise DeserializationError(
                f"Failed to construct CoverLetterRecord: {exc}", {"data": data}
            ) from exc
