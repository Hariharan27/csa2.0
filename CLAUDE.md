# CSA 2.0: Customer Sentiment Agent skill

## What we are building

A **Claude skill** that reads client calls from **Wispr Flow Notetaker**, through the
Wispr Flow connector, and tells the PM how the client feels.

The full design is in `docs/`:

- `docs/CSA 2.0 - BRD.pdf`: business requirements (BR-01 to BR-18)
- `docs/CSA 2.0 - Functional Requirements.pdf`: functional requirements (FR-*), tracker
  sheet tabs, NFRs

**Do not build everything in those docs at once.** Work in the phases below. Only build
the current phase. Use the docs as a reference, not as the to-do list.

## Code quality: always production grade

Small scope does not mean prototype quality. Every phase ships as production code.

- **Build to scale to the full BRD.** Phase 1 builds only a small part, but its design must
  let later phases plug in without a rewrite:
  - Keep separate layers: **source** (Wispr now; Gmail, MoM, Calendar later), **analysis**
    (sentiment now; grouping, action items, ratings later) and **output** (chat now;
    Google Sheet tracker and digest later).
  - Use one shared data model for a call or meeting, with fields named as in the FRS
    tracker tabs (`meeting_id`, `project_code`, `series_id`, `summary`, ...). Phase 1 can
    leave some fields empty.
  - Rating levels, strong and supporting signs, and confidence rules sit in one config
    or module, never copied around.
  - Rating level is set by rules in code; the AI only writes the explanation (FR-RAT-01).
    Same inputs must give the same level.
- **Error handling:** a connector being down, an empty transcript, a meeting still
  processing, unknown speakers or rate limits each get a clear message. Never fail silently.
- **Idempotent:** running twice gives the same result and no duplicates (FR-CAP-03).
- **Typed and validated:** validate connector responses before use. Don't trust field
  presence.
- **Tests:** unit tests for every rule and parser, with saved sample transcripts as
  fixtures. Use no real client data in fixtures.
- **Config, not hard-coding:** thresholds, levels and time windows go in config.
- **Security and privacy:** no secrets in code, no full transcripts in logs, read-only
  access (NFR-02, NFR-04).
- **Auditability:** record who and when for every rating and change (NFR-09).
- Clear names, small functions, short docstrings. No dead code or TODO stubs left behind.

## Current phase: Phase 1

### Step 1: Wispr Flow connector only

Goal: prove we can read meetings from Wispr Flow through Claude.

- Connector: **Wispr Flow** (`https://api.wisprflow.ai/connect/mcp`), from the Claude
  connector directory. Each user signs in with their own account (OAuth). Access is
  read-only for us.
- Read tools we use: `search_meetings`, `get_meeting` (with `view_transcript`, paged by
  `start_char`), `get_meeting_participants_enriched` (gives `relationship`: self |
  colleague | external | unknown; owned meetings only), `list_meeting_series`,
  `get_calendar_event`. All write tools (notes, folders) are off limits.
- Wispr key names live only in `csa/sources/wispr_fields.py`. `VERIFIED = False` until
  checked against a real response; then cut each alias list to the one real name.
- The skill should:
  1. Check that the connector responds (`search_meetings`, limit 1). If it doesn't, say
     so and how to connect it.
  2. List recent meetings.
  3. For one meeting, fetch: title, start and end time, speakers, transcript, Wispr
     summary, PM notes.
  4. Skip meetings that are still processing (no final transcript yet).
- Never call write tools such as `add_task`. Read only.

Done when: running the skill shows the last few Wispr meetings and prints one full
transcript with speaker names.

### Step 2: Basic sentiment analysis on one call

Goal: from one Wispr transcript, give a simple client sentiment.

- Input: one meeting from Step 1.
- Split speakers into **client** and **Ideas2IT**. For now, ask the user which speakers
  are client if it isn't clear. No setup sheet yet.
- Output, short:
  - Rating: **No warning / Watch / Concerned / High risk** (same levels as the docs)
  - 2 to 3 reasons, each with a **dated quote** from the client's own words
  - Confidence (low / medium / high), based on how much the client spoke
  - 1 to 3 actions for the PM
- Look for the strong signs from the FRS: the same complaint coming back, a senior
  person brought in, other vendors mentioned, the client correcting our minutes.
- Base the rating on what the client said, not on what the Ideas2IT side said.

How it is built (keep this split):
- Claude finds signs and verbatim client quotes and writes a findings file
  (`skills/csa-call-sentiment/SKILL.md` has the contract).
