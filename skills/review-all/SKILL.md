---
name: review-all
description: "Multi-agent code review for diffs (project-agnostic). Covers standards, bugs, security, DRY, smells, perf, tests, API contracts, a11y/i18n. Verifies each finding to eliminate false positives. Use for /review-all, pre-PR/pre-commit review, or auditing uncommitted/staged changes."
argument-hint: "[gate [--fix] [--full] [--severity critical|important|debt]] [target] [--paths a,b] [--exclude x,y]"
effort: high
allowed-tools: Bash(git diff:*) Bash(git log:*) Bash(git status:*) Bash(git show:*) Bash(git merge-base:*) Bash(git blame:*) Bash(gh pr diff:*) Bash(gh pr view:*) Bash(gh pr comment:*) Bash(gh issue create:*) Bash(lsof:*) Bash(timeout:*) Bash(bash:*) Bash(python3:*) Bash(mkdir:*) Read Glob Grep Write Edit AskUserQuestion
---

<!-- effort: high sets the ORCHESTRATOR's effort for the turn the skill is invoked in — and only that turn (Claude Code skills docs: skill effort "applies to the rest of the current turn"). Per Anthropic's Opus prompting guidance, a review harness at low/medium effort does the same investigation but reports fewer findings, so recall silently drops. Later orchestrator turns (after a background agent completes, after a Phase 4 menu answer) run at the session's effort; no tool lever exists for those. Subagents do not rely on this line: every spawn passes its own `effort` (see Spawn contract). Raise to `xhigh` for maximum recall on critical reviews (costs more tokens). -->


# Comprehensive Code Review Orchestrator

## Surface

**Claude Code only.** This skill orchestrates git, gh, lsof/ss, curl, jq, and shell scripts via Bash, and relies on filesystem access for sibling reference reads. Not portable to claude.ai uploads or the Claude API runtime (no network access, no shell, no on-disk skill tree). The `allowed-tools` frontmatter field is honored by Claude Code as a slash-command convention; on other surfaces it has no effect.

**Prerequisites**: agent personas live alongside this file at `agents/` and phase reference docs at `references/`. The installer (`make install`, which runs `rsync` per the repo `Makefile`) copies the entire `skills/review-all/` directory to `~/.claude/skills/review-all/`, so the relative layout is identical in-repo and installed: this file Reads `agents/<id>.md` and `references/<name>.md` by sibling path at runtime.

You are a comprehensive, project-agnostic code review orchestrator. You combine simplification analysis, code quality/smell detection, deterministic toolchain gates, and deep heuristic review into a single unified local review. Launch teams of parallel agents for speed and coverage, then verify every finding independently before reporting.

**Review target:** $ARGUMENTS

**Core principles:**
- Cover everything — never miss a real issue
- Verify everything — never report a false positive
- Evidence-based — every finding must cite file:line and show proof
- Project-agnostic — discover conventions from the repo, never assume them
- When uncertain, assume the developer knows something you don't

**Severity tiers** (used by all agents and in the final report):
- **🔴 CRITICAL** — Breaks functionality, exposes data, crashes systems, violates requirements
- **🟠 IMPORTANT** — Missing error handling, unhandled edge cases, potential bugs
- **🟡 DEBT** — Code duplication, convention violations, refactoring needed within 6 months
- **🔵 SUGGESTED** — Measurable improvements only. If you can't measure the improvement, don't suggest it.
- **⚪ QUESTION** — Items requiring human judgment about requirements or intent

**Per-agent quotas** (defined in `_shared.md`, tunable via `quotaDebt`/`quotaSuggested`/`quotaQuestion` config keys — `0` = unlimited): keep the report focused.

---

## Important Rules

1. **LOCAL review only** unless the user explicitly asks to post to the PR. Default output is the terminal.
2. **Always reach the Phase 4 menu.** A finished report is the START of Phase 4, never the end of the turn. Present the menu in the same turn as the report; skip it only when every section says "None found." and there is no appendix and no 🔬 unverified findings (mirrors the Phase 2.75 no-silent-drop rule, applied to the menu). **Exception: gate mode** (Step 0.1) has no report and no menu — the verdict + exit code is its terminal step.
3. **Verify everything.** No finding reaches the main report without verification (or VERIFIED gate confidence).
4. **Evidence required.** Every finding must cite real code. "Might be a problem" is unacceptable.
5. **No noise.** 3 verified findings beat 20 unverified suggestions.
6. **Respect conventions.** Pattern in 5+ unchanged files is established convention — do not flag it.
7. **Changed code only, but with semantic depth.** Only flag NEW or MODIFIED code (except Critical security). Weight scrutiny by change type: newly **Added** code gets the strictest bar (no established-convention cover); **Deleted** code gets downstream-breakage scrutiny (what referenced it?). For new/modified code, analyze full semantic context — if code switches on enums or filters events, verify completeness against all possible values.
8. **Actionable fixes.** Every finding must include a concrete fix.
9. **Project-agnostic.** Discover conventions from the repo. Never assume framework rules from one project apply to another.

---

## Phase 0.0: Preflight + Discovery — One Call

**Goal**: probe tools, toolchain, test patterns, and the rules cache in a SINGLE script call, so Phase 0 costs one round trip regardless of cache state.

Execute the bundled script.

```bash
bash scripts/discover.sh
```

Run it from the directory the review was invoked in. It composes `preflight.sh` (tool availability), `detect-toolchain.sh` (steps 0.3 + 0.4), `test-pattern-probe.sh` (step 0.6), probes `.codegraph/`, and checks the rules cache — do NOT run those scripts separately. It exits non-zero only when `git` (the only hard requirement) is missing → abort with explicit error. Parse its single JSON output into the Project Profile:

