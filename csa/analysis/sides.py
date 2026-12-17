"""Decide whether each person in a call is client or Ideas2IT. Source-neutral.

Order, first that decides wins (CLAUDE.md, step 3):
  1. the PM's own choice for this call (meeting.side_overrides)
  2. project People list by email, including client-provided emails
  3. project People list by name
  4. the source's relationship (Wispr: self/colleague = internal, external)
  5. email domain against our internal domains

Step 2 matters because a PM on a client-provided email looks "external" to Wispr.
Speakers in the transcript take the side of the person they match; a speaker who
matches nobody stays unknown and is listed for the PM.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Mapping

from csa.config import Settings
from csa.models import Meeting, Participant, Side


@dataclass(frozen=True)
class SideHints:
    email_sides: Mapping[str, Side] = field(default_factory=dict)  # from all projects
    name_sides: Mapping[str, Side] = field(default_factory=dict)   # from the call's project


def norm_name(name: str) -> str:
    return " ".join(re.sub(r"[^\w\s'-]", " ", name).split()).casefold()


def lookup_name(name: str, mapping: Mapping[str, Side]) -> Side | None:
    """Exact name, else a unique first-name match ("Dana" -> "Dana Smith")."""
    key = norm_name(name)
    normed = {norm_name(k): v for k, v in mapping.items()}
    if key in normed:
        return normed[key]
    first = key.split(" ")[0] if key else ""
    matches = [v for k, v in normed.items() if k.split(" ")[0] == first]
    return matches[0] if len(matches) == 1 else None


def _match_participant(speaker: str, people: list[Participant]) -> Participant | None:
    key = norm_name(speaker)
    for person in people:
        if norm_name(person.name) == key:
            return person
    first = key.split(" ")[0] if key else ""
    candidates = [p for p in people if norm_name(p.name).split(" ")[0] == first]
    return candidates[0] if len(candidates) == 1 else None


def _domain_side(emails: list[str], settings: Settings) -> Side | None:
    domains = {e.rsplit("@", 1)[-1].lower() for e in emails if "@" in e}
    if not domains:
        return None
    return Side.IDEAS2IT if domains & set(settings.internal_domains) else Side.CLIENT


def _participant_side(p: Participant, overrides: Mapping[str, Side], hints: SideHints,
                      settings: Settings) -> tuple[Side, str]:
    if (side := lookup_name(p.name, overrides)) is not None:
        return side, "override"
    for email in p.emails:
        if (side := hints.email_sides.get(email.lower())) is not None:
            return side, "people_email"
    if (side := lookup_name(p.name, hints.name_sides)) is not None:
        return side, "people_name"
    if p.relationship == "internal":
        return Side.IDEAS2IT, "relationship"
    if p.relationship == "external":
        return Side.CLIENT, "relationship"
    if (side := _domain_side(p.emails, settings)) is not None:
        return side, "domain"
    return Side.UNKNOWN, "none"


def resolve_sides(meeting: Meeting, settings: Settings, hints: SideHints | None = None) -> None:
    """Set the side of every participant and turn, and the unknown speaker list, in place."""
    hints = hints or SideHints()
    overrides = {k: Side(v) for k, v in meeting.side_overrides.items()}

    for p in meeting.participants:
        p.side, p.side_source = _participant_side(p, overrides, hints, settings)

    unknown: list[str] = []
    seen: dict[str, Side] = {}
    for turn in meeting.turns:
        if turn.speaker not in seen:
            side = lookup_name(turn.speaker, overrides)
            if side is None:
                side = lookup_name(turn.speaker, hints.name_sides)
            if side is None:
                person = _match_participant(turn.speaker, meeting.participants)
                side = person.side if person else Side.UNKNOWN
            seen[turn.speaker] = side
            if side is Side.UNKNOWN:
                unknown.append(turn.speaker)
        turn.side = seen[turn.speaker]
    meeting.unknown_speakers = unknown


def call_kind(meeting: Meeting) -> str:
    """client: a client took part; internal: only Ideas2IT people; unknown: can't tell yet.

    Uses resolved sides of participants and speakers (call resolve_sides first).
    """
    sides = {p.side for p in meeting.participants} | {t.side for t in meeting.turns}
    if Side.CLIENT in sides:
        return "client"
    if sides == {Side.IDEAS2IT}:
        return "internal"
    return "unknown"
