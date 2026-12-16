---
name: csa-wispr-capture
description: Read client calls recorded by Wispr Flow Notetaker through the Wispr Flow connector, and save each as a clean CSA meeting record with speakers marked client or Ideas2IT. Use when the user asks to check the Wispr connection, list recent Wispr calls, or capture or show a call's transcript for the Customer Sentiment Agent (CSA 2.0).
---

# CSA: Wispr capture

Reads meetings from Wispr Flow and saves them as CSA meeting records. Phase 1, step 1.

## Rules

- **Read only.** Use only these Wispr tools: `search_meetings`, `get_meeting`,
  `get_meeting_participants_enriched`, `list_meeting_series`, `get_calendar_event`.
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

### 2. List recent meetings

Call `search_meetings` with `sort: "start"` and `since` set to 7 days ago (ISO with Z),
unless the user gave a date or a name. Show a short table: local date and time, title,
has transcript (yes/no), shared (yes/no).

### 3. Pick the meeting

Use the one the user named. Otherwise use the most recent meeting with a transcript and
say which one you picked.

### 4. Fetch it

1. Call `get_meeting` with the `meeting_id` and `view_transcript: {"char_limit": 40000}`.
2. If the transcript is truncated, call again with `start_char` set to the exact
   continuation offset in the marker. Repeat until it is not truncated.
3. Join all transcript pages in order. **Remove the truncation markers.** Change nothing
   else in the text.
4. If the meeting is not `shared`, call `get_meeting_participants_enriched` with the
   same `meeting_id`. For shared meetings skip this (it is not supported for them).

### 5. Save the raw capture

Write `~/.csa/runs/raw/<meeting_id>.json` with exactly this shape:

```json
{
  "meeting": <the get_meeting response, as returned, without the transcript text>,
  "transcript": "<joined transcript text, or null if there is none>",
  "participants": <the get_meeting_participants_enriched response, or null>,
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
- "still processing": tell the user to try again later.
- "Project: Other": no setup, tag or rule matched. Offer to sort it now (the
  **csa-project-setup** skill, part D). If no project is set up yet, offer to set one up.
- "Ambiguous": a signal matched two projects. Mention it; the PM may want more specific
  spoken names in setup.

Speakers are marked client or Ideas2IT from the project's People list first (including
client-provided emails), then from Wispr. A call the PM already sorted keeps its project.

### 7. Tell the user

Give the report in a few lines: meeting, time, project and recurring call (and how it
was grouped), transcript status, speakers by side, and anything unknown or in Other.
Mention the saved file path.
