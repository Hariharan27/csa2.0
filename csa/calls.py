"""Call index: every call CSA knows about and the project it is mapped to.

A call enters the index when the PM lists their calls (title, time and attendees only,
no transcript) or when it is captured in full. Grouping state lives here, so a call can
be mapped, sit in Other, or be sorted by the PM before anyone reads its transcript.

It also holds two capture facts: capture_pending (the PM asked to capture it while Wispr
was still processing; the next listing offers it again) and the PM's capture choice for
the call (once, always this series, always this client), with who and when.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from csa.errors import CSAError
from csa.models import Meeting, Participant, Side, TranscriptStatus, parse_dt
from csa.store import JsonStore, SaveResult

GROUP_FIELDS = ("project_code", "client", "series_id", "series_name", "group_source",
                "group_confidence", "group_guesses")


@dataclass
class Attendee:
    name: str
    email: str | None = None


@dataclass
class CallEntry:
    meeting_id: str
    source: str
    title: str
    start_time: datetime
    end_time: datetime | None
    has_transcript: bool
    attendees: list[Attendee] = field(default_factory=list)
    captured: bool = False
    side_overrides: dict[str, str] = field(default_factory=dict)  # the PM's choices
    project_code: str | None = None
    client: str | None = None
    series_id: str | None = None
    series_name: str | None = None
    group_source: str | None = None
    group_confidence: str | None = None
    group_guesses: list[str] = field(default_factory=list)
    listed_at: datetime | None = None
    series_meeting_ids: list[str] = field(default_factory=list)   # same calendar series
    capture_pending: bool = False
    capture_choice: str | None = None        # once | series | client
    capture_choice_by: str | None = None
    capture_choice_on: str | None = None

    @property
    def is_other(self) -> bool:
        return self.project_code is None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        for key in ("start_time", "end_time", "listed_at"):
            if data[key] is not None:
                data[key] = data[key].isoformat().replace("+00:00", "Z")
        return data

    def content_key(self) -> dict[str, Any]:
        data = self.to_dict()
        data.pop("listed_at", None)
        return data

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "CallEntry":
        values = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        for key in ("start_time", "end_time", "listed_at"):
            values[key] = parse_dt(data[key]) if data.get(key) else None
        values["attendees"] = [Attendee(a["name"], a.get("email")) for a in data.get("attendees", [])]
        return cls(**values)

    @classmethod
    def from_meeting(cls, meeting: Meeting) -> "CallEntry":
        """Index entry for a fully captured meeting."""
        entry = cls(meeting.meeting_id, meeting.source, meeting.title, meeting.start_time,
                    meeting.end_time, meeting.transcript_status is TranscriptStatus.READY,
                    [Attendee(p.name, p.emails[0].lower() if p.emails else None)
                     for p in meeting.participants], captured=True,
                    side_overrides=dict(meeting.side_overrides),
                    series_meeting_ids=list(meeting.series_meeting_ids))
        copy_group(meeting, entry)
        return entry

    def to_meeting(self) -> Meeting:
        """A transcript-less Meeting, enough for grouping by calendar, title and rules."""
        meeting = Meeting(
            meeting_id=self.meeting_id, source=self.source, title=self.title,
            start_time=self.start_time, end_time=self.end_time,
            transcript_status=TranscriptStatus.NONE,
            participants=[Participant(a.name, Side.UNKNOWN, [a.email] if a.email else [])
                          for a in self.attendees],
            side_overrides=dict(self.side_overrides),
            series_meeting_ids=list(self.series_meeting_ids))
        copy_group(self, meeting)
        return meeting


def copy_capture_state(src: "CallEntry", dst: "CallEntry") -> None:
    """Carry the PM's capture choice (and a pending retry) to a rebuilt entry."""
    for key in ("capture_pending", "capture_choice", "capture_choice_by", "capture_choice_on"):
        setattr(dst, key, getattr(src, key))


def copy_group(src: Any, dst: Any) -> None:
    for key in GROUP_FIELDS:
        value = getattr(src, key)
        setattr(dst, key, list(value) if isinstance(value, list) else value)


class CallIndex:
    def __init__(self, root: Path):
        self._store = JsonStore(root, "calls", "listed_at", ("listed_at",))

    def get(self, source: str, meeting_id: str) -> CallEntry | None:
        data = self._store.read(source, meeting_id)
        return self._parse(data) if data else None

    def save(self, entry: CallEntry) -> SaveResult:
        return self._store.save(entry.source, entry.meeting_id, entry)

    def load_all(self) -> list[CallEntry]:
        return [self._parse(d) for d in self._store.read_all()]

    @staticmethod
    def _parse(data: dict[str, Any]) -> CallEntry:
        try:
            return CallEntry.from_dict(data)
        except (KeyError, TypeError, ValueError) as exc:
            raise CSAError(f"Saved call {data.get('meeting_id')!r} is not valid: {exc}") from exc