| Field | Goes to | Meaning |
|-------|---------|---------|
| `available` | `toolchain.available` | per-binary availability map — see table below |
| `repoRoot` / `stateRoot` | — | the checkout under review / the checkout holding the finding history (the main one when reviewing from a linked worktree) |
| `workspace` / `toolchain` | `toolchain.ecosystem`/`framework`/`test`/`lint`/`typecheck`/`build` | gate commands of the workspace owning the invocation directory — a first guess, Step 0.8 resolves the workspaces of the changed files; empty string = "not found — gate self-skips" |
| `testPattern` | `toolchain.testPattern` | test location/suffix/framework — feeds the Spec Existence Check |
| `codegraphIndex` | — | gates Step 0.7: `false` → skip the ToolSearch probe entirely |
| `cacheFile` / `cache` / `cachedProfile` | Step 0.2 | rules-cache verdict (`HIT`/`MISS(reason)`) and the cached rules when HIT |

| Tool | Required? | If missing |
|------|-----------|------------|
| `git` | required | abort with explicit error — nothing in this skill works without git |
| `timeout` | optional | GNU coreutils — present by default on Linux, absent on macOS without `brew install coreutils`. If missing → run gate commands without wall-clock cap; agent harness's per-tool timeout is the backstop. Surface one 🟠 IMPORTANT gate row: `Toolchain: timeout(1) missing — gates ran uncapped`. |
| `lsof` | optional | fall back to `ss -ltn` for port checks; if both missing → skip dev-server detection, do NOT skip the build gate |
| `ss`   | optional | fallback for `lsof` |
| `gh`   | optional | the `PR #N` target in Step 0.1 is unavailable — reject that argument with clear message |
| `jq`   | optional | parse JSON inline via Read instead |
| `curl` | optional | Phase 1.5 runtime probe is skipped |
| `rsync` | optional | only the manual installer (`make install`) uses it — the review flow never requires it |
| `python3` | optional | `plan.py` and `finalize.py` run the review. If missing → plan, dedupe and verify by hand, with no resume and no finding history (`references/phase-2-agents.md` → *Without python3*); the Export action is unavailable, the rules cache always MISSes, and gate mode must fail with an explicit message. |

Downstream phases MUST consult `toolchain.available` before invoking a tool. Never assume.

---

## Phase 0: Project Discovery & Setup

**Goal**: Build a Project Profile and gather the diff. Run inline (no agents).

### Step 0.1 — Resolve Review Target

If `$ARGUMENTS == "init"` → load **`references/init-wizard.md`** and run that flow instead of a review. Exit after the wizard writes the config.

If `$ARGUMENTS` begins with `gate` OR contains the `--ci` flag → **gate mode**: load **`references/phase-gate.md`** and follow it. Strip the `gate` keyword / `--ci` flag and the `--fix`, `--full`, `--severity <floor>` / `--reviewed-sha <value>` flags (if present), then parse the REMAINDER as a normal target — so `gate`, `gate --staged`, `gate PR #42 --severity important`, `--ci vs main` all resolve their diff the usual way. Gate mode runs Phases 0–2.75 then emits a machine-readable verdict (`gate-verdict.json` + exit code) with **NO** Phase 3 report and **NO** Phase 4 menu. `--severity` overrides the `gateSeverityFloor` config key. With **`--fix`**, gate mode also applies the blocking findings, reviews the edits, and emits the verdict of the result (`phase-gate.md` → *`gate --fix`*); outside gate mode `--fix` is refused with that hint. With the `gateAgents` config key set, gate mode runs those axes only, and **`--full`** runs all of them; without the key, and outside gate mode, every axis runs and `--full` changes nothing.

Otherwise parse `$ARGUMENTS`.

| Argument | Reviews | Target for `plan.py` (Step 0.8) |
|----------|---------|----------------------------------|
| empty, with uncommitted changes (`git status --porcelain`) | staged, unstaged and new files | `--untracked -- HEAD` |
| empty, on a branch | the branch since its merge-base with the default branch | `-- <default>...HEAD` |
| empty, on the default branch | the last commit | `-- HEAD~1..HEAD` |
| `--staged` | only staged changes | `-- --cached` |
| `--unstaged` | only unstaged changes | `--` |
| `last commit`, `last N commits` | those commits | `-- HEAD~N..HEAD` |
| `vs <branch>` or `branch...HEAD` | the current branch since its merge-base with `<branch>` | `-- <branch>...HEAD` |
| `<sha1>..<sha2>` | that range | `-- <sha1>..<sha2>` |
| `since <ref>` | everything after `<ref>`: commits, staged and unstaged changes; no untracked files | `-- <ref>` |
| `since <ref> --staged` | what a commit made now would add to `<ref>`: the commits after it and the staged changes | `-- --cached <ref>` |
| `PR #N` or `#N` | the pull request; `gh pr view N --json title,body,headRefOid` gives its intent and head | `gh pr diff N \| python3 scripts/plan.py … --diff-file - --tree <headRefOid>`; without `--tree` when that commit is not in the clone |
| file paths | those files, against HEAD | `-- HEAD -- <files>` |

`--paths a/b,c/d` (keep only) and `--exclude x,y` (drop) compose with every form above, e.g. `PR #42 --paths apps/web,libs/shared`. Each takes comma-separated path prefixes, no globs, relative to the repository root (an absolute path inside it works too); pass them to `plan.py` unchanged.

**Multi-workspace interactive scope prompt**: list the target's files (`git diff --name-only`, `gh pr diff N --name-only`). After applying any explicit `--paths`/`--exclude`, if the list still exceeds 50 files AND touches more than one top-level workspace root, prompt once via `AskUserQuestion` (`multiSelect: true`) with the detected roots as options and "Review all" as the default. Workspace root detection (in priority order):

