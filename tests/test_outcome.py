"""Internal call outcomes: every item needs a verbatim quote; problems reported at once."""

import json
from datetime import datetime, timezone

import pytest

from csa.__main__ import main
from csa.analysis.outcome import analyse_outcome
from csa.analysis.sentiment import FindingsError
from csa.errors import CSAError
from csa.models import Meeting, OutcomeKind, Side, TranscriptStatus, TranscriptTurn
from csa.store import MeetingStore, OutcomeStore, SaveResult

NOW = datetime(2026, 12, 17, tzinfo=timezone.utc)


def internal_call(status=TranscriptStatus.READY) -> Meeting:
    turns = [
        TranscriptTurn("Vik Rao", "QA is done locally, we can deploy once we get approval.", Side.IDEAS2IT),
        TranscriptTurn("Asha Pillai", "Let us schedule a review tomorrow with the whole team.", Side.IDEAS2IT),
        TranscriptTurn("Sam Iyer", "No reply from the client on the follow up mail yet.", Side.IDEAS2IT),
        TranscriptTurn("Asha Pillai", "Skill or agent, we still have not decided which way to go.", Side.IDEAS2IT),
    ]
    return Meeting("mtg_int_1", "wispr", "Team status", datetime(2026, 12, 16, 10, 30, tzinfo=timezone.utc),
                   None, status, turns=turns, project_code="DEMO")


def findings(**lists):
    return {"meeting_id": "mtg_int_1", "summary": "Weekly internal status.", **lists}


GOOD = findings(
    decisions=[{"text": "Review with the team tomorrow.",
                "quote": "schedule a review tomorrow with the whole team"}],
    blockers=[{"text": "Deploy waits for approval.", "quote": "we can deploy once we get approval"}],
    open_questions=[{"text": "Skill or agent not decided.", "quote": "we still have not decided which way to go"}],
    actions=[{"text": "Set up the review.", "quote": "Let us schedule a review tomorrow",
              "owner": "Asha Pillai", "due": "2026-12-17"}],
    client_risks=[{"text": "Client silent on follow-up.", "quote": "No reply from the client"}],
)


def test_builds_items_with_speaker_and_date():
    out = analyse_outcome(internal_call(), GOOD, now=NOW)
    assert [i.kind for i in out.items] == list(OutcomeKind)
    action = out.of(OutcomeKind.ACTION)[0]
    assert (action.owner, action.due, action.speaker, action.date) == (
        "Asha Pillai", "2026-12-17", "Asha Pillai", "2026-12-16")
    assert out.of(OutcomeKind.CLIENT_RISK)[0].speaker == "Sam Iyer"
    assert out.summary == "Weekly internal status." and out.project_code == "DEMO"


def test_empty_lists_are_fine():
    assert analyse_outcome(internal_call(), findings(), now=NOW).items == []


def test_every_problem_is_reported_at_once():
    bad = {"meeting_id": "other", "decisions": [{"text": "x", "quote": "words that were never said"}],
           "blockers": "none", "actions": [{"text": "y", "quote": "we can deploy once", "due": "Friday"}],
           "client_risks": [{"text": "z", "quote": "No reply from the client", "owner": "Sam"}],
           "extra": []}
    with pytest.raises(FindingsError) as exc:
        analyse_outcome(internal_call(), bad, now=NOW)
    text = "\n".join(exc.value.problems)
    for expected in ('"meeting_id" must be', '"summary" is missing', "not in the call",
                     '"blockers" must be a list', "due must be a date", "for actions only",
                     "unknown keys"):
        assert expected in text


def test_quote_word_limits():
    with pytest.raises(FindingsError, match="3 to 60 words"):
        analyse_outcome(internal_call(), findings(decisions=[{"text": "x", "quote": "QA is"}]), now=NOW)


def test_needs_a_final_transcript():
    with pytest.raises(CSAError, match="no final transcript"):
        analyse_outcome(internal_call(TranscriptStatus.PROCESSING), GOOD, now=NOW)


def test_save_twice_is_unchanged(tmp_path):
    store = OutcomeStore(tmp_path)
    assert store.save(analyse_outcome(internal_call(), GOOD, now=NOW)) is SaveResult.CREATED
    again = analyse_outcome(internal_call(), GOOD, now=datetime(2026, 12, 18, tzinfo=timezone.utc))
    assert store.save(again) is SaveResult.UNCHANGED
    assert store.exists("wispr", "mtg_int_1") and len(store.load_all()) == 1


def test_cli_outcome(tmp_path, capsys):
    MeetingStore(tmp_path).save(internal_call())
    path = tmp_path / "f.json"
    path.write_text(json.dumps(GOOD))
    assert main(["outcome", "mtg_int_1", str(path), "--data-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Blockers (1)" in out and "[Asha Pillai, due 2026-12-17]" in out
