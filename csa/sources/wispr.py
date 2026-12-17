"""Wispr Flow source adapter.

Claude calls the Wispr Flow connector (MCP tools only Claude can call) and saves the
responses to one raw capture file per meeting. This module validates that file and
turns it into a csa.models.Meeting.

Raw capture file contract (written by the csa-wispr-capture skill):

    {
      "meeting":      <get_meeting response, as returned>,             required
      "transcript":   "<all transcript pages joined, markers removed>", string or null
      "participants": <get_meeting_participants_enriched response>,    object or null
      "series":       <list_meeting_series response>,                  object or null
      "fetched_at":   "<ISO 8601 UTC time the skill fetched it>"        optional
    }
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from csa.analysis.sides import SideHints, resolve_sides
from csa.config import Settings
from csa.errors import RawInputError, SourceSchemaError
from csa.models import Meeting, Participant, Side, TranscriptStatus
from csa.sources import wispr_fields as F
from csa.sources.transcript import parse_turns

SOURCE = "wispr"
EMAIL_LIKE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# ---------- raw file ----------

def load_raw(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise RawInputError(f"Raw capture file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise RawInputError(f"Raw capture file is not valid JSON: {path} ({exc.msg})") from exc

    if not isinstance(data, dict):
        raise RawInputError("Raw capture file must be a JSON object.")
    if not isinstance(data.get("meeting"), dict):
        raise RawInputError('Raw capture file needs a "meeting" object (the get_meeting response).')
    if data.get("transcript") is not None and not isinstance(data["transcript"], str):
        raise RawInputError('"transcript" must be a string or null.')
    if data.get("participants") is not None and not isinstance(data["participants"], dict):
        raise RawInputError('"participants" must be an object or null.')
    if data.get("series") is not None and not isinstance(data["series"], dict):
        raise RawInputError('"series" must be an object (the list_meeting_series response) or null.')
    return data


# ---------- field access ----------

def _get(obj: Mapping[str, Any], names: tuple[str, ...], default: Any = None) -> Any:
    for name in names:
        if name in obj and obj[name] is not None:
            return obj[name]
    return default


def _unwrap(obj: dict[str, Any], key: str) -> dict[str, Any]:
    """Some responses wrap the record, e.g. {"meeting": {...}}. Return the record."""
    inner = obj.get(key)
    if isinstance(inner, dict) and not _get(obj, F.MEETING["meeting_id"]):
        return inner
    return obj


def _parse_time(value: Any, field_name: str, meeting_id: str | None) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise SourceSchemaError(SOURCE, f"missing {field_name} time", meeting_id)
    text = value.strip().replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError as exc:
        raise SourceSchemaError(SOURCE, f"{field_name} time is not ISO 8601: {value!r}", meeting_id) from exc
    if parsed.tzinfo is None:
        raise SourceSchemaError(SOURCE, f"{field_name} time has no time zone: {value!r}", meeting_id)
    return parsed.astimezone(timezone.utc)


# ---------- participants ----------

def _parse_participants(raw: dict[str, Any] | None, meeting_id: str) -> list[Participant]:
    """Participants as Wispr reports them. Sides are set later by resolve_sides."""
    if not raw:
        return []
    rows = _get(raw, F.PARTICIPANTS_RESPONSE["participants"])
    if not isinstance(rows, list):
        raise SourceSchemaError(SOURCE, "participants response has no participants list", meeting_id)

    people: list[Participant] = []
    for row in rows:
        if not isinstance(row, dict):
            raise SourceSchemaError(SOURCE, "participant entry is not an object", meeting_id)
        name = _get(row, F.PARTICIPANT["name"])
        if not isinstance(name, str) or not name.strip():
            continue  # nameless rows (rooms, bots) cannot be matched to speech
        emails = [e for e in (_get(row, F.PARTICIPANT["emails"], []) or []) if isinstance(e, str)]
        rel = str(_get(row, F.PARTICIPANT["relationship"], "") or "").lower()
        relationship = ("internal" if rel in F.RELATIONSHIP_INTERNAL
                        else "external" if rel in F.RELATIONSHIP_EXTERNAL else None)
        spoke = _get(row, F.PARTICIPANT["spoke"])
        people.append(Participant(
            name=name.strip(),
            side=Side.UNKNOWN,
            emails=emails,
            contact_id=_get(row, F.PARTICIPANT["contact_id"]),
            role=_get(row, F.PARTICIPANT["role"]),
            spoke=spoke if isinstance(spoke, bool) else None,
            relationship=relationship,
        ))
    return people


def _series_ids(raw: dict[str, Any] | None, meeting_id: str) -> list[str]:
    """Ids of the other recorded calls in this call's recurring calendar series."""
    if not raw or _get(raw, F.SERIES_RESPONSE["recurring"]) is not True:
        return []
    rows = _get(raw, F.SERIES_RESPONSE["meetings"])
    if not isinstance(rows, list):
        raise SourceSchemaError(SOURCE, "series response has no meetings list", meeting_id)
    ids = {str(_get(_unwrap(r, "meeting"), F.MEETING["meeting_id"]) or "")
           for r in rows if isinstance(r, dict)}
    return sorted(i for i in ids if i and i != meeting_id)