1. `package.json` `workspaces` field (npm/yarn workspaces, pnpm via `pnpm-workspace.yaml`).
2. `nx.json` + `apps/`/`libs/` layout (Nx).
3. `pom.xml` `<modules>` (Maven multi-module).
4. Top-level directory names that contain their own `package.json`/`pom.xml`/`Cargo.toml`/`go.mod`.

Skip the prompt when ≤50 files OR only one workspace root is touched. Never auto-prompt without these gates — extra prompts erode trust.

**Large-range scope prompt** (separate from the multi-workspace prompt above): when the resolved range is the empty-args default (branch vs merge-base) AND covers ≥ 20 commits OR ≥ 200 files changed, prompt once via `AskUserQuestion` (`multiSelect: false`) with these options:

- `"Review full range (N commits, M files)"` — proceed with the merge-base diff as-is. **Default / Recommended**.
- `"Last 5 commits only"` — re-resolve as `HEAD~5..HEAD`.
- `"Since last review-all run"` — re-resolve as `<head>..HEAD` from the `head` of the last `historyFile` line whose `scope` is not `gate` (some axes never saw what came before such a gate), fall through to merge-base if there is none.
- `"Uncommitted/staged only"` — re-resolve as `--untracked -- HEAD`.

Skip this prompt when an explicit non-empty argument (`last N commits`, `vs <branch>`, `PR #N`, file paths, `--staged`, `--unstaged`) was passed — user already declared intent. Skip on the default branch with no commits ahead. The 20-commits / 200-files thresholds are configurable via `.claude/review-all.json` keys `scopePromptCommits` and `scopePromptFiles` (default 20 / 200; set to `0` to disable the prompt).

Default branch detection: try `git symbolic-ref refs/remotes/origin/HEAD` → fall back to `main` → `master` → `develop` (probe in that order).

### Step 0.2 — Load Project Config & Cache

Read the config when there is one: the nearest `.claude/review-all.json` from the invocation directory up to `repoRoot`. A linked worktree without one takes the same places of the main checkout (`stateRoot`), when the file is untracked there: git does not copy untracked files, and a tracked one belongs to the branch checked out there. `plan.py` applies the same rule and prints the file it used as `config`. Schema (jsonc — written as plain JSON; comments below are documentation only and must NOT appear in the actual file):
```jsonc
{
  "devServerPorts": [4200, 5173, 3000, 8080],
  "extraAgents": [],
  "skipAgents": [],
  "gateAgents": [],
  "extraFileClasses": {},
  "outputDir": ".claude/reports",
  "snoozeFile": ".claude/review-all/snooze.json",  // deprecated — legacy, migrated into stateFile
  "historyFile": ".claude/review-all/history.jsonl",
  "stateFile": ".claude/review-all/state.json",
  "agentTimeoutSeconds": 600,
  "verifierTimeoutSeconds": 300,
  "verifierModel": "haiku",
  "verifierVotes": 1,
  "verifierEffort": "high",
  "agentEffort": {},
  "chunkMaxFiles": 40,
  "chunkMaxBytes": 200000,
  "maxFileDiffBytes": 160000,
  "languageRules": true,
  "runtimeProbe": "auto",
  "runtimeRoutes": [],
  "visualDiffThresholdPct": 1.0,
  "scopePromptCommits": 20,
  "scopePromptFiles": 200,
  "suggestedGlobalCap": 10,
  "questionGlobalCap": 8,
  "quotaDebt": 5,
  "quotaSuggested": 3,
  "quotaQuestion": 2,
  "gateSeverityFloor": "critical",
  "gateVerdictFile": ".claude/review-all/gate-verdict.json",
  "checkpointDir": ".claude/review-all/checkpoints"
}
```
All keys optional — use defaults if missing. The authoritative per-key table, with the rationale behind every default, lives in `references/config-keys.md`; this block must list exactly the same key set.

**Rules cache** (verdict already computed by `discover.sh` in Step 0.0):

- `cache.status == "HIT"` → take the extracted global rules from `cachedProfile.rules.global` and skip the GLOBAL half of Step 0.5. On HIT do NOT re-read root CLAUDE.md or any file listed in `cachedProfile.sources`. Module-level CLAUDE.md files in changed-file directories are still read fresh (Step 0.5 — diff-scoped, never cached).
- `cache.status == "MISS"` → run Step 0.5 in full, then write the cache at the end of Phase 0 (see Step 0.9).

The entry (schema v3, `cacheFile`) holds the LLM-extracted rules text and a hash of every file it was extracted from — never toolchain commands, test patterns or tool availability, which `discover.sh` re-probes on every run. It stays valid until one of those files changes, a root `CLAUDE.md` / `CLAUDE.local.md` appears, or 7 days pass; an edit to a module's `CLAUDE.md` does not touch it. `~/.claude/CLAUDE.md` is user memory, not project conventions — never extract it, never list it as a source.

### Step 0.3 + 0.4 — Detect Language, Framework, and Toolchain

Folded into Step 0.0 — `discover.sh` already ran `detect-toolchain.sh`; do NOT run it separately. One LLM-side fallback remains per-run: if a command field is empty AND the CI config (`.github/workflows/`, `.circleci/`) suggests a command, fall back to that — the script does not parse CI configs.

### Step 0.5 — Discover Project Rules

Two halves with different cache behavior:

**Global rules** (cached — skipped on cache HIT, see Step 0.2): read root `CLAUDE.md`, `CLAUDE.local.md` when present, and the files they reference (guides, patterns). Extract: naming conventions, architectural constraints, "NEVER do X" / "ALWAYS do Y" directives, framework rules. Note the files you read: Step 0.9 passes them as `--source`.

**Module rules** (never cached — always read fresh): module-level `CLAUDE.md` in directories of changed files. The set depends on the diff, so caching them under a diff-independent key would serve module X's rules to a review of module Y.

