"""Integration tests for the JSON-backed CareerJobsRegistry and the CareerJobRecord helpers."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from shared.models.career_job_record import (
    CareerJobRecord,
    compute_content_hash,
    compute_url_hash,
    normalize_job_url,
)
from shared.models.exceptions import DeserializationError
from shared.registries.career_jobs_registry import CareerJobsRegistry

COMPANY = uuid.uuid4()


def make_career_job(path: str = "1", **overrides) -> CareerJobRecord:
    url = f"https://acme.com/jobs/{path}"
    defaults = {
        "career_job_id": uuid.uuid4(),
        "company_id": COMPANY,
        "job_title": "Engineer",
        "job_url": url,
        "url_hash": compute_url_hash(normalize_job_url(url)),
        "content_hash": compute_content_hash("Engineer", "Build things"),
        "extraction_method": "json_ld",
        "status": "active",
    }
    defaults.update(overrides)
    return CareerJobRecord(**defaults)


@pytest.fixture
def registry(tmp_registry_dir) -> CareerJobsRegistry:
    return CareerJobsRegistry(file_path=str(tmp_registry_dir / "career_jobs.json"))


def test_url_helpers():
    url = "https://Acme.com/Jobs/1/?utm_source=x&id=7"
    assert normalize_job_url(url) == "https://acme.com/jobs/1/?id=7"
    assert compute_url_hash("a") == compute_url_hash("a")
    assert compute_content_hash(" Title ", None) == compute_content_hash("title", "")


@pytest.mark.parametrize(
    "field,value",
    [("remote_type", "x"), ("job_type", "x"), ("extraction_method", "x"), ("status", "x")],
)
def test_career_job_rejects_unknown_values(field, value):
    with pytest.raises(ValueError):
        make_career_job(**{field: value})


def test_career_job_rejects_inverted_salary():
    with pytest.raises(ValueError):
        make_career_job(salary_min=10, salary_max=5)


def test_career_job_round_trip_and_bad_dict():
    job = make_career_job(posted_at=datetime(2026, 1, 1))
    restored = CareerJobRecord.from_dict(job.to_dict())
    assert restored.url_hash == job.url_hash
    assert restored.posted_at.tzinfo is not None
    with pytest.raises(DeserializationError):
        CareerJobRecord.from_dict({"job_title": "x"})


async def test_save_get_and_lookups(registry):
    job = make_career_job()
    await registry.save(job)
    assert (await registry.get(job.career_job_id)).job_title == "Engineer"
    assert [j.career_job_id for j in await registry.get_by_company(COMPANY)] == [job.career_job_id]
    assert await registry.url_hash_exists(COMPANY, job.url_hash)
    assert not await registry.url_hash_exists(COMPANY, "missing")
    assert await registry.get_content_hash(COMPANY, job.url_hash) == job.content_hash
    assert await registry.get_content_hash(COMPANY, "missing") is None
    with pytest.raises(KeyError):
        await registry.get(uuid.uuid4())


async def test_save_upserts_on_company_and_url_hash(registry):
    await registry.save(make_career_job())
    await registry.save_many([make_career_job(job_title="Senior"), make_career_job("2")])
    assert await registry.count() == 2
    assert await registry.count_by_company(COMPANY) == 2


async def test_get_active_orders_and_pages(registry):
    now = datetime.now(timezone.utc)
    jobs = [make_career_job(str(i), last_seen_at=now - timedelta(days=i)) for i in range(3)]
    closed = make_career_job("9", status="closed")
    await registry.save_many(jobs + [closed])
    active = await registry.get_active(limit=2, offset=1)
    assert [j.career_job_id for j in active] == [jobs[1].career_job_id, jobs[2].career_job_id]


async def test_updates_and_close(registry):
    old = datetime(2026, 1, 1, tzinfo=timezone.utc)
    job = make_career_job(last_seen_at=old)
    await registry.save(job)
    await registry.update_last_seen(job.career_job_id)
    assert (await registry.get(job.career_job_id)).last_seen_at > old
    await registry.update_content(job.career_job_id, job_title="Lead")
    assert (await registry.get(job.career_job_id)).job_title == "Lead"
    await registry.mark_closed(job.career_job_id)
    assert (await registry.get(job.career_job_id)).status == "closed"


async def test_mark_missing_jobs_closed_and_counts(registry):
    seen, gone = make_career_job("1"), make_career_job("2")
    other = make_career_job("3", company_id=uuid.uuid4())
    await registry.save_many([seen, gone, other])
    assert await registry.mark_missing_jobs_closed(COMPANY, {seen.url_hash}) == 1
    assert await registry.mark_missing_jobs_closed(COMPANY, {seen.url_hash}) == 0
    assert (await registry.get(gone.career_job_id)).status == "closed"
    assert await registry.count_active_by_company() == {str(COMPANY): 1, str(other.company_id): 1}
