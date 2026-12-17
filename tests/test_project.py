import copy
import json
from datetime import date
from pathlib import Path

import pytest

from csa.config import Settings
from csa.errors import CSAError
from csa.models import Side
from csa.setup.project import Capture, ProjectStore, validate_project
from csa.store import SaveResult

FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = Settings(internal_domains=("ideas2it.com",), display_tz="Asia/Kolkata",
                    processing_grace_minutes=120, data_dir=Path("unused"))


@pytest.fixture
def data():
    return json.loads((FIXTURES / "project_samp.json").read_text())


def problems_of(data, others=()):
    project, problems, warnings = validate_project(data, SETTINGS, list(others))
    return project, "\n".join(problems), warnings


def test_valid_project(data):
    project, problems, warnings = problems_of(data)
    assert problems == "" and warnings == []
    assert project.project_code == "SAMP" and project.capture is Capture.ALL_CLIENT_CALLS
    assert [s.series_id for s in project.series] == ["sprint-review", "weekly-status"]
    assert project.series[1].spoken_names == ["Weekly status"]     # defaults to its name
    assert project.series[0].tz == "Asia/Kolkata"


def test_client_provided_email_counts_as_ideas2it(data):
    project, _, _ = problems_of(data)
    sides = project.email_sides()
    assert sides["priya.nair@sampleco.example"] is Side.IDEAS2IT
    assert sides["dana@sampleco.example"] is Side.CLIENT


def test_code_is_upper_cased(data):
    data["project_code"] = "samp"
    assert problems_of(data)[0].project_code == "SAMP"


@pytest.mark.parametrize("change,expected", [
    (lambda d: d.update(project_code="1X"), "project_code"),
    (lambda d: d.update(pm="not-an-email"), "pm is not a valid email"),
    (lambda d: d.update(client_domains=[], client_team=[]), "client_domains needs"),
    (lambda d: d.update(spoken_names=["ab"]), "too short"),
    (lambda d: d.update(client_domains=["gmail.com"]), "personal email provider"),
    (lambda d: d.update(client_domains=["ideas2it.com"]), "our own domain"),
    (lambda d: d.update(client_domains=["not a domain"]), "is not a domain"),
    (lambda d: d["ideas2it_team"][0].update(email="priya@sampleco.example"), "must be an Ideas2IT address"),
    (lambda d: d["client_team"][0].update(email="dana@ideas2it.com"), "put this person in ideas2it_team"),
    (lambda d: d["client_team"][0].update(type="boss"), "type must be one of"),
    (lambda d: d["client_team"][0].update(email="priya.nair@sampleco.example"), "listed on both teams"),
    (lambda d: d["series"][0].update(weekday="someday"), "weekday must be one of"),
    (lambda d: d["series"][0].update(start_time="25:00"), "HH:MM"),
    (lambda d: d["series"][0].update(tz="Mars/Base"), "not a known time zone"),
    (lambda d: d["series"][1].update(name="Sprint review"), "used twice"),
    (lambda d: d.update(capture="sometimes"), "capture must be one of"),
    (lambda d: d.update(capture="listed_series", series=[]), "no series are listed"),
    (lambda d: d.update(start_date="15/12/2026"), "YYYY-MM-DD"),
    (lambda d: d.update(quiet_periods=[{"start": "2026-12-31", "end": "2026-12-01"}]), "ends before"),
    (lambda d: d.update(ideas2it_team="Priya"), "ideas2it_team must be a list"),
    (lambda d: d.update(calendar_access="yes"), "calendar_access must be"),
])
def test_each_problem_is_reported(data, change, expected):
    change(data)
    project, problems, _ = problems_of(data)
    assert project is None and expected in problems


def test_all_problems_reported_together(data):
    data.update(pm="x", client="", capture="nope")
    _, problems, _ = problems_of(data)
    assert problems.count("\n") >= 2


def test_email_side_conflict_across_projects(data):
    other, _, _ = problems_of(copy.deepcopy(data))
    data["project_code"] = "OTHR"
    data["spoken_names"] = ["Other Co"]
    data["client_team"][0]["email"] = "sam@ideas2it.com"     # ours in SAMP
    _, problems, _ = problems_of(data, [other])
    assert "put this person in ideas2it_team" in problems


