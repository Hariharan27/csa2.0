"""Internal call outcome: validate the AI's findings and build an Outcome.

Internal calls have no client voice, so they get no sentiment rating. Claude reads the
call and lists what it settled, left stuck or left open. This module checks every item
against the transcript (verbatim quote, from any speaker) and builds the record.
Client risks here are second-hand: our team reporting on the client, never client words.

Findings file contract (written by the client-pulse skill):

    {
      "meeting_id": "<id>",                        required, must match the meeting
      "summary": "<one line: what this call was about>",   required
      "decisions":      [{"text": "...", "quote": "..."}],
      "blockers":       [{"text": "...", "quote": "..."}],
      "open_questions": [{"text": "...", "quote": "..."}],
      "actions":        [{"text": "...", "quote": "...", "owner": "Name", "due": "YYYY-MM-DD"}],
      "client_risks":   [{"text": "...", "quote": "..."}]
    }

Every list is optional and may be empty. owner and due are optional, actions only.
"""

from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timezone
from typing import Any

from csa.analysis.quotes import find_turn, norm
from csa.analysis.sentiment import FindingsError, MAX_QUOTE_WORDS, MIN_QUOTE_WORDS
from csa.errors import CSAError
from csa.models import Meeting, Outcome, OutcomeItem, OutcomeKind, TranscriptStatus

LISTS = {
    "decisions": OutcomeKind.DECISION,
    "blockers": OutcomeKind.BLOCKER,
    "open_questions": OutcomeKind.OPEN_QUESTION,
    "actions": OutcomeKind.ACTION,
    "client_risks": OutcomeKind.CLIENT_RISK,
}
MAX_ITEMS_PER_LIST = 10
MAX_TEXT_CHARS = 200
MAX_SUMMARY_CHARS = 300
MAX_OWNER_CHARS = 80


def _item(raw: Any, where: str, kind: OutcomeKind, meeting: Meeting,
          problems: list[str]) -> OutcomeItem | None:
    if not isinstance(raw, dict):
        problems.append(f"{where}: must be an object")
        return None
    text, quote = raw.get("text"), raw.get("quote")
    bad = len(problems)
    if not isinstance(text, str) or not text.strip():
        problems.append(f"{where}: text is missing")
    elif len(text) > MAX_TEXT_CHARS:
        problems.append(f"{where}: text is longer than {MAX_TEXT_CHARS} characters")
    if not isinstance(quote, str) or not quote.strip():
        problems.append(f"{where}: quote is missing")
        return None
    words = len(quote.split())
    if words < MIN_QUOTE_WORDS or words > MAX_QUOTE_WORDS:
        problems.append(f"{where}: quote must be {MIN_QUOTE_WORDS} to {MAX_QUOTE_WORDS} words, got {words}")
    turn = find_turn(quote, meeting.turns)
    if turn is None:
        problems.append(f"{where}: those exact words are not in the call. Quote it verbatim.")

    owner, due = raw.get("owner"), raw.get("due")
    if kind is not OutcomeKind.ACTION and (owner or due):
        problems.append(f"{where}: owner and due are for actions only")
    if owner is not None and (not isinstance(owner, str) or len(owner) > MAX_OWNER_CHARS):
        problems.append(f"{where}: owner must be a name")
    if due is not None:
        try:
            due = date.fromisoformat(str(due)).isoformat()
        except ValueError:
            problems.append(f"{where}: due must be a date YYYY-MM-DD, got {due!r}")
    if len(problems) > bad or turn is None:
        return None
    return OutcomeItem(kind=kind, text=text.strip(), quote=quote.strip(), speaker=turn.speaker,
                       date=meeting.date, owner=(owner or None) and owner.strip(),
                       due=due or None, timestamp=turn.timestamp)


def analyse_outcome(meeting: Meeting, data: dict[str, Any], analysed_by: str | None = None,
                    now: datetime | None = None) -> Outcome:
    if meeting.transcript_status is not TranscriptStatus.READY:
        raise CSAError(f"Meeting {meeting.meeting_id} has no final transcript "
                       f"({meeting.transcript_status.value}); capture it again later.")
    problems: list[str] = []
    if str(data.get("meeting_id", "")) != meeting.meeting_id:
        problems.append(f'"meeting_id" must be "{meeting.meeting_id}"')
    summary = data.get("summary")
    if not isinstance(summary, str) or not summary.strip():
        problems.append('"summary" is missing: one line on what the call was about')
    elif len(summary) > MAX_SUMMARY_CHARS:
        problems.append(f'"summary" is longer than {MAX_SUMMARY_CHARS} characters')
    unknown = set(data) - set(LISTS) - {"meeting_id", "summary"}
    if unknown:
        problems.append(f"unknown keys {sorted(unknown)}; use {', '.join(LISTS)}")

    items: list[OutcomeItem] = []
    seen: set[tuple[str, str]] = set()
    for key, kind in LISTS.items():
        raw_list = data.get(key, [])
        if not isinstance(raw_list, list):
            problems.append(f'"{key}" must be a list (use [] when there are none)')
            continue
        if len(raw_list) > MAX_ITEMS_PER_LIST:
            problems.append(f'"{key}" has {len(raw_list)} items; give at most {MAX_ITEMS_PER_LIST}')
        for i, raw in enumerate(raw_list, start=1):
            item = _item(raw, f"{key} {i}", kind, meeting, problems)
            if item and (kind.value, norm(item.text)) not in seen:
                seen.add((kind.value, norm(item.text)))
                items.append(item)
    if problems:
        raise FindingsError(problems)

    payload = json.dumps({"meeting": meeting.content_key(), "findings": data},
                         sort_keys=True, ensure_ascii=False)
    return Outcome(
        meeting_id=meeting.meeting_id, meeting_source=meeting.source,
        project_code=meeting.project_code, week=meeting.week, summary=summary.strip(),
        items=items, input_hash=hashlib.sha256(payload.encode()).hexdigest(),
        analysed_by=analysed_by, analysed_at=now or datetime.now(timezone.utc),
    )