- `csa/analysis/sentiment.py` rejects any quote that is not the client's exact words,
  reporting every problem at once.
- `csa/analysis/rules.py` is the only place that sets the level and confidence. Signs,
  weights and thresholds live there; bump `RULES_VERSION` on any change. A test keeps the
  skill's sign tables in sync with `rules.SIGNS`.
- One call alone is never High confidence (FR-RAT-05).

Done when: the skill rates one real call, and every reason has a quote. Built and tested
on sample data; real-call run pending.

### Step 3: Project setup and call tagging in the skill

Goal: capture and group calls that have no Ideas2IT calendar invite (VDI, client-provided
email, ad hoc link, in person). Setup is done by chatting with the skill, not in a sheet.
Full user flow: one-pager "CSA 2.0: Call capture and grouping flow"
(https://claude.ai/artifact/B6cUV3DbfSnwkBn6CiwoZ1).

- **First-time check ("set up CSA"):** confirm the Wispr connector responds; remind the
  PM of the Wispr settings (detect any call, start automatically, stop when the call
  ends, consent notice on) and record their confirmation with the date (FR-SET-06).
- **Project setup ("set up a new project"):** ask only for what is missing, in one round
  (FR-SET-01). Store per project:
  - code, name, client, stage, start date, quiet periods, PM, tech leads
  - spoken names (what people say aloud for the project)
  - Ideas2IT team: name, role, Ideas2IT email, **client-provided email**
  - client team: name, role, email, type (main contact, decision maker, day-to-day, other)
  - client email domains (never personal domains such as gmail.com)
  - recurring calls: name, weekday, start time
  - capture choice: this call only, always this series, or always this client
- **Storage:** one JSON file per project under `~/.csa/data/projects/` (outside the repo: it holds
  client names and emails). Validate on load. Field names follow the FRS Config, People
  and Rules tabs so a later phase can sync them to the Google Sheet.
- **"Starting now" tag:** the PM says e.g. "Starting the Sample Co sprint review now".
  Claude shows the project's recurring calls, the PM picks one or "one-off", and Claude
  saves project, series and time. It does **not** start a recording; the Wispr connector
  has no record tool, so the PM presses record in Wispr.
- **Speaker side order** (replaces the Phase 1 order): manual choice → project People
  list, including client-provided emails → Wispr `relationship` → email domain.
- **Grouping order**, first match wins; store the source and confidence on every call:
  1. starting-now tag within 30 minutes of the call's start
  2. `#code` in the PM's Wispr notes, or the project name in the call title
  3. project spoken name said by an Ideas2IT speaker in the first 3 minutes
  4. calendar link: recurring series (another call of the series already in a project,
     from `list_meeting_series`), or attendee domains from setup
  5. learned rules from earlier PM answers (speakers, title, time slot)
  6. similarity to the PM's calls in the last 8 weeks
  7. nothing matches → **Other**
- **List my calls:** calls are mapped from title, time and attendees alone (no
  transcript), stored in a call index, and re-mapped when setup changes. From Other the
  PM puts a call in a project or drafts a new project from it.
- **Still processing:** a capture asked for while Wispr is processing is marked pending;
  the next call listing offers it again once the transcript is ready.
- **Other:** captured anyway. Show Other calls first next time, with the top 2 guesses.
  A PM answer adds a rule; never learn from unconfirmed guesses (FR-GRP-12).

Done when: a VDI or no-invite test call, tagged with "starting now", lands in the right
project and series, and an untagged unknown call lands in Other. Built and tested on
sample data; real-call run pending.

### Step 4: One skill `/client-pulse` and the project sentiment report

Goal: a PM gets project-wise sentiment with almost no effort. The three skills are
merged into one, `skills/client-pulse/SKILL.md`; the CLI stays as the engine.

- **First run** (once, saved in the profile): connect the calendar in Wispr (Claude only
  checks it), set up client calls that are not on the calendar, and one
  **auto-analyse** answer (default yes) for all calls. A project may override it.
- **Options:** 1) Show my sentiment report 2) Sort my calls 3) Set up / change a project.
- **Report:** no questions. Read the last 7 days, map calls, fetch and analyse every new
  call with auto-analyse on (`csa pending`), then `csa report` writes one standalone
  HTML file in `~/.csa/reports/`: project cards → calls → quotes and actions; Internal
  and Other groups. Nothing is analysed twice.
- **Internal calls** (only Ideas2IT people) get an outcome analysis, not sentiment:
  decisions, blockers, open questions, actions (owner, due) and client risks our team
  reported (second-hand). Every item has a verbatim quote (`csa/analysis/outcome.py`).
