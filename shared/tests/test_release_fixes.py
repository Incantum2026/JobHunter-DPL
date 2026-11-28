"""Tests for the 0.4.0 release fixes: locking, FAILED rows, null/non-str values, DeliveryStatus."""

import asyncio
import json
import multiprocessing
import sys
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from shared.models.application_record import ApplicationRecord, _delivery_status_from
from shared.models.cover_letter_record import CoverLetterRecord
from shared.models.delivery_status import DeliveryStatus
from shared.models.exceptions import DeserializationError, RegistryError
from shared.models.job_record import JobRecord
from shared.registries._jsonstore import (
    async_path_lock,
    lock_path_for,
    locked_update,
    write_records,
)
from shared.registries.application_log import ApplicationLog
from shared.tests.conftest import make_application_record, make_job_record
from shared.tests.test_cover_letter_record import make_cover_letter


def _rows(log: ApplicationLog) -> list:
    return json.loads(Path(log._path).read_text(encoding="utf-8"))


# ── Concurrency in one process ───────────────────────────────────────────────

async def test_concurrent_send_and_delivery_update_keep_both(application_log):
    first = make_application_record()
    second = make_application_record()
    await application_log.record_send(first)
    await asyncio.gather(
        application_log.record_send(second),
        application_log.update_delivery(first.application_id, "queued"),
    )
    assert (await application_log.get(first.application_id)).delivery_status == "queued"
    assert (await application_log.get(second.application_id)).user_id == second.user_id


async def test_concurrent_duplicate_sends_allow_exactly_one(application_log):
    a = make_application_record(user_id="u-dup")
    b = make_application_record(user_id="u-dup", job_id=a.job_id)
    results = await asyncio.gather(
        application_log.record_send(a), application_log.record_send(b), return_exceptions=True
    )
    errors = [r for r in results if isinstance(r, Exception)]
    assert len(errors) == 1 and isinstance(errors[0], RegistryError)
    assert len(_rows(application_log)) == 1


async def test_two_logs_on_one_path_share_the_lock(tmp_registry_dir):
    path = tmp_registry_dir / "applications.json"
    log_a, log_b = ApplicationLog(str(path)), ApplicationLog(str(path))
    assert async_path_lock(log_a._path) is async_path_lock(log_b._path)
    records = [make_application_record() for _ in range(10)]
    await asyncio.gather(
        *(log.record_send(r) for log, r in zip([log_a, log_b] * 5, records))
    )
    assert len(_rows(log_a)) == 10


async def test_update_from_a_second_event_loop(application_log):
    record = make_application_record()
    await application_log.record_send(record)

    async def on_other_loop():
        assert async_path_lock(application_log._path) is not main_lock
        await application_log.update_status(record.application_id, "replied")

    main_lock = async_path_lock(application_log._path)
    await asyncio.to_thread(asyncio.run, on_other_loop())
    assert (await application_log.get(record.application_id)).status == "replied"


async def test_writes_create_the_sidecar_lock_file(application_log):
    await application_log.record_send(make_application_record())
    assert lock_path_for(application_log._path).exists()


# ── Concurrency across processes (POSIX flock) ───────────────────────────────

def _increment_many(path: str, times: int) -> None:
    def bump(records):
        if not records:
            records.append({"n": 0})
        records[0]["n"] += 1
        return None, True

    for _ in range(times):
        locked_update(Path(path), bump)


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="cross-process check on Linux")
def test_locked_update_loses_no_update_across_processes(tmp_path):
    path = tmp_path / "counter.json"
    ctx = multiprocessing.get_context("spawn")
    procs = [ctx.Process(target=_increment_many, args=(str(path), 50)) for _ in range(2)]
    for p in procs:
        p.start()
    for p in procs:
        p.join(timeout=120)
    assert all(p.exitcode == 0 for p in procs)
    assert json.loads(path.read_text(encoding="utf-8"))[0]["n"] == 100


def test_locked_update_leaves_file_untouched_on_error(tmp_path):
    path = tmp_path / "data.json"
    locked_update(path, lambda records: (records.append({"a": 1}), True))

    def fail(records):
        records.append({"b": 2})
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError):
        locked_update(path, fail)
    assert json.loads(path.read_text(encoding="utf-8")) == [{"a": 1}]


