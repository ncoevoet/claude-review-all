# Examples & Common Issues

## Examples

User says: "review my changes" (nothing staged or committed ahead)
→ Empty-argument path: review the current branch vs its merge-base with the default branch, or the last commit if on the default branch with no changes.

User says: "/review-all PR #42 --paths apps/web,libs/shared"
→ Resolve via `gh pr diff 42`, then apply the `--paths` include filter to restrict the diff to those two prefixes before running phases.

User says: "review-all init"
→ Load `references/init-wizard.md` and run the config wizard instead of a review; exit after writing `.claude/review-all.json`.

User says: "pre-commit check on my staged files"
→ Run with `--staged` — review only staged changes through the deterministic gates and parallel heuristic agents, then present the fix-scope menu.

User says: "/review-all gate --fix since origin/main"
→ Gate mode with fixes: review everything after `origin/main`, apply the 🔴/🟠/🟡 findings, review the edits, then print the final verdict. Nothing is committed or staged.

## Common Issues

- **`git` missing in Phase 0.0 discovery** → `discover.sh` exits non-zero; abort with explicit error — nothing in the skill works without git (it is the only hard requirement).
- **`PR #N` target requested but `gh` is unavailable** → reject that argument with clear message; the GitHub PR resolution path needs the `gh` CLI.
- **Agent or verifier never returns** → the Phase 2.75 completion gate re-spawns it once; if still fails, surface it under the `⚠️ PARTIAL REVIEW` banner — never drop it silently.
- **`gate --fix` stays blocked after its fixes** → each remaining entry says why: `manual` (needs a cross-file change or a new file), `skipped`, `no outcome recorded`, `raised again after the fix`, or a gate command the fix broke. Fix those by hand and run the gate again.
- **The gate is blocked with `action: rerun`** → the coverage was partial: an agent or verifier never returned, or a file changed, joined the target or was in conflict while the review ran (`unreviewed` in the verdict names it). There is nothing to fix; leave the tree alone and run the gate again.
- **`plan.py` stops with `… matches nothing`** → the `--paths` prefix or the path is mistyped. Prefixes start at the repository root, whatever directory you are in, and a new file needs `--untracked`.
- **`gate --fix` changes nothing and prints `not fixed: …`** → the working tree does not hold the reviewed code, so an edit could land on something else. Check out the reviewed commit, or stage or stash the unreviewed edits, then run it again.
- **Report printed, turn ended, no menu** → premature-completion stop (the #1 Phase 4 failure mode). The mandatory menu gate requires the Phase 4 menu in the SAME turn as the report unless every section is "None found." with no appendix — re-present it.
- **Stale rules after a branch switch** → the rules cache stores a content hash of every file it was extracted from, not its mtime, so a branch where one of them differs gives a MISS and a fresh extraction. Toolchain commands and tool availability are never cached at all — re-probed every run. Legacy `claudeMdHash`-era cache files auto-MISS on the schema check.
- **Resolved range is huge** (≥20 commits or ≥200 files on the empty-args default) → the large-range scope prompt offers narrower options; skip it only when an explicit argument already declared intent.
- **A re-run re-spawns every axis instead of resuming** → the checkpoint key changed. It covers HEAD, the exact diff bytes, the personas + `SKILL.md`, and `REVIEW.md`/`.claude/review-all.json`, so any edit to the working tree or to the skill invalidates all axes by design. The `slots` printed by `plan.py` say which axes are `resumed`. The `gates` slot and the brief never resume: they describe commands run in this session.