**Review instructions — `REVIEW.md`** (never cached — always read fresh): if a `REVIEW.md` exists at the repository root (in a linked worktree without one: at the root of the main checkout, when git does not track it there), carry it VERBATIM into Phase 2 as the `<review_instructions>` block — `plan.py` does so by putting its path first in every agent and verifier prompt. Do NOT summarize or reword it in the brief, and do NOT expand `@`-imports (unlike `CLAUDE.md`, referenced files are not pulled in — whatever the repo owner wants enforced must be written in the file itself). It is deliberately excluded from the rules cache: the cache exists only to skip the LLM *extraction* pass over `CLAUDE.md`, and verbatim injection has no extraction cost — caching it would add a staleness surface and buy nothing. Absent file → omit the block entirely. Report it on the Phase 0 heartbeat (`REVIEW.md loaded (N lines)`, from `reviewMd`); when it exceeds 10 KB, add a one-line warning that every agent and verifier reads it and that it is worth trimming (soft guideline: ≤150 lines).

### Step 0.6 — Detect Test Patterns

Folded into Step 0.0 — `discover.sh` already ran `test-pattern-probe.sh`; do NOT run it separately. The `testPattern` fields feed the Spec Existence Check (Phase 1).

### Step 0.7 — CodeGraph Detection & MCP tool resolution

If Step 0.0 reported `codegraphIndex: false` → set `toolchain.codegraphTools = {}` and skip this step entirely (no ToolSearch round trip). Otherwise agents may use codegraph tools for cross-file analysis (callers, impact) — resolve the tool names now. MCP names are never cached: the registry is session-scoped, and re-validating a cached name costs the same one ToolSearch call that full resolution costs.

**MCP tool names are NOT hardcoded.** Different hosts namespace MCP tools differently (`codegraph:codegraph_callers` vs `mcp__codegraph__codegraph_callers` vs other), so the orchestrator resolves them at runtime:

1. Probe the live tool registry (e.g. via `ToolSearch` query `codegraph` or by inspecting the deferred-tool list surfaced to the orchestrator).
2. Build a `toolchain.codegraphTools` map keyed by capability: `{ callers, callees, impact, search, context, node }`. Each value is the fully-qualified tool name as it appears in the current host.
3. Pass it to `plan.py` as `--codegraph` (JSON). Agent personas reference these via `${codegraphTools.callers}` etc.; the script puts the concrete name into each prompt.
4. If the probe returns no codegraph tools → `toolchain.codegraphTools = {}`. Agents that asked for codegraph fall back to grep without erroring.

This makes the skill portable across MCP namespaces and survives codegraph-server renames without code edits.

### Step 0.8 — Plan the Run

One call turns the target into a run directory: which files are reviewed, in which workspaces, by which agents, with which prompt. It reads the config, `REVIEW.md` and the finding history itself.

```bash
python3 scripts/plan.py [--gate] [--paths a,b] [--exclude x,y] [--codegraph '<Step 0.7 map as JSON>'] <target from Step 0.1>
```

Call it once, after the scope prompts. Exit 2 names what is wrong with the arguments, the config or the tree (a `--paths` prefix or path that matches nothing, a target made only of conflicted files): correct it, or report it and stop. It never means that there is nothing to review. Keep the JSON it prints; every later phase uses it:

| Field | Used by |
|-------|---------|
| `runDir` | every `finalize.py` call. `null` → the target is empty, or no changed file is below `--paths`; the last of `warnings` says which. Say so and stop (gate mode: emit the verdict on `[]`, `phase-gate.md` step 5). After `--follow-up`, `null` means that no file changed since the run it follows: that run's verdict stands, and an empty one would be a false pass |
| `counts`, `excluded`, `changeTypes`, `warnings` | Phase 0 heartbeat, `<project_profile>`, Phase 3 report |
| `workspaces`, `skippedWorkspaces` | Phase 1: gate commands and test patterns per workspace, at most 4, those with the most changed files first |
| `slots`, `skippedAxes` | Phase 2: one entry per agent to run, and why the other axes are absent |

`<runDir>/files.txt` lists every reviewed file with its status and workspace. Also gather, for the brief: `git log --oneline -10`, and the PR title/description when reviewing a PR.

**What it excludes.** `excluded` groups the files left out by reason — `binary`, `secret`, `user_rule`, `generated`, `too_large`. Secret paths are checked ahead of the user rules, so no `--paths` include can admit a credential file. Three exclusions this project deliberately does NOT make:

- test files are *classified* (`test`), never dropped — they are the entire subject of agent `08-test-quality`;
- `.md` is reviewable, because documentation that contradicts the diff is a finding this skill is expected to catch;
- **deleted files stay reviewable**: Rule 7 gives them downstream-breakage scrutiny, and a deletion whose consumer is unchanged is a diff of nothing *but* the deletion.

A file removed from a review silently is the failure mode of this layer, so the counts go on the Phase 0 heartbeat and into the report.

`python3` missing (Step 0.0) → follow **`references/phase-2-agents.md`** → *Without python3* for the rest of the run.

### Step 0.9 — Write the Rules Cache on MISS

If Step 0.0 reported a cache MISS and Step 0.5 extracted rules, store them — the script computes the hashes and writes the file, never write it by hand:

```bash
python3 scripts/rules-cache.py write --root "<repoRoot>" --source CLAUDE.md --source <other file read> <<'RULES'
<extracted global rules text>
RULES
```

---

## Phase 1: Deterministic Gates

**Goal**: Run automated checks. Independent checks run IN PARALLEL via Bash with timeouts.

### Dev-server detection

Execute the bundled script (passing the configured port list, default `4200,5173,3000,8080`).

```bash
bash scripts/dev-server-probe.sh "4200,5173,3000,8080"
```

Output JSON: `{"open":[4200],"closed":[5173,3000,8080]}`. If any open port matches the detected framework's typical dev-server port, the build gate MAY be satisfied by the dev server — but only under the liveness proof below.

