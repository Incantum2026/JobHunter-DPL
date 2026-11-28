"""Tests for the fields and validation added in v0.4.0."""

import uuid
from datetime import datetime, timezone

import pytest

from shared.models import DELIVERY_STATUSES, DeliveryStatus
from shared.models.application_record import ApplicationRecord
from shared.models.exceptions import DeserializationError
from shared.models.job_record import SOURCE_PATTERN, JobRecord, is_valid_source
from shared.tests.conftest import make_application_record, make_job_record


# ── JobRecord.source ─────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "source", ["linkedin", "arachnos:linkedin", "career_page", "job-board-2", "a" * 50]
)
def test_job_source_accepts_slugs(source):
    make_job_record(source=source).validate()


@pytest.mark.parametrize(
    "source", ["", "LinkedIn", "has space", "a" * 51, "slash/source", "dot.source", None, 5]
)
def test_job_source_rejects_invalid_slugs(source):
    with pytest.raises(ValueError, match="source must match"):
        make_job_record(source=source).validate()


def test_is_valid_source_uses_pattern():
    assert SOURCE_PATTERN.pattern == r"^[a-z0-9_:\-]{1,50}$"
    assert is_valid_source("naukri")
    assert not is_valid_source("Naukri")


def test_from_dict_rejects_invalid_source_slug():
    data = make_job_record().to_dict()
    data["source"] = "bad source"
    with pytest.raises(DeserializationError, match="Invalid source"):
        JobRecord.from_dict(data)


def test_from_dict_accepts_new_source_slug():
    data = make_job_record(source="arachnos:indeed").to_dict()
    assert JobRecord.from_dict(data).source == "arachnos:indeed"


# ── JobRecord new fields ─────────────────────────────────────────────────────

def test_job_new_fields_default():
    record = make_job_record()
    assert record.origin == "legacy"
    assert record.arachnos_job_id is None
    assert record.source_url is None
    assert record.recruiter_id is None


@pytest.mark.parametrize("origin", ["arachnos", "jobhunter", "legacy"])
def test_job_origin_accepts_known_values(origin):
    make_job_record(origin=origin).validate()


def test_job_origin_rejects_unknown_value():
    with pytest.raises(ValueError, match="origin"):
        make_job_record(origin="scraper").validate()


def test_job_new_fields_round_trip():
    original = make_job_record(
        origin="arachnos",
        arachnos_job_id=str(uuid.uuid4()),
        source_url="https://jobs.example.org/1",
        recruiter_id="recruiter-1",
    )
    restored = JobRecord.from_dict(original.to_dict())
    assert restored == original


def test_job_from_old_dict_uses_defaults():
    data = make_job_record().to_dict()
    for key in ("origin", "arachnos_job_id", "source_url", "recruiter_id"):
        data.pop(key)
    restored = JobRecord.from_dict(data)
    assert restored.origin == "legacy"
    assert restored.source_url is None


def test_job_remote_type_and_job_type_accept_none():
    record = make_job_record(remote_type=None, job_type=None)
    record.validate()
    restored = JobRecord.from_dict(record.to_dict())
    assert restored.remote_type is None
    assert restored.job_type is None


def test_job_type_defaults_when_key_missing():
    data = make_job_record().to_dict()
    data.pop("job_type")
    assert JobRecord.from_dict(data).job_type == "fulltime"


def test_job_from_dict_invalid_uuid():
    data = make_job_record().to_dict()
    data["job_id"] = "not-a-uuid"
    with pytest.raises(DeserializationError, match="Invalid job_id"):
        JobRecord.from_dict(data)


def test_job_from_dict_invalid_datetime():
    data = make_job_record().to_dict()
    data["posted_at"] = "yesterday"
    with pytest.raises(DeserializationError, match="Failed to construct JobRecord"):
        JobRecord.from_dict(data)


def test_job_validate_rejects_non_uuid_id():
    with pytest.raises(ValueError, match="job_id must be a UUID"):
        make_job_record(job_id="abc").validate()


@pytest.mark.parametrize(
    "field_name, value",
    [("status", "archived"), ("email_trust", "high")],
)
def test_job_validate_rejects_unknown_members(field_name, value):
    with pytest.raises(ValueError, match=field_name):
        make_job_record(**{field_name: value}).validate()


# ── DeliveryStatus ───────────────────────────────────────────────────────────

def test_delivery_status_values():
    assert DELIVERY_STATUSES == {
        "sending", "queued", "sent", "failed", "unconfirmed", "manual"
    }
    assert DeliveryStatus.SENT == "sent"
    assert DeliveryStatus("unconfirmed") is DeliveryStatus.UNCONFIRMED


# ── ApplicationRecord delivery fields ───────────────────────────────────────

def test_application_delivery_defaults():
    # An omitted delivery_status follows status (default "sent"), the same
    # rule as for 0.3.x rows. Reserve-before-send callers pass "sending".
    record = make_application_record()
    assert record.delivery_status == "sent"
    assert make_application_record(status="withdrawn").delivery_status == "sending"
    assert make_application_record(delivery_status="sending").delivery_status == "sending"
    assert record.provider_email_id is None
    assert record.delivery_error is None
    assert record.delivered_at is None
    assert record.idempotency_key is None
    assert record.draft_id is None
    record.validate()


@pytest.mark.parametrize("status", sorted(DELIVERY_STATUSES))
def test_application_accepts_every_delivery_status(status):
    make_application_record(delivery_status=status).validate()


def test_application_accepts_enum_member():
    record = make_application_record(delivery_status=DeliveryStatus.SENDING)
    record.validate()
    assert record.to_dict()["delivery_status"] == "sending"


@pytest.mark.parametrize("status", ["delivered", "pending", "confirmed_sent", ""])
def test_application_rejects_unknown_delivery_status(status):
    with pytest.raises(ValueError, match="delivery_status"):
        make_application_record(delivery_status=status).validate()


def test_application_rejects_non_uuid_draft_id():
    with pytest.raises(ValueError, match="draft_id"):
        make_application_record(draft_id="draft-1").validate()


def test_application_delivery_fields_round_trip():
    original = make_application_record(
        provider_email_id="em_123",
        delivery_status="sent",
        delivery_error=None,
        delivered_at=datetime(2026, 11, 21, 10, 0, tzinfo=timezone.utc),
        idempotency_key=str(uuid.uuid4()),
        draft_id=uuid.uuid4(),
    )
    restored = ApplicationRecord.from_dict(original.to_dict())
    assert restored == original


def test_application_from_old_dict_uses_defaults():
    data = make_application_record().to_dict()
    for key in ("provider_email_id", "delivery_status", "delivered_at", "draft_id"):
        data.pop(key)
    restored = ApplicationRecord.from_dict(data)
    assert restored.delivery_status == "sent"  # 0.3.x record, status "sent"
    assert restored.draft_id is None


def test_application_from_dict_invalid_draft_id():
    data = make_application_record().to_dict()
    data["draft_id"] = "nope"
    with pytest.raises(DeserializationError, match="Invalid draft_id"):
        ApplicationRecord.from_dict(data)
