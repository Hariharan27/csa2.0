"""Find a quoted phrase in a call's turns, ignoring case, spacing and curly quotes."""

from __future__ import annotations

import re

from csa.models import TranscriptTurn


def norm(text: str) -> str:
    text = text.replace("\u2019", "'").replace("\u2018", "'")
    text = text.replace("\u201c", '"').replace("\u201d", '"')
    return " ".join(text.split()).casefold()


def strip_edges(text: str) -> str:
    return re.sub(r"^[\s\"'.,;:!?-]+|[\s\"'.,;:!?-]+$", "", text)


def find_turn(quote: str, turns: list[TranscriptTurn]) -> TranscriptTurn | None:
    """The first turn that holds the quote verbatim, else None."""
    needle = norm(strip_edges(quote))
    for turn in turns:
        if needle and needle in norm(turn.text):
            return turn
    return None
