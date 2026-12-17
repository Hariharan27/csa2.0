"""Field names in Wispr Flow connector responses.

The only place that knows Wispr's key names. If Wispr renames a field, change it here.

VERIFIED is False until the names below are checked against a real get_meeting,
search_meetings and get_meeting_participants_enriched response. Until then each
logical field lists the names the connector's documentation implies, first match wins.
Once verified, cut each tuple down to the one real name and set VERIFIED = True.
"""

VERIFIED = False

MEETING = {
    "meeting_id": ("id", "meeting_id"),
    "title": ("title", "name"),
    "start": ("start", "start_time", "started_at", "start_at"),
    "end": ("end", "end_time", "ended_at", "end_at"),
    "summary": ("summary",),
    "content": ("content", "notes"),
    "has_transcript": ("has_transcript",),
    "finalized": ("finalized",),     # false while Wispr is still processing (seen 2026-12-17)
    "share_link": ("share_link",),
    "shared": ("shared",),
    "owner": ("owner",),
}

OWNER = {"name": ("name",)}

PARTICIPANTS_RESPONSE = {
    "participants": ("participants",),
    "user": ("user",),
}

PARTICIPANT = {
    "name": ("name", "display_name"),
    "contact_id": ("contact_id",),
    "emails": ("emails",),
    "spoke": ("spoke", "spoke_in_meeting", "has_spoken"),
    "role": ("role",),
    "relationship": ("relationship",),
}

# Wispr relationship values (documented): self | colleague | external | unknown.
RELATIONSHIP_INTERNAL = frozenset({"self", "colleague"})
RELATIONSHIP_EXTERNAL = frozenset({"external"})

# Connector health check (search_meetings and list_upcoming_meetings responses).
# Seen in real responses on 2026-12-16.
SEARCH_RESPONSE = {"meetings": ("meetings",)}
UPCOMING_RESPONSE = {
    "events": ("events",),
    "calendar_connected": ("calendar_connected",),
}
EVENT = {
    "title": ("title",),
    "start": ("start",),
    "conference_url": ("conference_url",),
}

# One result of search_meetings (a call list entry; no transcript). Seen 2026-12-16:
# attendees is a list of plain names; get_meeting gives no emails either. Emails come
# only from get_meeting_participants_enriched (owned meetings).
SEARCH_ITEM = {
    "attendees": ("attendees", "participants"),
}
ATTENDEE = {
    "name": ("name", "display_name"),
    "email": ("email", "emails"),
}
ATTENDEE_MORE_PREFIX = "...("   # "...(10 more attendees, use get_meeting ...)..."
# list_upcoming_meetings event id (seen 2026-12-16).
EVENT_ID = ("calendar_id", "id")

# list_meeting_series response (owned meetings only). Seen 2026-12-17:
# {"meeting_id", "recurring": bool, "reason", "meetings": [search_meetings items], ...}.
# A meeting with no recurring calendar series gives recurring false and no meetings.
SERIES_RESPONSE = {
    "recurring": ("recurring",),
    "meetings": ("meetings",),
}