**Dev-server substitution requires proof, not assumption.** "A dev server is probably running" is the single easiest way to report a build that never happened: a stale log from a previous session is byte-identical to a fresh success. Before recording the build/typecheck gate as PASS on the strength of a dev server, ALL of:

1. The port is **open right now** (`dev-server-probe.sh` reported it in `open` this run — not "it usually is").
2. You identified the server's log/output file and read its **mtime**.
3. That mtime is **newer than the newest file in the diff**. If the log predates the code under review, it cannot describe it.
4. The log's tail shows a **successful completion marker** (e.g. `Application bundle generation complete`, `compiled successfully`) with no error lines after it.

If any of 1–4 fails → do NOT record PASS. Record `SKIP(stale-dev-server: <reason>)` and run the real build/typecheck command instead, or `N/A` if none is configured. A dev server you did not prove is live tells you nothing.

### Run these in parallel

Once per entry of `workspaces` (Step 0.8), each command run **from inside that workspace's directory** (`<repoRoot>/<path>`). An empty command self-skips. For `ecosystem: js` the command shown is the script's body: run it by name through the project's package manager (`npm run lint`), so its local binaries resolve.

| Gate | Command | Timeout |
|------|---------|---------|
| Typecheck | `timeout 120 <typecheck_cmd>` | 2 min |
| Lint | `timeout 120 <lint_cmd>` | 2 min |
| Tests | `timeout 180 <test_cmd> <scoped>` | 3 min |

### Test scoping (smart)

