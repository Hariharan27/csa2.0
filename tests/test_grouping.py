import copy
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from csa.analysis.grouping import group, opener_text
from csa.analysis.learning import Rule, rules_from_assignment, slot_of
from csa.analysis.sides import SideHints, resolve_sides
from csa.config import Settings
from csa.models import Meeting, Participant, Side, TranscriptStatus, TranscriptTurn
from csa.setup.project import validate_project
from csa.setup.tags import make_tag

FIXTURES = Path(__file__).parent / "fixtures"
TZ = "Asia/Kolkata"
SETTINGS = Settings(internal_domains=("ideas2it.com",), display_tz=TZ,
                    processing_grace_minutes=120, data_dir=Path("unused"))
TUE_1100 = datetime(2026, 12, 15, 5, 30, tzinfo=timezone.utc)   # Tue 11:00 IST


def project(code="SAMP", **changes):
    data = json.loads((FIXTURES / "project_samp.json").read_text())
    data["project_code"] = code
    data.update(changes)
    p, problems, _ = validate_project(data, SETTINGS)
    assert not problems, problems
    return p


OTHER = dict(name="Other Co app", client="Other Co", spoken_names=["Other Co"],
             client_domains=["otherco.example"], series=[],
             ideas2it_team=[{"name": "Kiran Das", "email": "kiran@ideas2it.com"}],
             client_team=[{"name": "Lee Wong", "email": "lee@otherco.example"}])


def meeting(turns, start=TUE_1100, notes="", title="Meeting", participants=(), mid="m1"):
    m = Meeting(meeting_id=mid, source="wispr", title=title, start_time=start,
                end_time=start + timedelta(minutes=30), transcript_status=TranscriptStatus.READY,
                notes=notes, turns=[TranscriptTurn(s, t, Side(side), ts) for s, t, side, ts in turns],
                participants=list(participants))
    return m


def plain(*lines):
    """Turns with no side yet; sides come from resolve_sides with the project."""
    return [(s, t, "unknown", ts) for s, t, ts in lines]


@pytest.fixture
def samp():
    return project()


@pytest.fixture
def othr():
    return project("OTHR", **OTHER)


def run(m, projects, tags=(), rules=(), past=()):
    hints = SideHints({e: s for p in projects for e, s in p.email_sides().items()},
                      {k: v for p in projects for k, v in p.name_sides().items()})
    resolve_sides(m, SETTINGS, hints)
    return group(m, list(projects), list(tags), list(rules), list(past), TZ)


def test_tag_wins_and_sets_series(samp, othr):
    tag = make_tag(samp, "weekly-status", TUE_1100 - timedelta(minutes=10), None)
    m = meeting(plain(("Kiran Das", "Welcome to the Other Co call", "00:00:05")))
    r = run(m, [samp, othr], tags=[tag])
    assert (r.project_code, r.series_id, r.source, r.confidence) == ("SAMP", "weekly-status", "tag", "high")


def test_one_off_tag_has_no_series(samp):
    tag = make_tag(samp, None, TUE_1100, None)
    r = run(meeting(plain(("Priya Nair", "hello there all", None))), [samp], tags=[tag])
    assert r.project_code == "SAMP" and r.series_id is None


def test_tag_outside_window_ignored(samp):
    tag = make_tag(samp, None, TUE_1100 - timedelta(minutes=45), None)
    r = run(meeting(plain(("Ravi", "hello there all", None))), [samp], tags=[tag])
    assert r.is_other


def test_note_tag(samp, othr):
    r = run(meeting(plain(("Ravi", "hello", None)), notes="Agenda #othr and notes"), [samp, othr])
    assert (r.project_code, r.source) == ("OTHR", "note_tag")


def test_note_tag_two_projects_is_ambiguous(samp, othr):
    r = run(meeting(plain(("Ravi", "hello", None)), notes="#SAMP vs #OTHR"), [samp, othr])
    assert r.is_other and "note_tag: matches OTHR, SAMP" in r.skipped


def test_spoken_name_by_our_side_in_opener(samp, othr):
    m = meeting(plain(("Priya Nair", "This is the Sample Co sprint review", "00:00:04"),
                      ("Dana Smith", "Hi", "00:00:10")), start=TUE_1100 + timedelta(days=1))
    r = run(m, [samp, othr])
    assert (r.project_code, r.source, r.series_id) == ("SAMP", "spoken_name", "sprint-review")


def test_spoken_name_by_client_does_not_count(samp):
    m = meeting(plain(("Dana Smith", "This is the Sample Co call", "00:00:04")))
    m.participants = []
    r = run(m, [samp])
    assert r.source != "spoken_name"


