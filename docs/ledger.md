# Change ledger

One row per shipped or reverted change, built only from commit messages and tag annotations. The `observed` column quotes the evidence as the message states it; nothing is inferred.

Verdict vocabulary (borrowed from the edit-row record of google-research/harness2):

- `helped` / `hurt`: a stated eval contrast supports the direction.
- `no observed effect`: a stated eval shows the baseline arm already matches the treatment arm.
- `confounded`: a single run, or several simultaneous component changes, stand behind a difference. Prefer this over `helped`/`hurt` in those cases.
- `unmeasured`: no eval evidence is stated.

A lesson that rests only on `confounded` rows is a guess.

| SHA | Component | Change | Observed | Verdict |
|---|---|---|---|---|
| 08f90ba | scripts/eval-scorecard.py, run-evals-headless.sh | v0.7.0 A: suite recall/precision/F1/SNR scorecard, SCORE lines, config hook | "each eval-validated for non-regression"; no case ids or k/N stated | unmeasured |
| 08f90ba | verifierVotes (verifier) | v0.7.0 B: opt-in majority-vote verifier, default 1 | same non-regression claim; no case ids or k/N | unmeasured |
| 08f90ba | SKILL.md Phase 2 | v0.7.0 D: previously-dismissed digest passed to finding agents | same non-regression claim; no case ids or k/N | unmeasured |
| 08f90ba | beyond-the-diff blast-radius prototype | removed before the v0.7.0 commit | "prototyped and evaluated but removed before this commit: the skill already performs cross-file caller analysis — the control arm caught a designed cross-file break and executed the code to confirm the runtime error — so the feature was redundant" | no observed effect |
| 36c88b0 | agents/_shared.md, verifier, Phase 1 gates | v0.7.1: claim classes, `unverified` verdict (v5 to v6), gate provenance | none stated (tests/check-claim-class.sh added as a doc gate) | unmeasured |
| f78c517 | REVIEW.md support | v0.8.0: repo-root REVIEW.md injected into agents and verifier | case 90, per 206787c: baseline FAIL (1/3) vs treatment PASS (3/3); contrast was v0.7.1 baseline vs whole v0.8.0 tree (REVIEW.md, diff ordering, gate_results, staleness rule shipped together); case 90 targets REVIEW.md | confounded |
| f78c517 | scripts/agent-order.py | v0.8.0: per-agent diff ordering | only case 02 exercises it; 02 returned PASS (2/3) then FAIL (1/3) on identical baseline code (206787c) | unmeasured |
| f78c517 | gate_results block, dedupe.py corroboration | v0.8.0: failing-gate output to agents; corroborating_agents | case 92 passes on both arms (206787c) | no observed effect |
| 206787c | consistency persona | v0.8.1: staleness rule removed | case 91, two fixture designs, N=3, both arms: v0.7.1 baseline PASS 3/3, same as treatment | no observed effect |
| 2589d55 | evals cases 90, 91, 92 | rewritten so each case needs its feature; 92 added (gates genuinely fail) | "A/B of the rewritten cases has not run yet" | unmeasured |
| 642f017 | per-axis checkpointing, model tiers | v0.9.0: HEAD+diff-keyed resume; 4 opus / 6 sonnet tiers | none stated (tag message only) | unmeasured |
| eb01031 | phase-4-menu.md, config-keys.md | v0.9.1: pin every Phase 4 spawn, drop verifierModel "inherit" | refusal by the model-pin hook stated as observed; no eval | unmeasured |
| fc19e9b | SKILL.md, phase-3-report.md, runner | v0.9.2: severity tally named in required sections; `SCORE,<id>,MISSING` | two captured headless reports lacked the tally comment; no A/B | unmeasured |
| 3205fe9 | agents/_shared.md | exploration budget (tool order, ~15 search calls) | 78 review subagents: 1813 Bash / 238 Read / 10 CodeGraph / 1 Grep; "no A/B" | unmeasured |
| 4f15f63 | Phase 2.5 spawn site | verifier model stated where the orchestrator reads it; persona loaded once | 19 verifiers: 12 sonnet, 7 opus, 0 haiku; no A/B | unmeasured |
| be5146d | agents/_shared.md, Phase 2.5 | v0.9.3: packages 3205fe9 + 4f15f63 | "No eval A/B this cycle"; pass-rate signal below noise floor | unmeasured |
| 86b2bc4 | run-evals-headless.sh | REVIEW_ALL_EVAL_MODEL, CONFIG line, exit 3 on empty filter | harness tooling; haiku-vs-sonnet verifier A/B "not included" | unmeasured |
| bfebcfb | select-agents.py, select-files.py, rules/ | pre-dispatch agent and file selection; language rule packs | deterministic counts only (630 vs 910 spawns over 91 fixtures); no graded review quality | unmeasured |
| a17b670 | same as bfebcfb | v0.10.0 release of bfebcfb | "No eval A/B backs this release"; baseline arm running, treatment not | unmeasured |
| 33a8bf3 | state.json `rejected`, code-hash.py | machine dismissals remembered across runs | payoff is spend avoided; "unmeasured and unmeasurable by this harness"; case 98 non-discriminating by construction | unmeasured |
| 33a8bf3 | reverted security evidence-discipline rules (cases 93-98) | convention carve-out, 3 severity-inflation guards, boundary+trace schema; reverted pre-release | baseline at opus: 93 PASS (2/3), 94 PASS (1/1), 95-98 PASS (3/3) each | no observed effect |
| f328056 | v0.10.1 release | packages 33a8bf3; 93 left open | N=3 cannot separate 2/3 from 3/3; about N=10 per arm needed | unmeasured |
| f4c52fb | scripts/severity-tally.py | recover per-tier counts when the tally comment is dropped | 7 of 9 headless runs carried the comment; a harness repair, no review-quality claim | unmeasured |
| f27c30e | agents/_shared.md | attempt the observation before the unverified cap | case 01 over six runs: 0, 0, 1, 2, 5 findings; N=10 A/B stopped after three baseline runs (2, 0, 0) | unmeasured |
| 9689f52 | v0.10.2 release | packages f4c52fb + f27c30e | "Neither fix has a demonstrated recall or precision effect" | unmeasured |
| fe3c4ab | SKILL.md layout, references/troubleshooting.md | v0.10.3: hard rules hoisted, examples moved; text unchanged | "No eval was run"; effect of placement unmeasured | unmeasured |
| 1b817f2 | phase-4-menu.md, SKILL.md Phase 4, check-phase4-menu.sh | v0.11.0: one-step menu with finding-ID ranges; Mode A sub-menu, Mode C menu and triage Round 3 removed, their actions typed in `Other` | transcript audit, 51 sessions / 82 runs: primary menu ~30 answers (Fix by scope 20, Triage 3, Skip 1, More actions 0); broadest scope 9/9; improvised one-step menus ~10, Recommended picked ~90%; no A/B | unmeasured |
| e6eeb2a | persona frontmatter, phase-2-agents.md, SKILL.md spawn contract, phase-4-menu.md, config-keys.md, check-agent-models.sh, scripts/spawn-audit.py | v0.12.0: explicit `effort` on every spawn (xhigh 02/06 + Deep-dive; high 03/04/07/08/09 + verifier + test generator; medium 01/05/10 + Ask-a-question); `verifierEffort`, `agentEffort` | transcripts of two reviews before the change: axes at high, verifiers and one Phase 4 Deep-dive at medium (skill effort binds only its first turn); no A/B of the new levels | unmeasured |
| be81e42 | 02/04/08 personas, _shared.md, verifier.md (v8), file-classes.json, select-files.py, config-keys.md, SKILL.md, evals 100-106 | v0.13.0: parity, sibling-sink, CWE-532, ordering, DST, derived-state and test-hygiene checks; incomplete-fix escape; `extraFileClasses` | gaps from 656 external MR-bot findings (90 explicitly covered); "No eval was run" | unmeasured |
| 6ffe179 | discover.sh, rules cache | gate commands resolved from the changed files' workspace; rules cache fixed | transcripts of 188 runs; one live run on a Java root with a JS app used the app's `npm run lint` / `npm test`, not the root build; no A/B | unmeasured |
| 7373521 | gate-verdict.py, phase-gate.md | a blocked verdict carries `impact`, `fix` and `action`; `--severity debt` | unit tests only | unmeasured |
| dab1627 | plan.py, finalize.py, SKILL.md | the helper steps the orchestrator wired by hand become two scripts; findings submitted to a run directory; history shared across worktrees | live runs: 0 script errors, 6 of 6 axes resumed on an unchanged diff (0 spawns); review quality against the earlier flow not compared | unmeasured |
| a1680b8 | gate `--fix`, phase-gate.md, `since <ref>` | applies the blocking findings, reviews the edits, at most 2 rounds | one live run with 3 planted defects: 3 fixed, tests green; no A/B | unmeasured |
| 252b8e1 | plan.py `--follow-up` | fixes that leave no diff are still judged by `close` | live run before: the final verdict was emitted on a hand-written `[]`; after: from the follow-up's own `export.json` | unmeasured |
| 14b7d5e | SKILL.md Spec Existence Check | a missing spec carries provenance and skips the verifier | live run before: scored 60, appendix, gate passed; after: gate blocked; one run each | unmeasured |
| 756fa2f | plan.py, finalize.py, gate-verdict.py, code-hash.py, phase-gate.md | false passes and lost dismissals found by two independent reviews; false block found by a live run; `since <ref> --staged` | each reproduced, then a test; no A/B | unmeasured |
| 6d705fa | plan.py, finalize.py, workspaces.py | paths are compared with `/` on Windows; verifiers there got an empty diff | replay with Windows-style paths before: 0 bytes; after: 193 bytes; tests with `ntpath` | unmeasured |
| 9731a45, fba704d | common.py, finalize.py, state-sweep.py, rules-cache.py, workspaces.py | first run on a real Windows machine: 7 of 370 tests failed there; after: all pass | GitHub Actions `windows` job, Python tests only; no live review on Windows | unmeasured |
| 36b7f3e | plan.py, finalize.py, gate-verdict.py, agents/reviewer.md, SKILL.md, phase-gate.md | v0.15.0: `gateAgents` and `gate --full`, verdict `scope` and `axes`; axes start as `review-all:reviewer`; a linked worktree takes the untracked rules of its main checkout | startup of one probe spawn each: 5,003 tokens against 50,506 for `general-purpose`; the gate, the worktree rule and the rule-file list have unit tests only: they changed after the replay below | unmeasured |
| a8cdfd0 | 02/04/09 personas, _shared.md, verifier.md (v9), evals 107-112 | v0.15.0: late answers, record switch, empty completion, hand-written parsing, twins, a client whose server is in the same repository | replay of 3 past merge requests at the commit an outside reviewer first saw, 28 known defects, full review, old against new, two of them twice, blind judges: 7 defects reported in the old runs, 12 in the new; no 🔴/🟠 ruled false in either; cost +8.1%. The new runs also had the reviewed project's new `REVIEW.md` and the lighter reviewer, and lost two defects the old ones reported. Evals 107-112 not run | confounded |
