import copy
import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from csa.__main__ import main
from csa.analysis.sentiment import FindingsError, load_findings, rate_meeting
from csa.config import Settings
from csa.errors import CSAError
from csa.models import Confidence, Meeting, RatingLevel, Side, TranscriptStatus
from csa.sources import wispr
from csa.store import MeetingStore, RatingStore, SaveResult

FIXTURES = Path(__file__).parent / "fixtures"
SETTINGS = Settings(internal_domains=("ideas2it.com",), display_tz="UTC",
                    processing_grace_minutes=120, data_dir=Path("unused"))
NOW = datetime(2026, 12, 16, tzinfo=timezone.utc)


@pytest.fixture
def meeting() -> Meeting:
    raw = wispr.load_raw(FIXTURES / "meeting_ready.json")
    return wispr.parse_meeting(raw, SETTINGS, overrides={"Sam": Side.IDEAS2IT}, now=NOW)


def findings(*items, actions=("Share the login fix plan with Dana by Friday.",)):
    return {"meeting_id": "mtg_test_001",
            "findings": [{"sign": s, "quote": q, "note": "note"} for s, q in items],
            "actions": list(actions)}


REPEAT = ("repeat_complaint", "the login delay is back again")
RAISED = ("frustration", "We raised this two weeks ago")


def test_rates_and_builds_dated_reasons(meeting):
    r = rate_meeting(meeting, findings(REPEAT), now=NOW)
    assert r.level is RatingLevel.CONCERNED
    assert r.confidence is Confidence.LOW          # 22 client words < 50
    reason = r.reasons[0]
    assert (reason.speaker, reason.date, reason.timestamp) == ("Dana Smith", "2026-12-15", "00:00:20")
    assert reason.weight == "strong"
    assert r.week == "2026-W51" and r.rules_version == "1"
    assert "22 client words" in r.coverage


def test_quote_across_wrapped_line_matches(meeting):
    # "back again." and "We raised..." were on two lines in the raw transcript.
    r = rate_meeting(meeting, findings(("frustration", "back again. We raised this")), now=NOW)
    assert r.level is RatingLevel.WATCH


def test_curly_quotes_and_case_are_normalized(meeting):
    r = rate_meeting(meeting, findings(("frustration", "THE LOGIN DELAY is back again")), now=NOW)
    assert r.reasons[0].speaker == "Dana Smith"


def test_quote_from_ideas2it_side_is_rejected(meeting):
    with pytest.raises(FindingsError, match="from Priya Nair \\(ideas2it\\), not the client"):
        rate_meeting(meeting, findings(("frustration", "We will share a fix plan")), now=NOW)


def test_paraphrase_is_rejected(meeting):
    with pytest.raises(FindingsError, match="not in any client turn"):
        rate_meeting(meeting, findings(("frustration", "the login is slow again")), now=NOW)


def test_all_problems_reported_together(meeting):
    data = findings(("nonsense", "the login delay is back again"), ("frustration", "too short"))
    data["meeting_id"] = "wrong"
    with pytest.raises(FindingsError) as err:
        rate_meeting(meeting, data, now=NOW)
    text = str(err.value)
    assert "meeting_id" in text and "unknown sign 'nonsense'" in text and "got 2" in text


def test_watch_or_worse_needs_actions(meeting):
    with pytest.raises(FindingsError, match="give 1 to 3 actions"):
        rate_meeting(meeting, findings(RAISED, actions=()), now=NOW)


def test_no_warning_needs_no_actions(meeting):
    r = rate_meeting(meeting, findings(actions=()), now=NOW)
    assert r.level is RatingLevel.NO_WARNING and r.reasons == [] and r.actions == []


def test_too_many_actions(meeting):
    with pytest.raises(FindingsError, match="at most 3"):
        rate_meeting(meeting, findings(REPEAT, actions=("a", "b", "c", "d")), now=NOW)


def test_exact_duplicate_finding_kept_once(meeting):
    r = rate_meeting(meeting, findings(REPEAT, REPEAT), now=NOW)
    assert len(r.reasons) == 1


def test_reasons_ordered_strong_first(meeting):
    r = rate_meeting(meeting, findings(RAISED, REPEAT), now=NOW)
    assert [x.weight for x in r.reasons] == ["strong", "supporting"]


def test_same_input_same_rating(meeting):
    a = rate_meeting(copy.deepcopy(meeting), findings(REPEAT, RAISED), now=NOW)
    b = rate_meeting(copy.deepcopy(meeting), findings(REPEAT, RAISED), now=NOW)
    assert a.content_key() == b.content_key()


def test_too_few_client_words(meeting):
    meeting.turns = [t for t in meeting.turns if t.side is not Side.CLIENT]
    with pytest.raises(CSAError, match="too few to rate"):
        rate_meeting(meeting, findings(), now=NOW)


def test_needs_final_transcript(meeting):
    meeting.transcript_status = TranscriptStatus.PROCESSING
    with pytest.raises(CSAError, match="no final transcript"):
        rate_meeting(meeting, findings(), now=NOW)


def test_meeting_round_trips_through_store(tmp_path, meeting):
    store = MeetingStore(tmp_path)
    store.save(meeting)
    loaded = store.load("wispr", "mtg_test_001")
    assert loaded.content_key() == meeting.content_key()


def test_load_missing_meeting(tmp_path):
    with pytest.raises(CSAError, match="Capture it first"):
        MeetingStore(tmp_path).load("wispr", "nope")


def test_rating_store_idempotent(tmp_path, meeting):
    store = RatingStore(tmp_path)
    assert store.save(rate_meeting(meeting, findings(REPEAT), now=NOW)) is SaveResult.CREATED
    later = datetime(2026, 12, 17, tzinfo=timezone.utc)
    assert store.save(rate_meeting(meeting, findings(REPEAT), now=later)) is SaveResult.UNCHANGED
    assert store.save(rate_meeting(meeting, findings(REPEAT, RAISED), now=later)) is SaveResult.UPDATED
    saved = json.loads(store.path_for(rate_meeting(meeting, findings(), now=NOW)).read_text())
    assert saved["rated_at"] == "2026-12-16T00:00:00Z"   # first rating time kept


def test_load_findings_errors(tmp_path):
    bad = tmp_path / "f.json"
    bad.write_text("[]")
    with pytest.raises(FindingsError, match="JSON object"):
        load_findings(bad)
    with pytest.raises(CSAError, match="not found"):
        load_findings(tmp_path / "none.json")


def test_cli_transcript_and_rate(tmp_path, capsys):
    raw = str(FIXTURES / "meeting_ready.json")
    assert main(["capture", raw, "--data-dir", str(tmp_path), "--internal", "Sam"]) == 0
    capsys.readouterr()

    assert main(["transcript", "mtg_test_001", "--client-only", "--data-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Dana Smith (client)" in out and "Priya Nair" not in out

    f = tmp_path / "findings.json"
    f.write_text(json.dumps(findings(REPEAT)))
    assert main(["rate", "mtg_test_001", str(f), "--data-dir", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert "Rating:      Concerned" in out and '"the login delay is back again"' in out

    f.write_text(json.dumps(findings(("frustration", "made up words here"))))
    assert main(["rate", "mtg_test_001", str(f), "--data-dir", str(tmp_path)]) == 2
    assert "Findings need fixing" in capsys.readouterr().err
