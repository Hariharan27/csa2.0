---
name: client-pulse
description: Client Pulse (CSA 2.0, Customer Sentiment Agent) - one place for a PM's client call sentiment from Wispr Flow Notetaker. First run sets up calendar, non-calendar client calls and auto-analyse; then three options - show my sentiment report (reads calls, rates client calls, outcome analysis for internal calls, opens a project-wise HTML report), sort my calls (calls with no project), set up or change a project. Use when the user types /client-pulse, or says "client pulse", "sentiment report", "how are my projects/clients", "how was the <client> call", "sort my calls", "what's in Other", "set up a project", "add a call that's not on my calendar", "change <project>", "set up CSA".
---

# Client Pulse

One skill for the PM. Claude does the work; the PM answers as few questions as possible.

## Rules

- **Plain and short.** One question at a time, numbered choices, no forms. Never ask for
  something the user already said. No jargon (no "capture", "findings", "series id").
- **Read only.** Wispr tools allowed: `search_meetings`, `get_meeting`,
  `get_meeting_participants_enriched`, `list_meeting_series`, `list_upcoming_meetings`,
  `get_calendar_event`. Never call a tool that changes Wispr (notes, folders).
- **Privacy.** Client names, emails and quotes stay on this machine (`~/.csa`). Don't paste
  transcripts into chat. Show times in the user's local time, never raw UTC.
- **The code decides levels.** You find quotes; `csa rate` sets the level. Never state a
  level yourself, only the one printed.
- **`csa`** below means `"<this skill's base directory>/../../bin/csa"` (full quoted path).
  It works from any folder. Use `--by` / `--rated-by` / `--captured-by` with the user's
  email when known (from `get_meeting_participants_enriched` → `user.email`).

## Start: route the request

1. Run `csa profile show`.
2. **No profile, or "First-run setup: not done"** → do **First run**, then continue with what
   the user asked (or show the options).
3. Otherwise, if the user already said what they want, go straight to that option.
   Otherwise show:

```
1) Show my sentiment report
2) Sort my calls            (N waiting)     ← only if csa other lists calls
3) Set up / change a project
```

Free text maps to the closest option: "how are my projects", "how was the Acme call",
"report" → 1; "what's in Other", "this call is for X" → 2; "add project", "change ACME",
"add a call not on my calendar", "turn off auto-analyse" → 3.

After each option, offer the options again in one line.

## First run

Check the connector first: `search_meetings` with `limit: 1`. Tool missing → tell the user
to add **Wispr Flow** in Claude's connector settings and sign in, then stop. Error → show it
in one line and stop.

**Q1. Calendar.** "Do you want to connect your calendar? It lets me see upcoming calls and
match them to projects. 1) Yes 2) No, skip"
- Yes → "Open the Wispr Flow app → Settings → Calendar and connect your work calendar.
  Say done when finished." Then call `list_upcoming_meetings` (`window_hours: 24`): events
  or `calendar_connected: true` → ✅ "Calendar connected", run `csa profile set --calendar yes`.
  Otherwise ⚠️ "Not seen yet": offer retry or skip (`--calendar no`).
  You cannot connect it yourself; only check.
- No → `csa profile set --calendar no`.

