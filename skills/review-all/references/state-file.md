# Finding Lifecycle — `.claude/review-all/state.json`

Loaded by `/review-all` Phase 2.5. Tracks each unique finding across runs so unchanged findings skip re-verification and stale findings auto-decay. `finalize.py` reads and writes this file: `collect` applies rule 2, `close` rules 3–5, `mark` records dismissals. Never edit it by hand during a review.

## Contents

- [Why this exists](#why-this-exists)
- [Schema](#schema)
- [Status semantics](#status-semantics)
- [Lifecycle rules (run by Phase 2.5)](#lifecycle-rules-run-by-phase-25)
- [What a run may conclude](#what-a-run-may-conclude)
- [Machine rejections vs. human dismissals](#machine-rejections-vs-human-dismissals)
- [Migration from `snooze.json`](#migration-from-snoozejson)
- [Interaction with `history.jsonl`](#interaction-with-historyjsonl)
- [Code hash computation](#code-hash-computation)

## Why this exists

`history.jsonl` is append-only and only counts recurrence. It cannot answer: "is finding X still present?", "was finding Y fixed?", "is finding Z snoozed?". `state.json` is the authoritative per-finding lifecycle store. `history.jsonl` remains the audit log.

## Schema

Path: `.claude/review-all/state.json` (location overridable via `.claude/review-all.json` key `stateFile`). A review in a linked git worktree uses the main checkout's file, and its `history.jsonl`: all worktrees of a repository share one finding history. Writers take a lock next to the file.

```json
{
  "version": 1,
  "migrations": [],
  "findings": {
    "<root_cause_key>": {
      "status": "open|fixed|wontfix|stale|snoozed|rejected",
      "severity": "CRITICAL|IMPORTANT|DEBT|SUGGESTED|QUESTION",
      "first_seen_sha": "<commit sha when first reported>",
      "last_seen_sha": "<commit sha of most recent run that re-saw it>",
      "last_seen_at": "<ISO timestamp>",
      "file_line": "<path:line at last sighting>",
      "code_hash": "<sha256 of the flagged lines at last sighting>",
      "fix_commit_sha": "<sha that resolved it, or null>",
      "snoozed_until": "<ISO timestamp, or null>",
      "miss_count": 0,
      "score": 82,
      "verdict": "keep|appendix|drop",
      "wontfix_reason": "<why, when given; snoozed_reason likewise>",
      "also": [{"status": "wontfix", "file_line": "…", "code_hash": "…", "severity": "…", "last_seen_at": "…"}],
      "verifier_version": 2,
      "run_key": "<key of the run that scored it>"
    }
  }
}
```

## Status semantics

| Status | Meaning | Set by |
|--------|---------|--------|
| `open` | Finding present in latest run, not suppressed | default on first sight |
| `fixed` | Code at `file_line` changed AND finding no longer surfaced | Phase 2.5 transition: was `open`, not re-seen, code hash no longer found near `file_line` |
| `wontfix` | User explicitly dismissed in Phase 4 menu | Phase 4 user action |
| `stale` | Not re-seen for 2+ consecutive runs while code unchanged | Phase 2.5 promotion: `miss_count >= 2` |
| `snoozed` | Suppressed until `snoozed_until` | Phase 4 user action; replaces old `snooze.json` |
| `rejected` | A Phase 2.5 verifier scored the finding < 50 on a previous run | Phase 2.5 Step 2.5b, on a `drop` verdict |

## Lifecycle rules (run by Phase 2.5)

1. **Load** `state.json`. If absent, treat as empty.
2. **Before verification**, for each candidate finding:
   - `code_hash` *matches current code at `file_line`* when the same seven lines are found there or, after lines were added or removed above, elsewhere in the file.
   - An entry *covers* a candidate when its `code_hash` matches and the candidate lies within those seven lines. One key can name several places in a file; a decision about one of them says nothing about the others, and `also` keeps the earlier `wontfix` decisions when another place is dismissed, or raised while the dismissed code is not in the reviewed tree. The hash leaves out the `\r` of CRLF, which git may write in the working tree only. A finding without a line is covered by a dismissal without one, whatever severity it is raised at.
   - If status is `snoozed` and `snoozed_until` is in the future → drop, wherever the candidate is and whatever its code: a snooze is a date, not a judgment of the code.
   - If status is `wontfix` and the entry covers the candidate, or a decision in `also` does → drop without spending a verifier.
   - If status is `rejected` AND the entry covers the candidate AND the stored
     `verifier_version` equals the current `verifier.md` frontmatter `version` → drop without
     spending a verifier, **unless the candidate's severity is 🔴 CRITICAL** (see *Machine
     rejections* below). Log "skipped N previously-rejected findings".
   - A `gates` finding with its provenance ignores a `rejected` entry, and a `wontfix` given at a lower severity: a command that fails now outweighs both.
   - If status is `open` AND the entry covers the candidate AND `run_key`, severity and `verifier_version` are the same → reuse the stored `score` and `verdict` (skip verifier). Log "reused state for N findings". An entry without a stored score is verified again. The run key covers HEAD and the exact diff, so this is the idempotent-re-run case only (`/review-all` twice on the same tree): a verdict rests on all the code that was reviewed with it.
3. **After verification**, for every kept/appendix finding:
   - If new key → insert as `open`, `first_seen_sha = HEAD`, `last_seen_sha = HEAD`, `miss_count = 0`.
   - If existing → update `last_seen_sha = HEAD`, `last_seen_at`, `file_line`, `code_hash`, `score`, `verdict`, `run_key`, reset `miss_count = 0`.
   - If existing AND status was `fixed` or `stale` → set status back to `open` and clear `fix_commit_sha` (regression: a resolved finding re-surfaced).
   - For every finding a verifier returned as `drop`, insert or update its entry with
     `status: rejected`, the current `file_line`, `severity`, `code_hash`, `last_seen_sha = HEAD`,
     and the `verifier_version` that produced the drop. An existing `wontfix` or `snoozed` entry
     stays as it is, and so does a `rejected` one that does not cover the finding. `unverified`
     verdicts are **not** recorded as rejected — they are open questions, not refutations.
4. **Sweep** existing entries not re-seen in this run (only those the run could have seen, see below):
   - `open` entry, `code_hash` no longer matches code at `file_line` (or file deleted) → transition to `fixed`, set `fix_commit_sha = HEAD`.
   - `open` entry, code still matches → increment `miss_count`. If `miss_count >= 2` → transition to `stale`.
   - `snoozed` entry, `snoozed_until` in the past → transition to `open` (resume normal lifecycle; will be re-evaluated next run that surfaces it).
   - `rejected` and `wontfix` entries are not swept. Their `code_hash` is compared when a run raises the finding again (rule 2): on changed code the dismissal no longer applies, the finding is verified from scratch, and a kept one becomes `open`. Sweeping them would let a branch that rewrote the code erase a dismissal that still holds on every other branch.
   - Time-bound fallback: for `open` entries only, if `last_seen_at` is older than 30 days → transition to `stale`. Prevents entries with `miss_count == 1` (or suppressed by `skipAgents`) from sitting around indefinitely. `snoozed` entries are NOT subject to this rule — their lifetime is bounded by `snoozed_until` (handled by the preceding `snoozed → open` transition), and a long snooze (e.g. 90 days) must not be silently promoted to `stale` at day 30.
5. **Write** state back atomically (whole file, under the lock). An entry that is not an object is kept as it is; a file that holds no finding history at all stops the run instead of being overwritten.

## What a run may conclude

Absence proves something only when the run looked. An unseen `open` entry is counted as missed, `fixed` or `stale` only when all of these hold; otherwise it merely ages (30 days):

- **its file was reviewed** in this run, not excluded, outside the diff or outside `--paths`;
- **its `last_seen_sha` is an ancestor of the reviewed HEAD** — an entry from another branch says nothing about this one, and the reverse;
- **the run was complete** — a partial run marks nothing `fixed` or `stale`, and neither does a gate limited by `gateAgents`: an entry does not say which axis raised it;
- **the file was not edited since the review started**, so that a fix applied from the menu is not recorded against the commit that was reviewed.

When the reviewed commit is not in the clone (a PR diff read from the host), there is no code to hash: state is neither read nor written, `mark --status` refuses, and only `history.jsonl` gets its lines.

`scripts/state-sweep.py` holds the transitions of rule 4; `finalize.py` decides which entries it may touch.

## Machine rejections vs. human dismissals

`wontfix` is a **decision**; `rejected` is a **score**. They are stored in the same file and read by
the same Step 2.5.0 filter, but they are not equally trusted, because a stored score can preserve a
mistake indefinitely and this skill documents verifier mis-scoring on novel patterns as its weak
spot (`README.md` → Limits).

Three independent invalidations bound a `rejected` entry, and any one of them reopens it:

1. **The code changed** at `file_line` — the entry no longer matches, and the finding is verified again.
2. **The verifier persona changed** — the entry stores the `verifier_version` that produced the
   drop, and Step 2.5.0 honours it only on an exact match. A `verifier.md` frontmatter bump
   therefore invalidates every machine rejection in the file at once, exactly as it invalidates
   every reused `open` verdict.
3. **The candidate is 🔴 CRITICAL** — never suppressed by a machine rejection at all. The
   candidate goes to a verifier and is re-adjudicated. This is the asymmetry that keeps one bad
   score from permanently burying a real critical; `wontfix` has no such carve-out, because a human
   dismissing a 🔴 is a decision the review must respect.

No config key governs this. The three invalidations are exact, so there is nothing to tune —
deleting the entry (or the file) is the escape hatch.

## Migration from `snooze.json`

Each one-shot migration is identified by a string id stored in the top-level `migrations` array. Before running a migration, check membership; after running, append its id and write atomically. Re-runs are no-ops.

`snooze-v1` migration. `close` runs both passes every time — they are independent and the cleanup pass must remain reachable after the migration is recorded.

1. **Cleanup pass** (runs first, every invocation): if `"snooze-v1"` ∈ `migrations` AND `.claude/review-all/snooze.json` still exists → delete `snooze.json`. Then go to step 5.
2. **Migration pass**: if `"snooze-v1"` ∈ `migrations` → skip steps 3–4 (already migrated).
3. Read legacy `.claude/review-all/snooze.json` if present. For each entry, create/update the matching `state.json` finding with `status: snoozed`, `snoozed_until: <legacy expiry>`.
4. Append `"snooze-v1"` to `migrations`. Leave `snooze.json` in place this cycle (rollback safety); the next run's cleanup pass deletes it.
5. Done.

## Interaction with `history.jsonl`

`history.jsonl` keeps its current append-only role for audit + recurrence detection. The recurrence escalation rule in `phase-2.5-verification.md` (3 distinct HEADs) still uses it — `state.json` does NOT replace history, it complements it.

## Code hash computation

**Do not compute this by hand.** One implementation lives in `scripts/code-hash.py`, for the same
reason the rules cache is hashed only by `rules-cache.py`: a hash that two producers derive
independently is a hash that silently stops matching, and every `wontfix` suppression, reused
verdict and `rejected` machine-dismissal in this file is decided by that comparison.

```bash
python3 scripts/code-hash.py anchored "$REPO_ROOT" "src/users/UserService.ts:42"
python3 scripts/code-hash.py anchorless "<file_line>" "<severity>" "<root_cause_key>"
```

For each finding with a concrete `file:line`, `code_hash = sha256(<3 lines before>\n<flagged line>\n<3 lines after>)`, joined with `\n`, 1-based lines clamped to the file. The ±3 context lines make the hash robust to whitespace-only edits elsewhere in the file while still detecting real code changes at the flagged location. The stored line is tried first, then the rest of the file; a line beyond the end of the file matches nothing. A missing or unreadable file hashes the empty string, so a deletion never matches a hash taken while the file existed — the entry reopens rather than silently staying suppressed.

Findings without a line anchor (cross-file findings, missing-spec findings, repo-wide rules) use the `anchorless` subcommand: `code_hash = sha256("<file_line>|<severity>|<root_cause_key>")`. These hashes change only when the finding's identifying tuple changes, so reuse semantics still work; `fixed` transitions for these findings depend on the finding no longer surfacing rather than on code-window divergence.
