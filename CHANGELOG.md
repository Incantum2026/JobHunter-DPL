# Changelog

All notable changes to `jobhunter-dpl`. Versions follow SemVer; the git tag is `v<version>`.

## 0.5.0

### Removed

- **Breaking:** `VariantRecord.docx_key`. Resumes are rendered to PDF only. Code that passes or reads
  `docx_key` must drop it; a stored dictionary that still has the key loads, and the key is ignored.

## 0.4.0

Note: the tag `v0.3.1` was created while `pyproject.toml` still said `0.3.0`, so the installed
metadata of a `v0.3.1` build reports 0.3.0. There is no separate 0.3.1 change set: it differs from
`v0.3.0` only in the line endings of `pyproject.toml`. Version 0.4.0 fixes the mismatch (CI now
fails a tag that differs from the `pyproject.toml` version).

### Added

- `DeliveryStatus` (`shared/models/delivery_status.py`): the canonical email delivery states
  `sending`, `queued`, `sent`, `failed`, `unconfirmed`, `manual`, with `DeliveryStatusType` and
  `DELIVERY_STATUSES`.
- `CoverLetterRecord`: `cover_letter_id`, `user_id`, `job_id`, `variant_id`, `content_text`,
  `file_key`, `status`, `source`, `check_result`, `prompt_version`, `created_at`, `updated_at`,
  `approved_at`.
- `JobRecord`: `origin` (`arachnos` / `jobhunter` / `legacy`, default `legacy`), `arachnos_job_id`,
  `source_url`, `recruiter_id`.
- `ApplicationRecord`: `provider_email_id`, `delivery_status` (derived from `status` when omitted,
  see Compatibility), `delivery_error`, `delivered_at`, `idempotency_key`, `draft_id`.
- `ApplicationLogBase.update_delivery(application_id, delivery_status, *, provider_email_id,
  delivered_at, delivery_error)`, implemented by the JSON `ApplicationLog` and stubbed in
  `PostgresApplicationRepository`. It is **not abstract** (the base raises `NotImplementedError`),
  so a log class written for 0.3.x, or one that already subclasses `ApplicationLogBase` such as
  JobHunter's `PostgresApplicationRepository`, still instantiates.
- CI workflow: tests on Python 3.10 and 3.12 on pushes to `main`, on `v*` tags and on pull
  requests; a tag build fails unless the tag equals the `pyproject.toml` version.
- `shared/registries/_jsonstore.py`: shared locked JSON I/O for the JSON registries. The
  cross-process lock is taken on a sidecar file, `<data file>.lock`, created next to each data file
  (`fcntl.flock` on POSIX, `msvcrt.locking` on Windows).

### Changed

- `JobRecord.source` is any slug matching `^[a-z0-9_:\-]{1,50}$` instead of
  `linkedin` / `naukri` / `indeed`. `SourceType` keeps the old literal as a documented alias.
- `JobRecord.remote_type` and `JobRecord.job_type` accept `None`.
- `pyproject.toml`: `testpaths` is `shared/tests`.
- `ApplicationRecord.status` accepts `withdrawn`.
- JSON `ApplicationLog`: a row whose delivery FAILED no longer blocks a new application to the same
  job (`has_user_applied_to_job`, `record_send`), and failed and manual rows no longer count toward
  `get_applications_sent_today`. This matches JobHunter's resend rule.
- `from_dict` rejects values outside the allowed sets with `DeserializationError`:
  `ApplicationRecord` (`status`, `delivery_status`), `JobRecord` (`origin`) and `CoverLetterRecord`
  (`status`, `source`, empty `user_id`).
- `CoverLetterRecord.to_dict` / `from_dict` deep-copy `check_result`.
- Coverage: the gate now measures the library only (`shared/tests/*` is omitted) and is set to 96%,
  the measured library number after new tests for the company and career-jobs registries.
- The wheel no longer ships the test suite (`shared.tests*` is excluded from the package find).
- `DeliveryStatus`: `str()` and f-strings give the plain value (`"sent"`, not
  `"DeliveryStatus.SENT"`).
- JSON `ApplicationLog`: every change (`record_send` including its duplicate check,
  `update_status`, `update_delivery`, `update_reply_count`, `clear_old_records`) is one
  read-modify-write under an asyncio lock shared by all logs on the same file and event loop plus the
  cross-process file lock. Concurrent changes no longer overwrite each other, and two concurrent
  `record_send` calls for the same user and job store one row and raise `RegistryError` for the other.
- JSON `ApplicationLog.count_by_user` no longer counts rows whose delivery FAILED, so a failed send and
  its retry count once.
- JSON `ApplicationLog.update_delivery` raises `ValueError` for a non-string status (was `TypeError`).
- JSON job, variant, company and career-jobs registries: each single read and each single write
  takes the sidecar file lock; on Windows the lock now waits until granted (it was non-blocking and
  failed at once when held), and writes are locked too (they were not). Their read-modify-write is
  NOT done under the file lock: job, company and career-jobs registries guard it with a per-instance
  `asyncio.Lock` only, `JobRegistry.delete_by_source` takes no lock, and `VariantRegistry` has no
  `asyncio.Lock`. Only `ApplicationLog` is safe across processes and across objects. Production
  should use the PostgreSQL repositories.
- JSON writes flush and fsync the temp file before `os.replace`. A write that fails (for example a
  value json cannot serialise) removes the temp file and leaves the data file unchanged.
- JSON `ApplicationLog` scans (`get_applications_sent_today`, `has_user_applied_to_job`,
  `record_send`, `count_by_user`) use a stored `delivery_status` only when it is a valid
  `DeliveryStatus` string, and otherwise derive it from `status`. A malformed row no longer raises
  `TypeError` in the filter. Building a record from it still raises `DeserializationError`, so
  `get_applications_sent_today` raises for such a row (as `get()` does) rather than hide it.
- `ApplicationRecord` raises `ValueError` (not `TypeError`) when constructed with a non-string
  `status` or `delivery_status`, and `validate()` does the same. `CoverLetterRecord.validate()`
  raises `ValueError` for a non-string `status` or `source`.
- `CoverLetterRecord.from_dict`: an empty-string `status` or `source` takes the default, the same rule
  as `ApplicationRecord` (it raised `DeserializationError`).
- `from_dict`: a null `status` / `delivery_status` (`ApplicationRecord`), `origin` / `status` /
  `email_trust` (`JobRecord`) or `status` / `source` (`CoverLetterRecord`) takes the default, the same
  as a missing key. A non-string value for a checked choice (for example a list) raises
  `DeserializationError` instead of `TypeError`; `CoverLetterRecord` also rejects a non-string
  `user_id`. `JobRecord.validate()` raises `ValueError` for a non-string choice value.

### Compatibility

Dictionaries written by 0.3.x still load: every new field has a default.

`delivery_status` follows one rule whenever it is missing or null, both for a 0.3.x dict loaded with
`from_dict` and for an `ApplicationRecord` built in code without it: `sent` when `status` is `sent`,
`replied`, `interview_scheduled`, `rejected` or `ghosted` (the email had gone out), and `sending`
otherwise (`withdrawn`). A missing or null `status` counts as `sent`, its default. It never derives
`queued`, which would read as "accepted but not yet sent" and could trigger a resend. A caller that
reserves a row before sending must pass `delivery_status="sending"` explicitly, because the default
`status="sent"` would otherwise derive `sent`. JobHunter's orchestration repo always passes
`delivery_status`, so it is not affected.

The JSON registries now create a `<data file>.lock` file next to each data file. Ignore these files
in backups and version control; they hold no data.
