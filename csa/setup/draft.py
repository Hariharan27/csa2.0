"""Draft a new project setup from one call (Other -> "set up a new project from this call").

Fills what the call can tell: our people, client people, client email domains and, if
the call repeats, its weekday and time. Everything else is listed as missing, so the
skill asks only for that. The draft is a normal project file for `csa project save`.
"""

from __future__ import annotations

from datetime import date
from typing import Any
from zoneinfo import ZoneInfo

from csa.analysis.grouping import title_text
from csa.config import PERSONAL_EMAIL_DOMAINS, Settings
from csa.models import Meeting, Side

# Fields the PM must give; a draft leaves them empty.
ASK_FIELDS = ("project_code", "name", "client", "stage", "spoken_names")


def _domain(email: str | None) -> str | None:
    return email.rsplit("@", 1)[1].lower() if email and "@" in email else None


def draft_from_call(meeting: Meeting, settings: Settings, pm_email: str | None,
                    recurring: bool, today: date | None = None
                    ) -> tuple[dict[str, Any], list[str], list[str]]:
    """Return (draft, missing field names, people to ask about). Sides must be resolved."""
    internal = set(settings.internal_domains)
    ours: list[dict[str, Any]] = []
    theirs: list[dict[str, Any]] = []
    domains: list[str] = []
    unsure: list[str] = []          # people the call cannot place; the skill asks
    seen: set[str] = set()
    for p in meeting.participants:
        email = p.emails[0].lower() if p.emails else None
        key = (email or p.name).lower()
        if key in seen:
            continue
        seen.add(key)
        domain = _domain(email)
        if domain in internal:
            ours.append({"name": p.name, "role": "", "email": email})
        elif p.side is Side.CLIENT or (domain and p.side is not Side.IDEAS2IT):
            theirs.append({"name": p.name, "role": "", "email": email, "type": "other"})
            if domain and domain not in PERSONAL_EMAIL_DOMAINS and domain not in domains:
                domains.append(domain)
        else:
            unsure.append(p.name)

    if pm_email and not any(p["email"] == pm_email.lower() for p in ours):
        ours.insert(0, {"name": pm_email.split("@")[0].replace(".", " ").title(),
                        "role": "PM", "email": pm_email.lower()})

    series = []
    if recurring:
        local = meeting.start_time.astimezone(ZoneInfo(settings.display_tz))
        name = meeting.title.strip() if title_text(meeting.title) else "Weekly call"
        series.append({"name": name, "weekday": f"{local:%a}".lower(),
                       "start_time": f"{local:%H:%M}"})

    draft: dict[str, Any] = {
        "project_code": None, "name": None, "client": None, "stage": None,
        "start_date": (today or date.today()).isoformat(),
        "pm": pm_email.lower() if pm_email else None,
        "tech_leads": [],
        "spoken_names": [],
        "client_domains": domains,
        "ideas2it_team": ours,
        "client_team": theirs,
        "series": series,
        "capture": "all_client_calls",
        "calendar_access": True,
        "mom_expected": False,
    }
    missing = [f for f in ASK_FIELDS if not draft[f]]
    if not draft["pm"]:
        missing.append("pm")
    if not theirs:
        missing.append("client_team")
    return draft, missing, unsure
