"""Project setup: the FRS Config and People tabs, kept as one JSON file per project.

The PM fills it by chatting with the client-pulse skill. Only the code, the client and a
way to recognise the client (an email domain or a client email) are required; the rest
is optional and filled in over time. `validate_project` checks a file and lists every
problem at once; `ProjectStore` saves it under data/projects/ (git-ignored: it holds
client names and emails).
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from csa.config import PERSONAL_EMAIL_DOMAINS, Settings
from csa.errors import CSAError
from csa.models import SCHEMA_VERSION, Side
from csa.store import JsonStore, SaveResult

CODE_RE = re.compile(r"^[A-Z][A-Z0-9]{1,9}$")
EMAIL_RE = re.compile(r"^[^@\s]+@[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$")
DOMAIN_RE = re.compile(r"^[a-z0-9-]+(\.[a-z0-9-]+)+$")
TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


class Capture(str, Enum):
    ALL_CLIENT_CALLS = "all_client_calls"   # always this client
    LISTED_SERIES = "listed_series"         # always these recurring calls
    MANUAL = "manual"                       # only calls the PM picks


class ClientType(str, Enum):
    MAIN_CONTACT = "main_contact"
    DECISION_MAKER = "decision_maker"
    DAY_TO_DAY = "day_to_day"
    OTHER = "other"


@dataclass
class Person:
    name: str
    role: str = ""
    email: str | None = None
    client_provided_email: str | None = None   # Ideas2IT people only
    type: str | None = None                    # client people only (ClientType)


@dataclass
class Series:
    series_id: str          # slug, e.g. "sprint-review"
    name: str
    weekdays: list[str]     # mon..sun, e.g. ["mon", "tue", "wed", "thu", "fri"]
    start_time: str         # HH:MM in tz
    tz: str
    spoken_names: list[str] = field(default_factory=list)

    @property
    def days_text(self) -> str:
        """"tue", "mon-fri" or "mon,wed" for display."""
        idx = [WEEKDAYS.index(d) for d in self.weekdays]
        if len(idx) > 2 and idx == list(range(idx[0], idx[-1] + 1)):
            return f"{self.weekdays[0]}-{self.weekdays[-1]}"
        return ",".join(self.weekdays)


@dataclass
class QuietPeriod:
    start: str
    end: str
    reason: str = ""


@dataclass
class Project:
    project_code: str
    name: str
    client: str
    stage: str               # "" when not given
    start_date: str          # "" when not given
    pm: str                  # "" when not given
    spoken_names: list[str]
    ideas2it_team: list[Person]
    client_team: list[Person]
    capture: Capture
    tech_leads: list[str] = field(default_factory=list)
    client_domains: list[str] = field(default_factory=list)
    series: list[Series] = field(default_factory=list)
    quiet_periods: list[QuietPeriod] = field(default_factory=list)
    calendar_access: bool | None = None
    mom_expected: bool | None = None
    auto_analyse: bool | None = None   # None: follow the PM profile
    setup_checked_by: str | None = None
    setup_checked_on: str | None = None
    updated_at: str | None = None
    schema_version: int = SCHEMA_VERSION

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["capture"] = self.capture.value
        return data

    def content_key(self) -> dict[str, Any]:
        data = self.to_dict()
        data.pop("updated_at", None)
        return data

    def email_sides(self) -> dict[str, Side]:
        out: dict[str, Side] = {}
        for p in self.ideas2it_team:
            for e in (p.email, p.client_provided_email):
                if e:
                    out[e.lower()] = Side.IDEAS2IT
        for p in self.client_team:
            if p.email:
                out[p.email.lower()] = Side.CLIENT
        return out

    def name_sides(self) -> dict[str, Side]:
        out = {p.name: Side.IDEAS2IT for p in self.ideas2it_team}
        out.update({p.name: Side.CLIENT for p in self.client_team})
        return out

    def series_by_id(self, series_id: str) -> Series | None:
        return next((s for s in self.series if s.series_id == series_id), None)


# ---------- validation ----------

def _req_str(data: dict, key: str, where: str, problems: list[str]) -> str:
    value = data.get(key)
    if not isinstance(value, str) or not value.strip():
        problems.append(f"{where}{key} is missing")
        return ""
    return value.strip()


def _email(value: Any, where: str, problems: list[str], required: bool = False) -> str | None:
    if value in (None, ""):
        if required:
            problems.append(f"{where} is missing")
        return None
    if not isinstance(value, str) or not EMAIL_RE.match(value.strip()):
        problems.append(f"{where} is not a valid email: {value!r}")
        return None
    return value.strip().lower()


def _opt_str(data: dict, key: str, problems: list[str]) -> str:
    value = data.get(key)
    if value is None:
        return ""
    if not isinstance(value, str):
        problems.append(f"{key} must be text")
        return ""
    return value.strip()


def _days(raw: dict, where: str, problems: list[str]) -> list[str]:
    """Weekdays from "weekdays": [...] or "weekday": "tue" | "mon-fri" | "mon,wed"."""
    value = raw.get("weekdays", raw.get("weekday"))
    parts = value if isinstance(value, list) else str(value or "").split(",")
    days: list[str] = []
    for part in parts:
        text = str(part).strip().lower()
        ends = [t.strip()[:3] for t in text.split("-")] if "-" in text else [text[:3]]
        if not all(e in WEEKDAYS for e in ends) or len(ends) > 2:
            problems.append(f"{where}weekday must be one of {', '.join(WEEKDAYS)} "
                            f"or a range like mon-fri, got {part!r}")
            return []
        a, b = WEEKDAYS.index(ends[0]), WEEKDAYS.index(ends[-1])
        if b < a:
            problems.append(f"{where}weekday range {part!r} runs backwards")
            return []
        days += [d for d in WEEKDAYS[a:b + 1] if d not in days]
    if not days:
        problems.append(f"{where}weekday must be one of {', '.join(WEEKDAYS)}")
    return sorted(days, key=WEEKDAYS.index)


def _date(value: Any, where: str, problems: list[str]) -> str:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError:
        problems.append(f"{where} must be a date YYYY-MM-DD, got {value!r}")
        return ""


def _str_list(value: Any, where: str, problems: list[str]) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list) or not all(isinstance(v, str) and v.strip() for v in value):
        problems.append(f"{where} must be a list of non-empty strings")
        return []
    return [v.strip() for v in value]


def _people(value: Any, side: Side, settings: Settings, problems: list[str]) -> list[Person]:
    label = "ideas2it_team" if side is Side.IDEAS2IT else "client_team"
    if value is None:
        return []                   # people are optional; calls fill them in later
    if not isinstance(value, list):
        problems.append(f"{label} must be a list")
        return []
    people: list[Person] = []
    for i, raw in enumerate(value, start=1):
        where = f"{label}[{i}]."
        if not isinstance(raw, dict):
            problems.append(f"{label}[{i}] must be an object")
            continue
        name = _req_str(raw, "name", where, problems)
        email = _email(raw.get("email"), f"{where}email", problems, required=side is Side.IDEAS2IT)
        person = Person(name=name, role=str(raw.get("role") or "").strip(), email=email)
        if side is Side.IDEAS2IT:
            if email and email.rsplit("@", 1)[1] not in settings.internal_domains:
                problems.append(f"{where}email must be an Ideas2IT address, got {email}")
            person.client_provided_email = _email(
                raw.get("client_provided_email"), f"{where}client_provided_email", problems)
        else:
            ctype = raw.get("type", ClientType.OTHER.value)
            if ctype not in {t.value for t in ClientType}:
                problems.append(f"{where}type must be one of {[t.value for t in ClientType]}")
            person.type = ctype
            if email and email.rsplit("@", 1)[1] in settings.internal_domains:
                problems.append(f"{where}email {email} is an Ideas2IT address; "
                                "put this person in ideas2it_team")
        people.append(person)
    return people


def _series(value: Any, default_tz: str, problems: list[str]) -> list[Series]:
    if value is None:
        return []
    if not isinstance(value, list):
        problems.append("series must be a list")
        return []
    out: list[Series] = []
    for i, raw in enumerate(value, start=1):
        where = f"series[{i}]."
        if not isinstance(raw, dict):
            problems.append(f"series[{i}] must be an object")
            continue
        name = _req_str(raw, "name", where, problems)
        sid = str(raw.get("series_id") or re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-"))
        if not SLUG_RE.match(sid):
            problems.append(f"{where}series_id {sid!r} must be lowercase letters, digits and -")
        weekdays = _days(raw, where, problems)
        start = str(raw.get("start_time", ""))
        if not TIME_RE.match(start):
            problems.append(f"{where}start_time must be HH:MM (24 hour), got {start!r}")
        tz = str(raw.get("tz") or default_tz)
        try:
            ZoneInfo(tz)
        except (ZoneInfoNotFoundError, ValueError):
            problems.append(f"{where}tz {tz!r} is not a known time zone")
        spoken = _str_list(raw.get("spoken_names"), f"{where}spoken_names", problems)
        out.append(Series(sid, name, weekdays, start, tz, spoken or [name]))
    ids = [s.series_id for s in out]
    for dup in sorted({i for i in ids if ids.count(i) > 1}):
        problems.append(f"series_id {dup!r} is used twice")
    return out


def validate_project(data: Any, settings: Settings,
                     others: list[Project] = ()) -> tuple[Project | None, list[str], list[str]]:
    """Return (project, problems, warnings). project is None when there are problems."""
    if not isinstance(data, dict):
        return None, ["the project file must be a JSON object"], []
    problems: list[str] = []
    warnings: list[str] = []

    code = str(data.get("project_code", "")).strip().upper()
    if not CODE_RE.match(code):
        problems.append("project_code must be 2 to 10 capital letters or digits, starting "
                        f"with a letter (e.g. SAMP), got {data.get('project_code')!r}")
    client = _req_str(data, "client", "", problems)
    name = _opt_str(data, "name", problems) or client
    stage = _opt_str(data, "stage", problems)
    start_date = (_date(data.get("start_date"), "start_date", problems)
                  if data.get("start_date") else "")
    pm = _email(data.get("pm"), "pm", problems) or ""
    tech_leads = [e for i, v in enumerate(_str_list(data.get("tech_leads"), "tech_leads", problems))
                  if (e := _email(v, f"tech_leads[{i + 1}]", problems))]

    # Names people say aloud for the project; by default the client's name.
    spoken = _str_list(data.get("spoken_names"), "spoken_names", problems)
    if "spoken_names" not in data and len(client) >= 3:
        spoken = [client]
    for s in spoken:
        if len(s) < 3:
            problems.append(f"spoken name {s!r} is too short to detect reliably (3+ characters)")

    domains = [d.lower().lstrip("@") for d in _str_list(data.get("client_domains"),
                                                         "client_domains", problems)]
    for d in domains:
        if not DOMAIN_RE.match(d):
            problems.append(f"client domain {d!r} is not a domain like sampleco.com")
        elif d in PERSONAL_EMAIL_DOMAINS:
            problems.append(f"client domain {d} is a personal email provider; it cannot "
                            "identify a client. List those people by email in client_team.")
        elif d in settings.internal_domains:
            problems.append(f"client domain {d} is our own domain")

    team = _people(data.get("ideas2it_team"), Side.IDEAS2IT, settings, problems)
    clients = _people(data.get("client_team"), Side.CLIENT, settings, problems)
    series = _series(data.get("series"), settings.display_tz, problems)

    capture_raw = data.get("capture") or Capture.ALL_CLIENT_CALLS.value
    try:
        capture = Capture(capture_raw)
    except ValueError:
        problems.append(f"capture must be one of {[c.value for c in Capture]}")
        capture = Capture.MANUAL
    if capture is Capture.LISTED_SERIES and not series:
        problems.append("capture is listed_series but no series are listed")

    quiet: list[QuietPeriod] = []
    for i, q in enumerate(data.get("quiet_periods") or [], start=1):
        if not isinstance(q, dict):
            problems.append(f"quiet_periods[{i}] must be an object")
            continue
        qs = _date(q.get("start"), f"quiet_periods[{i}].start", problems)
        qe = _date(q.get("end"), f"quiet_periods[{i}].end", problems)
        if qs and qe and qe < qs:
            problems.append(f"quiet_periods[{i}] ends before it starts")
        quiet.append(QuietPeriod(qs, qe, str(q.get("reason") or "")))

    if not domains and not any(p.email for p in clients):
        problems.append("client_domains needs the client's email domain (e.g. sampleco.com), "
                        "or list a client person with an email")

    for key in ("calendar_access", "mom_expected", "auto_analyse"):
        if data.get(key) is not None and not isinstance(data.get(key), bool):
            problems.append(f"{key} must be true, false or null")

    # The same email can't be ours in one place and the client's in another.
    sides: dict[str, Side] = {}
    for p in team:
        for e in (p.email, p.client_provided_email):
            if e:
                sides[e] = Side.IDEAS2IT
    for p in clients:
        if not p.email:
            continue
        if sides.get(p.email) is Side.IDEAS2IT:
            problems.append(f"{p.email} is listed on both teams")
        else:
            sides[p.email] = Side.CLIENT
    for other in others:
        if other.project_code == code:
            continue
        for e, side in other.email_sides().items():
            if e in sides and sides[e] is not side:
                problems.append(f"{e} is {side.value} in project {other.project_code} "
                                f"but {sides[e].value} here")
        shared = {s.casefold() for s in spoken} & {s.casefold() for s in other.spoken_names}
        if shared:
            warnings.append(f"spoken name(s) {sorted(shared)} also used by {other.project_code}; "
                            "calls saying them will not be grouped by spoken name")

    if problems:
        return None, problems, warnings
    return Project(
        project_code=code, name=name, client=client, stage=stage, start_date=start_date,
        pm=pm, spoken_names=spoken, ideas2it_team=team, client_team=clients,
        capture=capture, tech_leads=tech_leads, client_domains=domains, series=series,
        quiet_periods=quiet, calendar_access=data.get("calendar_access"),
        mom_expected=data.get("mom_expected"), auto_analyse=data.get("auto_analyse"),
        setup_checked_by=data.get("setup_checked_by"),
        setup_checked_on=data.get("setup_checked_on"),
    ), [], warnings


def project_from_dict(data: dict[str, Any], settings: Settings) -> Project:
    """Rebuild a saved project. Raises CSAError if the file was edited into a bad state."""
    project, problems, _ = validate_project(data, settings)
    if project is None:
        raise CSAError(f"Saved project {data.get('project_code')!r} is not valid: "
                       + "; ".join(problems))
    project.updated_at = data.get("updated_at")
    return project


# ---------- store ----------

class ProjectStore:
    def __init__(self, root: Path, settings: Settings):
        self._store = JsonStore(root, "projects", "updated_at", ("updated_at",), keep_first=False)
        self.dir = self._store.dir
        self.settings = settings

    def path(self, code: str) -> Path:
        return self._store.path("project", code.upper())

    def load(self, code: str) -> Project:
        data = self._store.read("project", code.upper())
        if data is None:
            raise CSAError(f"No project {code.upper()}. Set it up first (csa project save).")
        return project_from_dict(data, self.settings)

    def load_all(self) -> list[Project]:
        if not self.dir.exists():
            return []
        out = []
        for path in sorted(self.dir.glob("project-*.json")):
            try:
                out.append(project_from_dict(json.loads(path.read_text(encoding="utf-8")),
                                             self.settings))
            except json.JSONDecodeError as exc:
                raise CSAError(f"Project file is corrupt: {path} ({exc.msg})") from exc
        return out

    def save(self, project: Project) -> SaveResult:
        """Save; updated_at is set by the store on create and kept when nothing changed."""
        project.updated_at = None
        return self._store.save("project", project.project_code, project)

    def mark_checked(self, code: str, by: str, today: date | None = None) -> Project:
        project = self.load(code)
        if not EMAIL_RE.match(by):
            raise CSAError(f"--by must be an email, got {by!r}")
        project.setup_checked_by = by.lower()
        project.setup_checked_on = (today or datetime.now(timezone.utc).date()).isoformat()
        self.save(project)
        return project
