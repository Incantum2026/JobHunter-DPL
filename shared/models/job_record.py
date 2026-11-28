"""JobRecord dataclass representing a single scraped job listing."""

import logging
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal, Optional

from shared.models.exceptions import DeserializationError

logger = logging.getLogger(__name__)

# Sources known before v0.4.0. Kept as a documented alias for type hints; the
# ``source`` field itself accepts any slug matching SOURCE_PATTERN (for example
# "arachnos:linkedin" or "jobhunter").
SourceType = Literal["linkedin", "naukri", "indeed"]
RemoteType = Literal["onsite", "hybrid", "remote"]
JobType = Literal["fulltime", "parttime", "contract", "internship"]
StatusType = Literal["raw", "reviewed", "applied", "closed"]
EmailTrustType = Literal["unknown", "verified", "low"]
OriginType = Literal["arachnos", "jobhunter", "legacy"]

SOURCE_PATTERN = re.compile(r"^[a-z0-9_:\-]{1,50}$")

_VALID_REMOTE_TYPES = {"onsite", "hybrid", "remote", None}
_VALID_JOB_TYPES = {"fulltime", "parttime", "contract", "internship", None}
_VALID_STATUSES = {"raw", "reviewed", "applied", "closed"}
_VALID_EMAIL_TRUST = {"unknown", "verified", "low"}
_VALID_ORIGINS = {"arachnos", "jobhunter", "legacy"}
_REQUIRED_FIELDS = ("job_id", "source", "external_id", "title", "company_name", "description")
_DATETIME_FIELDS = ("posted_at", "scraped_at", "last_seen_at")


def is_valid_source(source: object) -> bool:
    """Return True when ``source`` is a string slug matching SOURCE_PATTERN."""
    return isinstance(source, str) and SOURCE_PATTERN.fullmatch(source) is not None


def _parse_dt(val: Optional[str]) -> Optional[datetime]:
    if val is None:
        return None
    return datetime.fromisoformat(val)


def _check_member(name: str, value: object, allowed: set) -> None:
    # The isinstance test keeps an unhashable value (a list) a ValueError.
    if not (value is None or isinstance(value, str)) or value not in allowed:
        raise ValueError(f"{name} must be one of {allowed}, got {value!r}")