# ---------- call list (no transcript) ----------

def _attendees(rows: Any) -> list[tuple[str, str | None]]:
    """Attendees as (name, email). search_meetings gives plain names (seen 2026-12-16) and
    ends long lists with a "...(N more attendees...)" note; calendar events give objects."""
    out: list[tuple[str, str | None]] = []
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, str):
            name = row.strip()
            if name and not name.startswith(F.ATTENDEE_MORE_PREFIX):
                out.append((name, name.lower() if EMAIL_LIKE.match(name) else None))
            continue
        if not isinstance(row, dict):
            continue
        name = _get(row, F.ATTENDEE["name"])
        email = _get(row, F.ATTENDEE["email"])
        if isinstance(email, list):
            email = next((e for e in email if isinstance(e, str)), None)
        email = email.strip().lower() if isinstance(email, str) and "@" in email else None
        name = name.strip() if isinstance(name, str) and name.strip() else (email or "")
        if name:
            out.append((name, email))
    return out


def parse_listing(item: Any) -> tuple[str, str, datetime, datetime | None, bool,
                                      list[tuple[str, str | None]]]:
    """One search_meetings result -> (id, title, start, end, has_transcript, attendees)."""
    if not isinstance(item, dict):
        raise SourceSchemaError(SOURCE, "call list entry is not an object")
    record = _unwrap(item, "meeting")
    meeting_id = _get(record, F.MEETING["meeting_id"])
    if not isinstance(meeting_id, (str, int)) or str(meeting_id).strip() == "":
        raise SourceSchemaError(SOURCE, "call list entry has no meeting id")
    meeting_id = str(meeting_id)
    start = _parse_time(_get(record, F.MEETING["start"]), "start", meeting_id)
    end_raw = _get(record, F.MEETING["end"])
    end = _parse_time(end_raw, "end", meeting_id) if end_raw else None
    title = str(_get(record, F.MEETING["title"], "") or "(untitled)").strip()
    has_transcript = _get(record, F.MEETING["has_transcript"]) is True
    return meeting_id, title, start, end, has_transcript, _attendees(
        _get(record, F.SEARCH_ITEM["attendees"]))


def parse_upcoming(event: Any) -> tuple[str, str, datetime, datetime | None,
                                        list[tuple[str, str | None]]] | None:
    """One list_upcoming_meetings event -> (calendar id, title, start, end, attendees)."""
    if not isinstance(event, dict):
        return None
    event_id = _get(event, F.EVENT_ID)
    start = _get(event, F.EVENT["start"])
    if not isinstance(event_id, str) or not isinstance(start, str):
        return None
    try:
        start_dt = _parse_time(start, "start", event_id)
        end_raw = _get(event, F.MEETING["end"])
        end_dt = _parse_time(end_raw, "end", event_id) if end_raw else None
    except SourceSchemaError:
        return None
    title = str(_get(event, F.EVENT["title"]) or "(untitled)").strip()
    return event_id, title, start_dt, end_dt, _attendees(
        _get(event, F.SEARCH_ITEM["attendees"]))


