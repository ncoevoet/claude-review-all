# Phase 2 — Agent Inputs and Spawn Conditions

Loaded by `/review-all` Phase 2. Lists every parallel agent, the diff slice it receives, and when it runs. `scripts/plan.py` applies all of it: this file is the rule book, not a list of steps to perform — except *Timeouts & retry*, and *Without python3*.

## Contents

- [Agent inputs (per agent)](#agent-inputs-per-agent)
- [Per-agent diff ordering](#per-agent-diff-ordering)
- [Agents to spawn](#agents-to-spawn)
- [Model per axis](#model-per-axis)
- [Effort per axis](#effort-per-axis)
- [Checkpoint resume (per axis)](#checkpoint-resume-per-axis)
- [Chunking large slices](#chunking-large-slices)
- [Timeouts & retry](#timeouts--retry)
- [Without python3](#without-python3)

## Agent inputs (per agent)

All slices are cut from the **filtered diff** — after `--paths` / `--exclude` and the scope prompts of Step 0.1. No agent sees files outside the user-resolved scope, and each gets only the slice it needs:

| Agent | Diff slice |
|-------|-----------|
| Standards (01) | Reviewable diff |
| Bugs & Security (02) | Reviewable diff |
| DRY & Smells (03) | Reviewable diff |
| Consistency & History (04) | Reviewable diff |
| Simplification (05) | Reviewable diff |
| Security Deep Dive (06) | Files with class `security` |
| Performance (07) | Reviewable diff |
| Test Quality (08) | Files with class `test`, plus Added files with class `code` |
| API & Contract (09) | Files with class `contract` |
| A11y & i18n (10) | Files with class `ui` or `i18n` |

**"Reviewable diff" is narrower than "full diff" was.** It is the changed-file set after Step 0.8's pre-dispatch gates — binary, secret paths, the generated/vendor/lock list, and any single file whose diff exceeds `maxFileDiffBytes`. Six of these ten axes receive it, so a lockfile or a `dist/` bundle that slipped through used to be duplicated six times over. What is *not* done here is concern-based narrowing of those six — Performance still sees every reviewable file, not a guess at which files have hot paths. That is where a missed bug would hide, and it is deliberately not attempted.

All agents also read the brief (Project Profile, CLAUDE.md rules, failing Phase 1 gates, PR description if applicable) and the `<previously_dismissed>` digest of dismissed findings from `stateFile`. Related files, callers and `git blame` are looked up by the agent itself. Agents suppress a matching finding only when its location is **unchanged in this diff** — see `agents/_shared.md` → Previously-dismissed findings. (This reverses the earlier "agents don't need the suppression list" stance: feeding the team's own dismissals up front spares re-deriving and re-verifying them; the Phase 2.5 Step 2.5.0 central filter still drops any that slip through, so it remains the guarantee — the digest is a spend-saving hint, not the gate.)

## Per-agent diff ordering

Every agent sees the same diff content, but **each sees the files in a different order**. Attention is not uniform across a long prompt, so ten agents handed an identically ordered diff share the same weak middle; permuting per agent decorrelates that blind spot at zero token cost. (Same lever as the randomized-order passes Cursor's Bugbot reports, and the multi-pass aggregation gain measured in SWR-Bench — here it comes free, because ten passes already run.)

The order is a permutation per agent number, derived from `sha256("<agent>:<path>")` (`scripts/agent-order.py`, applied by `plan.py` when it writes the slices) — reproducible across runs and machines, so a review stays replayable.

Rules:

1. **Apply only when the agent's slice holds ≥ 3 files.** Below that a permutation carries no information.
2. **Chunk composition is computed on the canonical `git` order first; the per-agent order is then applied to the files *within* each chunk.** Chunk membership must stay identical across agents and runs — otherwise related siblings (a source file and its spec) land in different chunks for different agents, and the Phase 2.75 chunk accounting stops being comparable.
3. **Hunks within a file are NEVER reordered.** The unit is the file; a file's hunks stay in source order.
4. **The verifier is unaffected.** It re-reads cited sources by `file:line`, so its judgment is order-independent by construction.

## Agents to spawn

**Spawn conditions are data, not prose.** Each condition below names a *file class* assigned by `scripts/file-classes.json` and evaluated by `scripts/select-agents.py`. The orchestrator spawns the `slots` that `plan.py` prints; it does not re-derive these conditions by reading the diff.

| # | Agent | Persona | Model | Effort | Spawn condition |
|---|-------|---------|-------|--------|-----------------|
| 1 | Standards & Clarity | `01-standards.md` | `sonnet` | `medium` | Always |
| 2 | Bugs & Security | `02-bugs-security.md` | `opus` | `xhigh` | Always |
| 3 | DRY & Code Smells | `03-dry-smells.md` | `sonnet` | `high` | Always |
| 4 | Consistency & History | `04-consistency-history.md` | `sonnet` | `high` | Always |
| 5 | Simplification | `05-simplification.md` | `sonnet` | `medium` | Always |
| 6 | Security Deep Dive | `06-security-deep-dive.md` | `opus` | `xhigh` | Any file with class `security` |
| 7 | Performance | `07-performance.md` | `opus` | `high` | Always |
| 8 | Test Quality | `08-test-quality.md` | `sonnet` | `high` | Any file with class `test`, OR any Added file with class `code` |
| 9 | API & Contract | `09-api-contract.md` | `opus` | `high` | Any file with class `contract` |
| 10 | A11y & i18n | `10-a11y-i18n.md` | `sonnet` | `medium` | Any file with class `ui` or `i18n` |

No axis runs when the reviewable set is empty — a review whose every changed file was excluded spawns nothing and says so. `extraAgents` and `skipAgents` from `.claude/review-all.json` are honoured; `skipAgents` overrides an `Always` row.

**Why this moved out of the personas.** Axes 6, 8, 9 and 10 each still carry an `**Only spawn this agent if** …` / `## Skip if` line, and that line can only execute once the agent is already running. As the sole mechanism it bought nothing: a backend-only diff paid four spawns — persona plus `_shared.md` plus project profile, a measured **73 545-character floor** before any diff — to receive four empty arrays. The persona lines stay as a fallback for a hand-spawned agent; the gate is now the script.

Each agent returns findings with `root_cause_key` (used for cross-agent dedup).

## Model per axis

**Every spawn passes an explicit `model`, and a `subagent_type` of `review-all:reviewer`** (`general-purpose` when the Agent tool does not list it: `make install` copies the skill without the plugin's agents). That type starts without the user's `CLAUDE.md`, the skill list and the editing tools, which no axis uses and every spawn would pay for; the prompt lists the `CLAUDE.md` files that govern the slice instead. Omitting `model` is not "use the default" — it silently inherits the parent session's tier, so a review started on an expensive model runs all ten axes there, including the ones that gain nothing from it. The column above is the source of truth for the orchestrator; the same value is declared in each persona's frontmatter `model:` field so the tier travels with the persona it describes. **An agent whose persona declares no `model` — anything added via `extraAgents` — spawns at `sonnet`.**

The split is by **what the axis has to prove**, not by how important it feels:

- **`opus` — the finding is a claim about behavior.** Bugs & Security, Security Deep Dive, Performance, API & Contract each have to simulate execution, adversarial input, or a downstream consumer to know whether the finding holds at all. That is the reasoning the larger model buys, and it is also where a false negative is most expensive.
- **`sonnet` — the finding is a mismatch against a known shape.** Standards, DRY & Smells, Consistency & History, Simplification, Test Quality, A11y & i18n compare the diff against a convention, a sibling occurrence, a git-history precedent, or a checklist. The evidence is in the diff and the cited file; a bigger model re-reads the same lines to the same conclusion.

Precision is preserved from the other end regardless of tier: **every finding still passes the Phase 2.5 hostile verifier**, so a weaker axis over-flagging costs a verifier call, not a false positive in the report. The asymmetric risk is a missed bug, which is why the behavioral axes stay on `opus`.

Verifiers are out of scope for this table — they already spawn with an explicit model, the `verifierModel` config tier (default `haiku`, see `config-keys.md`), and that covers the Step 2.5b-vote passes too.

## Effort per axis

**Every spawn also passes an explicit `effort`.** The table's Effort column is the source of truth; each persona repeats it in frontmatter `effort:`. An `agentEffort` entry in `.claude/review-all.json` (keyed by persona id, e.g. `"02-bugs-security"`) overrides the column. An agent whose persona declares no `effort` — anything added via `extraAgents` — spawns at `high`. The verifier is not covered by that default: it has no `effort:` on purpose and always spawns at `verifierEffort`.

Why it must be per spawn: the skill's own `effort: high` frontmatter applies only to the turn the skill was invoked in. Every later turn — each background-agent completion, each Phase 4 menu answer — runs at the session's effort (`medium` by default on Opus/Sonnet/Haiku 5.5 in Claude Code, per the model-config docs). Measured on two real reviews' transcripts: the axes ran at `high`, the verifiers at `medium`. Omitting `effort` therefore does not mean "the skill's floor"; it means whatever turn the spawn happened to land in.

The level follows what the axis must *do*, not how important it feels:

- **`xhigh` — simulate execution across lines or files.** Bugs & Security, Security Deep Dive. A cross-line mechanism or a source→sink trace is exactly where stopping early loses the finding. Models without `xhigh` fall back to `high`.
- **`high` — the axis depends on searching beyond the slice.** Performance, API & Contract (consumer lookup), DRY & Smells (existing-helper lookup), Consistency & History (`git log`/`blame`), Test Quality (do the assertions exercise the change). Anthropic's effort docs warn that lower effort is "more likely to skip a search, stop early, or skip a check".
- **`medium` — checklist against evidence already in the slice.** Standards, Simplification, A11y & i18n. Output is mostly 🟡/🔵 and capped by the shared quotas.

No axis runs at `low` by default: skipping a check is the opposite of what a reviewer is for. An `agentEffort` override may still set it — that is the project's explicit choice. The `medium` and `xhigh` choices are not yet eval-measured — `agentEffort` exists so a project can raise or lower one axis without editing the persona.

## Checkpoint resume (per axis)

An interrupted review must not re-pay for the agents that already finished. `finalize.py put` stores each return in the run directory, `<checkpointDir>/<runKey>/findings/<slot>.json` (default `.claude/review-all/checkpoints/`). When the same review is planned again, `plan.py` lands in the same directory and marks those slots `resumed`.

Rules:

1. **The key is all-or-nothing.** `runKey` = sha256 over the skill fingerprint (`SKILL.md`, every `agents/*.md` persona, the rule packs), the reviewed repo's HEAD sha, the exact diff bytes, and a manifest of `REVIEW.md` + `.claude/review-all.json`. The bytes are those of the RESOLVED, FILTERED diff, so a narrowed `--paths` scope never resumes findings of a wider diff. A new commit, an edited working tree, an edited persona or an edited `REVIEW.md` changes the key and nothing resumes. There is no partial or fuzzy match.
2. **Only complete returns are stored.** `put` refuses a malformed array; a timed-out or failed agent never submitted. A chunked axis resumes chunk by chunk. `[]` is a complete result and IS stored.
3. **Stored pre-dedupe, pre-verification.** The file holds the agent's own return. It is independent of `state.json`, which tracks finding lifecycle *across different diffs*; conflating them would let a verified-away finding resurrect, or a diff change go unnoticed.
4. **Resumed counts as returned** in the Phase 2.75 completion gate, and the Phase 3 report names the resumed axes (`references/phase-3-report.md` → *Agents run*) — a reader must never mistake reused findings for a fresh pass.
5. **Gate results never resume.** They need a command run in this session, so `plan.py` clears the `gates` slot and the brief.
6. **Stale files are deleted, not kept.** `plan.py` removes run directories older than 7 days, except the current and the previous run. Force a full re-run by deleting the run directory.
7. **One session per target and checkout.** Two sessions that review the same target in the same checkout at the same time share the run directory, and the later return of an axis replaces the earlier one. Use a worktree for the second.

## Chunking large slices

A single agent's diff slice can blow past the model context window on big refactors. When a slice holds more than `chunkMaxFiles` files (default `40`) or `chunkMaxBytes` bytes of diff (default `200000`; `0` disables either limit), `plan.py` splits it into slots `<axis>.c1`, `<axis>.c2`, …, each respecting both limits:

- a file never spans two chunks; one file above the byte limit gets a chunk of its own;
- every chunk runs with the axis's own `model` and `effort`, and is told which chunk it is and not to speculate about the omitted files;
- `collect` merges the chunks: duplicate keys across chunks collapse into one finding.

An axis has returned only when **all** its chunks returned; a missing chunk follows the retry rule below on its own.

## Timeouts & retry

- Every Phase 2 agent has a wall-clock budget: `agentTimeoutSeconds` (default `600`). Verifiers: `verifierTimeoutSeconds` (default `300`).
- An agent that exceeds its budget, fails, or ends without submitting shows up in the `missing` list of `collect` (exit 3). Re-spawn it ONCE, with the same prompt, `model` and `effort`, preceded by `"Previous run failed (<timeout|error|nothing submitted>). Re-attempting with same inputs."`.
- After one retry, surrender — do not loop. Call `collect --partial`; the report banner names what is missing.
- An agent whose shell is denied cannot submit and returns its array as its message instead: submit it yourself with `finalize.py put --slot <slot>`, unchanged.

## Without python3

The scripts are how the review runs; without them it still runs, by hand and with less:

1. **Plan.** Every changed file is reviewable and every axis spawns, except those whose persona says to skip this diff. Apply `skipAgents`, `extraAgents`, and the chunk limits above. Gate commands come from the root toolchain of Step 0.0.
2. **Prompt.** Paste the blocks in the canonical order of SKILL.md Phase 2: `REVIEW.md`, persona, `_shared.md`, rule packs, profile, gate failures, diff. Read each persona once. Replace `${quota.*}` with the config values (defaults `5` / `3` / `2`, `0` = no limit) and `${codegraphTools.X}` with the resolved tool names. Agents return their JSON array as their message.
3. **Verify.** Group the findings by `root_cause_key` yourself, keep the most severe one, apply the global caps, and spawn one verifier per source agent with `verifier.md`. Apply the score bands of `phase-2.5-verification.md`.
4. **What is lost.** No resume, no finding history (dismissed findings come back, nothing is recorded), no export. Say so in the report's Summary. Gate mode stops with a message instead: its verdict needs `gate-verdict.py`.
