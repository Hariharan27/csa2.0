"""Basic call sentiment: validate the AI's findings and build a Rating.

Claude reads the client's turns and writes a findings file. This module checks it
strictly, then lets csa.analysis.rules decide the level and confidence.

Findings file contract (written by the csa-call-sentiment skill):

    {
      "meeting_id": "<id>",                     required, must match the meeting
      "findings": [                             required, may be empty
        {"sign": "<name from rules.SIGNS>",
         "quote": "<exact words from ONE client turn>",
         "note": "<one line in plain words>"}
      ],
      "actions": ["<action for the PM>", ...]   0 to 3; at least 1 for Watch or worse
    }
"""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from csa.analysis import rules
from csa.errors import CSAError
from csa.models import (Meeting, Rating, RatingLevel, Reason, Side, TranscriptStatus,
                        TranscriptTurn)

MIN_QUOTE_WORDS = 3
MAX_QUOTE_WORDS = 60
MAX_NOTE_CHARS = 200
MAX_ACTION_CHARS = 200
MAX_ACTIONS = 3

_WEIGHT_ORDER = {rules.Weight.STRONG: 0, rules.Weight.SUPPORTING: 1, rules.Weight.POSITIVE: 2}


class FindingsError(CSAError):
    """The findings file is wrong. The message lists every problem found."""

    def __init__(self, problems: list[str]):
        self.problems = problems
        super().__init__("Findings need fixing:\n- " + "\n- ".join(problems))


@dataclass(frozen=True)
class _Finding:
    sign: str
    quote: str
    note: str


