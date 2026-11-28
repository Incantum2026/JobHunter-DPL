"""JSON-backed implementation of JobRegistryBase."""

import asyncio
import logging
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List

from shared.models.exceptions import JobNotFoundError, RegistryError
from shared.models.job_record import JobRecord
from shared.registries._jsonstore import read_json, write_json
from shared.registries.base import JobRegistryBase

logger = logging.getLogger(__name__)

_executor = ThreadPoolExecutor(max_workers=4)


# Locked I/O shared by the JSON registries (sidecar <file>.lock, see _jsonstore).
_read_sync = read_json
_write_sync = write_json


class JobRegistry(JobRegistryBase):
    """JSON-file-backed registry for JobRecord objects.

    Stores all records in a single JSON file. Suitable for Phase 0 (<10k jobs).
    All I/O is dispatched to a thread pool to remain non-blocking.
    An asyncio.Lock serialises concurrent writes within the same event loop.

    Args:
        file_path: Path to the JSON storage file.
    """

    def __init__(self, file_path: str = "registries/jobs.json") -> None:
        self._path = Path(file_path)
        self._lock = asyncio.Lock()

    async def _read(self) -> List[dict]:
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(_executor, _read_sync, self._path)

    async def _write(self, records: List[dict]) -> None:
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(_executor, _write_sync, self._path, records)

    async def save(self, jobs: List[JobRecord]) -> None:
        """Persist a list of job records, merging with existing data by job_id.

        Args:
            jobs: List of JobRecord instances to save.
        """
        async with self._lock:
            existing = await self._read()
            index = {r["job_id"]: r for r in existing}
            for job in jobs:
                index[str(job.job_id)] = job.to_dict()
            await self._write(list(index.values()))
        logger.debug("Saved %d jobs to %s", len(jobs), self._path)

    async def get(self, job_id: uuid.UUID) -> JobRecord:
        """Retrieve a single job by ID.

        Args:
            job_id: UUID of the job.

        Returns:
            The matching JobRecord.

        Raises:
            JobNotFoundError: If no job with that ID exists.
        """
        records = await self._read()
        target = str(job_id)
        for r in records:
            if r.get("job_id") == target:
                return JobRecord.from_dict(r)
        raise JobNotFoundError(f"Job not found: {job_id}", {"job_id": target})

    async def get_many(self, job_ids: List[uuid.UUID]) -> List[JobRecord]:
        """Retrieve multiple jobs by their IDs.

        Args:
            job_ids: List of UUIDs to retrieve.

        Returns:
            List of matching JobRecord instances.
        """
        targets = {str(jid) for jid in job_ids}
        records = await self._read()
        return [JobRecord.from_dict(r) for r in records if r.get("job_id") in targets]

    async def get_all_with_email(self) -> List[JobRecord]:
        """Return all jobs that have a non-null apply_email.

        Returns:
            List of JobRecord instances with apply_email set.
        """
        records = await self._read()
        return [JobRecord.from_dict(r) for r in records if r.get("apply_email")]

    async def get_by_source(self, source: str) -> List[JobRecord]:
        """Return all jobs from a specific source platform.

        Args:
            source: Source slug matching ^[a-z0-9_:\\-]{1,50}$, e.g. "arachnos:indeed".

        Returns:
            List of matching JobRecord instances.
        """
        records = await self._read()
        return [JobRecord.from_dict(r) for r in records if r.get("source") == source]

    async def get_by_status(self, status: str) -> List[JobRecord]:
        """Return all jobs with a specific status.

        Args:
            status: One of "raw", "reviewed", "applied", "closed".

        Returns:
            List of matching JobRecord instances.
        """
        records = await self._read()
        return [JobRecord.from_dict(r) for r in records if r.get("status") == status]

    async def exists(self, job_id: uuid.UUID) -> bool:
        """Check whether a job exists.

        Args:
            job_id: UUID to check.

        Returns:
            True if the job exists, False otherwise.
        """
        target = str(job_id)
        records = await self._read()
        return any(r.get("job_id") == target for r in records)

    async def count(self) -> int:
        """Return the total number of stored jobs.

        Returns:
            Integer count of all job records.
        """
        records = await self._read()
        return len(records)

    async def delete_by_source(self, source: str) -> int:
        """Delete all jobs from a specific source.

        Args:
            source: Source slug matching ^[a-z0-9_:\\-]{1,50}$, e.g. "arachnos:indeed".

        Returns:
            Number of records deleted.
        """
        records = await self._read()
        kept = [r for r in records if r.get("source") != source]
        deleted = len(records) - len(kept)
        if deleted:
            await self._write(kept)
        logger.debug("Deleted %d jobs from source '%s'", deleted, source)
        return deleted

    async def initialize_from_data(self, raw_jobs: List[dict]) -> None:
        """Load scraper output and save to registry.

        Args:
            raw_jobs: List of raw job dictionaries from scraper output.

        Raises:
            RegistryError: If any record fails to deserialize.
        """
        jobs = []
        for raw in raw_jobs:
            try:
                jobs.append(JobRecord.from_dict(raw))
            except Exception as exc:
                raise RegistryError(
                    f"Failed to deserialize job: {exc}", {"raw": raw}
                ) from exc
        await self.save(jobs)
