"""Errors raised by CSA. Each carries a message that is safe to show the user."""


class CSAError(Exception):
    """Base class for all CSA errors."""


class SourceSchemaError(CSAError):
    """A source returned data that does not match what we expect."""

    def __init__(self, source: str, problem: str, meeting_id: str | None = None):
        self.source = source
        self.problem = problem
        self.meeting_id = meeting_id
        where = f" (meeting {meeting_id})" if meeting_id else ""
        super().__init__(f"{source} response is not as expected{where}: {problem}")


class RawInputError(CSAError):
    """The raw capture file written by the skill is missing or malformed."""