@dataclass(frozen=True)
class JobRecord:
    """Immutable representation of a scraped job listing.

    Args:
        job_id: Unique UUID for this job record.
        source: Source slug, matching ``^[a-z0-9_:\\-]{1,50}$``.
        external_id: ID assigned by the source platform.
        title: Job title.
        company_name: Name of the hiring company.
        company_domain: Company website domain.
        location: Job location string.
        remote_type: Work arrangement type, or None when unknown.
        salary_min: Minimum salary offered.
        salary_max: Maximum salary offered.
        experience_min: Minimum years of experience required.
        experience_max: Maximum years of experience required.
        description: Full job description text.
        skills_required: List of required skill strings.
        job_type: Employment type, or None when unknown.
        apply_email: Email address to send applications to.
        email_trust: Trust level of the apply_email address.
        apply_url: Direct application URL.
        posted_at: When the job was posted.
        scraped_at: When the job was scraped.
        last_seen_at: When the job was last observed active.
        status: Current processing status of this record.
        origin: Which system produced the record: arachnos, jobhunter or legacy.
        arachnos_job_id: Arachnos dataset job id, when origin is arachnos.
        source_url: URL of the original job posting.
        recruiter_id: Recruiter who posted the job, when origin is jobhunter.

    Raises:
        DeserializationError: If from_dict() receives invalid data.
    """

    job_id: uuid.UUID
    source: str
    external_id: str
    title: str
    company_name: str
    company_domain: Optional[str]
    location: Optional[str]
    remote_type: Optional[RemoteType]
    salary_min: Optional[float]
    salary_max: Optional[float]
    experience_min: Optional[int]
    experience_max: Optional[int]
    description: str
    skills_required: list = field(default_factory=list)
    job_type: Optional[JobType] = "fulltime"
    apply_email: Optional[str] = None
    email_trust: EmailTrustType = "unknown"
    apply_url: Optional[str] = None
    posted_at: Optional[datetime] = None
    scraped_at: Optional[datetime] = None
    last_seen_at: Optional[datetime] = None
    status: StatusType = "raw"
    origin: OriginType = "legacy"
    arachnos_job_id: Optional[str] = None
    source_url: Optional[str] = None
    recruiter_id: Optional[str] = None

    def validate(self) -> None:
        """Validate field constraints.

        Raises:
            ValueError: If any field violates its constraint.
        """
        if not isinstance(self.job_id, uuid.UUID):
            raise ValueError(f"job_id must be a UUID, got {type(self.job_id)}")
        if not is_valid_source(self.source):
            raise ValueError(
                f"source must match {SOURCE_PATTERN.pattern}, got {self.source!r}"
            )
        _check_member("remote_type", self.remote_type, _VALID_REMOTE_TYPES)
        _check_member("job_type", self.job_type, _VALID_JOB_TYPES)
        _check_member("status", self.status, _VALID_STATUSES)
        _check_member("email_trust", self.email_trust, _VALID_EMAIL_TRUST)
        _check_member("origin", self.origin, _VALID_ORIGINS)

    def to_dict(self) -> dict:
        """Serialize to a JSON-compatible dictionary.

        Returns:
            Dictionary with all fields; UUIDs and datetimes as strings.
        """
        return {
            "job_id": str(self.job_id),
            "source": self.source,
            "external_id": self.external_id,
            "title": self.title,
            "company_name": self.company_name,
            "company_domain": self.company_domain,
            "location": self.location,
            "remote_type": self.remote_type,
            "salary_min": self.salary_min,
            "salary_max": self.salary_max,
            "experience_min": self.experience_min,
            "experience_max": self.experience_max,
            "description": self.description,
            "skills_required": list(self.skills_required),
            "job_type": self.job_type,
            "apply_email": self.apply_email,
            "email_trust": self.email_trust,
            "apply_url": self.apply_url,
            "posted_at": self.posted_at.isoformat() if self.posted_at else None,
            "scraped_at": self.scraped_at.isoformat() if self.scraped_at else None,
            "last_seen_at": self.last_seen_at.isoformat() if self.last_seen_at else None,
            "status": self.status,
            "origin": self.origin,
            "arachnos_job_id": self.arachnos_job_id,
            "source_url": self.source_url,
            "recruiter_id": self.recruiter_id,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "JobRecord":
        """Deserialize from a dictionary.

        Args:
            data: Dictionary containing job record fields.

        Returns:
            A new JobRecord instance.

        Raises:
            DeserializationError: If required fields are missing or invalid.
        """
        job_id = _checked_job_id(data)
        try:
            return cls(job_id=job_id, **_optional_kwargs(data))
        except Exception as exc:
            raise DeserializationError(
                f"Failed to construct JobRecord: {exc}", {"data": data}
            ) from exc


def _checked_job_id(data: dict) -> uuid.UUID:
    """Check required fields, the source slug and the origin, and return the parsed job_id."""
    missing = [k for k in _REQUIRED_FIELDS if k not in data or data[k] is None]
    if missing:
        raise DeserializationError(f"Missing required fields: {missing}", {"data": data})
    if not is_valid_source(data["source"]):
        raise DeserializationError(
            f"Invalid source: {data['source']!r}", {"pattern": SOURCE_PATTERN.pattern}
        )
    origin = data.get("origin")
    if origin is not None and (not isinstance(origin, str) or origin not in _VALID_ORIGINS):
        raise DeserializationError(
            f"Invalid origin: {origin!r}", {"allowed": sorted(_VALID_ORIGINS)}
        )
    try:
        return uuid.UUID(str(data["job_id"]))
    except (ValueError, AttributeError) as exc:
        raise DeserializationError(
            f"Invalid job_id: {data.get('job_id')!r}", {"error": str(exc)}
        ) from exc


def _optional_kwargs(data: dict) -> dict:
    """Build the constructor arguments other than job_id, applying defaults."""
    kwargs = {
        name: data.get(name)
        for name in (
            "company_domain", "location", "remote_type", "salary_min", "salary_max",
            "experience_min", "experience_max", "apply_email", "apply_url",
            "arachnos_job_id", "source_url", "recruiter_id",
        )
    }
    kwargs.update({name: data[name] for name in _REQUIRED_FIELDS if name != "job_id"})
    kwargs.update({name: _parse_dt(data.get(name)) for name in _DATETIME_FIELDS})
    kwargs["skills_required"] = list(data.get("skills_required") or [])
    kwargs["job_type"] = data.get("job_type", "fulltime")
    # A null column takes the default, the same as a missing key. job_type is
    # different: None is a valid job_type, so only a missing key defaults.
    kwargs["email_trust"] = data.get("email_trust") or "unknown"
    kwargs["status"] = data.get("status") or "raw"
    kwargs["origin"] = data.get("origin") or "legacy"
    return kwargs
