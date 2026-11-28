"""File locking and atomic I/O shared by the JSON-backed registries.

Every JSON registry keeps its records in one file and replaces that file
atomically on write (temp file + ``os.replace``). Because the data file is
replaced, its own inode cannot carry a lock, so the cross-process lock is
taken on a sidecar file, ``<data file>.lock``, which is never replaced.

* ``read_json`` / ``write_json`` hold the sidecar lock for one read or write.
* ``locked_update`` holds it across a whole read-modify-write, so a
  concurrent writer in another thread or process cannot lose the update.
* ``async_path_lock`` returns one ``asyncio.Lock`` per data file and event
  loop, so coroutines in one process queue on the loop instead of tying up
  executor threads that wait on the file lock.

On POSIX the sidecar lock is ``fcntl.flock`` (blocking). On Windows it is
``msvcrt.locking`` on byte 0 of the sidecar file, retried until it is
granted, and the same byte is unlocked; a write takes the lock too.
"""

import asyncio
import json
import os
import tempfile
import weakref
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Tuple, TypeVar

try:  # POSIX
    import fcntl
except ImportError:  # pragma: no cover - Windows only
    fcntl = None  # type: ignore[assignment]
    import msvcrt

T = TypeVar("T")


def lock_path_for(path: Path) -> Path:
    """The sidecar lock file for a data file."""
    return path.with_name(path.name + ".lock")


def _lock_fp(fp) -> None:
    if fcntl is not None:
        fcntl.flock(fp.fileno(), fcntl.LOCK_EX)
        return
    _windows_lock(fp)  # pragma: no cover - Windows only


def _unlock_fp(fp) -> None:
    if fcntl is not None:
        fcntl.flock(fp.fileno(), fcntl.LOCK_UN)
        return
    _windows_unlock(fp)  # pragma: no cover - Windows only


def _windows_lock(fp) -> None:  # pragma: no cover - Windows only
    # LK_LOCK retries for about 10 seconds, then raises OSError. Looping makes
    # the lock block until it is granted, as flock does on POSIX.
    while True:
        fp.seek(0)
        try:
            msvcrt.locking(fp.fileno(), msvcrt.LK_LOCK, 1)
            return
        except OSError:
            continue


def _windows_unlock(fp) -> None:  # pragma: no cover - Windows only
    fp.seek(0)
    msvcrt.locking(fp.fileno(), msvcrt.LK_UNLCK, 1)


@contextmanager
def process_lock(path: Path) -> Iterator[None]:
    """Hold the exclusive sidecar lock for ``path`` (blocks until granted)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(lock_path_for(path), "a", encoding="utf-8") as fp:
        _lock_fp(fp)
        try:
            yield
        finally:
            _unlock_fp(fp)


def read_records(path: Path) -> List[dict]:
    """Read the JSON list at ``path`` without locking ([] when missing or empty)."""
    if not path.exists():
        return []
    with open(path, "r", encoding="utf-8") as fp:
        content = fp.read()
    return json.loads(content) if content.strip() else []


def write_records(path: Path, records: List[dict]) -> None:
    """Atomically replace ``path`` with ``records`` without locking.

    The temp file is flushed and fsynced before it replaces ``path``. If
    writing it fails (for example a value json cannot serialise), the temp
    file is removed and ``path`` is left as it was.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        mode="w", encoding="utf-8", dir=str(path.parent), delete=False, suffix=".tmp"
    ) as tmp:
        tmp_path = tmp.name
        try:
            json.dump(records, tmp, ensure_ascii=False, indent=2)
            tmp.flush()
            os.fsync(tmp.fileno())
        except BaseException:
            tmp.close()
            os.unlink(tmp_path)
            raise
    os.replace(tmp_path, str(path))


def read_json(path: Path) -> List[dict]:
    """Read ``path`` under the sidecar lock."""
    with process_lock(path):
        return read_records(path)


def write_json(path: Path, records: List[dict]) -> None:
    """Write ``path`` under the sidecar lock."""
    with process_lock(path):
        write_records(path, records)


def locked_update(path: Path, update: Callable[[List[dict]], Tuple[T, bool]]) -> T:
    """Run one read-modify-write of ``path`` under the sidecar lock.

    ``update`` receives the current records and may change them in place. It
    returns ``(result, changed)``; the file is written only when ``changed``
    is true. An exception raised by ``update`` leaves the file untouched.
    """
    with process_lock(path):
        records = read_records(path)
        result, changed = update(records)
        if changed:
            write_records(path, records)
        return result


_async_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, Dict[str, asyncio.Lock]]"
_async_locks = weakref.WeakKeyDictionary()


def async_path_lock(path: Path) -> asyncio.Lock:
    """The asyncio.Lock for ``path`` on the running loop.

    Keyed by the absolute path, so two registry objects for the same file
    share it. Keyed by loop as well, because an asyncio.Lock cannot be used
    from a loop other than the one it was first used on.
    """
    loop = asyncio.get_running_loop()
    per_loop = _async_locks.setdefault(loop, {})
    key = os.path.abspath(str(path))
    lock = per_loop.get(key)
    if lock is None:
        lock = per_loop[key] = asyncio.Lock()
    return lock
