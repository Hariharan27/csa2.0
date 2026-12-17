---
name: csa-wispr-capture
description: List the PM's calls from Wispr Flow Notetaker with each call mapped to its project (unmatched calls go to Other), and capture a call in full with speakers marked client or Ideas2IT. Use when the user says "list my calls", "show my recent calls", asks which project a call belongs to, or wants to capture or see a call's transcript for the Customer Sentiment Agent (CSA 2.0).
---

# CSA: List and capture calls

Lists the PM's calls mapped to projects, and captures a call in full for analysis.

## Rules

- **Read only.** Use only these Wispr tools: `search_meetings`, `get_meeting`,
  `get_meeting_participants_enriched`, `list_meeting_series`, `get_calendar_event`,
  `list_upcoming_meetings`.
  Never call a tool that changes Wispr (`add_to_meeting_notes`, `edit_meeting_notes`,
  `create_folder`, `add_meeting_to_folder`, `add_series_to_folder`,
  `remove_meeting_from_folder`, `rename_folder`, `stop_adding_series_to_folder`).
- Show times in the user's local time, never raw UTC.
- Don't paste full transcripts into chat unless the user asks for one.
- **`csa` below** is the CSA command: `"<this skill's base directory>/../../bin/csa"`
  (use the full quoted path). It works from any folder. CSA keeps its files in `~/.csa`.

## Steps

### 1. Check the connection

Call `search_meetings` with `limit: 1`.

- Tool not available: tell the user the Wispr Flow connector isn't connected and that
  they connect it in Claude's connector settings. Stop.
- Error: show it in one line and stop.
- Empty list: say the connector works but there are no Wispr meetings yet. Stop.

### 2. List my calls ("list my calls", "show my recent calls")

1. Call `search_meetings` with `sort: "start"` and `since` set to 7 days ago (ISO with Z),
   unless the user gave dates.
2. Call `list_upcoming_meetings` with `window_hours: 24`.
3. If `has_more` is true, call again with `cursor` until it is false.
4. Write `~/.csa/runs/calls.json`:
   `{"fetched_at": "<now, ISO UTC>", "meetings": [<every search_meetings result, as returned>],
   "upcoming": <the list_upcoming_meetings response>}`
5. Run `csa calls ~/.csa/runs/calls.json` and show the output as it prints:
   mapped calls, **Other**, and calls coming up.
   - "Ready to capture now": these were still processing when the PM asked before.
     Capture each one now (steps 4 to 6), without asking again.
6. End with one next step:
   - Other has calls: "Want to sort them? For each: put it in a project, or set up a new
     project from it." Then follow the **csa-project-setup** skill, part C.
   - Otherwise: "Want me to analyse one of these calls?"

If the user wants one call in full (transcript, rating), go on to step 3.

### 3. Pick the call to capture

Use the one the user named. Otherwise use the most recent meeting with a transcript and
say which one you picked.

### 4. Fetch it

1. Call `get_meeting` with the `meeting_id` and `view_transcript: {"char_limit": 40000}`.
2. If the transcript is truncated, call again with `start_char` set to the exact
   continuation offset in the marker. Repeat until it is not truncated.
3. Join all transcript pages in order. **Remove the truncation markers.** Change nothing
   else in the text.
4. If the meeting is not `shared`, call `get_meeting_participants_enriched` and
   `list_meeting_series` with the same `meeting_id`. For shared meetings skip both
   (they work only for the PM's own meetings).

### 5. Save the raw capture

Write `~/.csa/runs/raw/<meeting_id>.json` with exactly this shape:

```json
{
  "meeting": <the get_meeting response, as returned, without the transcript text>,
  "transcript": "<joined transcript text, or null if there is none>",
  "participants": <the get_meeting_participants_enriched response, or null>,
  "series": <the list_meeting_series response, or null>,
  "fetched_at": "<now, ISO 8601 UTC ending in Z>"
}
```

### 6. Validate, save and report

```bash
csa capture ~/.csa/runs/raw/<meeting_id>.json
```

Add `--show-transcript` when the user wants the full transcript. Add
`--captured-by <user email>` when known.

- Exit code 2: the message says what is wrong with the data. Fix the raw file if you
  wrote it wrong (for example, a missing transcript); otherwise show the message.
- "Unknown side for: ...": ask the user which of those people are client and which are
  Ideas2IT, then re-run with `--client "Name"` / `--internal "Name"` for each.
- "still processing": tell the user Wispr is still working on it. CSA has marked it,
  and the next "list my calls" offers it again when it is ready.
- "Capture choice": ask the PM in one line: capture this call **once**, **always this
  series**, or **always this client**. Then run
  `csa choose <meeting_id> once|series|client --by <user email>`. "Always this series"
  adds the call as a weekly recurring call if it isn't one yet.
- "by series": another call of the same calendar series is already in that project.
- "Project: Other": no setup, tag or rule matched. Offer to sort it now (the
  **csa-project-setup** skill, part C). If no project is set up yet, offer to set one up.
- "Ambiguous": a signal matched two projects. Mention it; the PM may want more specific
  spoken names in setup.

Speakers are marked client or Ideas2IT from the project's People list first (including
client-provided emails), then from Wispr. A call the PM already sorted keeps its project.

### 7. Tell the user

Give the report in a few lines: meeting, time, project and recurring call (and how it
was grouped), transcript status, speakers by side, and anything unknown or in Other.
Mention the saved file path.
