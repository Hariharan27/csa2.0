"""All tunable settings in one place. Override with environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _env_list(name: str, default: tuple[str, ...]) -> tuple[str, ...]:
    raw = os.environ.get(name)
    if not raw:
        return default
    return tuple(part.strip().lower() for part in raw.split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    # Email domains that belong to our side. Used when Wispr gives no relationship.
    internal_domains: tuple[str, ...] = field(
        default_factory=lambda: _env_list("CSA_INTERNAL_DOMAINS", ("ideas2it.com",))
    )
    # Time zone for showing times to the user. Data is always stored in UTC.
    display_tz: str = field(default_factory=lambda: os.environ.get("CSA_TZ", "Asia/Kolkata"))
    # A meeting with no transcript that ended less than this long ago is still processing
    # (FR-CAP-04). After that it is treated as having no transcript.
    processing_grace_minutes: int = field(
        default_factory=lambda: int(os.environ.get("CSA_PROCESSING_GRACE_MINUTES", "120"))
    )
    # One home folder per PM, so the skills work from any folder. Holds data/ (projects,
    # meetings, ratings, rules), runs/ (files the skills write for the CLI) and
    # reports/ (the HTML sentiment report).
    home: Path = field(default_factory=lambda: Path(
        os.environ.get("CSA_HOME", "~/.csa")).expanduser())
    data_dir: Path = field(default=None)  # type: ignore[assignment]
    runs_dir: Path = field(default=None)  # type: ignore[assignment]
    reports_dir: Path = field(default=None)  # type: ignore[assignment]
    # The sentiment report looks back this many days unless asked otherwise.
    report_days: int = field(default_factory=lambda: int(os.environ.get("CSA_REPORT_DAYS", "7")))

    def __post_init__(self) -> None:
        if self.data_dir is None:
            object.__setattr__(self, "data_dir", Path(
                os.environ.get("CSA_DATA_DIR") or self.home / "data").expanduser())
        if self.runs_dir is None:
            object.__setattr__(self, "runs_dir", Path(
                os.environ.get("CSA_RUNS_DIR") or self.home / "runs").expanduser())
        if self.reports_dir is None:
            object.__setattr__(self, "reports_dir", Path(
                os.environ.get("CSA_REPORTS_DIR") or self.home / "reports").expanduser())


# Free email providers. Never used as a client domain rule: they identify no company.
PERSONAL_EMAIL_DOMAINS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "live.com", "msn.com",
    "yahoo.com", "yahoo.co.in", "icloud.com", "me.com", "aol.com", "proton.me",
    "protonmail.com", "zoho.com", "rediffmail.com", "gmx.com",
})


def load_settings() -> Settings:
    return Settings()
