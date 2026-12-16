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

Done when: the skill rates one real call, and every reason has a quote.

## Later phases (do not build yet)

Build these only when asked, in roughly this order:

1. Project setup and Google Sheet tracker (FR-SET, data tabs)
2. Hourly capture with scheduled tasks (FR-CAP)
3. Grouping calls into projects and recurring calls (FR-GRP)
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
skills/csa-wispr-capture/SKILL.md  Claude calls Wispr tools, saves runs/raw/<id>.json
csa/models.py                      shared Meeting / Participant / TranscriptTurn model
csa/sources/wispr.py               validate raw capture -> Meeting
csa/sources/wispr_fields.py        the only place with Wispr key names
csa/sources/transcript.py          "Speaker: text" parser (source neutral)
csa/store.py                       idempotent, atomic JSON store (data/meetings/)
csa/config.py                      all settings, env overridable (CSA_*)
csa/__main__.py                    CLI: python3 -m csa capture RAW_FILE
tests/                             pytest; fixtures use made-up data only
```

Why the split: only Claude can call MCP tools, so the skill fetches and saves raw JSON,
and Python does the validation and logic, where it can be tested.

Run tests: `python3 -m pytest -q`. Python 3.10+, no runtime dependencies.

## Git

- Never add a `Co-Authored-By: Claude` line (or any Claude credit) to commits or PRs.
- Keep commit messages short, one line, in the style of the existing history.
- Never commit `data/` or `runs/`; they hold meeting data.

Skills follow the normal Claude skill format: a folder with `SKILL.md` (name,
description, steps). Keep `SKILL.md` short and in plain words.
