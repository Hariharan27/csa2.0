"""Local store for normalized meetings: one JSON file per meeting.

Idempotent (FR-CAP-03): saving the same meeting twice writes nothing the second time
and keeps the first captured_at. Writes are atomic, so a crash never leaves half a file.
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

from csa.models import Meeting


class SaveResult(str, Enum):
    CREATED = "created"
    UPDATED = "updated"
    UNCHANGED = "unchanged"


_SAFE = re.compile(r"^[A-Za-z0-9._-]{1,100}$")


def _filename(meeting: Meeting) -> str:
    key = f"{meeting.source}-{meeting.meeting_id}"
    if _SAFE.match(key):
        return f"{key}.json"
    digest = hashlib.sha256(key.encode()).hexdigest()[:24]
    return f"{meeting.source}-{digest}.json"


class MeetingStore:
    def __init__(self, root: Path):
        self.dir = Path(root) / "meetings"

    def path_for(self, meeting: Meeting) -> Path:
        return self.dir / _filename(meeting)

    def save(self, meeting: Meeting) -> SaveResult:
        path = self.path_for(meeting)
        new = meeting.to_dict()
        result = SaveResult.CREATED

        if path.exists():
            old = json.loads(path.read_text(encoding="utf-8"))
            old_key = {k: v for k, v in old.items() if k not in ("captured_at", "captured_by")}
            if old_key == meeting.content_key():
                return SaveResult.UNCHANGED
            new["captured_at"] = old.get("captured_at") or new["captured_at"]
            result = SaveResult.UPDATED

        if not new.get("captured_at"):
            new["captured_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
        self._atomic_write(path, new)
        return result

    def _atomic_write(self, path: Path, data: dict) -> None:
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