def test_spoken_name_after_three_minutes_ignored(samp):
    m = meeting(plain(("Ravi", "hello all", "00:00:04"),
                      ("Priya Nair", "About Sample Co", "00:04:00")),
                start=TUE_1100 + timedelta(days=1))
    assert run(m, [samp]).source != "spoken_name"


def test_spoken_name_is_whole_words(samp):
    m = meeting(plain(("Priya Nair", "the portals are down", "00:00:04")),
                start=TUE_1100 + timedelta(days=1))
    assert run(m, [samp]).source != "spoken_name"


def test_calendar_domain(samp, othr):
    m = meeting(plain(("Ravi", "hello", None)),
                participants=[Participant("Lee", Side.UNKNOWN, ["lee2@otherco.example"])])
    r = run(m, [samp, othr])
    assert (r.project_code, r.source) == ("OTHR", "calendar")


def test_learned_rules_two_matches_high(samp, othr):
    rules = [Rule("speaker", "meena", "OTHR", None, None, "2026-12-01"),
             Rule("slot", "tue 11:00", "OTHR", None, None, "2026-12-01")]
    r = run(meeting(plain(("Meena", "budget numbers please", None))), [samp, othr], rules=rules)
    assert (r.project_code, r.source, r.confidence) == ("OTHR", "learned_rule", "high")


def test_learned_rule_one_match_medium(samp, othr):
    rules = [Rule("speaker", "meena", "OTHR", None, None, "2026-12-01")]
    m = meeting(plain(("Meena", "budget numbers please", None)), start=TUE_1100 + timedelta(days=2))
    r = run(m, [samp, othr], rules=rules)
    assert (r.project_code, r.confidence) == ("OTHR", "medium")


def test_similar_past_call(samp, othr):
    past = meeting([("Dana Smith", "earlier call", "client", None)], mid="old",
                   start=TUE_1100 - timedelta(weeks=2))
    past.project_code = "SAMP"
    m = meeting(plain(("Dana", "hello again", None)), start=TUE_1100 + timedelta(days=1))
    m.turns[0].speaker = "Dana Smith"
    # Make Dana unknown to setup so only similarity can decide.
    r = group(m, [othr, samp], [], [], [past], TZ)
    assert (r.project_code, r.source, r.confidence) == ("SAMP", "similar_call", "medium")


def test_other_with_slot_guess(samp, othr):
    r = run(meeting(plain(("Ravi", "hello", None))), [samp, othr])
    assert r.is_other and r.guesses == ["SAMP"]      # Tue 11:00 is SAMP's sprint review slot


def test_series_from_slot(samp):
    m = meeting(plain(("Priya Nair", "Welcome to Sample Co", "00:00:02")),
                start=datetime(2026, 12, 18, 10, 45, tzinfo=timezone.utc))   # Fri 16:15 IST
    r = run(m, [samp])
    assert r.series_id == "weekly-status"


def test_grouping_is_deterministic(samp, othr):
    m = meeting(plain(("Priya Nair", "This is Sample Co", "00:00:04")))
    a = run(copy.deepcopy(m), [samp, othr])
    b = run(copy.deepcopy(m), [othr, samp])
    assert (a.project_code, a.series_id, a.source) == (b.project_code, b.series_id, b.source)


def test_opener_word_limit_without_timestamps():
    long = " ".join(["word"] * 500)
    m = meeting(plain(("A", long, None), ("B", "Sample Co", None)))
    assert "sample co" not in opener_text(m, None)


def test_rules_from_assignment_skip_generic_title(samp):
    m = meeting([("Meena", "hi", "client", None), ("Priya", "hi", "ideas2it", None)])
    rules = rules_from_assignment(m, "SAMP", None, "pm@ideas2it.com", TZ)
    assert {(r.rule_type, r.value) for r in rules} == {("speaker", "meena"), ("slot", "tue 11:00")}
    m.title = "Sample Co roadmap"
    assert any(r.rule_type == "title" for r in rules_from_assignment(m, "SAMP", None, None, TZ))


def test_slot_of_uses_timezone():
    assert slot_of(TUE_1100, TZ) == "tue 11:00"
    assert slot_of(TUE_1100, "UTC") == "tue 05:30"


def test_title_with_underscores_maps_and_picks_series(samp, othr):
    m = meeting([], title="Sample Co_Sprint Review", start=TUE_1100 + timedelta(days=1))
    r = run(m, [samp, othr])
    assert (r.project_code, r.source, r.series_id) == ("SAMP", "title", "sprint-review")


def test_generic_title_is_ignored(samp):
    assert run(meeting([], title="Weekly"), [samp]).source != "title"
