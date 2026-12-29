# Phase 2.5 — Dedupe → Verify

Loaded by `/review-all` Phase 2.5. Eliminates duplicates, verifies survivors via batch verifiers, and persists scoring history for recurrence detection. `finalize.py collect` performs Steps 2.5.0 and 2.5a and writes the verifier batches; `finalize.py close` performs everything after the verifiers. The orchestrator only spawns what they print.

## Step 2.5.0 — Apply the finding history

`collect` reads `stateFile` per the rules in **`state-file.md`** (sibling of this file) and drops, before anything is verified:

- a finding whose entry is `wontfix` and covers it (same code, same place), or `snoozed` with a future `snoozed_until`;
- a finding whose entry is `rejected`, covers it, **and** has a stored `verifier_version` equal to the current one — a verifier already refuted it on identical code under identical instructions. **Except at 🔴 CRITICAL**: a 🔴 candidate is always sent to a verifier regardless of a stored rejection (`state-file.md` → *Machine rejections vs. human dismissals*). Counted as `rejected` in the output; report it as `skipped N previously-rejected findings`.

A `gates` finding with its provenance is dropped only by a snooze, or by a `wontfix` given at the same severity or above.

An `open` entry stored by the same run key (same HEAD, same diff) with the same severity and verifier version lends its score and verdict, and the finding skips the verifier (`reused` in the output). A `verifier_version` bump invalidates all of them. After the verifiers, `close` writes the outcome back. An `unverified` verdict is never recorded as `rejected` — it is an open question, not a refutation.

## Step 2.5a — Dedupe (cheap, before verify)

`collect` groups the findings of every slot by `root_cause_key`, keeps the most severe one (the longest evidence breaks a tie), lists the other agents that raised the same key in `confirmed_by`, and applies the global caps (prevents the report drowning in noise — with 10 agents the per-agent quotas alone allow up to 30 SUGGESTED + 20 QUESTION):

- at most `suggestedGlobalCap` (default 10) SUGGESTED findings, ranked by `confirmed_by` count then evidence richness. `0` = no cap.
- at most `questionGlobalCap` (default 8) QUESTION findings (same ranking). `0` = no cap.
- CRITICAL / IMPORTANT / DEBT have no global cap — never drop a real bug for noise reasons.

A finding of the `gates` slot with its command, exit code and time stays the primary whoever else raised it: the tool's own report is the proof. It takes the highest severity any agent gave the same key.

## Step 2.5b — Batch Verification

Persona: `verifier.md`. Spawn ONE verifier per source agent, IN PARALLEL — each verifies that agent's full finding list at once (`verify/<axis>.in.json`), and submits with `finalize.py put --slot verify/<axis>`, which rejects an incomplete or inconsistent verdict. ~5× cheaper than per-finding verifiers.

**Model tier**: verifier agents spawned at the `verifierModel` config tier (default `haiku`; see `config-keys.md`). Verification is a constrained re-read with JSON-schema output — Haiku handles it cleanly while cutting verifier token cost by 60–70% vs the source-agent tier. Override to `sonnet`/`opus` if you observe verifier mis-scoring on a given codebase — name the tier outright; the key takes a model id, so there is no `inherit` value.

**Effort**: every verifier spawn — batch and Step 2.5b-vote — passes `effort` from the `verifierEffort` config key (default `high`). The citation gate and the disproof checks are exactly the work lower effort is documented to skip, and Haiku keeps `high` cheap.

Each verifier receives: source agent's findings — each carrying `corroborating_agents`, the count of distinct agents that reported that root cause (from `dedupe.py`; a where-to-look prior and borderline tiebreak, never a substitute for the citation gate) — the **diff of the files its findings reference** (not the whole diff, and no source files), Project Profile, CLAUDE.md rules, the `<review_instructions>` block when the repo has a `REVIEW.md`, the `<gate_results>` block when a Phase 1 gate failed, and, per finding, `other_reports`: what other agents wrote under the same key (to apply the +10 cross-confirmation bonus). Scoping the input to the findings' files — instead of pre-loading the entire diff once per source agent — is the main verifier token saving and costs no precision: the verifier is already instructed to re-read the cited `file:line` itself (step 1), and uses `Read`/`Grep` on demand for the occasional cross-file check ("pattern in 5+ files", "handled by a caller elsewhere"). Snoozed/`wontfix` findings already filtered in Step 2.5.0 — verifier never sees them.

**When no verifier can be spawned**, `close` refuses to go on with zero batches returned. Do the verification yourself, from `verifier.md` and one batch at a time, and submit it with `put --slot verify/<axis> --verified-by orchestrator`: the report then says who verified.

