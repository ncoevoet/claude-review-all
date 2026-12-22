# Gate Mode — headless pass/fail (no report, no menu)

Loaded by `/review-all` when the target resolves to **gate mode** (Step 0.1: `$ARGUMENTS` begins with `gate`, or the `--ci` flag is present). Gate mode makes review-all consumable by a CI step or an autonomous loop (e.g. the `goal-loop` plugin's oracle): it runs the full review machinery but replaces the human-facing Phase 3 report + Phase 4 menu with a single machine-readable verdict and an exit code.

**The contract in one line:** run Phases 0–2.75 unchanged, then emit `gate-verdict.json` and terminate. **Never** call `AskUserQuestion`. **Never** present the Phase 4 menu. **Never** print the prose report. Plain gate mode changes no source file; `gate --fix` does, and only as described in [`gate --fix`](#gate---fix).

## Why a separate mode

Normal `/review-all` is interactive by design — Phase 4's menu is a *mandatory* gate (SKILL.md), and the skill treats ending the turn without it as a silent failure. An autonomous caller cannot answer a menu, and a loop needs a `{pass, blocking[]}` decision, not prose. Gate mode is the headless contract: same finding quality (same agents, same hostile verifier), different terminal step.

## Flow

1. **Phases 0.0 → 2.75 run exactly as in a normal review.** Discovery, deterministic gates (Phase 1), optional runtime probe (1.5), parallel heuristic agents (Phase 2), dedupe + batch verification (Phase 2.5), and the completion gate (Phase 2.75). No behavioural change — gate mode reuses all of it. Honor every config key (`verifierModel`, `skipAgents`, timeouts, etc.).
2. **Resolve the severity floor.** `--severity <floor>` argument if given, else config key `gateSeverityFloor` (default `critical`). See `config-keys.md`.
3. **The gateable finding set is `<runDir>/export.json`**, written by `finalize.py close`; never assemble it by hand. It holds only the **main-report KEPT findings** — verdict `keep` AND Phase 2.5 score ≥ 75 — and, in a follow-up, the earlier ones not shown to be resolved. **Exclude the appendix** (score 50–74): a borderline, lower-confidence guess must never block a loop. **Exclude every `unverified` finding regardless of its score**: the verdict marks a runtime/data/rendering claim that nobody observed (`verifier.md` → *The `unverified` verdict*), and a score does not promote it out of that bucket. Gate mode is a blocking oracle — an unobserved claim cannot carry that weight, and it is reported to humans in the 🔬 section instead. Each finding is reduced to the export shape:
   `{ "id", "severity", "file", "line", "root_cause_key", "title", "confidence", "impact", "fix" }`
   `impact` and `fix` are always present: the verdict is the caller's fix request, and a blocking entry without a `fix` cannot be acted on. `severity` is the **verified** one, before any recurrence escalation — being seen before never turns a gate red.
4. **Determine partial coverage.** If Phase 2.75 surfaced a `⚠️ PARTIAL REVIEW` (an agent or verifier never returned cleanly after its one retry; `partial: true` in `close`'s output), the review could not fully run. Pass `--partial` so the verdict **fails closed** — "couldn't verify" is treated as "not done", never as a green gate.
5. **Emit the verdict.**
   ```bash
   python3 scripts/gate-verdict.py < "<runDir>/export.json" \
     --severity "${gateSeverityFloor:-critical}" \
     --out "${gateVerdictFile:-.claude/review-all/gate-verdict.json}" \
     --reviewed-sha "${reviewedShaArgument:-$HEAD_SHA}" \
     ${PARTIAL:+--partial}
   ```
   `reviewedShaArgument` is the value of the caller's `--reviewed-sha <value>`, copied verbatim when given. A loop that identifies a tree by its own fingerprint (uncommitted work has no commit sha) passes it here and finds it back in `reviewedSha`.
   The script writes `gate-verdict.json`, prints the same JSON to stdout, and **exits 0 (pass) or 1 (blocked) or 2 (malformed)**. A finding blocks when its severity rank ≥ the floor's (`critical` → 🔴 only; `important` → 🔴+🟠; …).
6. **Terminate.** Print one human-readable summary line, then stop the turn:
   - pass → `✅ review-all gate: PASS (floor=<floor>, 0 blocking, <N> findings reviewed)`
   - blocked → `⛔ review-all gate: BLOCKED (floor=<floor>, <K> blocking) — see <gateVerdictFile>`
   - partial → `⛔ review-all gate: BLOCKED (partial coverage — review did not fully run)`

   When blocked, follow it with one line per `blocking[]` entry — the fix request: `F3 🟡 src/x.ts:42 — <title> → <fix>`.

   Do **not** open any menu, ask any question, or apply any fix (unless `--fix` was passed, below). The caller (CI / loop) reads `gate-verdict.json` and decides what to do. The exit code is the script's: a `claude -p` process ends with 0 on a blocked gate too, so a caller outside the session cannot rely on it.

## `gate --fix`

`gate --fix [target]` requests the fixes and carries them out: verdict → fixes → review of the edits → new verdict. It is for direct use, before a commit or a push. CI and loops use plain `gate` and act on `blocking[]` themselves.

**Floor.** `debt` by default, so 🔴, 🟠 and 🟡 findings are fixed; `gateSeverityFloor` does not apply. `--severity critical|important|debt` narrows it. Any other value is refused: 🔵 and ⚪ findings are never applied without a user choosing them.

1. **Run the flow above through step 5.** `action` is `none` or `rerun` → there is nothing to fix; go to the summary line.
2. **Check that fixing is allowed.** `applyRefused` in `<runDir>/result.json` is not null → the working tree does not hold the reviewed code (a PR diff, a range that does not end at HEAD, a `--staged` target whose files also carry unstaged edits). Apply nothing, keep the verdict, and add `not fixed: <applyRefused>` to the summary line.
3. **Apply every `blocking[]` entry** with the *Apply-fixes routine* of `phase-4-menu.md`, its *Guardrails* included: Read before Edit, one targeted edit, no new file. The full text of a finding is in `result.json`, under `findings` or `carried`.
4. **Record an outcome for every entry**, also for those not applied: `finalize.py mark --run-dir <runDir> --id F<N> --outcome applied|manual|skipped|guardrail-blocked --reason "…"`, with `--path <file>` when the fix is in another file. An entry without an outcome counts as not fixed. No entry applied → the verdict stands; go to the summary line.
5. **Review the edits.** `plan.py --repo <repoRoot> --follow-up <runDir>` prints a new `runDir` covering the edited files. It can have no `slots`, when the fixes restored the original code: go on all the same, because `close` is what checks the outcomes. `runDir: null` → no file changed, nothing was fixed, and the verdict stands; never emit one on `[]` here. Run Phase 1 on its `workspaces`, submit the `gates` and `brief` slots, then Phases 2 to 2.75 as usual. **A gate command that passed before the fixes and fails after them goes into the `gates` slot as `CRITICAL`**, whatever tier that failure normally gets: a fix that breaks the build must not end in a pass.
6. **New verdict**, from the new `runDir`'s `export.json`, with the same `--severity` and `--out`. An earlier blocking finding is still in it, with its number, unless its outcome is `applied`, its file changed, and the follow-up did not raise it again.
7. **Still `action: fix` → repeat from step 3 once more.** At most 2 fix rounds; after the second the verdict is final, whatever it says.

**Summary line**: the one of *Flow* step 6, extended with `fixed <A>, not fixed <B>, <R> round(s); covers the first review plus the <N> edited files, not a second full review`. When blocked, the list of remaining entries follows, each with the `carryReason` of `result.json` when it has one.

**Never**: commit, push, stage, stash, or roll back; open a menu; ask a question. The fixes are left as unstaged edits, and the caller decides what to do with them. A `--reviewed-sha` value describes the tree before the fixes, so do not combine it with `--fix`.

## REVIEW.md in gate mode

Gate mode runs Phases 0–2.75 unchanged, so a repo's `REVIEW.md` (SKILL.md Step 0.5) is honored headlessly exactly as in an interactive review. This is the supported way to raise the CI bar per repository or per path — a `REVIEW.md` line promoting a class of finding to 🔴 makes it blocking under the default `critical` floor, without touching any config.

**The same lever cuts both ways: a demotion can move a real defect below the floor and turn a blocked gate green.** That is the same trust model as `CLAUDE.md` — text committed to the repo is authoritative — but it has a sharper consequence here, because nobody reads a gate's reasoning. Two limits keep it bounded:

- `REVIEW.md` may recalibrate a finding's severity; it may **not** override the gate mechanism itself. The floor resolution (`--severity` / `gateSeverityFloor`), the ≥ 75 keep threshold, the appendix and `unverified` exclusions, and the fail-closed partial rule are not addressable from `REVIEW.md`.
- **When `REVIEW.md` is itself modified in the reviewed diff, say so in the terminal summary line** — append `(REVIEW.md modified in this diff)`. A change to the rules that grade a diff, arriving inside that same diff, is exactly the shape of a self-approving PR; the gate does not block on it, but it must never pass silently either.

## State & history

Gate mode still runs Phase 2.5's `state.json` lifecycle sweep and appends to `history.jsonl` (it is a real review). Idempotent re-runs on the same SHA reuse prior verdicts via the normal state-reuse fast path. This means a loop that re-invokes the gate on an unchanged tree pays near-zero verifier cost.

Gate mode needs `python3`: without it, stop with a message and exit code 2 — never hand-write a verdict.

Phase 2's per-axis checkpoints (`phase-2-agents.md` → *Checkpoint resume*) apply unchanged, and headless runs are where they pay most: a scheduled or CI gate that is cancelled mid-Phase-2 resumes the axes that had already returned instead of re-spawning all ten, provided HEAD, the diff, the personas and `REVIEW.md` are identical.

## Verdict shape

```json
{
  "tool": "review-all", "mode": "gate",
  "generated_at": "<iso>", "severityFloor": "critical",
  "reviewedSha": "<sha>", "partial": false,
  "pass": false, "action": "fix", "blockingCount": 1,
  "blocking": [
    {"id": "F3", "severity": "CRITICAL", "confidence": 85,
     "file": "src/x.ts", "line": 42, "title": "unguarded null deref",
     "root_cause_key": "missing-null-check:src/x.ts:load", "impact": "…", "fix": "…"}
  ],
  "summary": {"critical": 1, "important": 0, "debt": 2, "suggested": 0, "question": 0}
}
```

`summary` counts all kept findings by tier (context); `blocking` lists only those at/above the floor. `pass` is `false` whenever `blockingCount > 0` **or** `partial` is `true`.

`action` is what the caller does next:

| `action` | When | Meaning |
|---|---|---|
| `none` | pass | nothing at or above the floor |
| `fix` | ≥ 1 blocking finding | repair every `blocking[]` entry using its `fix`, then gate again |
| `rerun` | partial, nothing blocking | there is nothing to repair — run the review again |

**`gate --severity debt` requests a fix for every critical, important and debt finding.** The default floor stays `critical`.

## What gate mode must NOT do

- No `AskUserQuestion` — anywhere in the gate path.
- No Phase 3 prose report, no Phase 4 menu, no ticket/PR writes; no fix application unless `--fix` was passed.
- No blocking on appendix (50–74) or ⚪ QUESTION findings (QUESTION rank is below every normal floor).
- No blocking on an `unverified` finding, whatever it scored — the claim has no observation behind it.
- No silent pass on partial coverage — `--partial` forces a fail.