# ── count_by_user and FAILED rows ────────────────────────────────────────────

async def test_count_by_user_counts_a_failed_send_and_its_retry_once(application_log):
    first = make_application_record(user_id="u-count")
    await application_log.record_send(first)
    await application_log.update_delivery(first.application_id, DeliveryStatus.FAILED)
    retry = make_application_record(user_id="u-count", job_id=first.job_id)
    await application_log.record_send(retry)
    assert await application_log.count_by_user("u-count") == 1


# ── ApplicationLog paths not covered elsewhere ───────────────────────────────

async def test_update_delivery_accepts_enum_member(application_log):
    record = make_application_record()
    await application_log.record_send(record)
    await application_log.update_delivery(record.application_id, DeliveryStatus.UNCONFIRMED)
    assert _rows(application_log)[0]["delivery_status"] == "unconfirmed"


@pytest.mark.parametrize("bad", [None, ["sent"], 3])
async def test_update_delivery_rejects_non_str_status(application_log, bad):
    record = make_application_record()
    await application_log.record_send(record)
    with pytest.raises(ValueError):
        await application_log.update_delivery(record.application_id, bad)


async def test_update_reply_count(application_log):
    record = make_application_record()
    await application_log.record_send(record)
    await application_log.update_reply_count(record.application_id, 4)
    assert (await application_log.get(record.application_id)).reply_count == 4


async def test_sent_today_skips_missing_and_reads_naive_timestamps(application_log):
    naive = make_application_record(user_id="u-today").to_dict()
    naive["sent_at"] = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    missing = make_application_record(user_id="u-today").to_dict()
    missing["sent_at"] = None
    await application_log._write([naive, missing])
    sent = await application_log.get_applications_sent_today("u-today")
    assert [str(r.application_id) for r in sent] == [naive["application_id"]]


async def test_clear_old_records_removes_only_old_rows(application_log):
    now = datetime.now(timezone.utc)
    old = make_application_record(sent_at=now - timedelta(days=120)).to_dict()
    naive_old = make_application_record().to_dict()
    naive_old["sent_at"] = (now - timedelta(days=100)).replace(tzinfo=None).isoformat()
    recent = make_application_record().to_dict()
    undated = make_application_record().to_dict()
    undated["sent_at"] = None
    await application_log._write([old, naive_old, recent, undated])
    assert await application_log.clear_old_records(days=90) == 2
    kept = {r["application_id"] for r in _rows(application_log)}
    assert kept == {recent["application_id"], undated["application_id"]}
    assert await application_log.clear_old_records(days=90) == 0


# ── Null and non-string values in from_dict ──────────────────────────────────

def test_application_null_status_and_delivery_take_defaults():
    data = make_application_record().to_dict()
    data["status"] = None
    data["delivery_status"] = None
    record = ApplicationRecord.from_dict(data)
    assert (record.status, record.delivery_status) == ("sent", "sent")


@pytest.mark.parametrize("field", ["status", "delivery_status"])
@pytest.mark.parametrize("value", [["sent"], 1, {"x": 1}])
def test_application_non_str_choice_is_deserialization_error(field, value):
    data = make_application_record().to_dict()
    data[field] = value
    with pytest.raises(DeserializationError):
        ApplicationRecord.from_dict(data)


def test_job_null_choices_take_defaults():
    data = make_job_record().to_dict()
    data.update(origin=None, status=None, email_trust=None)
    record = JobRecord.from_dict(data)
    assert (record.origin, record.status, record.email_trust) == ("legacy", "raw", "unknown")


def test_job_non_str_origin_is_deserialization_error():
    data = make_job_record().to_dict()
    data["origin"] = ["legacy"]
    with pytest.raises(DeserializationError):
        JobRecord.from_dict(data)


# from_dict checks only origin; status and email_trust are checked by validate(),
# which must raise ValueError (not TypeError) for an unhashable value.
@pytest.mark.parametrize("field", ["status", "email_trust", "remote_type", "job_type"])
def test_job_validate_rejects_non_str_choice_with_value_error(field):
    data = make_job_record().to_dict()
    data[field] = ["raw"]
    with pytest.raises(ValueError):
        JobRecord.from_dict(data).validate()