## Step 2.5b-vote — Majority-vote re-verification (top severity only)

Skip this step entirely when `verifierVotes` (config-keys.md, default `1`) is `1` — the single Step 2.5b pass is final. When `verifierVotes > 1`, the first pass is not final for 🔴/🟠 findings; a single hostile verifier can mis-score a genuinely novel top-severity finding (the skill's documented weak spot), so re-verify those independently and decide by majority.

1. **Collect high-severity survivors.** Take every finding the first pass scored `keep` or `appendix` at **🔴 CRITICAL or 🟠 IMPORTANT** (after the cross-confirmation bonus). DEBT / SUGGESTED / QUESTION are never re-voted — they are capped already and the extra cost is not justified. Findings tagged `VERIFIED` from Phase 1 gates skip voting (the tool is the proof — same fast path as single-pass).
2. **Spawn the extra votes.** Re-batch those high-severity survivors **by source agent** and spawn `verifierVotes − 1` additional `verifier.md` instances per affected source agent — one extra batch per source-agent-with-high-sev per extra vote, NOT one verifier per finding. Each extra verifier is a fresh instance with the same scoped inputs as the first pass and **no shared context** with the first pass or the other extra votes — independence is the whole point of voting.
3. **Decide by majority** across the `verifierVotes` independent verdicts each finding now has (the original Step 2.5b verdict + the extra passes):
   - **keep** (main report) iff ⌈`verifierVotes` / 2⌉ or more passes returned `keep`.
   - else if a majority returned `keep` or `appendix` (i.e. not `drop`) → **appendix**.
   - else → **drop**.
   - Recorded score = **median** of the per-pass scores (stable against a single outlier pass).
   - Even `verifierVotes` with no strict keep-majority (a tie) → demote to appendix; a tie never keeps top severity. Odd N avoids ties — recommended.
4. **Completion gate still applies.** The extra-vote verifiers are spawned verifiers — `close` exits 4 to ask for them and 3 when one is missing; retry once, then `--partial` surfaces `⚠️ PARTIAL REVIEW`. A high-severity finding whose extra votes did not all return is decided on the votes that did return (never silently dropped).

Cost: voting multiplies only the high-severity batch-verifier calls, and only when `verifierVotes > 1`. A review with zero 🔴/🟠 survivors costs exactly the single-pass amount regardless of the setting.

## Threshold

- Score ≥ 75 → main report (`keep`)
- Score 50–74 → "Potential Issues" appendix (`appendix`)
- Score < 50 → silently dropped (`drop`)
- Runtime/data/rendering claim held on static evidence only → `unverified`, **regardless of score**

`unverified` is orthogonal to the score bands, not a fourth band: it is set by **claim class vs. evidence class** (`verifier.md` → *The `unverified` verdict`*), so a well-argued, high-scoring claim that nobody observed still lands there. These render in the report's 🔬 **Unverified — needs observation** section with their `needs_observation`, and are excluded from the must-fix count. They are never dropped: an unobserved lead is information, and rounding it to either `keep` or `drop` throws that information away.

When `verifierVotes > 1`, the threshold above sets each individual verifier's verdict; the final keep/appendix/drop for a 🔴/🟠 finding is the majority decision from Step 2.5b-vote, not a single pass's score. A finding any voter marks `unverified` stays `unverified` — one voter noticing the evidence gap is enough, since the others' agreement cannot manufacture an observation nobody made.

Findings tagged `confidence: VERIFIED` from Phase 1 gates skip verification entirely (auto-keep at 90) — but **only** if the gate row carries provenance showing a command run this session (SKILL.md Phase 1 → *Record Results*). A gate result read from a log or a prior run is not tool-confirmed and does not earn the fast path.

## History persistence

`close` appends each kept/appendix finding to `historyFile` (default `.claude/review-all/history.jsonl`):
```json
{"timestamp": "<iso>", "target": "<resolved>", "head": "<sha>", "scope": "full", "root_cause_key": "...", "severity": "...", "file_line": "...", "score": 90}
```
A `root_cause_key` seen at 3 or more distinct HEADs is marked `recurring` and its severity escalated by one tier (DEBT → IMPORTANT, etc.). Reviewing the same commit again, or looping the gate on it, does not count. The gate and the exports use `verified_severity`, before that escalation.

## State.json lifecycle sweep

`close` inserts and refreshes the entries of this run's findings, then sweeps the others with the transitions of `state-file.md`. Two things it does not touch: a finding outside the files reviewed by this run, and an entry last seen on a commit that is not an ancestor of the reviewed HEAD — neither run looked at it, so its absence proves nothing. A partial run marks nothing `fixed` or `stale`.
