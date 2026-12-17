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
    side_source: str = "none"      # override | people_email | people_name | relationship | domain | none
    relationship: str | None = None  # internal | external | None, as the source reported it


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
    side_overrides: dict[str, str] = field(default_factory=dict)  # name -> side, set by the PM
    share_link: str | None = None
    shared: bool = False
    owner_name: str | None = None
    # Grouping (FRS Meetings tab). project_code None + group_source "none" = Other.
    project_code: str | None = None
    client: str | None = None
    series_id: str | None = None
    series_name: str | None = None
    mom_link: str | None = None
    group_source: str | None = None
    group_confidence: str | None = None
    group_guesses: list[str] = field(default_factory=list)  # top project codes for Other
    series_meeting_ids: list[str] = field(default_factory=list)  # same calendar series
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

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Meeting":
        """Rebuild a Meeting saved by to_dict. Raises KeyError/ValueError on bad data."""
        if data.get("schema_version") != SCHEMA_VERSION:
            raise ValueError(f"unsupported meeting schema_version {data.get('schema_version')!r}")
        known = set(cls.__dataclass_fields__)
        values = {k: v for k, v in data.items() if k in known}
        values["start_time"] = parse_dt(data["start_time"])
        values["end_time"] = parse_dt(data["end_time"]) if data.get("end_time") else None
        values["captured_at"] = parse_dt(data["captured_at"]) if data.get("captured_at") else None
        values["transcript_status"] = TranscriptStatus(data["transcript_status"])
        values["turns"] = [
            TranscriptTurn(speaker=t["speaker"], text=t["text"], side=Side(t["side"]),
                           timestamp=t.get("timestamp"))
            for t in data.get("turns", [])
        ]
        values["participants"] = [
            Participant(**{**p, "side": Side(p["side"])}) for p in data.get("participants", [])
        ]
        return cls(**values)


# ---------- ratings (FRS Ratings tab) ----------

class RatingLevel(str, Enum):
    NO_WARNING = "no_warning"
    WATCH = "watch"
    CONCERNED = "concerned"
    HIGH_RISK = "high_risk"

    @property
    def label(self) -> str:
        return {"no_warning": "No warning", "watch": "Watch",
                "concerned": "Concerned", "high_risk": "High risk"}[self.value]


class Confidence(str, Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


@dataclass
class Reason:
    """One finding behind a rating, always backed by a verbatim client quote."""
    sign: str
    weight: str        # strong | supporting | positive
    note: str          # one line in plain words, written by the AI
    quote: str         # exact client words, checked against the transcript
    speaker: str
    date: str          # meeting date, YYYY-MM-DD
    timestamp: str | None = None
    source: str = "call"


@dataclass
class Rating:
    meeting_id: str
    meeting_source: str
    project_code: str | None
    week: str
    level: RatingLevel
    confidence: Confidence
    coverage: str
    reasons: list[Reason]
    actions: list[str]
    rules_version: str
    input_hash: str
    trend: str | None = None          # needs 2+ weeks of ratings (later phase)
    pm_verdict: str | None = None     # agree | disagree (later phase, FR-REV)
    pm_reason: str | None = None
    reviewed_on: str | None = None
    rated_by: str | None = None
    rated_at: datetime | None = None
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return _jsonable(asdict(self))

    def content_key(self) -> dict[str, Any]:
        data = self.to_dict()
        for key in ("rated_at", "rated_by"):
            data.pop(key, None)
        return data


class OutcomeKind(str, Enum):
    DECISION = "decision"            # what was agreed
    BLOCKER = "blocker"              # what is stuck
    OPEN_QUESTION = "open_question"  # what is still undecided
    ACTION = "action"                # who does what, by when
    CLIENT_RISK = "client_risk"      # client risk our team reported (second-hand)

    @property
    def label(self) -> str:
        return self.value.replace("_", " ").capitalize()


@dataclass
class OutcomeItem:
    """One outcome of an internal call, backed by a verbatim quote from the call."""
    kind: OutcomeKind
    text: str            # one line in plain words, written by the AI
    quote: str           # exact words from one turn, checked against the transcript
    speaker: str
    date: str            # meeting date, YYYY-MM-DD
    owner: str | None = None     # actions only
    due: str | None = None       # actions only, YYYY-MM-DD
    timestamp: str | None = None


@dataclass
class Outcome:
    """What an internal call settled, left stuck or left open (not a sentiment rating)."""
    meeting_id: str
    meeting_source: str
    project_code: str | None
    week: str
    summary: str
    items: list[OutcomeItem]
    input_hash: str
    analysed_by: str | None = None
    analysed_at: datetime | None = None
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        return _jsonable(asdict(self))

    def content_key(self) -> dict[str, Any]:
        data = self.to_dict()
        for key in ("analysed_at", "analysed_by"):
            data.pop(key, None)
        return data

    def of(self, kind: OutcomeKind) -> list[OutcomeItem]:
        return [i for i in self.items if i.kind is kind]


def parse_dt(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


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
