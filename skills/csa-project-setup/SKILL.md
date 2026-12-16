---
name: csa-project-setup
description: Setup for the Customer Sentiment Agent (CSA 2.0) - check that Wispr and CSA are ready, set up a project (team, client team, client-provided emails, client domains, recurring calls) from scratch or from a call, sort calls in Other into a project, and optionally tag a call that is starting now. Use when the user says "set up CSA", "check my CSA setup", "set up a new project", "what's in Other", "this call is for <project>", "new project from this call", "starting the <client> call now", or wants to change a project's team or recurring calls.
---

# CSA: Project setup and call tagging

Phase 1, step 3. Lets calls with **no Ideas2IT calendar invite** (VDI, client-provided
email, ad hoc link, in person) be captured and grouped correctly.

## Rules

- Setup is a chat. Ask **only for what is missing**, all in one round, in plain words.
  Never ask for something the user already told you.
- Client names and emails stay on this machine under `data/` (git-ignored). Never paste
  them anywhere else.
- **Tagging does not start a recording.** The Wispr connector has no record tool. Always
  remind the PM to press record in Wispr if it did not start.
- **`csa` below** is the CSA command: `"<this skill's base directory>/../../bin/csa"`
  (use the full quoted path). It works from any folder. CSA keeps its files in `~/.csa`.

## A. Setup check ("set up CSA", "check my CSA setup", "is CSA ready?")

Like a usage screen: show the PM what is ready and guide them on what is missing.

1. Make two read-only Wispr calls:
   - `search_meetings` with `limit: 1`, `sort: "start"`
   - `list_upcoming_meetings` with `window_hours: 24`
   If a tool is missing or fails, keep its response as `null` and put the message in `error`.
2. Save the responses as they came back to `~/.csa/runs/setup/connector-check.json`:
   `{"checked_at": "<now, ISO UTC>", "search_meetings": ..., "upcoming": ..., "error": null}`
3. Run `csa status` and show the checklist as it prints.
4. Walk the PM through **What to do next**, one item at a time, in plain words:
   - Wispr connector not working: explain how to add it in Claude's connector settings.
   - Calendar not connected: ask them to connect it in the Wispr Flow app.
   - Notetaker settings: list the 4 settings, ask them to say yes when done, then run
     `csa profile confirm-wispr --email <their email>`.
   - No calls recorded: tell them to check that Wispr records their next call.
   - No project: go to B.
5. If **Next calls** lists a call with no client invite (VDI, client email, in person),
   offer to tag it now (D, optional), with `--at` set to its start time.
6. After fixing anything, repeat from step 1 so the list shows the new state.

## B. Set up a new project ("set up a new project")

1. Ask, in one message, for whatever the user has not already given:
   - project code (2 to 10 capitals, e.g. SAMP), project name, client company
   - stage (e.g. discovery, build, UAT, support) and start date
   - PM email, tech lead emails
   - **names people say aloud** for the project (e.g. "Sample Co", "the portal")
   - **Ideas2IT team**: name, role, Ideas2IT email, and any **client-provided email**
     (e.g. hari@sampleco.com). Explain why: without it, Wispr thinks our person is the client.
   - **client team**: name, role, email, and type: main contact, decision maker,
     day-to-day, or other
   - client email domains (e.g. sampleco.com). Never gmail.com, outlook.com and the like.
   - **recurring calls**: name, weekday, start time (e.g. Sprint review, Tuesday 11:00)
   - capture choice: **all client calls**, **only the listed recurring calls**, or
     **only calls I pick** (`all_client_calls`, `listed_series`, `manual`)
   - optional: does the PM have the client's calendar? are MoMs sent? any quiet periods
     (holiday freezes)?
2. Write `~/.csa/runs/setup/<CODE>.json` in this shape:

