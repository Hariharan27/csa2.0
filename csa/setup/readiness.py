"""Readiness check: is this PM set up to capture calls? Like a usage screen for CSA.

Each check says ok, warn or todo, what was found and, when not ok, how to fix it in
plain words. Claude runs two read-only Wispr calls and saves them in a check file;
everything else comes from local data.

Check file contract (written by the csa-project-setup skill, runs/setup/connector-check.json):

    {
      "checked_at":      "<ISO 8601 UTC>",                          required
      "search_meetings": <search_meetings response, limit 1, sort start> or null,
      "upcoming":        <list_upcoming_meetings response, 24 hours>  or null,
      "error":           "<message if a Wispr call failed>"           or null
    }
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from enum import Enum
from pathlib import Path
from typing import Any

from csa.errors import RawInputError
from csa.models import Meeting, parse_dt
from csa.setup.project import Project
from csa.setup.tags import Profile
from csa.sources import wispr_fields as F

CHECK_MAX_AGE = timedelta(hours=24)
NEXT_CALLS_SHOWN = 3

NOTETAKER_SETTINGS = ("detect any call", "start recording automatically",
                      "stop when the call ends", "consent notice on")

FIX = {
    "not_checked": 'Run /client-pulse so Claude can test the Wispr connector.',
    "connector": ("In Claude, open Settings > Connectors, add Wispr Flow and sign in with "
                  "your own Wispr account. Then run /client-pulse again."),
    "calendar": ("Open the Wispr Flow app and connect your work calendar. Without it, "
                 "calls with an invite cannot be matched to a project by their attendees."),
    "calendar_unknown": "Wispr did not say whether a calendar is connected; check in the Wispr app.",
    "settings": ("In the Wispr Flow app, Notetaker settings, turn on: "
                 + ", ".join(NOTETAKER_SETTINGS) + '. Then tell Claude "Wispr settings done".'),
    "recordings": ("No call recorded yet. On your next call, check that Wispr shows it is "
                   "recording. If not, recheck the Notetaker settings or press record."),
    "projects": 'Run /client-pulse and pick "Set up / change a project".',
    "dm_check": ("Ask your delivery manager to review the project, then tell Claude "
                 "\"<CODE> checked by <their email>\"."),
    "other": 'Run /client-pulse and pick "Sort my calls".',
    "unknown": "Capture those calls again and tell Claude which speakers are client.",
}


class State(str, Enum):
    OK = "ok"
    WARN = "warn"
    TODO = "todo"


@dataclass
class Check:
    name: str
    state: State
    found: str
    fix: str = ""


@dataclass
class ConnectorCheck:
    checked_at: datetime
    error: str | None = None
    has_recordings: bool | None = None
    last_call_at: datetime | None = None
    calendar_connected: bool | None = None
    upcoming: list[tuple[str, datetime]] = field(default_factory=list)


def _get(obj: Any, names: tuple[str, ...]) -> Any:
    if not isinstance(obj, dict):
        return None
    return next((obj[n] for n in names if obj.get(n) is not None), None)


def load_connector_check(path: Path) -> ConnectorCheck | None:
    """Read the check file; None if it does not exist yet."""
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RawInputError(f"Connector check file is not valid JSON: {path} ({exc.msg})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("checked_at"), str):
        raise RawInputError(f'Connector check file needs "checked_at": {path}')
    try:
        check = ConnectorCheck(checked_at=parse_dt(data["checked_at"]))
    except ValueError as exc:
        raise RawInputError(f"checked_at is not an ISO time with zone: {data['checked_at']!r}") from exc
    if check.checked_at.tzinfo is None:
        raise RawInputError(f"checked_at has no time zone: {data['checked_at']!r}")
    check.error = data.get("error") or None

    meetings = _get(data.get("search_meetings"), F.SEARCH_RESPONSE["meetings"])
    if isinstance(meetings, list):
        check.has_recordings = bool(meetings)
        if meetings and isinstance(meetings[0], dict):
            start = _get(meetings[0], F.MEETING["start"])
            check.last_call_at = _safe_dt(start)

    upcoming = data.get("upcoming")
    connected = _get(upcoming, F.UPCOMING_RESPONSE["calendar_connected"])
    check.calendar_connected = connected if isinstance(connected, bool) else None
    for event in _get(upcoming, F.UPCOMING_RESPONSE["events"]) or []:
        start = _safe_dt(_get(event, F.EVENT["start"]))
        title = _get(event, F.EVENT["title"])
        if start and isinstance(title, str):
            check.upcoming.append((title.strip() or "(untitled)", start))
    if check.upcoming and check.calendar_connected is None:
        check.calendar_connected = True       # events can only come from a calendar
    return check


def _safe_dt(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else None


def run_checks(connector: ConnectorCheck | None, profile: Profile | None,
               projects: list[Project], meetings: list[Meeting],
               now: datetime | None = None) -> list[Check]:
    now = now or datetime.now(timezone.utc)
    checks: list[Check] = []

    # Wispr connector and what it reports
    if connector is None or now - connector.checked_at > CHECK_MAX_AGE:
        when = "never" if connector is None else f"last on {connector.checked_at:%d %b %H:%M} UTC"
        checks.append(Check("Wispr connector", State.TODO, f"not checked ({when})", FIX["not_checked"]))
    elif connector.error:
        checks.append(Check("Wispr connector", State.TODO, f"not working: {connector.error}", FIX["connector"]))
    else:
        checks.append(Check("Wispr connector", State.OK, "connected"))
        if connector.calendar_connected is True:
            checks.append(Check("Calendar in Wispr", State.OK, "connected"))
        elif connector.calendar_connected is False:
            checks.append(Check("Calendar in Wispr", State.TODO, "not connected", FIX["calendar"]))
        else:
            checks.append(Check("Calendar in Wispr", State.WARN, "unknown", FIX["calendar_unknown"]))
        if connector.has_recordings:
            last = f"last call {connector.last_call_at:%d %b %H:%M} UTC" if connector.last_call_at else "yes"
            checks.append(Check("Calls recorded", State.OK, last))
        elif connector.has_recordings is False:
            checks.append(Check("Calls recorded", State.WARN, "none yet", FIX["recordings"]))

    confirmed = profile.wispr_settings_confirmed_on if profile else None
    checks.append(Check("Notetaker settings", State.OK, f"confirmed {confirmed}") if confirmed
                  else Check("Notetaker settings", State.TODO, "not confirmed", FIX["settings"]))

    if not projects:
        checks.append(Check("Projects", State.TODO, "none set up", FIX["projects"]))
    else:
        unchecked = [p.project_code for p in projects if not p.setup_checked_on]
        found = f"{len(projects)} set up: " + ", ".join(p.project_code for p in projects)
        checks.append(Check("Projects", State.WARN, f"{found}; not checked: {', '.join(unchecked)}",
                            FIX["dm_check"]) if unchecked else Check("Projects", State.OK, found))

    other = sum(1 for m in meetings if not m.project_code)
    if other:
        checks.append(Check("Calls in Other", State.TODO, str(other), FIX["other"]))
    unknown = sum(1 for m in meetings if m.unknown_speakers)
    if unknown:
        checks.append(Check("Unknown speakers", State.TODO, f"in {unknown} call(s)", FIX["unknown"]))
    return checks


def next_calls(connector: ConnectorCheck | None, now: datetime | None = None) -> list[tuple[str, datetime]]:
    if connector is None:
        return []
    now = now or datetime.now(timezone.utc)
    return sorted((c for c in connector.upcoming if c[1] >= now - timedelta(minutes=15)),
                  key=lambda c: c[1])[:NEXT_CALLS_SHOWN]
