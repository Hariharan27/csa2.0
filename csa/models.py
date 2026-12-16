"""Shared data model for CSA.

Field names follow the FRS tracker tabs (Meetings, People) so later phases can write
these records to the Google Sheet tracker without renaming. Fields that later phases
fill (project_code, series_id, ...) exist now and stay None in Phase 1.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any

SCHEMA_VERSION = 1


class Side(str, Enum):
    CLIENT = "client"
    IDEAS2IT = "ideas2it"
    UNKNOWN = "unknown"


class TranscriptStatus(str, Enum):
    READY = "ready"            # final transcript available
    PROCESSING = "processing"  # recently ended, transcript not ready yet; retry later
    NONE = "none"              # no transcript and not expected (e.g. not recorded)


@dataclass
class Participant:
    name: str
    side: Side
    emails: list[str] = field(default_factory=list)
    contact_id: str | None = None
    role: str | None = None        # self | organizer | attendee | speaker-only
    spoke: bool | None = None
    side_source: str = "none"      # relationship | domain | override | none


@dataclass
class TranscriptTurn:
    speaker: str
    text: str
    side: Side = Side.UNKNOWN
    timestamp: str | None = None   # as given in the transcript, e.g. "00:03:12"


@dataclass
class Meeting:
    meeting_id: str
    source: str
    title: str
    start_time: datetime
    end_time: datetime | None
    transcript_status: TranscriptStatus
    summary: str = ""
    notes: str = ""
    transcript_text: str = ""
    turns: list[TranscriptTurn] = field(default_factory=list)
    participants: list[Participant] = field(default_factory=list)
    unknown_speakers: list[str] = field(default_factory=list)
    share_link: str | None = None
    shared: bool = False
    owner_name: str | None = None
    # Filled by later phases (FRS Meetings tab).
    project_code: str | None = None
    client: str | None = None
    series_id: str | None = None
    series_name: str | None = None
    mom_link: str | None = None
    group_source: str | None = None
    group_confidence: str | None = None
    captured_by: str | None = None
    captured_at: datetime | None = None
    schema_version: int = SCHEMA_VERSION

    @property
    def date(self) -> str:
        return self.start_time.date().isoformat()

    @property
    def week(self) -> str:
        year, week, _ = self.start_time.isocalendar()
        return f"{year}-W{week:02d}"

    def client_turns(self) -> list[TranscriptTurn]:
        return [t for t in self.turns if t.side is Side.CLIENT]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["date"] = self.date
        data["week"] = self.week
        return _jsonable(data)

    def content_key(self) -> dict[str, Any]:
        """Everything except capture metadata; equal keys mean nothing changed."""
        data = self.to_dict()
        data.pop("captured_at", None)
        data.pop("captured_by", None)
        return data


def _jsonable(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    if isinstance(value, datetime):
        return value.isoformat().replace("+00:00", "Z")
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_jsonable(v) for v in value]
    return value
