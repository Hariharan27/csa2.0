"""Split a plaintext transcript into speaker turns.

Source-neutral: works on any "Speaker: text" transcript, with or without a leading
timestamp such as "[00:03:12]" or "00:03:12". Lines that do not start a new turn are
joined to the turn before them, so wrapped lines are kept.
"""

from __future__ import annotations

import re

from csa.models import TranscriptTurn

# Optional timestamp, then a speaker label of 1 to 60 characters, then ": text".
# The speaker must start with a letter and may not contain ":" so that times
# inside the text ("at 10:30") do not look like speakers.
_TURN = re.compile(
    r"^\s*(?:\[?(?P<ts>\d{1,2}:\d{2}(?::\d{2})?)\]?\s*[-–]?\s*)?"
    r"(?P<speaker>[A-Za-z][^:\n]{0,59}?)\s*:\s+(?P<text>\S.*)$"
)


def parse_turns(text: str) -> list[TranscriptTurn]:
    turns: list[TranscriptTurn] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _TURN.match(line)
        if match:
            speaker = " ".join(match["speaker"].split())
            content = match["text"].strip()
            if turns and turns[-1].speaker == speaker and turns[-1].timestamp == match["ts"]:
                turns[-1].text += " " + content
            else:
                turns.append(TranscriptTurn(speaker=speaker, text=content, timestamp=match["ts"]))
        elif turns:
            turns[-1].text += " " + line
    return turns


def speakers_in_order(turns: list[TranscriptTurn]) -> list[str]:
    seen: dict[str, None] = {}
    for turn in turns:
        seen.setdefault(turn.speaker, None)
    return list(seen)