def test_shared_spoken_name_is_a_warning(data):
    other, _, _ = problems_of(copy.deepcopy(data))
    data["project_code"] = "OTHR"
    project, problems, warnings = problems_of(data, [other])
    assert project is not None and problems == ""
    assert "also used by SAMP" in warnings[0]


def test_store_round_trip_and_updated_at(tmp_path, data):
    store = ProjectStore(tmp_path, SETTINGS)
    project, _, _ = problems_of(data)
    assert store.save(project) is SaveResult.CREATED
    first = json.loads(store.path("SAMP").read_text())["updated_at"]
    assert store.save(problems_of(data)[0]) is SaveResult.UNCHANGED
    loaded = store.load("samp")
    assert loaded.content_key() == project.content_key()
    assert loaded.updated_at == first
    assert [p.project_code for p in store.load_all()] == ["SAMP"]


def test_mark_checked(tmp_path, data):
    store = ProjectStore(tmp_path, SETTINGS)
    store.save(problems_of(data)[0])
    p = store.mark_checked("SAMP", "DM@ideas2it.com", today=date(2026, 12, 16))
    assert (p.setup_checked_by, p.setup_checked_on) == ("dm@ideas2it.com", "2026-12-16")
    assert store.load("SAMP").setup_checked_on == "2026-12-16"
    with pytest.raises(CSAError, match="must be an email"):
        store.mark_checked("SAMP", "dm")


def test_load_missing_and_corrupt(tmp_path, data):
    store = ProjectStore(tmp_path, SETTINGS)
    with pytest.raises(CSAError, match="Set it up first"):
        store.load("NOPE")
    store.save(problems_of(data)[0])
    store.path("SAMP").write_text('{"project_code": "SAMP"}')
    with pytest.raises(CSAError, match="is not valid"):
        store.load("SAMP")


# ---------- minimal setup ----------

def test_minimal_project_needs_only_code_client_and_domain():
    project, problems, _ = problems_of({"project_code": "ACME", "client": "Acme Corp",
                                        "client_domains": ["acme.example"]})
    assert problems == ""
    assert (project.name, project.stage, project.pm, project.start_date) == ("Acme Corp", "", "", "")
    assert project.spoken_names == ["Acme Corp"]           # the client's name by default
    assert project.capture is Capture.ALL_CLIENT_CALLS and project.auto_analyse is None


def test_client_email_can_replace_the_domain():
    _, problems, _ = problems_of({"project_code": "ACME", "client": "Acme Corp",
                                  "client_team": [{"name": "Dana", "email": "dana@gmail.com"}]})
    assert problems == ""


@pytest.mark.parametrize("given,days,text", [
    ({"weekday": "tue"}, ["tue"], "tue"),
    ({"weekday": "Mon-Fri"}, ["mon", "tue", "wed", "thu", "fri"], "mon-fri"),
    ({"weekday": "mon,wed"}, ["mon", "wed"], "mon,wed"),
    ({"weekdays": ["fri", "mon"]}, ["mon", "fri"], "mon,fri"),
])
def test_series_days(given, days, text):
    data = {"project_code": "ACME", "client": "Acme Corp", "client_domains": ["acme.example"],
            "series": [{"name": "Client standup", "start_time": "09:30", **given}]}
    project, problems, _ = problems_of(data)
    assert problems == ""
    assert (project.series[0].weekdays, project.series[0].days_text) == (days, text)


@pytest.mark.parametrize("weekday", ["someday", "fri-mon", "mon-tue-wed"])
def test_bad_series_days(weekday):
    data = {"project_code": "ACME", "client": "Acme Corp", "client_domains": ["acme.example"],
            "series": [{"name": "Standup", "start_time": "09:30", "weekday": weekday}]}
    assert "weekday" in problems_of(data)[1]


def test_auto_analyse_must_be_true_false_or_null():
    data = {"project_code": "ACME", "client": "Acme Corp", "client_domains": ["acme.example"],
            "auto_analyse": "yes"}
    assert "auto_analyse must be true, false or null" in problems_of(data)[1]