```json
{
  "project_code": "SAMP", "name": "Sample Co portal", "client": "Sample Co",
  "stage": "build", "start_date": "2026-10-01",
  "pm": "priya@ideas2it.com", "tech_leads": ["sam@ideas2it.com"],
  "spoken_names": ["Sample Co", "the portal"],
  "client_domains": ["sampleco.com"],
  "ideas2it_team": [
    {"name": "Priya Nair", "role": "PM", "email": "priya@ideas2it.com",
     "client_provided_email": "priya.nair@sampleco.com"}
  ],
  "client_team": [
    {"name": "Dana Smith", "role": "Product owner", "email": "dana@sampleco.com",
     "type": "decision_maker"}
  ],
  "series": [
    {"name": "Sprint review", "weekday": "tue", "start_time": "11:00",
     "spoken_names": ["sprint review"]}
  ],
  "capture": "all_client_calls",
  "calendar_access": false, "mom_expected": true,
  "quiet_periods": [{"start": "2026-12-24", "end": "2027-01-01", "reason": "Holiday freeze"}]
}
```

   Times are local (the PM's time zone) unless a series gives `"tz"`.
3. Run `csa project save ~/.csa/runs/setup/<CODE>.json`.
   - "Project setup needs fixing": ask the user only about the listed problems, fix the
     file, save again.
   - Warnings about shared spoken names: tell the user that name won't be used to group
     calls, and suggest a more specific one.
4. Tell the user it is saved and that the **delivery manager** should check it:
   `csa project check <CODE> --by <delivery manager email>`.
5. Suggest a 2-minute internal **test call**: record it in Wispr, saying the
   project name in the first line, then say "list my calls".

**Changing a project:** `csa project show <CODE> > ~/.csa/runs/setup/<CODE>.json`,
edit only what the user asked, then save again.

## C. Sort calls in Other (main way to map calls)

Calls that CSA cannot map wait in Other. Nothing is lost.

1. Run `csa other` and show the list (time, title, people, guess).
2. Ask, once, for all of them: "For each call: a project code, **new** for a new project,
   or **skip**." Accept short replies such as "1 SAMP, 2 new, 3 skip".
3. **Existing project:** run
   `csa assign <meeting_id> <CODE> --by <their email>`
   (add `--series <series_id>` if they named the recurring call; otherwise CSA picks it by
   day and time). If people are listed with no email and you can't tell the side, ask and
   add `--client "Name"` / `--internal "Name"`.
4. **New project from the call:**
   1. Ask: "Does this call repeat every week?" Then run
      `csa project draft <meeting_id> [--recurring]`.
   2. Show what was filled (client domain, client people, our people, recurring time) and
      ask, in one message, only for **Still needed** plus anyone under
      "not sure which side". Offer to add roles or a client main contact.
   3. Fill those into the draft file it printed (keep everything else), then run
      `csa project save <draft file>`. Fix any listed problems with the user.
   4. Run `csa assign <meeting_id> <CODE> --by <their email>`.
5. Report in a few lines: which calls went where, and the **Moved:** lines (other calls
   that now match automatically). Say similar calls will map themselves next time.

## D. Tag a call before it starts (optional)

Only needed if the PM wants a call with **no invite** (VDI, client email, in person)
filed before it ends. If they skip it, the call goes to Other and they sort it after (C).

When the user says something like "starting the Sample Co sprint review now":

1. Find the project code (`csa project list` if unsure).
2. If they didn't name the recurring call, show the project's series and ask which, or
   "one-off". Don't ask if only one fits what they said.
3. Run `csa tag <CODE> --series <series_id>` (leave out `--series` for a
   one-off; add `--at "<YYYY-MM-DDTHH:MM>"` if the call started earlier, local time).
4. Reply in two lines: what was tagged, and **"This does not start recording; press
   record in Wispr if it hasn't started."**

## How grouping works (for questions)

First match wins: tag → #CODE in Wispr notes → project name in the call title →
project name said by our side in the first 3 minutes → invite attendees from setup →
learned rules → shared client speakers with recent calls → **Other**. Saving a project
or sorting a call re-maps the other calls. A call the PM sorted by hand never changes.
