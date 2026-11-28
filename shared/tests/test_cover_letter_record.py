"""Tests for CoverLetterRecord."""

import uuid
from datetime import datetime, timezone

import pytest

from shared.models import CoverLetterRecord
from shared.models.exceptions import DeserializationError


def make_cover_letter(**overrides) -> CoverLetterRecord:
    defaults = {
        "cover_letter_id": uuid.uuid4(),
        "user_id": "user-1",
        "job_id": uuid.uuid4(),
        "variant_id": uuid.uuid4(),
        "content_text": "Dear hiring team, ...",
    }
    defaults.update(overrides)
    return CoverLetterRecord(**defaults)


def test_defaults():
    record = make_cover_letter()
    assert record.status == "pending"
    assert record.source == "ai"
    assert record.check_result == {}
    assert record.file_key is None
    assert record.prompt_version == ""
    assert not record.is_approved()
    record.validate()


def test_is_approved():
    assert make_cover_letter(status="approved").is_approved()


def test_round_trip_all_fields():
    now = datetime(2026, 11, 21, 9, 30, tzinfo=timezone.utc)
    original = make_cover_letter(
        file_key="cover_letters/u/j/letter.pdf",
        status="approved",
        source="user_edited",
        check_result={"mode": "warn", "passed": False, "issues": ["Kubernetes"]},
        prompt_version="cover_letter_v1.1.0",
        created_at=now,
        updated_at=now,
        approved_at=now,
    )
    data = original.to_dict()
    assert data["cover_letter_id"] == str(original.cover_letter_id)
    assert data["approved_at"] == now.isoformat()
    assert CoverLetterRecord.from_dict(data) == original


def test_check_result_is_copied_on_serialise():
    record = make_cover_letter(check_result={"mode": "enforce"})
    data = record.to_dict()
    data["check_result"]["mode"] = "off"
    assert record.check_result["mode"] == "enforce"


@pytest.mark.parametrize("name", ["cover_letter_id", "job_id", "variant_id"])
def test_validate_rejects_non_uuid(name):
    with pytest.raises(ValueError, match=name):
        make_cover_letter(**{name: "abc"}).validate()


@pytest.mark.parametrize(
    "overrides, message",
    [
        ({"user_id": ""}, "user_id"),
        ({"status": "sent"}, "status"),
        ({"source": "human"}, "source"),
        ({"check_result": []}, "check_result"),
    ],
)
def test_validate_rejects_bad_values(overrides, message):
    with pytest.raises(ValueError, match=message):
        make_cover_letter(**overrides).validate()


def test_from_dict_missing_fields():
    with pytest.raises(DeserializationError, match="Missing required fields"):
        CoverLetterRecord.from_dict({"user_id": "user-1"})


def test_from_dict_invalid_uuid():
    data = make_cover_letter().to_dict()
    data["variant_id"] = "nope"
    with pytest.raises(DeserializationError, match="Failed to construct"):
        CoverLetterRecord.from_dict(data)


def test_from_dict_defaults_optional_fields():
    data = make_cover_letter().to_dict()
    for key in ("status", "source", "check_result", "prompt_version", "file_key"):
        data.pop(key)
    restored = CoverLetterRecord.from_dict(data)
    assert restored.status == "pending"
    assert restored.source == "ai"
    assert restored.check_result == {}
