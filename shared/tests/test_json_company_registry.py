"""Integration tests for the JSON-backed CompanyRegistry and the CompanyRecord helpers."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from shared.models.company_record import (
    CompanyRecord,
    build_dedup_fingerprint,
    normalize_company_name,
)
from shared.models.exceptions import DeserializationError
from shared.registries.company_registry import CompanyRegistry


def make_company(apex_domain: str = "acme.com", **overrides) -> CompanyRecord:
    name = overrides.pop("company_name", "Acme Technologies Pvt Ltd")
    normalized = normalize_company_name(name)
    defaults = {
        "company_id": uuid.uuid4(),
        "apex_domain": apex_domain,
        "source": "directory",
        "dedup_fingerprint": build_dedup_fingerprint(normalized, apex_domain),
        "company_name": name,
        "normalized_name": normalized,
    }
    defaults.update(overrides)
    return CompanyRecord(**defaults)


@pytest.fixture
def registry(tmp_registry_dir) -> CompanyRegistry:
    return CompanyRegistry(file_path=str(tmp_registry_dir / "companies.json"))


def test_normalize_and_fingerprint():
    assert normalize_company_name("Acme Technologies Pvt. Ltd.") == "acme"
    fingerprint = build_dedup_fingerprint("acme", "acme.com")
    assert len(fingerprint) == 32 and fingerprint == build_dedup_fingerprint("acme", "acme.com")


@pytest.mark.parametrize(
    "field,value",
    [("email_trust", "x"), ("ats_platform", "x"), ("crawl_status", "x"), ("source", "x")],
)
def test_company_rejects_unknown_values(field, value):
    with pytest.raises(ValueError):
        make_company(**{field: value})


def test_company_round_trip_and_bad_dict():
    company = make_company(related_company_id=uuid.uuid4(),
                           last_enriched_at=datetime(2026, 1, 1))
    restored = CompanyRecord.from_dict(company.to_dict())
    assert restored.related_company_id == company.related_company_id
    assert restored.last_enriched_at.tzinfo is not None
    with pytest.raises(DeserializationError):
        CompanyRecord.from_dict({"apex_domain": "x.com"})


async def test_save_get_and_lookups(registry):
    company = make_company()
    await registry.save(company)
    assert (await registry.get(company.company_id)).apex_domain == "acme.com"
    assert (await registry.get_by_apex_domain("acme.com")).company_id == company.company_id
    assert await registry.get_by_apex_domain("none.com") is None
    assert await registry.apex_domain_exists("acme.com")
    assert not await registry.apex_domain_exists("none.com")
    assert await registry.get_known_domains_set() == {"acme.com"}
    with pytest.raises(KeyError):
        await registry.get(uuid.uuid4())


async def test_save_upserts_on_apex_domain(registry):
    await registry.save(make_company())
    await registry.save(make_company(company_name="Acme Two"))
    assert await registry.count() == 1
    assert (await registry.get_by_apex_domain("acme.com")).company_name == "Acme Two"


async def test_save_many_merges_existing(registry):
    first = make_company(career_emails=["hr@acme.com"], industry=None)
    await registry.save(first)
    again = make_company(career_emails=["jobs@acme.com"], industry="SaaS")
    await registry.save_many([again, make_company("beta.io")])
    merged = await registry.get_by_apex_domain("acme.com")
    assert merged.company_id == first.company_id
    assert merged.career_emails == ["hr@acme.com", "jobs@acme.com"]
    assert merged.industry == "SaaS"
    assert await registry.count() == 2


async def test_status_updates_and_counts(registry):
    acme = make_company(ats_platform="lever")
    beta = make_company("beta.io")
    await registry.save_many([acme, beta])
    await registry.update_crawl_status(acme.company_id, "enriched")
    await registry.update_enrichment(acme.company_id, industry="Fintech", hq_location=None)
    found = await registry.get_by_crawl_status("enriched")
    assert [c.company_id for c in found] == [acme.company_id]
    assert found[0].industry == "Fintech"
    assert await registry.count_by_crawl_status() == {"enriched": 1, "pending": 1}
    assert await registry.count_by_ats_platform() == {"lever": 1, "none": 1}


async def test_pending_email_refresh(registry):
    now = datetime.now(timezone.utc)
    never = make_company("never.com", crawl_status="enriched")
    stale = make_company("stale.com", crawl_status="enriched",
                         email_last_crawled_at=now - timedelta(days=60))
    fresh = make_company("fresh.com", crawl_status="enriched",
                         email_last_crawled_at=now - timedelta(days=1))
    pending = make_company("pending.com")
    await registry.save_many([never, stale, fresh, pending])
    due = {c.apex_domain for c in await registry.get_pending_email_refresh(30)}
    assert due == {"never.com", "stale.com"}


async def test_pending_email_refresh_reads_naive_timestamp(registry):
    company = make_company("naive.com", crawl_status="enriched")
    row = company.to_dict()
    row["email_last_crawled_at"] = (datetime.now() - timedelta(days=90)).isoformat()
    await registry._write([row])
    assert len(await registry.get_pending_email_refresh(30)) == 1