def test_cover_letter_null_choices_take_defaults():
    data = make_cover_letter().to_dict()
    data.update(status=None, source=None)
    record = CoverLetterRecord.from_dict(data)
    assert (record.status, record.source) == ("pending", "ai")


@pytest.mark.parametrize(
    "field,value",
    [("status", ["pending"]), ("source", ["ai"]), ("user_id", ["u"]), ("user_id", 7),
     ("user_id", "")],
)
def test_cover_letter_bad_value_is_deserialization_error(field, value):
    data = make_cover_letter().to_dict()
    data[field] = value
    with pytest.raises(DeserializationError):
        CoverLetterRecord.from_dict(data)


# ── DeliveryStatus formatting and the delivery_status default ────────────────

def test_delivery_status_str_and_format_give_the_value():
    assert str(DeliveryStatus.SENT) == "sent"
    assert f"{DeliveryStatus.QUEUED}" == "queued"
    assert "{}".format(DeliveryStatus.FAILED) == "failed"
    assert DeliveryStatus.MANUAL == "manual"


@pytest.mark.parametrize(
    "status,expected",
    [("sent", "sent"), ("replied", "sent"), ("interview_scheduled", "sent"),
     ("rejected", "sent"), ("ghosted", "sent"), ("withdrawn", "sending")],
)
def test_delivery_status_is_derived_from_status(status, expected):
    assert make_application_record(status=status).delivery_status == expected


def test_explicit_delivery_status_wins():
    record = make_application_record(status="sent", delivery_status="sending")
    assert record.delivery_status == "sending"
    record = ApplicationRecord(
        application_id=uuid.uuid4(), user_id="u", job_id=uuid.uuid4(),
        resume_variant_id=uuid.uuid4(), delivery_status=DeliveryStatus.QUEUED,
    )
    assert record.delivery_status == "queued"


# ── Review fixes: failed writes, bad stored delivery_status, list values ─────

def test_failed_write_leaves_no_temp_file_and_keeps_data(tmp_path):
    path = tmp_path / "data.json"
    write_records(path, [{"a": 1}])
    with pytest.raises(TypeError):
        write_records(path, [{"bad": object()}])
    assert json.loads(path.read_text(encoding="utf-8")) == [{"a": 1}]
    assert [p.name for p in tmp_path.iterdir() if p.suffix == ".tmp"] == []


async def test_bad_stored_delivery_status_is_derived_in_scans(application_log):
    bad = make_application_record(user_id="u-bad").to_dict()
    bad["delivery_status"] = ["x"]
    derived = make_application_record(user_id="u-bad").to_dict()
    derived["delivery_status"] = None
    await application_log._write([bad, derived])
    assert _delivery_status_from(bad) == _delivery_status_from(derived) == "sent"
    assert await application_log.count_by_user("u-bad") == 2
    assert await application_log.has_user_applied_to_job("u-bad", uuid.UUID(bad["job_id"]))
    # The filter no longer fails with TypeError; building the record still
    # rejects the bad value, as from_dict does everywhere.
    with pytest.raises(DeserializationError):
        await application_log.get_applications_sent_today("u-bad")


@pytest.mark.parametrize("field", ["status", "delivery_status"])
def test_application_list_choice_on_construction_is_value_error(field):
    with pytest.raises(ValueError):
        make_application_record(**{field: ["sent"]})


@pytest.mark.parametrize("field", ["status", "delivery_status"])
def test_application_validate_list_choice_is_value_error(field):
    record = make_application_record()
    setattr(record, field, ["sent"])
    with pytest.raises(ValueError):
        record.validate()


@pytest.mark.parametrize("field", ["status", "source"])
def test_cover_letter_validate_list_choice_is_value_error(field):
    with pytest.raises(ValueError):
        make_cover_letter(**{field: ["ai"]}).validate()


def test_cover_letter_empty_choices_take_defaults():
    data = make_cover_letter().to_dict()
    data.update(status="", source="")
    record = CoverLetterRecord.from_dict(data)
    assert (record.status, record.source) == ("pending", "ai")