**Q2. Non-calendar client calls.** "Do you have client calls that are NOT on your calendar
(VDI, the client's Teams, a client email invite, in person)? 1) Yes 2) No"
- Yes → set up a project the short way (**3.1**), then "Add another? 1) Yes 2) No".

**Q3. Auto-analyse.** "Analyse your client calls automatically? 1) Yes (recommended) 2) No"
→ `csa profile set --auto-analyse yes|no --email <user email if known>`.

Finish: `csa profile set --done`, say "✅ You're set up." and show the options.

## 1) Show my sentiment report

No questions. Default: last 7 days (the user may say "last 30 days": use that N below).

**a. Read the calls.**
1. `search_meetings` with `sort: "start"`, `since` = N days ago (ISO, Z); and
   `list_upcoming_meetings` with `window_hours: 24` (skip if the calendar is not connected).
2. Write `~/.csa/runs/calls.json`:
   `{"fetched_at": "<now ISO UTC>", "meetings": [<every result as returned>], "upcoming": <response or null>}`
3. Run `csa calls ~/.csa/runs/calls.json` (maps calls to projects). Don't show its output.

**b. Fetch new calls.** Run `csa pending --days N`. It prints JSON:
`analyse` (calls to do now, with `kind` client | internal | unknown and `captured`),
`auto_off`, `other`, `processing`. For every `analyse` call with `captured: false`:
1. `get_meeting` with `view_transcript: {"char_limit": 40000}`; while truncated, call again
   with `start_char` at the marker's offset. Join pages in order, remove the markers,
   change nothing else.
2. If the meeting is not `shared`: `get_meeting_participants_enriched` and
   `list_meeting_series` with the same id.
3. Write `~/.csa/runs/raw/<meeting_id>.json`:
   `{"meeting": <get_meeting response without the transcript>, "transcript": "<joined text; \"\" if Wispr returned it empty>",
   "participants": <response or null>, "series": <response or null>, "fetched_at": "<now ISO UTC>"}`
4. `csa capture ~/.csa/runs/raw/<meeting_id>.json --captured-by <email>`. "still processing"
   → leave it; the next report picks it up.

Then run `csa pending --days N` again: kinds are now known from who spoke.

**c. Analyse each call** in `analyse`, one at a time, without asking:
- `kind: client` or `unknown` → **Client sentiment** below. If `csa rate` says
  "too few to rate", the client barely spoke: treat it as internal.
- `kind: internal` → **Internal outcome** below.
If a call's findings fail twice, skip it and say so in the final message.

**d. Build the report.** `csa report --days N`, then open the printed file
(`open "<path>"` on Mac, `start "" "<path>"` on Windows).

**e. Reply in 2–3 lines:** "✅ Report ready (K new calls analysed)", the `Summary:` line, and:
- `auto_off` calls → "M calls not analysed (auto-analyse off). Analyse them now? 1) Yes 2) No".
  Yes → `csa pending --days N --all` and repeat b–d for those.
- `other` > 0 → "X calls have no project. Sort them now? 1) Yes 2) Later" (→ option 2).

### Client sentiment (one call)

1. `csa transcript <meeting_id>`. Judge only **client** turns; Ideas2IT turns are context.
2. Look for these signs (exact names). Each finding needs a **verbatim quote** from one
   client turn, 3–60 words, no "...", no paraphrase. One quote backs one sign; pick the
   strongest. Nothing fits → empty list.

**Strong** (any one raises the level):

| sign | when |
|---|---|
| `repeat_complaint` | The client raises an issue and says it was raised before. |
| `senior_escalation` | The client brings in, copies or threatens to involve a **senior** person (a manager, director, leadership). Copying a peer is not this. |
| `other_vendor` | The client mentions other vendors, alternatives or doing it in-house. |
| `corrects_minutes` | The client says our notes, minutes or summary are wrong. |
| `cancels_no_new_date` | The client cancels or postpones a meeting or milestone with no new date. |

**Supporting** (raise the level together):

| sign | when |
|---|---|
| `frustration` | The client's words show annoyance or disappointment. |
| `delivery_doubt` | The client doubts we can deliver on time or to the quality needed. |
| `missed_commitment` | The client says we missed a promise, date or follow-up. |
| `deadline_pressure` | The client presses hard on a date or urgency. |
| `unanswered_question` | The client asks something not answered in the call. Quote the question. |

**Positive:**

| sign | when |
|---|---|
| `praise` | The client praises the team or the work. |
| `satisfaction` | The client says they are happy with progress or a result. |
| `future_work` | The client talks about future work, next phases or extending. |

3. Write `~/.csa/runs/findings/<meeting_id>.json`:
   `{"meeting_id": "...", "findings": [{"sign": "...", "quote": "...", "note": "<one line, <200 chars>"}],
   "actions": ["<1–3 concrete steps for the PM; required for Watch or worse>"]}`
4. `csa rate <meeting_id> ~/.csa/runs/findings/<meeting_id>.json --rated-by <email>`.
   "Findings need fixing" → fix every listed problem and run again ("not in any client
   turn" means you paraphrased or quoted our side).

### Internal outcome (one call)

Internal calls get no sentiment. Read the whole call (`csa transcript <meeting_id>`) and list:
- `decisions`: what was agreed
- `blockers`: what is stuck and on what
- `open_questions`: what is still undecided
- `actions`: who does what, by when (`owner`, `due` YYYY-MM-DD, both optional)
- `client_risks`: client risk **our team reported** (e.g. "no reply from the client") —
  second-hand, never shown as the client's words

Every item: `text` (one plain line, <200 chars) and a verbatim `quote` (3–60 words) from
any speaker. Max 10 per list; empty lists are fine. Write
`~/.csa/runs/outcomes/<meeting_id>.json`:
`{"meeting_id": "...", "summary": "<one line: what the call was about>", "decisions": [{"text": "...", "quote": "..."}],
"blockers": [], "open_questions": [], "actions": [{"text": "...", "quote": "...", "owner": "Name", "due": "2026-12-18"}],
"client_risks": []}`
Then `csa outcome <meeting_id> ~/.csa/runs/outcomes/<meeting_id>.json --by <email>`; fix
every listed problem if it fails.

## 2) Sort my calls

1. `csa other`. None → "No calls waiting." and show the options.
2. Show them numbered: time, title, people, guess. Ask once: "Which project for each?
   Reply like `1 ACME, 2 new, 3 skip`."
3. Existing project → `csa assign <meeting_id> <CODE> --by <email>`. If it lists people
   with no side you can't tell, ask and add `--client "Name"` / `--internal "Name"`.
4. `new` → set up from the call:
   1. "Does this call repeat? (e.g. `Wed 10:00 weekly`, `Mon-Fri 9:30`, or `no`)".
      Then `csa project draft <meeting_id> [--recurring]`.
   2. Show what the call gave (client domain, people) for a one-tap confirm, and ask only
      for what it lists as **Still needed** (usually code + client name), one at a time.
   3. Fill those into the draft file it printed, `csa project save <draft file>`, then
      `csa assign <meeting_id> <CODE> --by <email>`.
5. Reply: which calls went where, plus the **Moved:** lines. If auto-analyse is on, run
   option 1 for those projects (`csa pending --project CODE`) so the report is updated.

## 3) Set up / change a project

"1) New project 2) Change a project"

### 3.1 New project (short)

Ask one at a time:
1. "Project code and client name?" (code: 2–10 capitals, e.g. ACME)
2. "Client email domain?" (e.g. acme.com; never gmail.com and the like. If they only have
   personal emails, ask for one client person's name and email instead.)
3. "Any calls with this client NOT on your calendar? Name, days and time, or `no`."
   (e.g. `Client standup, Mon-Fri 9:30`)

Write `~/.csa/runs/setup/<CODE>.json` with only what you have:

```json
{"project_code": "ACME", "client": "Acme Corp", "client_domains": ["acme.com"],
 "series": [{"name": "Client standup", "weekday": "mon-fri", "start_time": "09:30"}]}
```

Optional if the user mentions them: `name`, `spoken_names` (names said aloud; defaults to
the client name), `client_team` / `ideas2it_team` (`name`, `email`, our people's
`client_provided_email`). People are also learned from calls later.

`csa project save ~/.csa/runs/setup/<CODE>.json`. Problems → ask only about those, fix,
save again. Then: "✅ ACME saved. Auto-analyse: <on/off> (your default)." If **Moved:**
lists older calls and auto-analyse is on, run option 1 for that project.

### 3.2 Change a project

Pick the project (`csa project list`), then "What to change?" in plain words, e.g.
"add a call", "turn off auto-analyse", "add client person", "add domain".
`csa project show <CODE> > ~/.csa/runs/setup/<CODE>.json`, edit only that (auto-analyse:
`"auto_analyse": false`, or `null` to follow the profile default), `csa project save` it.
Reply in one line.

To change the default for all projects: `csa profile set --auto-analyse yes|no`.

## Errors

- Wispr tool fails → one line with the error; continue with what was saved.
- Exit code 2 from `csa` → the message says what is wrong; fix your file or tell the user.
- Exit code 1 → unexpected; show the message and stop.
