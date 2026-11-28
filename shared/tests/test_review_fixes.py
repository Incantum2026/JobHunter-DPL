"""Tests for the 0.4.0 review fixes: legacy delivery status, delivery updates, validation."""

import uuid
from datetime import datetime, timezone

import pytest

from shared.models import CoverLetterRecord
from shared.models.application_record import ApplicationRecord
from shared.models.exceptions import ApplicationNotFoundError, DeserializationError
from shared.models.job_record import JobRecord
from shared.registries.base import ApplicationLogBase
from shared.repositories.postgres_application_repository import PostgresApplicationRepository
from shared.tests.conftest import make_application_record, make_job_record
from shared.tests.test_cover_letter_record import make_cover_letter


def _legacy(status):
    data = make_application_record(status=status).to_dict()
    for key in ("provider_email_id", "delivery_status", "delivery_error", "delivered_at"):
        data.pop(key)
    return data


# ── Legacy records ───────────────────────────────────────────────────────────

@pytest.mark.parametrize(
    "status", ["sent", "replied", "interview_scheduled", "rejected", "ghosted"]
)
def test_legacy_record_that_went_out_loads_as_sent(status):
    assert ApplicationRecord.from_dict(_legacy(status)).delivery_status == "sent"


def test_legacy_withdrawn_record_is_not_marked_sent():
    assert ApplicationRecord.from_dict(_legacy("withdrawn")).delivery_status == "sending"


def test_stored_delivery_status_wins_over_inference():
    data = _legacy("sent")
    data["delivery_status"] = "failed"
    assert ApplicationRecord.from_dict(data).delivery_status == "failed"


def test_empty_delivery_status_counts_as_missing():
    data = _legacy("replied")
    data["delivery_status"] = ""
    assert ApplicationRecord.from_dict(data).delivery_status == "sent"


# ── from_dict validation ─────────────────────────────────────────────────────

def test_application_from_dict_rejects_unknown_delivery_status():
    data = make_application_record().to_dict()
    data["delivery_status"] = "bounced"
    with pytest.raises(DeserializationError, match="delivery_status"):
        ApplicationRecord.from_dict(data)


def test_application_from_dict_rejects_unknown_status():
    data = make_application_record().to_dict()
    data["status"] = "hired"
    with pytest.raises(DeserializationError, match="status"):
        ApplicationRecord.from_dict(data)


def test_job_from_dict_rejects_unknown_origin():
    data = make_job_record().to_dict()
    data["origin"] = "foo"
    with pytest.raises(DeserializationError, match="origin"):
        JobRecord.from_dict(data)


@pytest.mark.parametrize(
    "field,value", [("status", "done"), ("source", "robot"), ("user_id", "")]
)
def test_cover_letter_from_dict_rejects_bad_values(field, value):
    data = make_cover_letter().to_dict()
    data[field] = value
    with pytest.raises(DeserializationError, match=field):
        CoverLetterRecord.from_dict(data)


def test_cover_letter_check_result_is_deep_copied():
    letter = make_cover_letter(check_result={"mode": "strict", "flags": ["a"]})
    copied = letter.to_dict()
    copied["check_result"]["flags"].append("b")
    assert letter.check_result["flags"] == ["a"]
    restored = CoverLetterRecord.from_dict(letter.to_dict())
    restored.check_result["flags"].append("c")
    assert letter.check_result["flags"] == ["a"]


# ── update_delivery and the duplicate / daily checks (JSON log) ──────────────

async def test_update_delivery_sets_every_delivery_field(application_log, application_factory):
    record = application_factory(delivery_status="queued")
    await application_log.record_send(record)
    when = datetime(2026, 11, 24, 9, 0, tzinfo=timezone.utc)
    await application_log.update_delivery(
        record.application_id, "sent", provider_email_id="em_1", delivered_at=when
    )
    stored = await application_log.get(record.application_id)
    assert (stored.delivery_status, stored.provider_email_id) == ("sent", "em_1")
    assert stored.delivered_at == when and stored.delivery_error is None


async def test_update_delivery_keeps_ids_and_clears_error(application_log, application_factory):
    record = application_factory(provider_email_id="em_9")
    await application_log.record_send(record)
    await application_log.update_delivery(record.application_id, "failed", delivery_error="boom")
    assert (await application_log.get(record.application_id)).delivery_error == "boom"
    await application_log.update_delivery(record.application_id, "queued")
    stored = await application_log.get(record.application_id)
    assert stored.provider_email_id == "em_9" and stored.delivery_error is None


async def test_update_delivery_rejects_unknown_status(application_log, application_factory):
    record = application_factory()
    await application_log.record_send(record)
    with pytest.raises(ValueError, match="delivery_status"):
        await application_log.update_delivery(record.application_id, "bounced")


async def test_update_delivery_unknown_application(application_log):
    with pytest.raises(ApplicationNotFoundError):
        await application_log.update_delivery(uuid.uuid4(), "sent")


async def test_failed_delivery_allows_a_retry(application_log, application_factory):
    first = application_factory(delivery_status="queued")
    await application_log.record_send(first)
    assert await application_log.has_user_applied_to_job(first.user_id, first.job_id)
    await application_log.update_delivery(first.application_id, "failed", delivery_error="x")
    assert not await application_log.has_user_applied_to_job(first.user_id, first.job_id)
    retry = application_factory(user_id=first.user_id, job_id=first.job_id)
    await application_log.record_send(retry)


async def test_daily_count_ignores_failed_and_manual(application_log, application_factory):
    user = "user-daily"
    rows = {
        status: application_factory(user_id=user, delivery_status=status)
        for status in ("sent", "queued", "failed", "manual")
    }
    for record in rows.values():
        await application_log.record_send(record)
    counted = {r.delivery_status for r in await application_log.get_applications_sent_today(user)}
    assert counted == {"sent", "queued"}


async def test_legacy_sent_record_still_counts_and_blocks(application_log, application_factory):
    record = application_factory(status="sent")
    data = record.to_dict()
    for key in ("delivery_status", "provider_email_id"):
        data.pop(key)
    await application_log._write([data])
    assert await application_log.has_user_applied_to_job(record.user_id, record.job_id)
    assert len(await application_log.get_applications_sent_today(record.user_id)) == 1


# ── Base class and Postgres stub ─────────────────────────────────────────────

async def test_base_update_delivery_is_not_abstract():
    assert "update_delivery" not in ApplicationLogBase.__abstractmethods__
    with pytest.raises(NotImplementedError):
        await ApplicationLogBase.update_delivery(object.__new__(PostgresApplicationRepository),
                                                 uuid.uuid4(), "sent")


async def test_postgres_stub_update_delivery_not_implemented():
    repo = object.__new__(PostgresApplicationRepository)
    with pytest.raises(NotImplementedError):
        await repo.update_delivery(uuid.uuid4(), "sent")