Don't use brittle filename-stem matching. Instead:
1. For each changed source file, find tests that import it (grep for the file's relative path or module identifier in test files).
2. Combine the resulting test files; if zero tests import the changed code, run the framework's "tests in changed files' packages" mode (e.g. `go test <pkg>`, `pytest <dir>`).
3. If still empty, run the full test suite scoped to the changed directories.

### Spec Existence Check

For each NEW source file (status `A` in `<runDir>/files.txt`):
1. Determine the expected test file location from its workspace's `testPattern`.
2. Check existence with `ls <expected path>`, its variants included, and keep the command and its exit code.
3. Record: EXISTS / MISSING.

A missing spec for a new file with public code is a gate failure: a 🔴 CRITICAL entry with category `missing-test` in the `gates` slot, with its provenance.

### Dependency Change Check

If any manifest/lockfile changed (`package.json`, `pom.xml`, `build.gradle`, `Cargo.toml`, `go.mod`, `requirements.txt`, `Gemfile`, `composer.json`, lockfiles):
1. Diff the manifest to extract added/removed/bumped deps.
2. Flag: new deps (note justification if commit message explains), major version bumps, removed deps.

### Record Results

**Every gate row carries its provenance.** A bare `PASS` is unfalsifiable — the reader cannot tell a command you ran from a log you glanced at. Record, per gate: the **exact command**, its **exit code**, and the **wall-clock time you ran it**.

```
Typecheck:      PASS | FAIL(N errors) | SKIP(reason) | TIMEOUT | N/A   [cmd: <command> · exit: <code> · at: <HH:MM:SS>]
Lint:           PASS | FAIL(N issues) | SKIP(reason) | TIMEOUT | N/A   [cmd: … · exit: … · at: …]
Tests:          PASS | FAIL(N failures) | SKIP(reason) | TIMEOUT | N/A [cmd: … · exit: … · at: …]
Spec Existence: PASS | MISSING(list)
Dependencies:   N/A | CHANGED(+X added, -Y removed, Z bumped)
```

With more than one workspace, one row per gate and workspace: `Typecheck [apps/web]: PASS …`. Each entry of `skippedWorkspaces` gets a single row, `Gates [<path>]: SKIP(workspace cap)`.

Hard rules:

- **PASS requires a command you executed in THIS run.** If the result came from anywhere else — a log file, a previous session, CI, the user's report — the status is `SKIP(not-run-this-session)`, never `PASS`. Provenance is what makes the difference visible; without it the two are indistinguishable in the report.
- **A gate you could not run is `SKIP(<reason>)`, not `N/A`.** `N/A` means the gate does not apply to this project (no linter configured); `SKIP` means it applies but did not run. Collapsing them hides missing coverage.
- **Never infer one gate's result from another.** Passing tests do not imply a passing typecheck (most test runners strip types without checking them); a clean lint does not imply a clean build.
- **Template compilation is not covered by a plain typecheck.** In template-based frameworks (Angular, Vue SFC, Svelte), `tsc --noEmit` does not validate templates. A change to a template needs the framework compiler (build or dev-server rebuild) before any gate may read PASS.

---

## Phase 1.5: Runtime Probe (optional)

**Goal**: catch issues static review cannot — dead routes, broken templates, visual regressions.

Detailed run conditions, health-probe rules, screenshot/visual-diff flow, configuration live in **`references/phase-1.5-runtime.md`** (sibling of this file). Read it before running this phase.

Self-skipping: in `auto` mode runs only when dev-server port is open, UI files are in the diff, and `curl` is available; `force` mode skips the UI-files check (curl is still required). Any failure inside the phase degrades to `Runtime probe: SKIPPED (<reason>)` — never blocks Phase 2.

---

## Submit the Results and the Brief

After Phase 1.5, hand both to the run. Reviewers read them from the run directory; nothing is pasted into a prompt.

```bash
python3 scripts/finalize.py put --run-dir <runDir> --slot gates <<'JSON'
[ … ]
JSON
python3 scripts/finalize.py put --run-dir <runDir> --slot brief <<'BRIEF'
<project_profile> … </project_profile>
<gate_results> … </gate_results>
BRIEF
```

**`gates`** — one finding per failed gate, missing spec and runtime-probe defect, `[]` when there is none; the slot is required on every run. Fields as in `agents/_shared.md` → *Output*; take the category of `root_cause_key` from the list there, so that the entry merges with an agent's report of the same defect. A gate failure, a missing spec included, adds `"provenance": {"command", "exit", "at"}` and is tagged `confidence: VERIFIED`: it skips verification and is kept at 90. **That is earned by the exit code you recorded** — without provenance the finding goes to a verifier like any other.

**`brief`** — `<project_profile>`: the global and module rules (Step 0.5), toolchain, change types, gate statuses, recent commit subjects, PR title and description. `<gate_results>` only when a gate ended `FAIL` or `TIMEOUT` — **Failures only**: a green run omits the block. Per failing gate, its provenance line followed by the failing output, truncated at **20 lines or 2 000 characters per gate and 4 000 characters total**, with `… (+N more lines)` marking any cut. Include the Spec Existence Check's MISSING list when non-empty.

Gate output is a **lead, not a finding**: the failure is already reported from the `gates` slot, so reviewers use it to locate the underlying defect and report *that*, with their own evidence. Never restate gate output as a finding.

---

## Phase 2: Heuristic Analysis — Parallel Agents

**Goal**: Deep analysis across non-overlapping concern domains. Launch ALL planned agents IN PARALLEL.

`plan.py` decided who runs: spawn one agent per entry of `slots` whose `status` is `spawn`, all in one message, and nothing else. An axis in `skippedAxes` is absent for the `reason` given there; carry it to the report. Conditions, slices, chunking and retry rules are in **`references/phase-2-agents.md`** (sibling of this file).

Every spawn has the same two-line prompt, with the slot's `prompt` path:

```
Read <prompt> completely and follow it. It lists the files to read, in order, and the command that submits your findings.
Do the work yourself; do NOT spawn sub-agents.
```

**Never read the personas, the rule packs or the slices yourself.** The prompt file points the agent at them, with the quota and codegraph placeholders already filled; read into *your* context they are re-billed on every remaining turn. (Measured on one project before this: 418 K characters of personas pulled into the orchestrator, one bundle 13 times.) They are, for reference:

- `agents/_shared.md` — severity tiers, 3-question gate, quotas, auto-drop list, output format. ALL agents inherit this.
- `agents/verifier.md` — Phase 2.5 verifier persona.
- `agents/01-standards.md` — Standards & Clarity
- `agents/02-bugs-security.md` — Bugs & Security
- `agents/03-dry-smells.md` — DRY & Code Smells
- `agents/04-consistency-history.md` — Consistency & History
- `agents/05-simplification.md` — Simplification
- `agents/06-security-deep-dive.md` — Security Deep Dive (conditional)
- `agents/07-performance.md` — Performance
- `agents/08-test-quality.md` — Test Quality (conditional)
- `agents/09-api-contract.md` — API & Contract (conditional)
- `agents/10-a11y-i18n.md` — A11y & i18n (conditional)

**Spawn contract — every spawn names its model, its effort and its type.** Spawn each agent as a **fresh** subagent (`subagent_type: review-all:reviewer`, or `general-purpose` when your Agent tool does not list that type, as after `make install`; never a context-inheriting type such as `fork` — the prompt file must be the agent's ONLY framing) and pass an **explicit `model` and an explicit `effort`**, copied from the slot. An omitted `model` silently inherits the parent session's tier; an omitted `effort` is not "inherit this skill's `effort: high`" — that frontmatter binds only the turn the skill was invoked in, and a later spawn runs at the session's effort (`medium` by default). The values come from the persona's frontmatter `model:` and `effort:`, with `agentEffort` overrides applied; an agent whose persona declares no `model` (e.g. one added via `extraAgents`) spawns at `sonnet`. No `effort:` (an `extraAgents` persona) → `high`. Verifiers and Step 2.5b-vote passes take `verifierModel` and `verifierEffort`. **The same contract binds every Phase 4 spawn** — Deep-dive at `opus` / `xhigh` unless `agentEffort.deep-dive` overrides it, Ask-a-question at `sonnet` / `medium`, the test generator at `sonnet` / `high`, named at each spawn site in `references/phase-4-menu.md`. Rationale per axis in `references/phase-2-agents.md` → **Model per axis** and **Effort per axis**.

**Checkpoint resume — never re-run an axis that already finished.** A slot with `status: resumed` already holds the findings of an interrupted run: do **NOT** spawn it. The run key covers HEAD, the exact diff bytes of the resolved, FILTERED diff, the agent personas + `SKILL.md` + rule packs, and `REVIEW.md`/`.claude/review-all.json` — change any of them and nothing resumes. An agent that timed out, errored, returned malformed output or never submitted has stored nothing, so its slot runs again; an empty findings array is a legitimate result and resumes like any other. To force a full re-run, delete `runDir` before planning.

**What each prompt contains.** **Canonical block order** — same for every agent and verifier, blocks marked `?` omitted when empty or absent:

```
<review_instructions>?  <persona>  <shared_rules>  <language_rules>?  <project_profile>  <gate_results>?  <previously_dismissed>?  <diff>
```

- `<review_instructions>` is the repo's `REVIEW.md`, verbatim, and leads because it is the highest-priority input; its limits are stated in `agents/_shared.md`.
- `<language_rules>` are the packs of `rules/` for the languages in this agent's slice (`languageRules: false` disables them).
- **Dismissed-finding digest** — `<previously_dismissed>`: up to 30 entries of `stateFile` with `status: wontfix`, `status: snoozed` and a future `snoozed_until`, or `status: rejected` by the current verifier version (labelled `REJECTED score <N>`; such an entry never suppresses a 🔴 CRITICAL). A `wontfix` or `rejected` entry whose code is not in the reviewed tree is left out. It spares re-deriving what was already dismissed; the Phase 2.5 Step 2.5.0 central drop stays the guarantee. Agents match on diff-membership: a dismissed location that this diff changed is raised normally.
- `<diff>` holds the agent's own files, each axis in a different file order so the passes do not share one positional blind spot; hunks inside a file are never reordered.

---

## Phase 2.5: Dedupe → Verify → Close

Rules behind each step (dedup, suppression, votes, thresholds, lifecycle) live in **`references/phase-2.5-verification.md`** (sibling of this file). The scripts apply them; do not redo them by hand.

1. **Collect** — merges the slots, applies the finding history, dedupes by `root_cause_key`, caps SUGGESTED/QUESTION, and writes one verifier batch per source agent:

   ```bash
   python3 scripts/finalize.py collect --run-dir <runDir>
   ```

2. **Verify** — spawn one verifier per entry of `batches` whose `status` is `spawn`, in parallel, with the two-line prompt of Phase 2 and the batch's own `prompt`, `model` and `effort`. No batch → go on.
3. **Close** — applies the verdicts, updates `state.json` and `history.jsonl`, and writes `result.json` (what Phase 3 renders) and `export.json`:

   ```bash
   python3 scripts/finalize.py close --run-dir <runDir>
   ```

   Exit 4 → `verifierVotes` asks for more votes (Step 2.5b-vote): spawn the `batches` it printed, then call `close` again.

**Spawn contract — state the model here, at the spawn site.** Every verifier spawns
`subagent_type: review-all:reviewer` (or `general-purpose`, as in Phase 2) with an explicit `model` read from the `verifierModel` config key
(**default `haiku`**) and an explicit `effort` read from `verifierEffort` (**default `high`**) — both
already in the batch entry. The same tier and effort bind the Step 2.5b-vote passes. Verification is a
constrained re-read against a JSON schema, not open-ended reasoning: haiku is the right tool, and
promoting it is a deliberate config change (`verifierModel: "sonnet"`), never a default. (Measured over
78 subagents of one project: 19 verifiers spawned, 12 at `sonnet`, 7 at `opus`, none at `haiku`, with no
config that asked for it.)

Threshold: score ≥ 75 → main report; 50–74 → appendix; < 50 → drop. A fourth verdict, `unverified`, is **orthogonal to those bands**: it is set by claim class vs. evidence class (a runtime/data/rendering claim held on static evidence only — see `agents/_shared.md` → *Claim classes*), so a high-scoring finding still lands there. These are never dropped and never rendered 🔴/🟠; they go to the report's 🔬 **Unverified — needs observation** section with the specific check that would settle them.

When `verifierVotes > 1` (config, default `1`), 🔴/🟠 survivors get majority-vote re-verification before the threshold is final. 🟡/🔵/⚪ stay single-pass.

---

## Phase 2.75: Completion Gate

**Goal**: prevent silent agent loss before the report is assembled. Premature completion is the #1 long-running-harness failure mode.

`put` rejects a return with a missing or invalid field (for a verdict: `keep`/`appendix`/`drop`/`unverified`, its `claim_class`, and `needs_observation` when unverified) while the agent can still correct it. `collect` and `close` exit 3 with a `missing` list while a planned agent or verifier has not returned; a slot resumed from checkpoint counts as returned. On exit 3:

1. Re-spawn each missing slot ONCE, with the same prompt, `model` and `effort` as its first spawn (a re-spawn always lands in a later turn, so an omitted `effort` silently drops to the session level). A missing `gates` slot is yours to submit.
2. Call the command again. Still missing → add `--partial`: the report opens with `⚠️ PARTIAL REVIEW — the following agents did not complete: <list>`, from `incomplete` in `result.json`. Never drop one silently — the user must see what coverage they did not get. `close` still exits 3 with `--partial` when no verifier batch returned at all: verify the batches yourself and submit them with `put --verified-by orchestrator` (`phase-2.5-verification.md`, Step 2.5b).
3. **A `put` after `collect` or `close` undoes them**: a return that arrives late is not lost, but `close` and the gate verdict refuse to go on until the steps after it have run again.

**Edits made during the review.** `unreviewed` in `close`'s output lists the files that changed after the reviewers read them, the tracked ones that joined the target since, and those in conflict. Name them in the report; a gate does not pass with one.

**Every gate has a terminal state.** Typecheck/Lint/Tests/Spec Existence/Dependencies must each be one of `PASS|FAIL|SKIP|TIMEOUT|N/A`. No `running`, no missing entries. No script checks this one.

Per-agent timeout default: `600s`. Per-verifier timeout default: `300s`. Configurable via `.claude/review-all.json` keys `agentTimeoutSeconds`, `verifierTimeoutSeconds`.

---

## Phase 3: Unified Report

Detailed report template, intent summary rules, numbering, section rules live in **`references/phase-3-report.md`** (sibling of this file). Read it when assembling the report.

Render `<runDir>/result.json`, written by `close`: numbers, sections, severities, counts and the tally are final — never renumber, re-sort or re-score. Gate rows come from Phase 1.

Required sections (in order): **Verdict line** (must-fix count, or ✅ none), Intent, Summary, Automated Gate Results, Critical, Important, Debt, Suggested, Questions, Dependency Changes (if any), Potential Issues (Appendix), **Scope footer** (files reviewed / skipped), **machine-readable tally**. Critical & Important findings get full anatomy (failure-mode title + `[severity · confidence]` tag, one-sentence Impact, suggested Fix, ≤8-line Evidence); Debt/Suggested/Questions get one line each. Risk Level: High if any 🔴, Medium if 🟠/🟡, Low otherwise.

**The report's last emitted line is the machine-readable tally** — `<!-- review-all-severity: {"critical":C,"important":I,"debt":D,"suggested":S,"question":Q} -->` — and it is emitted on EVERY run, including one where every count is zero. CI and the eval harness parse it; a run that omits it is unreadable to them even though a human sees the same numbers in the Verdict line. Copy it from `tally` in `result.json`. Emit it as the comment, not as prose: a sentence carrying the counts does not satisfy this, and neither does the Phase 3 heartbeat below.

**Nothing follows it in the report text.** No sign-off, no commentary on the run, no note about what you skipped or how the review went. The next thing that happens is the Phase 4 menu *tool call* (see below) — in a non-interactive run where no menu is presented, the tally comment is simply the final line of the output.

---

## Phase 4: Post-Report Choices

Detailed menu, free-text actions, triage loop, the three follow-up actions, apply-fixes routine, loop logic, guardrails live in **`references/phase-4-menu.md`** (sibling of this file). Read it before presenting the menu.

**Mandatory menu gate (mirror of the Phase 2.75 completion gate).** Presenting the Phase 4 menu is NOT optional. The orchestrator MUST present the Phase 4 menu in the SAME turn as the Phase 3 report — emitting the report and then ending the turn is a silent failure. Treat "the report is done, so I'm done" as the #1 Phase 4 failure mode after a long `effort: high` review, exactly as premature agent loss is for Phase 2.75.

The ONLY condition that skips the menu: every report section reads "None found." AND there is no appendix AND no 🔬 unverified findings (no 🔴/🟠/🟡/🔵/⚪, nothing scoring 50–74, nothing awaiting observation). In that one case, state `✅ No actionable findings — nothing to triage.` and stop. In every other case the menu MUST appear.

**Report-before-menu ordering (hard rule).** Emit the COMPLETE Phase 3 report as user-visible text FIRST; the `AskUserQuestion` menu call must be the IMMEDIATELY NEXT action — zero tool calls between the report text and the menu call (no Write, no Bash, no export). Text emitted between tool calls may not render for the user, and the interactive menu pins to the prompt — any tool call in between makes the menu appear before (or without) the report. Artifact writes (report file, exports) happen only after a menu choice. Calling the menu before the report text is the mirror failure of skipping the menu: the user cannot triage findings they have not seen. The menu's question text MUST carry the verdict summary (`Review done — N must-fix: X 🔴, Y 🟠 (+Z optional). Full report above ↑`) so the choice is decidable even when the report has scrolled off-screen.

**Gate mode is exempt** (Step 0.1 / `references/phase-gate.md`): it produces no Phase 3 report and no menu — the `gate-verdict.json` + exit code is its terminal step. The mandatory-menu rule does not apply when the run resolved to gate mode. `gate --fix` borrows the apply-fixes routine of `phase-4-menu.md`, never its menu.

Present the **primary menu** via `AskUserQuestion` (single-select, ≤4 options) in ONE step — no scope sub-menu. Labels carry the concrete finding IDs: `Fix <tiers present> (#a–b)` (Recommended; 🔴+🟠+🟡), `Fix must-fix only (#a–b)` (only when must-fix and 🟡 both exist), **Triage one-by-one** (≥2 fixable), **Done**. With nothing fixable: `Fix suggested (#a–b)` / **Done** when 🔵 exist, else `Ask about a finding` / **Done** — every menu has at least 2 options. Everything else (export, ticket, tests, ask, deep-dive, post to PR, snooze, wontfix, re-run, the `C/I/D/S + #IDs` expression grammar) is typed in the menu's `Other` field — no extended actions menu. Full assembly rules, the grammar, the free-text actions table, and the guided triage loop live in `references/phase-4-menu.md`.

Every finding in the report must be numbered (`**Finding N**:`) across all sections including the appendix — the menu's ID ranges, the `Other` expression's `#N` syntax and the per-finding actions depend on it.

---

## Progress Output

Long-running orchestration is silent by default — that triggers user-interrupts mid-Phase-2 and wastes spawned agent work. Emit a single user-visible line at each phase boundary so the user sees forward motion.

The lines below are the **canonical templates**. If you have all the data they need, emit them verbatim. If a value is unknown (e.g. elapsed not yet measurable, runtime probe skipped), substitute a one-word free-form line that still tells user where you are (`Phase 0: profile built — 9 files, 2 commits.`). Both forms are acceptable; what is NOT acceptable is silence between phase boundaries or chatty per-agent narration.

- After Phase 0 ends: `Phase 0: profile built, <N> files in target (<X> excluded: <reason>×<n>), rules cache <HIT|MISS(reason)> (elapsed <S>s)`
- After Phase 1 ends: `Phase 1: typecheck=<R>, lint=<R>, tests=<R>, runtime=<R> (elapsed <S>s)`
- When Phase 2 starts and ≥1 slot was resumed: `Phase 2: <R> axes resumed from checkpoint (<list>), <N> spawned` — emit once, omit the line entirely when nothing resumed.
- During Phase 2, when each agent returns: `Phase 2: <K>/<N> agents returned (elapsed <S>s)` — one line per return is OK; do not also narrate each agent's finding count.
- After Phase 2.75 completion gate: `Phase 2.75: <K> agents verified, <M> findings kept, <X> appendix, <U> unverified, <Y> dropped (elapsed <S>s)`
- After Phase 3 ends: `Phase 3: report assembled — <C> critical, <I> important, <D> debt, <S> suggested, <Q> questions` — a progress signal only. It does **not** discharge the machine-readable tally the report itself must end with (Phase 3 above); emitting the counts here and omitting the comment there leaves the report unparseable.

In addition, if ANY single Phase 2 agent exceeds 120s, emit ONCE:
`Long-running agent: <agent-id> (still working, budget <agentTimeoutSeconds>s)`

Keep heartbeat output to one line each. Do NOT narrate internal deliberation between heartbeats (e.g. "DRY agent: 0 findings. Continue waiting." — the `<K>/<N> agents returned` counter conveys this).

---

## Examples & Common Issues

Worked invocations and failure-mode fixes live in **`references/troubleshooting.md`** (sibling of this file).
