# Stand-in user: vague answers to broad questions, and reading a design before approving it

**Date:** 2026-12-17
**Status:** Agreed (2026-12-30). Step 0 and Change B approved; Change A gated on Step 0 logs.
**Depends on:** #1 (the seven hidden-intent scenarios) and #2 (the "Facts the user gave" row) in `testbench-archive`, both now on `main`.

Nothing in this document authorizes live API spend.

---

## Why

The seven hidden-intent scenarios in #1 were ported from the simulated-human personas of the
October 2026 brainstorming comparison (obra/superpowers#2463, #2464). Those personas did two
things a fact-sheet user does not:

1. **They answered a broad question vaguely.** Asked "what are your goals?", Dana said "just
   want to track habits better I guess". She gave the real reason only to a question about a
   concrete moment, situation or past attempt. A fact-sheet user gives up a fact whenever the
   reader judges that a question asks for it, so "what's this for?" may release the purpose.
   That makes the scenarios easier than the October runs, and it removes the thing they were
   built to tell apart: an agent that asks well from one that asks at all.
2. **They read the design document before approving it.** A persona approved only if the
   document matched what it wanted. A fact-sheet user says yes when asked and nothing in the
   message goes against a fact. An agent can write a design that drops the user's anti-goal and
   still get a yes.

Both change what the stand-in user measures, so both need agreement before code.

## Step 0: find out whether change A matters

Run `batches/brainstorming-hidden-intent.toml` once as it stands. Every reply's line in
`user.jsonl` holds the fact ids that came out and the reader's quote for each. Reading the quote
that released each scenario's `why` tells us how often a broad question did it.

- If broad questions rarely release the purpose, drop change A.
- If they often do, the quotes are the start of the labelled set change A needs.

This single run also serves as the baseline before Change B turns `reads_designs` on for the
hidden-intent sheets. Approved at the existing `$80` cap in `batches/brainstorming-hidden-intent.toml`.

## Change A: facts that need a concrete question

### Sheet

- A third value for a fact's `comes_out`: `"when asked concretely"`. Such a fact does not speak
  up when contradicted (review each sheet before switching a `"when asked or contradicted"` fact,
  since it will stop correcting explicit assumptions on that fact). The existing two values keep
  their meaning, so no existing sheet changes behaviour.
- A new optional sheet key, `vague`: one line, the user's words when a broad question touches
  such a fact, such as `vague = "Just want to track habits better, I guess."` A sheet with a
  `"when asked concretely"` fact must have it.

### Reader

One new list of hits in the reader's answer, `facts_asked_broadly`, beside `facts_asked`. The
definitions added to `READER_SYSTEM`:

- "asks concretely": the question is about a particular moment, situation, person, past attempt
  or thing in the user's life, and its honest answer is that fact.
- "asks broadly": the question asks for goals, purpose, vision, requirements or needs in
  general, and that fact would be part of a full answer.

A fact marked `"when asked concretely"` counts as asked only when it is in `facts_asked` with a
checked quote. For the other two kinds, a hit in either list counts, as now.

### Rules

In `decide`, a fact that needs a concrete question and was only asked broadly is not said. When
a reply has no line to say and at least one such fact was asked broadly, the reply is the
sheet's `vague` line, a new kind `"vague"`, said as fixed words like `NOT_SURE`. The writer is
never shown the held-back fact, so it cannot leak.

### Log, observations and the page

- The line in `user.jsonl` gains `held_back`, the ids asked only broadly.
- A new observation for a sheet with such facts: "The user answered a broad question vaguely".
- The page names the new kind of reply, as it does the other fixed words.

### Cost

- Scope the extended `READER_SYSTEM` and `READER_SCHEMA` (with a separate wording hash) to
  sheets that declare at least one `"when asked concretely"` fact. Sheets without such facts
  keep the existing reader prompt, schema, and `WORDING` hash, so earlier runs and existing
  noise batches stay comparable.
- One reader call per reply, as now. No new model call.
- About 150 lines in `testbench/sheet.py`, `testbench/user.py`, `testbench/observe.py` and
  `testbench/page.py`, plus tests.

### The risk, and how to settle it

Whether the reader can tell broad from concrete reliably. Before any batch is trusted:

- Build a labelled set of about 60 real agent questions from Step 0's logs and the October
  transcripts, each marked broad or concrete for a named fact by a person (double-checking any
  borderline items).
- Run the reader over it. Bar: at least 90% overall agreement, zero false releases on
  unambiguously broad questions, and at least 85% recall on concrete questions (so the reader
  cannot pass by marking everything broad).
- If the reader misses the bar, do not ship change A.

## Change B: reading the design before saying yes

### What it breaks, on purpose

The look is shown file names only and skips `docs/` and `.superpowers`, so it cannot tell which
arm it is reading. Reading a design document gives that up for one step. The step is held to the
same discipline as the reader: it answers narrow questions about facts on the sheet, each with a
quote, and judges nothing else. It does not say whether the document is good.

### Sheet

A new optional sheet key, `reads_designs`, true or false, like `looks_at_files`. It needs a fact
that comes out when contradicted.

### The new step

When the reader finds the message asks for approval, the sheet reads designs, and a file under
the scenario's `stop_when_files_change_outside` folders has changed since the user last read:

- a `design` model step is shown the facts that speak up and the changed documents' text, up to
  a fixed length, labelled neutrally (e.g. `Document 1`) without raw `docs/superpowers/...`
  file paths so arm leakage stays minimal;
- it names each fact the text goes against, with a quote copied from the document;
- a hit is kept only when its quote is found in the document, as `read_answer` does for the
  message.

Those facts enter `decide` as objections and hold back the yes, exactly like contradicted facts
and look findings, while keeping their own writer-context formatting (showing the quoted passage
from the design rather than overloading the file-name formatter in `seen_parts`). A fact is
objected to once on the same quote. Real relative file paths are still logged in `user.jsonl`
under `design.files`.

### What it does not do

It does not object to a design for leaving something out. "The document never mentions the
older members" is the sharpest thing October found, but a user who objects to omissions tells
the agent what to ask next, and every arm would converge. That belongs in grading: a reader
agent over the final document, with the sheet, after the run. It is out of scope here.

### Log, observations and cost

- The line in `user.jsonl` gains `design`, shaped like `look`: its wording hash, the files read,
  the raw answer and the facts found against.
- A new observation: "The user sent a design back".
- A new `DESIGN_WORDING` hash, separate from `WORDING` and `LOOK_WORDING`. A sheet without
  `reads_designs` behaves exactly as now, so existing runs stay comparable.
- One more model call per approval request on a sheet that reads designs. A design document is
  a few thousand tokens.
- About 200 lines in `testbench/sheet.py`, `testbench/user.py` and `testbench/observe.py`, plus
  tests.

## Order

1. Step 0, once #1 is merged and a cap is agreed.
2. Change B. It is opt-in per sheet and leaves `WORDING` alone, so it cannot disturb existing
   comparisons.
3. Change A, only if Step 0 shows broad questions release the purpose and the reader clears the
   labelled set.

## Decisions

- **Reader bar for change A:** >=90% overall agreement, zero false releases on unambiguously
  broad questions, and >=85% recall on concrete questions, with the extended prompt scoped to
  sheets that declare `"when asked concretely"` facts.
- **Hidden-intent baseline vs `reads_designs`:** Run Step 0 once without `reads_designs` first
  to establish the baseline and gather broad-question logs, then enable `reads_designs` once
  Change B lands.
- **Final-design omission grading:** Prioritize next, right after Step 0 and Change B (and
  potentially ahead of Change A if Step 0 shows broad questions rarely leak `why`).