- **Minimal project:** only code, client and a client domain (or a client email) are
  required. Recurring calls may run on several days ("mon-fri").
- No per-call "capture choice" question: auto-analyse replaces it.

## Later phases (do not build yet)

Build these only when asked, in roughly this order:

1. Google Sheet tracker sync for setup and meetings (FRS data tabs)
2. Hourly capture with scheduled tasks (FR-CAP)
3. Grouping by MoM and recurring-call detection without a calendar (FR-GRP-04, FR-GRP-09)
4. Action items and carry-over (FR-ACT)
5. Health check / doctor (FR-DOC)
6. Weekly ratings with trends, Delivery skill, digest (FR-RAT, FR-DIG)
7. PM review, next-call prep, MoM link check (FR-REV, FR-PREP, FR-LNK)
8. Voice tone from recordings (FR-RAT-09)

## Rules (from the docs, apply in every phase)

- Read only: never send email, contact the client, or edit client-facing files.
- Every rating reason must have a quote from a source.
- English only for now.
- Wispr transcripts are stored in Wispr's US cloud. Use only test or approved calls
  until legal and InfoSec sign off.
- Wispr runs on the user's laptop (Mac or Windows), not inside a VDI. Wispr keeps no
  audio, so there is no voice tone in Phase 1.

## Project layout

```
skills/client-pulse/SKILL.md       the one skill: first run, report, sort calls, project setup
csa/models.py                      shared Meeting / Rating models (FRS tab field names)
csa/sources/wispr.py               validate raw capture -> Meeting
csa/sources/wispr_fields.py        the only place with Wispr key names
csa/sources/transcript.py          "Speaker: text" parser (source neutral)
csa/analysis/rules.py              signs, thresholds, level and confidence rules
csa/analysis/sentiment.py          validate findings + quotes -> Rating
csa/analysis/outcome.py            internal calls: validate outcomes + quotes -> Outcome
csa/analysis/quotes.py             find a verbatim quote in a call's turns
csa/analysis/sides.py              client vs Ideas2IT order (override, People, Wispr, domain)
csa/analysis/grouping.py           project + series grouping order, Other with guesses
csa/analysis/learning.py           rules learned from PM answers (data/rules)
csa/setup/project.py               project setup model, validation, store (data/projects)
csa/setup/tags.py                  "starting now" tags; PM profile and auto-analyse (data/profile)
csa/setup/readiness.py             setup check: connector, calendar, settings, projects
csa/calls.py                       call index: every known call and its project (data/calls)
csa/setup/draft.py                 draft a new project from a call's attendees and time
csa/pipeline.py                    list, capture, regroup, assign, pending and report calls
csa/output/report.py               project-wise HTML sentiment report (~/.csa/reports)
csa/store.py                       idempotent, atomic JSON store (data/<kind>/)
csa/config.py                      all settings, env overridable (CSA_*)
bin/csa                            launcher: runs the CLI from any folder
.claude-plugin/                    plugin.json + marketplace.json (plugin "csa")
csa/__main__.py                    CLI: csa capture | transcript | rate | outcome |
                                   project | tag | calls | other | regroup | assign |
                                   pending | report | profile | status | where
tests/                             pytest; fixtures use made-up data only
```

Why the split: only Claude can call MCP tools, so the skill fetches and saves raw JSON,
and Python does the validation and logic, where it can be tested.

Run tests: `python3 -m pytest -q`.

## Plugin and data

- Installed as a Claude Code plugin from the `ideas2it-csa` marketplace (this repo), so
  the skills work in any folder. Skills call `<skill base dir>/../../bin/csa`.
- All PM data lives in `~/.csa` (`data/`, `runs/` and `reports/`; override with
  `CSA_HOME`), never in the repo or the plugin folder.
- Installs are copies: after a change, bump the version in `csa/__init__.py`,
  `pyproject.toml` and both `.claude-plugin/*.json` (a test checks they agree), then run
  `claude plugin marketplace update ideas2it-csa` and `claude plugin update csa@ideas2it-csa`. Python 3.10+, no runtime dependencies.

## Git

- Never add a `Co-Authored-By: Claude` line (or any Claude credit) to commits or PRs.
- Keep commit messages short, one line, in the style of the existing history.
- Never commit `data/`, `runs/` or `reports/`; they hold meeting data.

Skills follow the normal Claude skill format: a folder with `SKILL.md` (name,
description, steps). Keep `SKILL.md` short and in plain words.
