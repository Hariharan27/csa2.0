"""Local store: one JSON file per record, by kind (meetings, ratings, outcomes).

Idempotent (FR-CAP-03): saving the same record twice writes nothing the second time
and keeps the first timestamp. Writes are atomic, so a crash never leaves half a file.
Later phases add a Google Sheet store with the same save() contract.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

from csa.errors import CSAError
from csa.models import Meeting, Outcome, Rating


class SaveResult(str, Enum):
    CREATED = "created"
    UPDATED = "updated"
    UNCHANGED = "unchanged"


class _Record(Protocol):
    def to_dict(self) -> dict[str, Any]: ...
    def content_key(self) -> dict[str, Any]: ...


_SAFE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def record_filename(source: str, record_id: str) -> str:
    key = f"{source}-{record_id}"
    if _SAFE.match(key):
        return f"{key}.json"
    digest = hashlib.sha256(key.encode()).hexdigest()[:24]
    return f"{source}-{digest}.json"


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


class JsonStore:
    """Files under <root>/<kind>/.

    `stamp` is a time field the store fills: with keep_first it keeps the first value
    (captured_at, rated_at); otherwise it is set to now on every real change (updated_at).
    """

    def __init__(self, root: Path, kind: str, stamp: str, volatile: tuple[str, ...],
                 keep_first: bool = True):
        self.dir = Path(root) / kind
        self.stamp = stamp
        self.volatile = volatile
        self.keep_first = keep_first

    def path(self, source: str, record_id: str) -> Path:
        return self.dir / record_filename(source, record_id)

    def read(self, source: str, record_id: str) -> dict[str, Any] | None:
        path = self.path(source, record_id)
        if not path.exists():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            raise CSAError(f"Stored file is corrupt: {path} ({exc.msg})") from exc

    def read_all(self) -> list[dict[str, Any]]:
        if not self.dir.exists():
            return []
        out = []
        for path in sorted(self.dir.glob("*.json")):
            try:
                out.append(json.loads(path.read_text(encoding="utf-8")))
            except json.JSONDecodeError as exc:
                raise CSAError(f"Stored file is corrupt: {path} ({exc.msg})") from exc
        return out

    def save(self, source: str, record_id: str, record: _Record) -> SaveResult:
        path = self.path(source, record_id)
        new = record.to_dict()
        old = self.read(source, record_id)
        result = SaveResult.CREATED
        if old is not None:
            old_key = {k: v for k, v in old.items() if k not in self.volatile}
            if old_key == record.content_key():
                return SaveResult.UNCHANGED
            new[self.stamp] = (old.get(self.stamp) or new.get(self.stamp)) if self.keep_first \
                else _now_iso()
            result = SaveResult.UPDATED
        if not new.get(self.stamp):
            new[self.stamp] = _now_iso()
        self._atomic_write(path, new)
        return result

    def _atomic_write(self, path: Path, data: dict[str, Any]) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.dir, prefix=".tmp-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, ensure_ascii=False, indent=2, sort_keys=True)
                handle.write("\n")
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise


class MeetingStore:
    def __init__(self, root: Path):
        self._store = JsonStore(root, "meetings", "captured_at", ("captured_at", "captured_by"))
        self.dir = self._store.dir

    def path_for(self, meeting: Meeting) -> Path:
        return self._store.path(meeting.source, meeting.meeting_id)

    def save(self, meeting: Meeting) -> SaveResult:
        return self._store.save(meeting.source, meeting.meeting_id, meeting)

    def load_all(self) -> list[Meeting]:
        out = []
        for data in self._store.read_all():
            try:
                out.append(Meeting.from_dict(data))
            except (KeyError, TypeError, ValueError) as exc:
                raise CSAError(f"Saved meeting {data.get('meeting_id')!r} is not valid: {exc}") from exc
        return out

    def exists(self, source: str, meeting_id: str) -> bool:
        return self._store.path(source, meeting_id).exists()

    def load(self, source: str, meeting_id: str) -> Meeting:
        data = self._store.read(source, meeting_id)
        if data is None:
            raise CSAError(
                f"No saved meeting {source}:{meeting_id}. Capture it first "
                "(python3 -m csa capture <raw file>)."
            )
        try:
            return Meeting.from_dict(data)
        except (KeyError, TypeError, ValueError) as exc:
            raise CSAError(f"Saved meeting {source}:{meeting_id} is not valid: {exc}") from exc


class RatingStore:
    def __init__(self, root: Path):
        self._store = JsonStore(root, "ratings", "rated_at", ("rated_at", "rated_by"))
        self.dir = self._store.dir

    def path_for(self, rating: Rating) -> Path:
        return self._store.path(rating.meeting_source, rating.meeting_id)

    def save(self, rating: Rating) -> SaveResult:
        return self._store.save(rating.meeting_source, rating.meeting_id, rating)

    def load_all(self) -> list[dict[str, Any]]:
        """Saved ratings as plain dicts (the report reads them; nothing rebuilds them)."""
        return self._store.read_all()

    def exists(self, source: str, meeting_id: str) -> bool:
        return self._store.path(source, meeting_id).exists()


class OutcomeStore:
    """Outcomes of internal calls, one file per call (data/outcomes/)."""

    def __init__(self, root: Path):
        self._store = JsonStore(root, "outcomes", "analysed_at", ("analysed_at", "analysed_by"))
        self.dir = self._store.dir

    def path_for(self, outcome: Outcome) -> Path:
        return self._store.path(outcome.meeting_source, outcome.meeting_id)

    def save(self, outcome: Outcome) -> SaveResult:
        return self._store.save(outcome.meeting_source, outcome.meeting_id, outcome)

    def load_all(self) -> list[dict[str, Any]]:
        return self._store.read_all()

    def exists(self, source: str, meeting_id: str) -> bool:
        return self._store.path(source, meeting_id).exists()
