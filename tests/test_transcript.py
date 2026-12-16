from csa.sources.transcript import parse_turns, speakers_in_order


def test_plain_speaker_lines():
    turns = parse_turns("Alice: Hello there.\nBob: Hi Alice.")
    assert [(t.speaker, t.text) for t in turns] == [("Alice", "Hello there."), ("Bob", "Hi Alice.")]
    assert turns[0].timestamp is None


def test_bracketed_and_bare_timestamps():
    turns = parse_turns("[00:01:02] Alice: One.\n00:02 - Bob: Two.")
    assert [(t.timestamp, t.speaker) for t in turns] == [("00:01:02", "Alice"), ("00:02", "Bob")]


def test_wrapped_line_joins_previous_turn():
    turns = parse_turns("Alice: First part\nsecond part.")
    assert len(turns) == 1
    assert turns[0].text == "First part second part."


def test_time_inside_text_is_not_a_speaker():
    turns = parse_turns("Alice: Let's meet at 10:30 tomorrow.")
    assert len(turns) == 1
    assert turns[0].text == "Let's meet at 10:30 tomorrow."


def test_text_before_first_speaker_is_dropped_not_misread():
    assert parse_turns("no speaker here\nstill none") == []


def test_blank_lines_ignored_and_order_of_speakers():
    turns = parse_turns("\nB: x\n\nA: y\nB: z\n")
    assert speakers_in_order(turns) == ["B", "A"]


def test_url_line_does_not_start_turn():
    turns = parse_turns("Alice: see link\nhttps://example.invalid/x")
    assert len(turns) == 1
    assert turns[0].text.endswith("https://example.invalid/x")
