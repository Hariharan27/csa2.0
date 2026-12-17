"""PM profile: first-run answers and the auto-analyse setting."""

import json
from datetime import date
from pathlib import Path

import pytest

from csa.__main__ import main
from csa.config import Settings
from csa.errors import CSAError
from csa.setup.project import validate_project
from csa.setup.tags import Profile, ProfileStore, effective_auto_analyse

SETTINGS = Settings(internal_domains=("ideas2it.com",), display_tz="Asia/Kolkata",
                    processing_grace_minutes=120, data_dir=Path("unused"))


def project(auto=None):
    data = {"project_code": "ACME", "client": "Acme Corp", "client_domains": ["acme.example"]}
    if auto is not None:
        data["auto_analyse"] = auto
    return validate_project(data, SETTINGS)[0]


def test_update_changes_only_given_fields(tmp_path):
    store = ProfileStore(tmp_path)
    store.update(email="Priya@ideas2it.com", calendar_connected=True)
    profile = store.update(auto_analyse=False, setup_done=True, today=date(2026, 12, 17))
    assert (profile.email, profile.calendar_connected, profile.auto_analyse,
            profile.setup_done_on) == ("priya@ideas2it.com", True, False, "2026-12-17")
    again = store.update(setup_done=True, today=date(2026, 12, 20))
    assert again.setup_done_on == "2026-12-17"          # first finish date kept


def test_confirm_wispr_keeps_other_answers(tmp_path):
    store = ProfileStore(tmp_path)
    store.update(auto_analyse=False)
    profile = store.confirm_wispr("priya@ideas2it.com", date(2026, 12, 17))
    assert (profile.auto_analyse, profile.wispr_settings_confirmed_on) == (False, "2026-12-17")


def test_old_profile_file_loads_with_defaults():
    profile = Profile.from_dict({"email": "a@ideas2it.com", "wispr_settings_confirmed_on": None})
    assert (profile.auto_analyse, profile.calendar_connected, profile.setup_done_on) == (
        True, None, None)


def test_bad_email_is_rejected(tmp_path):
    with pytest.raises(CSAError, match="must be an email"):
        ProfileStore(tmp_path).update(email="priya")


@pytest.mark.parametrize("project_auto,profile_auto,expected", [
    (None, True, True), (None, False, False), (False, True, False), (True, False, True)])
def test_project_setting_wins_over_profile(project_auto, profile_auto, expected):
    assert effective_auto_analyse(project(project_auto), Profile(auto_analyse=profile_auto)) is expected


def test_auto_analyse_defaults_on():
    assert effective_auto_analyse(None, None) is True


def test_cli_profile_set_and_show(tmp_path, capsys):
    assert main(["profile", "set", "--auto-analyse", "no", "--calendar", "yes", "--done",
                 "--data-dir", str(tmp_path)]) == 0
    assert main(["profile", "show", "--data-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Auto-analyse:   off" in out and "Calendar:       connected" in out
    assert "First-run setup: done" in out
