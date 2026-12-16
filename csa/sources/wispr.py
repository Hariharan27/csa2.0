"""Wispr Flow source adapter.

Claude calls the Wispr Flow connector (MCP tools only Claude can call) and saves the
responses to one raw capture file per meeting. This module validates that file and
turns it into a csa.models.Meeting.

Raw capture file contract (written by the csa-wispr-capture skill):

    {
      "meeting":      <get_meeting response, as returned>,             required
      "transcript":   "<all transcript pages joined, markers removed>", string or null
      "participants": <get_meeting_participants_enriched response>,    object or null
      "fetched_at":   "<ISO 8601 UTC time the skill fetched it>"        optional
    }
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping

from csa.config import Settings
from csa.errors import RawInputError, SourceSchemaError
from csa.models import Meeting, Participant, Side, TranscriptStatus
from csa.sources import wispr_fields as F
from csa.sources.transcript import parse_turns, speakers_in_order

SOURCE = "wispr"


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


def _norm_name(name: str) -> str:
    return " ".join(re.sub(r"[^\w\s'-]", " ", name).split()).casefold()


# ---------- participants and sides ----------

def _side_from_emails(emails: list[str], settings: Settings) -> Side | None:
    domains = {e.rsplit("@", 1)[-1].lower() for e in emails if "@" in e}
    if not domains:
        return None
    if domains & set(settings.internal_domains):
        return Side.IDEAS2IT
    return Side.CLIENT


def _parse_participants(
    raw: dict[str, Any] | None,
    settings: Settings,
    overrides: Mapping[str, Side],
    meeting_id: str,
) -> list[Participant]:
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
        relationship = str(_get(row, F.PARTICIPANT["relationship"], "") or "").lower()

        side, source = Side.UNKNOWN, "none"
        if _norm_name(name) in overrides:
            side, source = overrides[_norm_name(name)], "override"
        elif relationship in F.RELATIONSHIP_INTERNAL:
            side, source = Side.IDEAS2IT, "relationship"
        elif relationship in F.RELATIONSHIP_EXTERNAL:
            side, source = Side.CLIENT, "relationship"
        elif (by_domain := _side_from_emails(emails, settings)) is not None:
            side, source = by_domain, "domain"

        spoke = _get(row, F.PARTICIPANT["spoke"])
        people.append(
            Participant(
                name=name.strip(),
                side=side,
                emails=emails,
                contact_id=_get(row, F.PARTICIPANT["contact_id"]),
                role=_get(row, F.PARTICIPANT["role"]),
                spoke=spoke if isinstance(spoke, bool) else None,
                side_source=source,
            )
        )
    return people


def _match_speaker(speaker: str, people: list[Participant]) -> Participant | None:
    """Exact name match, else a unique first-name match ("Kalpana" -> "Kalpana R")."""
    key = _norm_name(speaker)
    for person in people:
        if _norm_name(person.name) == key:
            return person
    first = key.split(" ")[0] if key else ""
    candidates = [p for p in people if _norm_name(p.name).split(" ")[0] == first]
    return candidates[0] if len(candidates) == 1 else None


# ---------- meeting ----------

def parse_meeting(
    raw: dict[str, Any],
    settings: Settings,
    overrides: Mapping[str, Side] | None = None,
    now: datetime | None = None,
) -> Meeting:
    """Validate a raw capture and build a Meeting.

    overrides maps a person's name (any case) to a Side; it wins over Wispr's data.
    """
    overrides = {_norm_name(k): v for k, v in (overrides or {}).items()}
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
    if has_transcript is True and not transcript_text:
        raise RawInputError(
            f"Meeting {meeting_id} has a transcript in Wispr but none was saved. "
            "Fetch it with get_meeting and view_transcript, page until not truncated, and save again."
        )
    if transcript_text:
        status = TranscriptStatus.READY
    elif now - (end or start) < timedelta(minutes=settings.processing_grace_minutes):
        status = TranscriptStatus.PROCESSING
    else:
        status = TranscriptStatus.NONE

    owner = _get(record, F.MEETING["owner"])
    shared = bool(_get(record, F.MEETING["shared"], False))
    people = _parse_participants(raw.get("participants"), settings, overrides, meeting_id)

    turns = parse_turns(transcript_text) if transcript_text else []
    unknown: list[str] = []
    for speaker in speakers_in_order(turns):
        person = _match_speaker(speaker, people)
        if _norm_name(speaker) in overrides:
            side = overrides[_norm_name(speaker)]
        elif person is not None:
            side = person.side
        else:
            side = Side.UNKNOWN
        if side is Side.UNKNOWN:
            unknown.append(speaker)
        for turn in turns:
            if turn.speaker == speaker:
                turn.side = side

    fetched_at = raw.get("fetched_at")
    captured_at = _parse_time(fetched_at, "fetched_at", meeting_id) if fetched_at else None

    return Meeting(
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
        unknown_speakers=unknown,
        share_link=_get(record, F.MEETING["share_link"]),
        shared=shared,
        owner_name=_get(owner, F.OWNER["name"]) if isinstance(owner, dict) else None,
        captured_at=captured_at,
    )