# ---------- meeting ----------

def parse_meeting(
    raw: dict[str, Any],
    settings: Settings,
    overrides: Mapping[str, Side] | None = None,
    now: datetime | None = None,
    hints: SideHints | None = None,
) -> Meeting:
    """Validate a raw capture and build a Meeting with every speaker's side resolved.

    overrides maps a person's name to a Side (the PM's choice; kept on the meeting).
    hints carries the project People lists (see csa.analysis.sides).
    """
    now = now or datetime.now(timezone.utc)
    record = _unwrap(raw["meeting"], "meeting")

    meeting_id = _get(record, F.MEETING["meeting_id"])
    if not isinstance(meeting_id, (str, int)) or str(meeting_id).strip() == "":
        raise SourceSchemaError(SOURCE, "missing meeting id")
    meeting_id = str(meeting_id)

    start = _parse_time(_get(record, F.MEETING["start"]), "start", meeting_id)
    end_raw = _get(record, F.MEETING["end"])
    end = _parse_time(end_raw, "end", meeting_id) if end_raw else None
    if end and end < start:
        raise SourceSchemaError(SOURCE, "end time is before start time", meeting_id)

    transcript_text = (raw.get("transcript") or "").strip()
    has_transcript = _get(record, F.MEETING["has_transcript"])
    # null = not fetched. "" = fetched and empty: Wispr says has_transcript for a call with
    # no meaningful audio but returns no text (seen 2026-12-17); that call has no transcript.
    if has_transcript is True and raw.get("transcript") is None:
        raise RawInputError(
            f"Meeting {meeting_id} has a transcript in Wispr but none was saved. "
            "Fetch it with get_meeting and view_transcript, page until not truncated, and save again."
        )
    if transcript_text:
        status = TranscriptStatus.READY
    elif _get(record, F.MEETING["finalized"]) is False:
        status = TranscriptStatus.PROCESSING
    elif _get(record, F.MEETING["finalized"]) is True and raw.get("transcript") is not None:
        status = TranscriptStatus.NONE          # final, and Wispr gave no words
    elif now - (end or start) < timedelta(minutes=settings.processing_grace_minutes):
        status = TranscriptStatus.PROCESSING
    else:
        status = TranscriptStatus.NONE

    owner = _get(record, F.MEETING["owner"])
    shared = bool(_get(record, F.MEETING["shared"], False))
    people = _parse_participants(raw.get("participants"), meeting_id)
    turns = parse_turns(transcript_text) if transcript_text else []

    fetched_at = raw.get("fetched_at")
    captured_at = _parse_time(fetched_at, "fetched_at", meeting_id) if fetched_at else None

    meeting = Meeting(
        meeting_id=meeting_id,
        source=SOURCE,
        title=str(_get(record, F.MEETING["title"], "") or "(untitled)").strip(),
        start_time=start,
        end_time=end,
        transcript_status=status,
        summary=str(_get(record, F.MEETING["summary"], "") or ""),
        notes=str(_get(record, F.MEETING["content"], "") or ""),
        transcript_text=transcript_text,
        turns=turns,
        participants=people,
        side_overrides={name: side.value for name, side in (overrides or {}).items()},
        share_link=_get(record, F.MEETING["share_link"]),
        shared=shared,
        owner_name=_get(owner, F.OWNER["name"]) if isinstance(owner, dict) else None,
        captured_at=captured_at,
        series_meeting_ids=_series_ids(raw.get("series"), meeting_id),
    )
    resolve_sides(meeting, settings, hints)
    return meeting
