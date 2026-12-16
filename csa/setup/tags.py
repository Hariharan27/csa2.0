"""Call tags ("starting now") and the PM profile.

A tag is the PM telling Claude, just before a call, which project and recurring call is
about to start. It does not start a recording: the Wispr connector cannot. At capture
time, a Wispr meeting that starts close to the tag is grouped to it.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from csa.errors import CSAError
from csa.models import parse_dt
from csa.setup.project import EMAIL_RE, Project
from csa.store import JsonStore, SaveResult


@dataclass
class Tag:
    tag_id: str
    project_code: str
    series_id: str | None       # None = one-off call
    series_name: str | None
    started_at: datetime        # UTC
    created_by: str | None = None

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["started_at"] = self.started_at.isoformat().replace("+00:00", "Z")
        return data

    def content_key(self) -> dict[str, Any]:
        return self.to_dict()

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Tag":
        return cls(data["tag_id"], data["project_code"], data.get("series_id"),
                   data.get("series_name"), parse_dt(data["started_at"]), data.get("created_by"))


def make_tag(project: Project, series_id: str | None, started_at: datetime,
             created_by: str | None) -> Tag:
    if started_at.tzinfo is None:
        raise CSAError("Tag time needs a time zone.")
    started_at = started_at.astimezone(timezone.utc).replace(microsecond=0)
    series_name = None
    if series_id:
        series = project.series_by_id(series_id)
        if series is None:
            known = ", ".join(s.series_id for s in project.series) or "none set up"
            raise CSAError(f"Project {project.project_code} has no series {series_id!r}. "
                           f"Known: {known}.")
        series_name = series.name
    if created_by and not EMAIL_RE.match(created_by):
        raise CSAError(f"--by must be an email, got {created_by!r}")
    tag_id = f"{project.project_code}-{started_at:%Y%m%dT%H%M}"
    return Tag(tag_id, project.project_code, series_id, series_name, started_at,
               created_by.lower() if created_by else None)


class TagStore:
    def __init__(self, root: Path):
        self._store = JsonStore(root, "tags", "created_at", ("created_at",))

    def save(self, tag: Tag) -> SaveResult:
        return self._store.save("tag", tag.tag_id, tag)

    def load_all(self) -> list[Tag]:
        try:
            return [Tag.from_dict(d) for d in self._store.read_all()]
        except (KeyError, ValueError) as exc:
            raise CSAError(f"A saved tag is not valid: {exc}") from exc


@dataclass
class Profile:
    email: str
    wispr_settings_confirmed_on: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def content_key(self) -> dict[str, Any]:
        return self.to_dict()


class ProfileStore:
    """One profile per person running the skill on this machine (FR-SET-06)."""

    def __init__(self, root: Path):
        self._store = JsonStore(root, "profile", "updated_at", ("updated_at",), keep_first=False)

    def load(self) -> Profile | None:
        data = self._store.read("profile", "me")
        if data is None:
            return None
        return Profile(data["email"], data.get("wispr_settings_confirmed_on"))

    def confirm_wispr(self, email: str, today: date | None = None) -> Profile:
        if not EMAIL_RE.match(email):
            raise CSAError(f"--email must be an email, got {email!r}")
        profile = Profile(email.lower(),
                          (today or datetime.now(timezone.utc).date()).isoformat())
        self._store.save("profile", "me", profile)
        return profile
