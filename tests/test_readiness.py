import json
from datetime import datetime, timezone

import pytest

from csa.__main__ import main
from csa.errors import RawInputError
from csa.setup.readiness import (ConnectorCheck, State, load_connector_check, next_calls,
                                 run_checks)
from csa.setup.tags import Profile

NOW = datetime(2026, 12, 16, 10, 0, tzinfo=timezone.utc)


def write(tmp_path, **data):
    base = {"checked_at": "2026-12-16T09:40:00Z", "error": None,
            "search_meetings": {"meetings": [], "count": 0},
            "upcoming": {"calendar_connected": True, "events": [
                {"title": "Status update", "start": "2026-12-16T10:30:00Z"}]}}
    base.update(data)
    path = tmp_path / "check.json"
    path.write_text(json.dumps(base))
    return path


def states(checks):
    return {c.name: c.state for c in checks}


def test_fresh_setup_lists_what_to_do(tmp_path):
    check = load_connector_check(write(tmp_path))
    got = states(run_checks(check, None, [], [], now=NOW))
    assert got == {"Wispr connector": State.OK, "Calendar in Wispr": State.OK,
                   "Calls recorded": State.WARN, "Notetaker settings": State.TODO,
                   "Projects": State.TODO}


def test_calendar_not_connected_is_todo(tmp_path):
    check = load_connector_check(write(tmp_path, upcoming={"calendar_connected": False, "events": []}))
    c = next(c for c in run_checks(check, None, [], [], now=NOW) if c.name == "Calendar in Wispr")
    assert c.state is State.TODO and "Wispr Flow app" in c.fix


def test_connector_error_hides_wispr_details(tmp_path):
    check = load_connector_check(write(tmp_path, error="tool not found", upcoming=None))
    checks = run_checks(check, None, [], [], now=NOW)
    assert checks[0].state is State.TODO and "tool not found" in checks[0].found
    assert "Calendar in Wispr" not in states(checks)


def test_missing_or_stale_check_asks_to_run_it(tmp_path):
    assert load_connector_check(tmp_path / "nope.json") is None
    assert run_checks(None, None, [], [], now=NOW)[0].found == "not checked (never)"
    old = ConnectorCheck(checked_at=datetime(2026, 12, 14, tzinfo=timezone.utc))
    assert run_checks(old, None, [], [], now=NOW)[0].state is State.TODO


def test_recordings_and_settings_ok(tmp_path):
    check = load_connector_check(write(tmp_path, search_meetings={"meetings": [
        {"id": "m1", "start": "2026-12-15T05:30:00Z"}]}))
    got = states(run_checks(check, Profile("pm@ideas2it.com", "2026-12-16"), [], [], now=NOW))
    assert got["Calls recorded"] is State.OK and got["Notetaker settings"] is State.OK


def test_next_calls_skip_past_and_sort(tmp_path):
    check = load_connector_check(write(tmp_path, upcoming={"events": [
        {"title": "Later", "start": "2026-12-16T12:00:00Z"},
        {"title": "Soon", "start": "2026-12-16T10:30:00Z"},
        {"title": "Done", "start": "2026-12-16T08:00:00Z"},
        {"title": 5, "start": "bad"}]}))
    assert [t for t, _ in next_calls(check, now=NOW)] == ["Soon", "Later"]
    assert check.calendar_connected is True     # events imply a calendar


@pytest.mark.parametrize("text", ["{", '{"checked_at": 5}', '{"checked_at": "yesterday"}',
                                  '{"checked_at": "2026-12-16T09:00:00"}'])
def test_bad_check_file(tmp_path, text):
    path = tmp_path / "c.json"
    path.write_text(text)
    with pytest.raises(RawInputError):
        load_connector_check(path)


def test_status_cli_orders_todo_first(tmp_path, capsys):
    # The CLI uses the real clock, so the check must be fresh.
    fresh = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    path = write(tmp_path, checked_at=fresh)
    assert main(["status", "--connector", str(path), "--data-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    steps = out.split("What to do next:")[1]
    assert steps.index("Notetaker settings") < steps.index("Calls recorded")
