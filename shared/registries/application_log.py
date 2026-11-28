"""JSON-backed implementation of ApplicationLogBase."""

import asyncio
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, List, Optional, Tuple, TypeVar

from shared.models.application_record import ApplicationRecord, _delivery_status_from
from shared.models.delivery_status import DELIVERY_STATUSES, DeliveryStatus
from shared.models.exceptions import ApplicationNotFoundError, RegistryError
from shared.registries._jsonstore import async_path_lock, locked_update, read_json
from shared.registries.base import ApplicationLogBase

logger = logging.getLogger(__name__)

_executor = ThreadPoolExecutor(max_workers=4)


_NOT_COUNTED = frozenset({DeliveryStatus.FAILED.value, DeliveryStatus.MANUAL.value})

T = TypeVar("T")


def _is_live(r: dict) -> bool:
    """A row counts as an application unless its delivery FAILED."""
    return _delivery_status_from(r) != DeliveryStatus.FAILED.value


def _has_live_application(records: List[dict], user_id: str, job_id: uuid.UUID) -> bool:
    target = str(job_id)
    return any(
        r.get("user_id") == user_id and r.get("job_id") == target and _is_live(r)
        for r in records
    )


def _find(records: List[dict], application_id: uuid.UUID) -> dict:
    target = str(application_id)
    for r in records:
        if r.get("application_id") == target:
            return r
    raise ApplicationNotFoundError(
        f"Application not found: {application_id}", {"application_id": target}
    )


