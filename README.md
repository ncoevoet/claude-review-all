# /review-all

[![CI](https://github.com/ncoevoet/claude-review-all/actions/workflows/ci.yml/badge.svg)](https://github.com/ncoevoet/claude-review-all/actions/workflows/ci.yml)
[![version](https://img.shields.io/badge/version-0.15.0-blue)](.claude-plugin/plugin.json)
[![license](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![Claude Code plugin](https://img.shields.io/badge/Claude%20Code-plugin-8A2BE2)](https://code.claude.com/docs/en/plugins)

Multi-agent code review for [Claude Code](https://code.claude.com/docs/en/overview), for any language or stack. It runs the repo's own typecheck/lint/tests, has up to ten review agents read the diff in parallel, then has a separate verifier re-check every finding before it reaches the report.

![/review-all report](docs/demo.png)

## Install

```
/plugin marketplace add ncoevoet/claude-review-all
/plugin install review-all@ncoevoet-review-all
```

Or, to hack on the skill: `git clone` this repo and run `make install`, which copies `skills/review-all/` to `~/.claude/skills/review-all/` (`make uninstall` removes it).

Requires Claude Code, `git`, `bash`, `python3`. Without `python3` an interactive review still runs, but with no resume, no finding history and no export, and gate mode refuses to run. `gh` is optional: it is used for `PR #N` targets and for the post-to-PR / create-issue actions.

## Use

| Argument | Reviews |
|---|---|
| _(empty)_ | Uncommitted changes, new untracked files included, else current branch vs default branch, else last commit |
| `--staged` / `--unstaged` | Only staged / unstaged changes |
| `last commit`, `last N commits` | `HEAD~N..HEAD` |
| `vs <branch>` | Current branch vs merge-base with `<branch>` |
| `since <ref>` | Everything after `<ref>`: commits, staged and unstaged changes, but no untracked files |
| `since <ref> --staged` | The same without the unstaged changes: what a commit made now would add to `<ref>` |
| `<sha1>..<sha2>` | A commit range |
| `PR #N` or `#N` | A GitHub PR (needs `gh`) |
| _file paths_, `--paths a,b`, `--exclude x,y` | Narrow the diff to / away from these paths |
| `gate` / `--ci` | Headless mode: JSON verdict and exit code, no menu (see [Gate mode](#gate-mode-ci)) |
| `gate --fix [target]` | Same verdict, but the blocking findings are fixed first and the edits reviewed (see [Fixing](#fixing-gate---fix)) |
| `gate --full [target]` | Every axis, when `gateAgents` limits the gate to some (see [Delta gate and full review](#delta-gate-and-full-review)) |

```
/review-all
/review-all PR #123
/review-all vs main --exclude apps/legacy
/review-all gate --severity important
/review-all gate --fix since origin/main
/review-all gate --fix --full vs origin/main
```

## How it works

1. **Discover.** One script (`scripts/discover.sh`) detects the toolchain, test layout and available tools. In a monorepo the gate commands come from the workspace that owns the changed files (at most 4 per review; the rest is reported as skipped), not from the repository root. Rules extracted from `CLAUDE.md` are cached; toolchain data is re-probed every run.
2. **Plan.** `plan.py` resolves the diff and writes one prompt per agent into a run directory, so no diff is pasted into a prompt. It uses two selectors: `select-files.py` drops binaries, secrets, generated/vendor output and oversized files before any agent runs. `select-agents.py` picks the axes: six always run; security deep-dive, test-quality, API-contract and a11y/i18n run only when the diff contains matching files. Skipped axes are named in the report.
3. **Deterministic gates.** Typecheck, lint and scoped tests run in parallel. A new source file with public code and no test file is a 🔴 finding. A failing gate becomes a finding directly, and its output is passed to the agents as a `<gate_results>` block.
4. **Review in parallel.** Axes: standards, bugs+security, DRY, consistency, simplification, security deep-dive, performance, test quality, API contract, a11y/i18n. Every spawn names its model: `opus` for behavioral axes (bugs, security, performance, API contract) and `sonnet` for the others. Each agent gets the diff in its own file order (`agent-order.py`), plus per-language rule packs from `rules/`. Each agent submits its findings to the run directory under `.claude/review-all/checkpoints/` through `finalize.py`, which rejects malformed ones, so an interrupted run picks up where it stopped and an unchanged diff is not reviewed twice.
5. **Dedupe and verify.** `finalize.py` also merges and numbers the findings, applies the verifiers' scores, and stops if an agent has not returned. Findings are grouped by root cause (the report says "Flagged independently by N agents"). Then a verifier (Haiku by default) tries to disprove each one: a behavior claim has to be backed by a quoted source line. Findings scoring ≥75 go in the report, 50–74 in the appendix, and the rest are dropped.
6. **Claim classes.** A runtime, data or rendering claim that is backed only by reading the source gets the `unverified` verdict. It is shown in its own section with the observation that would settle it, and it never blocks a gate.
7. **Report.** It opens with a verdict line, then gate results with a **Provenance** column (command, exit code, time), then findings by severity. It ends with a machine-readable `<!-- review-all-severity: {…} -->` tally.
8. **Menu.** One step, with the finding IDs in the labels: fix every 🔴/🟠/🟡 (recommended), fix must-fix only, Triage one-by-one, or done. Type anything else in `Other`: a scope such as `I #7 #9`, or an action (export JSON/SARIF, ticket, tests, ask, post to PR, snooze, re-run). After a fix, the changed files get a delta review.

Findings you dismiss (`wontfix`), snooze, or that the verifier rejected are stored in `.claude/review-all/state.json`. Later runs pass them to the agents as a `<previously_dismissed>` digest so they are not raised again. Details for each phase: `skills/review-all/references/`.

### Severity tiers

- **🔴 CRITICAL**: breaks functionality, exposes data, crashes, violates a requirement.
- **🟠 IMPORTANT**: missing error handling, unhandled edge case, likely bug.
- **🟡 DEBT**: duplication, convention violation, refactor needed soon.
- **🔵 SUGGESTED**: a measurable improvement only. If it can't be measured, it isn't suggested.
- **⚪ QUESTION**: needs a human decision about requirements or intent.

## Gate mode (CI)

`/review-all gate` runs the same review but replaces the report and menu with `.claude/review-all/gate-verdict.json`. The script that writes it exits `0` for pass, `1` for blocked, `2` for malformed input. That is not the exit code of `claude -p`, which ends with `0` on a blocked gate too: a CI step has to read `pass` from the file, and should delete the file before the run.

```json
{ "pass": false, "severityFloor": "critical", "partial": false, "unreviewed": [], "scope": "full",
  "axes": ["01-standards", "02-bugs-security", "…"], "action": "fix", "blockingCount": 1,
  "blocking": [ {"id": "F3", "severity": "CRITICAL", "file": "src/x.ts", "line": 42, "title": "unguarded null deref",
                 "impact": "…", "fix": "…"} ] }
```

A blocked verdict is a fix request: each `blocking[]` entry carries the location, the impact and the suggested fix, and `action` says what to do next (`none`, `fix` or `rerun`).

By default only 🔴 findings block; `--severity important` makes 🟠 block too, and `--severity debt` requests fixes for 🔴, 🟠 and 🟡. A caller that identifies the tree by its own fingerprint passes it as `--reviewed-sha <value>` and reads it back in the verdict. Appendix and `unverified` findings never block. The gate also fails, with `action: rerun`, when an agent did not return, or when a file of the target changed, or a tracked file joined it, while the review ran; `unreviewed` names the files. See `references/phase-gate.md`.

### Delta gate and full review

Reviewing every commit with ten axes costs more than it finds. Set `gateAgents` to the axes a commit needs, and give the whole branch one full review before its merge request:

```json
{ "gateAgents": ["02-bugs-security", "06-security-deep-dive", "08-test-quality", "09-api-contract"] }
```

- `gate` then runs those axes, each only when the diff holds files for it. `gate --full` runs all of them. A normal `/review-all` always does.
- The verdict says what ran: `scope` is `gate` or `full`, `axes` lists them. A loop or a CI job that needs every axis passes `--full` or checks `scope`.
- Without the key, a gate runs every axis. When none of the named axes has a file to review, all axes run.
- A limited gate never marks an earlier finding as fixed: the axis that raised it may not have run.

### Fixing: `gate --fix`

`/review-all gate --fix [target]` requests the fixes and carries them out:

1. It gates with floor `debt`, so 🔴, 🟠 and 🟡 findings block. `--severity critical` or `important` narrows that.
2. It applies the fix of every blocking finding, one targeted edit each. It never creates files, so a missing spec stays open.
3. It reviews the edited files, re-runs their typecheck, lint and tests, and writes a new verdict. A finding counts as fixed only when its file changed and the second review did not raise it again.
4. If something still blocks, it repeats this once. After two rounds the verdict is final.

The edits stay unstaged; it never commits, pushes, stages or rolls back. It applies nothing when the working tree is not the code it reviewed: a PR, a commit other than `HEAD`, or a commit or `--staged` target whose files carry local edits that were not reviewed. A fix can restore the original line, so look at the diff before you commit.

## Use as a commit gate

The [workflow-kit](https://github.com/ncoevoet/claude-workflow-kit) plugin's `commit-gate-guard` skill (0.17.0 or later) reviews before each commit with `/review-all gate --fix since <last reviewed commit>`. It covers everything since the last commit that passed, not only the staged changes. The edits are staged by path, and the commit is blocked while a 🔴, 🟠 or 🟡 finding stays open. Tests are left to the pre-push hook.

When review-all is missing or older than 0.14.0, the skill spawns **one** read-only `opus` agent instead. That agent gets the **bugs+security persona** (`agents/02-bugs-security.md`) and `agents/_shared.md` when they are installed, a short inline brief otherwise, and blocks on 🔴/🟠.

This couples the two plugins: **a change to the personas or to gate mode also changes every commit gate that uses them.**

| | `/review-all gate` | `commit-gate-guard` |
|---|---|---|
| Scope | The target you name | Delta since the last commit that passed |
| Agents | 6 to 10 (more when a very large diff is chunked), plus verifiers | The same, plus a review of the fixes; 1 in the fallback |
| Changes code | No | Yes, fixes blocking findings; not in the fallback |
| When | CI, autonomous loops | Every `git commit` with code in it |

## How it was built

The skill grew out of several years of daily use of Claude for code review on real work projects. The rules in the personas and in `_shared.md` mostly come from specific failures: a missed bug or a false positive seen in real use, turned into a rule, and since this repo was published (May 2026), turned into an eval case before the fix lands. The commit history since then shows that eval-driven phase, including the changes that were reverted.

## How it's tested

**Eval suite.** There are 112 labeled cases in `skills/review-all/evals/`: 56 TypeScript, 24 Java, 11 Python, 11 JavaScript, 5 Go, 4 Rust, 1 generated large diff. Each case is counted once, by the language of most of its fixture files. Four of them also ship a SQL migration. Most are recall cases, where a planted bug (race, leak, injection, N+1, broken contract…) must be reported. The rest are precision cases, where correct code that looks suspicious must not be flagged. Some cases cover gate mode, the rules cache, `REVIEW.md`, a toolchain whose tests really fail, and dismissal state that carries across runs.

**Runner.** `scripts/run-evals-headless.sh` builds each fixture into a throwaway git repo and runs `/review-all` there with `claude -p`. A second LLM call then grades the report against the case's rubric. `eval-scorecard.py` adds up recall, precision and F1. Runs use `REVIEW_ALL_EVAL_RUNS=3` or more and compare pass rates, because a single run is noisy. `REVIEW_ALL_EVAL_MODEL` pins the model so two runs can be compared. `REVIEW_ALL_EVAL_KEEP_DIR=/tmp/keep` keeps each run's report, judge output and `CONFIG.txt` under `/tmp/keep/<case-id>/`; it refuses a case directory that is not empty. `scripts/replicate-divergence.py /tmp/keep/<case-id> [more dirs…]` then prints a per-run judge and tally table and a finding-cluster by run matrix, with the `DIVERGENT` rows flagged. The idea, that variance between replicates is the signal, comes from google-research/harness2. `scripts/spawn-audit.py <session.jsonl>` reads a session's subagent transcripts and prints the model and reasoning effort each spawn actually ran at. Use it to check the spawn contract on a live run instead of trusting the docs.

**Ledger.** [`docs/ledger.md`](docs/ledger.md) records a verdict per change (helped, hurt, no observed effect, confounded, unmeasured), built from commit messages only.

**A/B before shipping.** A change to a persona or the verifier is run on the relevant cases with and without the change. If it gives no gain, it is reverted. A case only counts as evidence if the version without the change actually fails it. This rule has led to reverting shipped-looking work: a doc-staleness rule and a set of severity-inflation rules were dropped because the baseline already passed their cases.

**Known limits.**
- The grader is an LLM.
- At N=3, a 2/3 result cannot be told apart from 3/3. Cases `01` and `02` vary too much on identical code to use for A/B.
- Some features shipped **unmeasured**: per-agent diff ordering, remembering verifier rejections, the v0.10.2 observation rule, and everything in v0.13.0 and v0.14.0. v0.15.0 was replayed on past merge requests, but its own cases `107` to `112` were not run. [`evals/README.md`](skills/review-all/evals/README.md) and the release commits say which, and why.
- Savings from skipping work (fewer agent or verifier calls) do not show up in the report, so a report-grading harness cannot measure them.

**CI without an API key** (`bash tests/run.sh`, on every push):
- a check that no real project names appear in fixtures;
- eval schema validation;
- shellcheck;
- 20 Python unit-test files;
- 15 `tests/check-*.sh` doc gates.

Behavior that exists only as instructions cannot be run headlessly, so each doc gate greps the docs for the key sentence. Each gate was checked by deleting that sentence on a scratch copy and confirming the gate fails.

## Project rules

Rules come from four places. Only the first two are read from your repo; the last two live inside the skill.

| Source | Scope | Freshness |
|---|---|---|
| Root `CLAUDE.md` (+ files it references, + root `CLAUDE.local.md`) | Whole repo: naming, architecture, "NEVER X / ALWAYS Y" | Rules extracted by an LLM, cached for 7 days, re-extracted when one of those files changes |
| `CLAUDE.md` in a changed file's directory | That module only | Read on every run |
| `REVIEW.md` at the repo root | What to flag and at what severity; wins over everything else | Read on every run, injected verbatim (see below) |
| Language rule packs (`skills/review-all/rules/`) | Mistakes a language tends to produce, and false positives to avoid | Part of the skill |

`~/.claude/CLAUDE.md` is ignored: it describes you, not the project.

### Language rule packs

The skill ships packs for TypeScript/JavaScript, Java, Python, Go, Rust, SQL, JSON and Markdown, plus `default.md` for everything else. `scripts/file-classes.json` maps file globs to packs (`"**/*.go": "go.md"`). Each agent gets the packs for the languages in its part of the diff, one copy per language, as a `<language_rules>` block. Set `"languageRules": false` to turn them off, for example when your `REVIEW.md` already covers the same ground.

To add a language, or tighten an existing pack:

1. Write `skills/review-all/rules/<lang>.md`. Terse bullets, defects only (correctness, resources, concurrency, security), max 60 lines. It must end with a `#### Do not report` section of at least 4 false positives.
2. Add the glob to `rule_packs` in `skills/review-all/scripts/file-classes.json`, above the `**/*` catch-all.
3. Run `bash tests/check-rule-packs.sh`.

There is no per-project pack directory: packs are part of the skill. Make the change in a clone and `make install` it, or send a PR. Edits made inside the plugin cache are lost when the plugin updates. For rules that apply to one project only, use `REVIEW.md` or `CLAUDE.md`.

### Custom agents

`"extraAgents": ["my-axis"]` spawns `skills/review-all/agents/my-axis.md` on every run, on top of the automatically selected axes. It runs at `sonnet` unless its frontmatter declares a `model:`. Its findings go through the same verifier. `"skipAgents"` turns an axis off.

## Review instructions

A `REVIEW.md` at the repo root changes what gets flagged, and at what severity. It is read on every run (never cached) and injected as the top-priority block into every agent and the verifier.

```markdown
## Raise the bar per path
- In `scripts/`, only report if near-certain and severe.
- In `src/payments/`, treat any missing error handling as 🔴 CRITICAL.

## Do not report
- Anything CI already enforces: lint, formatting, type errors
```

- **Verbatim means verbatim.** The file is never summarized, and `@`-imports are not expanded. Keep it short, since it goes into every prompt (the review warns above 10 KB).
- It controls what is reviewed, not what counts as proof. A finding it promotes still has to be proven at that severity.
- In gate mode it can move findings above or below the blocking floor. When `REVIEW.md` itself changes in the diff, the gate summary says so.

## Configuration

`.claude/review-all.json` is optional, and every key has a default. A linked git worktree without its own `REVIEW.md` or `review-all.json` uses the one of the main checkout when git does not track it there. `/review-all init` walks you through creating it.

```json
{ "verifierModel": "haiku", "verifierVotes": 1, "verifierEffort": "high", "agentEffort": {}, "skipAgents": [], "gateAgents": [], "extraAgents": [],
  "quotaDebt": 5, "quotaSuggested": 3, "suggestedGlobalCap": 10, "maxFileDiffBytes": 160000 }
```

- `verifierVotes: 3` has three verifier passes vote on 🔴/🟠 findings.
- Every subagent spawn passes an explicit reasoning effort sized to its job (`xhigh` bugs/security, `high` search-heavy axes and the verifier, `medium` checklist axes). `agentEffort: {"02-bugs-security": "max"}` overrides one axis; `verifierEffort` sets the verifier. The skill's own `effort: high` covers only its first turn, so without per-spawn effort the verifiers ran at the session default (observed in real review transcripts), and so would any Phase 4 agent.
- Set the quota and cap keys to `0` to get every verified finding (🔴/🟠 are never capped).
- File exclusion patterns are in `scripts/file-classes.json`. Test files, `.md` and deleted files are always reviewed.
- Full key table: `references/config-keys.md`.

If the repo has a `.codegraph/` index and a CodeGraph MCP server is connected, agents use it for callers and impact analysis. Otherwise they use `git grep`.

## Limits

- Costs more tokens than a single-pass review, because both the agents and the verifier run.
- The Haiku verifier can mis-score a new kind of pattern and push a real finding to the appendix. `verifierModel: "sonnet"` or `verifierVotes: 3` reduce this.
- `state.json` is per repo and per machine: linked git worktrees use the main checkout's file, but it is not shared across a team.
- Claude Code only: it needs git, bash and filesystem access.

## Development

```bash
bash tests/run.sh    # no API key needed
```

Eval schema, the case list and the iteration loop: [`skills/review-all/evals/README.md`](skills/review-all/evals/README.md).

## License

MIT — see [LICENSE](LICENSE).
