---
name: csa-call-sentiment
description: Rate how a client feels in one captured call for the Customer Sentiment Agent (CSA 2.0) - No warning, Watch, Concerned or High risk - with the client's own words as proof, a confidence level and 1 to 3 actions for the PM. Use when the user asks how a client felt in a call, for the sentiment or rating of a call, or whether a call shows warning signs. Works on calls already captured with csa-wispr-capture.
---

# CSA: Call sentiment

Rates one captured call. Phase 1, step 2.

**You find the signs and quotes. The code decides the level.** Never state a level
yourself; report the one `rate` prints.

## Rules

- Judge only the **client's** words. What the Ideas2IT side says is context, not evidence.
- Every finding needs a **verbatim quote** from one client turn: exact words, 3 to 60
  words, no "...", no paraphrase. The code rejects anything else.
- Only report what the words show. No guessing about tone of voice (there is no audio).
- Don't paste the full transcript into chat.
- **`csa` below** is the CSA command: `"<this skill's base directory>/../../bin/csa"`
  (use the full quoted path). It works from any folder. CSA keeps its files in `~/.csa`.

## Steps

### 1. Make sure the call is captured

If the user names a call that isn't saved yet, use the **csa-wispr-capture** skill
first. You need its `meeting_id`.

### 2. Read the call

```bash
csa transcript <meeting_id>
```

If it lists **Unknown side** speakers who say a lot, ask the user which are client and
re-capture with `--client "Name"` / `--internal "Name"` before rating.

### 3. Find the signs

Read every client turn and look for these signs. Use the exact sign names.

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

One quote can back only one sign; pick the strongest that fits. If nothing fits, use an
empty list. Don't stretch a sign to fill the list.

### 4. Write the findings file

Write `~/.csa/runs/findings/<meeting_id>.json`:

```json
{
  "meeting_id": "<meeting_id>",
  "findings": [
    {"sign": "repeat_complaint",
     "quote": "the login delay is back again",
     "note": "Login delay is back; client says it was raised two weeks ago."}
  ],
  "actions": ["Share the login fix plan with Dana by Friday."]
}
```

- `note`: one plain line, under 200 characters, saying what the quote shows.
- `actions`: 1 to 3 short, concrete steps for the PM (who, what, by when if said).
  Needed for Watch or worse; optional for No warning.

### 5. Rate

```bash
csa rate <meeting_id> ~/.csa/runs/findings/<meeting_id>.json
```

Add `--rated-by <user email>` when known.

- Exit code 2 with "Findings need fixing": fix **every** listed problem in the file and
  run again. A quote "not in any client turn" means you paraphrased or quoted the wrong
  person: copy the client's exact words from step 2.
- "too few to rate": tell the user the client barely spoke, and why (unknown speakers).

### 6. Tell the user

Keep it short:

- **Rating** and **confidence** exactly as printed, and the coverage line.
- Each reason: one line of what it means, then the quote with speaker and time.
- The actions.
- If confidence is low, say why (little client speech, or many unknown speakers).
- Confidence is never high from one call alone; emails and MoMs come in later phases.