class ApplicationLog(ApplicationLogBase):
    """JSON-file-backed log for ApplicationRecord objects.

    Every change is one read-modify-write under a lock for the file: an
    asyncio.Lock shared by all ApplicationLog objects for that path on the
    running loop, plus a cross-process lock on ``<file>.lock`` held from the
    read to the write. Concurrent updates therefore cannot overwrite each
    other, and record_send's duplicate check and append are one step.

    Args:
        file_path: Path to the JSON storage file.
    """

    def __init__(self, file_path: str = "registries/applications.json") -> None:
        self._path = Path(file_path)

    async def _read(self) -> List[dict]:
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(_executor, read_json, self._path)

    async def _write(self, records: List[dict]) -> None:
        """Replace the whole file with ``records``, under the same locks as _update."""
        def replace_all(current: List[dict]) -> Tuple[None, bool]:
            current[:] = records
            return None, True

        await self._update(replace_all)

    async def _update(self, update: Callable[[List[dict]], Tuple[T, bool]]) -> T:
        """Run ``update`` as one locked read-modify-write (see locked_update)."""
        loop = asyncio.get_running_loop()
        async with async_path_lock(self._path):
            return await loop.run_in_executor(_executor, locked_update, self._path, update)

    async def record_send(self, record: ApplicationRecord) -> None:
        """Log a new application send.

        Prevents duplicate applications for the same (user_id, job_id) pair.

        Args:
            record: ApplicationRecord to persist.

        Raises:
            RegistryError: If the user has already applied to this job.
        """
        row = record.to_dict()

        def append(records: List[dict]) -> Tuple[None, bool]:
            if _has_live_application(records, record.user_id, record.job_id):
                raise RegistryError(
                    f"User {record.user_id!r} has already applied to job {record.job_id}",
                    {"user_id": record.user_id, "job_id": str(record.job_id)},
                )
            records.append(row)
            return None, True

        await self._update(append)
        logger.debug(
            "Recorded application %s for user %s", record.application_id, record.user_id
        )

    async def get(self, application_id: uuid.UUID) -> ApplicationRecord:
        """Retrieve an application by ID.

        Args:
            application_id: UUID of the application.

        Returns:
            The matching ApplicationRecord.

        Raises:
            ApplicationNotFoundError: If no application with that ID exists.
        """
        target = str(application_id)
        for r in await self._read():
            if r.get("application_id") == target:
                return ApplicationRecord.from_dict(r)
        raise ApplicationNotFoundError(
            f"Application not found: {application_id}", {"application_id": target}
        )

    async def get_by_user(self, user_id: str) -> List[ApplicationRecord]:
        """Return all applications submitted by a user.

        Args:
            user_id: Identifier of the user.

        Returns:
            List of ApplicationRecord instances.
        """
        return [
            ApplicationRecord.from_dict(r)
            for r in await self._read()
            if r.get("user_id") == user_id
        ]

    async def get_by_job(self, job_id: uuid.UUID) -> List[ApplicationRecord]:
        """Return all applications to a specific job.

        Args:
            job_id: UUID of the job.

        Returns:
            List of ApplicationRecord instances.
        """
        target = str(job_id)
        return [
            ApplicationRecord.from_dict(r)
            for r in await self._read()
            if r.get("job_id") == target
        ]

    async def has_user_applied_to_job(self, user_id: str, job_id: uuid.UUID) -> bool:
        """Check whether a user has already applied to a job.

        Args:
            user_id: Identifier of the user.
            job_id: UUID of the job.

        A row whose delivery FAILED does not count, so the user can try again.

        Returns:
            True if an application already exists for this user+job pair.
        """
        return _has_live_application(await self._read(), user_id, job_id)

    async def get_applications_sent_today(self, user_id: str) -> List[ApplicationRecord]:
        """Return applications sent by a user in the last 24 hours.

        Failed deliveries and manual applications (no email) do not count
        toward the daily limit.

        Args:
            user_id: Identifier of the user.

        Returns:
            List of ApplicationRecord instances sent within the last 24 hours.
        """
        cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
        result = []
        for r in await self._read():
            if r.get("user_id") != user_id or _delivery_status_from(r) in _NOT_COUNTED:
                continue
            sent_raw = r.get("sent_at")
            if not sent_raw:
                continue
            sent = datetime.fromisoformat(sent_raw)
            if sent.tzinfo is None:
                sent = sent.replace(tzinfo=timezone.utc)
            if sent >= cutoff:
                result.append(ApplicationRecord.from_dict(r))
        return result

    async def update_status(self, application_id: uuid.UUID, new_status: str) -> None:
        """Update the status of an application.

        Args:
            application_id: UUID of the application.
            new_status: New status string.

        Raises:
            ApplicationNotFoundError: If the application does not exist.
        """
        def set_status(records: List[dict]) -> Tuple[None, bool]:
            r = _find(records, application_id)
            r["status"] = new_status
            r["last_activity_at"] = datetime.now(timezone.utc).isoformat()
            return None, True

        await self._update(set_status)

    async def update_delivery(
        self,
        application_id: uuid.UUID,
        delivery_status: str,
        *,
        provider_email_id: Optional[str] = None,
        delivered_at: Optional[datetime] = None,
        delivery_error: Optional[str] = None,
    ) -> None:
        """Record where an application email is in the delivery path.

        Args:
            application_id: UUID of the application.
            delivery_status: A DeliveryStatus value.
            provider_email_id: Email id assigned by the mail provider; kept as is when None.
            delivered_at: When the provider reported the email as sent; kept when None.
            delivery_error: Provider error message; None clears an earlier one.

        Raises:
            ValueError: If delivery_status is not a DeliveryStatus value.
            ApplicationNotFoundError: If the application does not exist.
        """
        status = getattr(delivery_status, "value", delivery_status)
        if not isinstance(status, str) or status not in DELIVERY_STATUSES:
            raise ValueError(
                f"delivery_status must be one of {sorted(DELIVERY_STATUSES)}, got {status!r}"
            )

        def set_delivery(records: List[dict]) -> Tuple[None, bool]:
            r = _find(records, application_id)
            r["delivery_status"] = status
            r["delivery_error"] = delivery_error
            if provider_email_id is not None:
                r["provider_email_id"] = provider_email_id
            if delivered_at is not None:
                r["delivered_at"] = delivered_at.isoformat()
            return None, True

        await self._update(set_delivery)

    async def update_reply_count(self, application_id: uuid.UUID, count: int) -> None:
        """Set the reply count for an application.

        Args:
            application_id: UUID of the application.
            count: New reply count value.

        Raises:
            ApplicationNotFoundError: If the application does not exist.
        """
        def set_reply_count(records: List[dict]) -> Tuple[None, bool]:
            _find(records, application_id)["reply_count"] = count
            return None, True

        await self._update(set_reply_count)

    async def count_by_user(self, user_id: str) -> int:
        """Count applications submitted by a user.

        A row whose delivery FAILED is not counted, the same rule as
        has_user_applied_to_job: a failed attempt and its retry count once.

        Args:
            user_id: Identifier of the user.

        Returns:
            Integer count.
        """
        return sum(
            1 for r in await self._read() if r.get("user_id") == user_id and _is_live(r)
        )

    async def clear_old_records(self, days: int = 90) -> int:
        """Remove records older than the specified number of days.

        Args:
            days: Age threshold in days (default 90).

        Returns:
            Number of records removed.
        """
        cutoff = datetime.now(timezone.utc) - timedelta(days=days)

        def prune(records: List[dict]) -> Tuple[int, bool]:
            kept = []
            for r in records:
                sent_raw = r.get("sent_at")
                if not sent_raw:
                    kept.append(r)
                    continue
                sent = datetime.fromisoformat(sent_raw)
                if sent.tzinfo is None:
                    sent = sent.replace(tzinfo=timezone.utc)
                if sent >= cutoff:
                    kept.append(r)
            removed = len(records) - len(kept)
            records[:] = kept
            return removed, removed > 0

        return await self._update(prune)