def load_findings(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise CSAError(f"Findings file not found: {path}") from exc
    except json.JSONDecodeError as exc:
        raise CSAError(f"Findings file is not valid JSON: {path} ({exc.msg})") from exc
    if not isinstance(data, dict):
        raise FindingsError(["the file must be a JSON object"])
    return data


def _norm(text: str) -> str:
    text = text.replace("’", "'").replace("‘", "'")
    text = text.replace("“", '"').replace("”", '"')
    return " ".join(text.split()).casefold()


def _strip_edges(text: str) -> str:
    return re.sub(r"^[\s\"'.,;:!?-]+|[\s\"'.,;:!?-]+$", "", text)


def _find_turn(quote: str, turns: list[TranscriptTurn]) -> TranscriptTurn | None:
    needle = _norm(_strip_edges(quote))
    for turn in turns:
        if needle and needle in _norm(turn.text):
            return turn
    return None


def _parse(data: dict[str, Any], meeting: Meeting) -> tuple[list[_Finding], list[str]]:
    problems: list[str] = []

    if str(data.get("meeting_id", "")) != meeting.meeting_id:
        problems.append(f'"meeting_id" must be "{meeting.meeting_id}"')

    raw_findings = data.get("findings")
    if not isinstance(raw_findings, list):
        problems.append('"findings" must be a list (use [] when there are none)')
        raw_findings = []

    findings: list[_Finding] = []
    seen: set[tuple[str, str]] = set()
    for i, item in enumerate(raw_findings, start=1):
        where = f"finding {i}"
        if not isinstance(item, dict):
            problems.append(f"{where}: must be an object")
            continue
        sign, quote, note = item.get("sign"), item.get("quote"), item.get("note")
        if sign not in rules.SIGNS:
            problems.append(f"{where}: unknown sign {sign!r}; use one of {', '.join(rules.SIGNS)}")
        if not isinstance(quote, str) or not quote.strip():
            problems.append(f"{where}: quote is missing")
            continue
        words = len(quote.split())
        if words < MIN_QUOTE_WORDS or words > MAX_QUOTE_WORDS:
            problems.append(f"{where}: quote must be {MIN_QUOTE_WORDS} to {MAX_QUOTE_WORDS} words, got {words}")
        if not isinstance(note, str) or not note.strip():
            problems.append(f"{where}: note is missing")
        elif len(note) > MAX_NOTE_CHARS:
            problems.append(f"{where}: note is longer than {MAX_NOTE_CHARS} characters")
        key = (str(sign), _norm(quote))
        if key in seen:
            continue  # exact duplicate: keep one, no error
        seen.add(key)
        findings.append(_Finding(str(sign), quote.strip(), str(note or "").strip()))

    actions = data.get("actions", [])
    if not isinstance(actions, list) or not all(isinstance(a, str) and a.strip() for a in actions):
        problems.append('"actions" must be a list of non-empty strings')
        actions = []
    elif len(actions) > MAX_ACTIONS:
        problems.append(f'"actions" has {len(actions)} items; give at most {MAX_ACTIONS}')
    elif any(len(a) > MAX_ACTION_CHARS for a in actions):
        problems.append(f"each action must be at most {MAX_ACTION_CHARS} characters")

    if problems:
        raise FindingsError(problems)
    return findings, [a.strip() for a in actions]


def _input_hash(meeting: Meeting, data: dict[str, Any]) -> str:
    payload = json.dumps({"meeting": meeting.content_key(), "findings": data,
                          "rules": rules.RULES_VERSION}, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def rate_meeting(meeting: Meeting, data: dict[str, Any], rated_by: str | None = None,
                 now: datetime | None = None) -> Rating:
    if meeting.transcript_status is not TranscriptStatus.READY:
        raise CSAError(f"Meeting {meeting.meeting_id} has no final transcript "
                       f"({meeting.transcript_status.value}); capture it again later.")
    client_turns = meeting.client_turns()
    client_words = sum(len(t.text.split()) for t in client_turns)
    if client_words < rules.THRESHOLDS.min_client_words_to_rate:
        unknown = ", ".join(meeting.unknown_speakers) or "none"
        raise CSAError(
            f"Only {client_words} client words in this call, too few to rate. "
            f"Unknown speakers: {unknown}. If some are client, re-capture with --client NAME."
        )

    findings, actions = _parse(data, meeting)

    problems: list[str] = []
    reasons: list[tuple[int, int, Reason]] = []
    order = {id(t): i for i, t in enumerate(meeting.turns)}
    for i, f in enumerate(findings, start=1):
        turn = _find_turn(f.quote, client_turns)
        if turn is None:
            other = _find_turn(f.quote, [t for t in meeting.turns if t.side is not Side.CLIENT])
            why = (f"those words are from {other.speaker} ({other.side.value}), not the client"
                   if other else "those exact words are not in any client turn")
            problems.append(f"finding {i} ({f.sign}): {why}. Quote the client verbatim.")
            continue
        sign = rules.SIGNS[f.sign]
        reasons.append((_WEIGHT_ORDER[sign.weight], order[id(turn)], Reason(
            sign=f.sign, weight=sign.weight.value, note=f.note, quote=f.quote,
            speaker=turn.speaker, date=meeting.date, timestamp=turn.timestamp,
        )))
    if problems:
        raise FindingsError(problems)

    level = rules.decide_level([r.sign for _, _, r in reasons])
    if level is not RatingLevel.NO_WARNING and not actions:
        raise FindingsError([f"level is {level.label}: give 1 to {MAX_ACTIONS} actions for the PM"])

    unknown_words = sum(len(t.text.split()) for t in meeting.turns if t.side is Side.UNKNOWN)
    confidence = rules.decide_confidence(client_words, unknown_words, {"call"})
    client_speakers = sorted({t.speaker for t in client_turns})
    coverage = (f"1 call on {meeting.date}; {client_words} client words from "
                f"{len(client_speakers)} client speaker(s); sources: call")

    return Rating(
        meeting_id=meeting.meeting_id,
        meeting_source=meeting.source,
        project_code=meeting.project_code,
        week=meeting.week,
        level=level,
        confidence=confidence,
        coverage=coverage,
        reasons=[r for _, _, r in sorted(reasons, key=lambda x: (x[0], x[1]))],
        actions=actions,
        rules_version=rules.RULES_VERSION,
        input_hash=_input_hash(meeting, data),
        rated_by=rated_by,
        rated_at=now or datetime.now(timezone.utc),
    )
