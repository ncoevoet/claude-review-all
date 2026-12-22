# Phase 3 — Unified Report

Loaded by `/review-all` Phase 3. Renders `<runDir>/result.json` into a structured markdown report read in a terminal by the engineer who wrote the diff. Optimize for **fast triage**: the reader should learn in one line whether anything blocks merge, then act on each must-fix finding without re-investigating it.

## Contents

- [Verdict line (top of report)](#verdict-line-top-of-report)
- [Intent summary](#intent-summary)
- [Numbering](#numbering)
- [Severity-letter emphasis](#severity-letter-emphasis)
- [Finding anatomy — full for must-fix, one line for optional](#finding-anatomy--full-for-must-fix-one-line-for-optional)
- [Severity encodes confidence at the top tier](#severity-encodes-confidence-at-the-top-tier)
- [Pre-existing findings get a 🟣 marker](#pre-existing-findings-get-a--marker)
- [Merge-readiness score](#merge-readiness-score)
- [Change-type buckets](#change-type-buckets)
- [Report Template](#report-template)
- [Section rules](#section-rules)

## Verdict line (top of report)

The first line after the title is a one-line verdict, so the reader triages before reading anything else:

- If any 🔴/🟠 exist: `> **Verdict:** N must-fix before merge — X 🔴 Critical, Y 🟠 Important.`
- If none: `> **Verdict:** ✅ No must-fix issues found.` (append ` N optional notes below.` only if there are any).

This mirrors how the report is actually used — "can I merge?" first, details second. Never pad a clean review with low-severity findings to look thorough; a confident clean verdict builds trust, and an empty 🔴/🟠 section is a valid outcome.

## Intent summary

Generate a 2-line "what this change appears to do" summary from:
- Commit message(s)
- File names and structure changed
- PR title/description if available

Helps the user calibrate findings.

## Numbering

Number findings continuously across all sections (Finding 1, 2, 3…) for Phase 4 reference. **Mandatory**: every finding — Critical, Important, Debt, Suggested, Questions, AND Appendix — MUST be prefixed with `**Finding N**:` using a single global counter. The Phase 4 menu's ID ranges and its `Other` expression (`#N` syntax) depend on this. Never omit the number, never reset between sections, never reuse a number. The numbers are the `id`s of `result.json` (`F1` → Finding 1); do not renumber them.

## Severity-letter emphasis

Section headers MUST bold the leading letter so users read legal `Other`-expression tokens directly from the report:

- `## 🔴 **C**ritical`
- `## 🟠 **I**mportant`
- `## 🟡 **D**ebt`
- `## 🔵 **S**uggested`
- `## ⚪ Questions` (no severity-letter token)

Mirrors the Phase 4 grammar (`C`/`I`/`D`/`S`) so the report documents the menu syntax.

## Finding anatomy — full for must-fix, one line for optional

Two tiers of detail. **This applies to every section, not just the first one**: Critical and Important findings get the full block; Debt, Suggested, and Questions get exactly one line each.

**Must-fix (🔴 Critical, 🟠 Important)** — full anatomy:
- **Title names the actual failure mode**, quoting the real symbol/identifier from the diff — `Race on `cache` map under concurrent writers`, not `Potential issue`. (Reviews whose titles name the failure mode get acted on without the reader re-investigating; prose that reuses the diff's identifiers predicts a fix.)
- An inline `[SEVERITY · CONFIDENCE]` tag on the title line, e.g. `[🔴 CRITICAL · VERIFIED]`.
- **Impact** — one sentence: what breaks and for whom. Not a restatement of the title.
- **Fix** — one concrete, minimal **suggested** fix (say "suggested", not "the fix"). Show a code/diff snippet only when the fix is unambiguous; for multi-file or design-level fixes give a short "to fix:" instruction instead of a misleadingly precise patch.
- **Evidence** — only the load-bearing source lines (~3–8), fenced and language-tagged. Not the whole function.
- **Flagged independently by N agents** — render when the finding's `corroborating_agents` (in `result.json`) is ≥ 2, naming them: `Flagged independently by 3 agents (bugs-and-security, performance, api-contract)`. Omit the line entirely at 1. The count is the reader's trust signal — it says how many personas arrived at this root cause on their own — but it is not itself proof; verification already decided the finding belongs here.

**Optional (🟡 Debt, 🔵 Suggested, ⚪ Questions)** — one line each, no Impact/Fix/Evidence block:
`**Finding N**: `file:line` — <failure mode + concrete identifier>`. If a tier has many entries, lead with the count.

**De-duplicate by root cause**: one root-cause key = one finding, even across agents or files. List the extra sites under that single finding (`also at file:line, file:line`) rather than emitting N near-identical findings — the same issue must not read like N problems.

## Severity encodes confidence at the top tier

A 🔴 CRITICAL finding should be VERIFIED or HIGH confidence — the verifier earns top severity by proof (`verifier.md` → "Severity must be earned by proof"). A 🔴 at MEDIUM confidence is a calibration smell that should already have been hardened or moved to the appendix upstream; render the confidence tag honestly and do not print `🔴 · MEDIUM`.

## Pre-existing findings get a 🟣 marker

A kept finding that this diff did NOT introduce (it survived the security-audit escape in `_shared.md` — a pre-existing 🔴/🟠 in audited auth/crypto/network/build code) carries a 🟣 marker so the reader instantly sees "not the code you just wrote": `**Finding N**: <title> — `file:line` 🟣 `[🔴 CRITICAL · HIGH]` (pre-existing)`. Introduced-vs-pre-existing is an axis independent of severity — surfacing it lets the reader separate "a bug I wrote" from "a bug I touched".

## Merge-readiness score

A `Merge-readiness` line in the Summary gives a graded companion to the binary Verdict. It is a **transparent ratio, not a weighted score** (Ousterhout's law — no voodoo constants):

- `must_fix_total` = count of 🔴 + 🟠 (only these block merge; 🟡/🔵/⚪ do not).
- `resolved` = must-fix findings already addressed (0 at the initial report; rises as fixes apply in the Phase 4 loop).
- `pct = round(100 × resolved / must_fix_total)`.
- **Special case**: `must_fix_total == 0` AND all run gates pass → `100% — ✅ ready to merge`.
- **Gate override**: if any gate FAILed/TIMEOUT, never show 100% even with zero must-fix — show the highest the blockers allow and append `(gates failing)`.

So the initial report on a diff with 3 blockers reads `Merge-readiness: 0% — 0/3 must-fix resolved`; after the Phase 4 apply-fixes/auto-delta resolves two, the re-presented report reads `67% — 2/3 must-fix resolved`. This makes the number genuinely useful in the fix loop, and it never invents a confidence it can't defend.

## Change-type buckets

The Summary's **Files Changed** line breaks the diff down by `git` change type (Added/Modified/Deleted/Renamed), the `changeTypes` counts printed by `plan.py`. This is informational AND calibrates scrutiny (SKILL.md Rule 7): newly **Added** code gets the strictest bar (no established-convention cover), **Deleted** code gets downstream-breakage scrutiny. Omit any bucket whose count is 0 to keep the line short (e.g. `12 files (+3 new · ~9 modified; +210, -44)`).

## Report Template

```markdown
# Comprehensive Review Report

> **Verdict:** {N must-fix before merge — X 🔴, Y 🟠 | ✅ No must-fix issues found.}

## Intent
{2-line summary of what the diff does, from commits/PR/files}

## Summary
- **Target**: {resolved target}
- **Files Changed**: X files (+N new · ~M modified · −K deleted · ▷R renamed; +Y lines, -Z lines)
- **Language/Framework**: {auto-detected}
- **Risk Level**: Low / Medium / High
- **Merge-readiness**: {pct}% — {resolved}/{total} must-fix resolved {| ✅ ready to merge}
- **Findings**: X 🔴 Critical, Y 🟠 Important, Z 🟡 Debt, W 🔵 Suggested, V ⚪ Questions
- **Agents run**: {list — append ` (♻️ resumed from checkpoint)` to each axis that was not re-spawned}
- **Agents skipped**: {axis — reason, comma-separated; omit the line when every axis ran}
- **Files excluded**: N (reason a×i, reason b×j) {omit the line when N is 0}
- **Verified by orchestrator**: {axes} {omit the line when `verifiedByOrchestrator` is empty: a verifier agent checked everything}

♻️ Resumed from checkpoint: {axes} — same HEAD, same diff, same personas; not re-run this session. {omit this line entirely when nothing resumed}

## Automated Gate Results

| Gate | Result | Provenance | Details |
|------|--------|------------|---------|
| Typecheck | ✅ PASS / ❌ FAIL(N) / ⏭ SKIP(reason) / ⏱ TIMEOUT / ➖ N/A | `<cmd>` · exit `<code>` · `<HH:MM:SS>` | … |
| Lint | … | `<cmd>` · exit `<code>` · `<HH:MM:SS>` | … |
| Tests | … | `<cmd>` · exit `<code>` · `<HH:MM:SS>` | … |
| Spec Existence | ✅ PASS / ❌ MISSING(N) | — | … |
| Dependencies | ➖ N/A / 📦 CHANGED(+X, -Y, Z bumped) | — | … |
| Profile cache | ♻️ HIT / 🔄 MISS(reason) | — | rules cache from Phase 0 — reason ∈ no-cache, unreadable, schema, source-changed, expired |

When the changed files span several workspaces, print one row per gate and workspace (`Typecheck [apps/web]`) and one `Gates [<path>]` row reading `⏭ SKIP(workspace cap)` for each workspace that got no gates.

The **Provenance** column is mandatory for the three runnable gates and must show a command executed in this run (SKILL.md Phase 1 → *Record Results*). A gate with no provenance may not be rendered `PASS` — print `⏭ SKIP(not-run-this-session)`. This column is what lets the reader distinguish a build that happened from one that was assumed.

## 🔴 **C**ritical
- **Finding 1**: {failure-mode title naming the real identifier} — `file:line` `[🔴 CRITICAL · VERIFIED]` {🔁 recurring if from history}
  - **Impact**: {one sentence — what breaks}
  - **Fix**: {one concrete suggested fix}
  - **Flagged independently by {N} agents**: {agents} — omit when N is 1
  <details><summary>Evidence</summary>

  {3–8 load-bearing source lines, fenced + language-tagged}
  </details>

> Missing spec files for new public code is always Critical.

## 🟠 **I**mportant
{Same full anatomy as Critical}

## 🟡 **D**ebt
- **Finding N**: `file:line` — {smell + identifier, one line}

## 🔵 **S**uggested
- **Finding N**: `file:line` — {measurable improvement, one line}

## ⚪ Questions
- **Finding N**: `file:line` — {question, one line}

## 🔬 Unverified — needs observation
{omit if none. Findings the verifier returned as `unverified` — a runtime/data/rendering claim held on static evidence only.}
- **Finding N**: `file:line` — {claim, one line} — **to settle**: {the specific observation}

## Dependency Changes
{omit if no manifests changed}

## Potential Issues (Appendix)
<details><summary>Findings scoring 50-74</summary>

- **Finding N**: `file:line` — Observation (confidence: {score}/100)
</details>

---
*Scope: {N} files / {agents that ran}. {Skipped: <files + reason (binary / generated / too-large)> | No files skipped.}*

<!-- review-all-severity: {"critical":C,"important":I,"debt":D,"suggested":S,"question":Q} -->
```

Copy the last line from `result.json` → `tally`.

## Section rules

- **An empty must-fix section is a valid, trust-building outcome.** If Critical/Important are empty, the Verdict says "✅ No must-fix issues found" and each empty section says "None found." Do NOT pad with low-severity findings to look thorough.
- For other empty sections write "None found." (omit only Dependency Changes / Questions when empty).
- Every main-section finding must score ≥ 75; 50–74 goes to the appendix.
- Risk Level: High if any 🔴, Medium if 🟠/🟡, Low otherwise.
- **Concision drives action.** One-sentence Impact; evidence capped to the load-bearing lines; Debt/Suggested/Questions one line each. The one-line rule applies to Debt, Suggested, AND Questions; the full-anatomy rule applies to Critical AND Important. If Critical+Important runs past ~1–2 screens, that is a calibration problem (over-flagging), not a formatting one — re-check verifier precision rather than just trimming text.
- **Scope footer**: end with the one-line scope note so the reader sees what was and was NOT reviewed (files skipped as binary/generated/too-large), pre-empting "did it even look at X?".
- **Quota overflow is surfaced, not silent**: when the global SUGGESTED/QUESTION cap dropped findings (`dropped.cap` in `result.json`, one total for both tiers), append `+N more suggested/question findings (capped)` after the Questions section instead of dropping silently — the reader must know coverage was capped, not assume the tier was empty.
- **Unverified findings never merge into a severity tier.** A `unverified` verdict renders only in the 🔬 section with its `needs_observation`, never as 🔴/🟠 and never silently dropped. The Verdict line counts must-fix as 🔴+🟠 only, so unverified items do not block merge — but they must remain visible, because the alternative is stating an unobserved claim as fact or losing a real lead. When the section is non-empty, append `+N unverified` to the Verdict line.
- **The report's own prose is subject to the citation gate.** The Intent, Summary, and Gate sections are assertions like any finding: they must be traceable to a command you ran or a line you read. The verifier's citation discipline (`verifier.md` step 2) exists because unbacked claims mislead — that reasoning does not stop applying at the section boundary. Do not describe behaviour in the Summary that no finding established.
- **Nothing is dropped silently.** Step 0.8's selection removes files from the review before any agent sees them — binary, secret paths, generated/vendor/lock output, and single files over `maxFileDiffBytes`. Every one of those appears in the **Files excluded** count, grouped by its typed reason (`7 (generated×4, binary×2, too_large×1)`). When the count is over 5, list the paths under the Summary as a one-line-per-file block so the reader can contest an exclusion; at or under 5, name them inline. A reviewer who does not know a file was skipped cannot tell a clean review from an incomplete one, and this layer's whole risk is exactly that confusion.
- **Files edited during the review are named.** `unreviewed` in `result.json` is not empty → add `⚠️ Edited after the review started, or in conflict: <files>` under the Summary: the findings describe the earlier content.
- **A skipped axis states its reason.** `Agents skipped: 10-a11y-i18n — no files with class ui or i18n, 06-security-deep-dive — no files with class security`. Use the `reason` strings of `skippedAxes` verbatim; never write "not applicable". An absent axis and a *failed* axis look identical to a reader otherwise, and Phase 2.75 already owns the failure wording — this line is for the deliberate case.
- **Both lines carry their N.** `Files excluded: 0` is omitted, but `Files excluded: 7` with no breakdown is not acceptable — a number that cannot be attributed reads the same as a number nobody checked.
- **Resumed axes are named, never implied.** When any axis was reused from a Phase 2 checkpoint instead of re-spawned, mark it in the **Agents run** list and add exactly one line under the Summary: `♻️ Resumed from checkpoint: <axes> — same HEAD, same diff, same personas; not re-run this session.` One line, whatever the count. The findings are as valid as a fresh pass (the key guarantees identical input), but the reader is entitled to know which conclusions were reached in this session — the same reason a gate row carries provenance. Omit the line entirely when nothing resumed.
- **Machine-readable tally**: the report's final line is an HTML comment `<!-- review-all-severity: {"critical":…,"important":…,"debt":…,"suggested":…,"question":…} -->` so CI and scripts can parse per-tier counts (e.g. with `jq`) and gate on them. **Emit it on every run, including one where every count is zero** — a consumer cannot distinguish "no findings" from "the line was dropped", so an omitted tally reads as a broken run. It must be the comment itself: the Verdict line and the Phase 3 heartbeat both carry the same numbers in prose, and neither is parseable. **Nothing follows it** — no sign-off, no remark about the run, no note on what was skipped. In a non-interactive run (no Phase 4 menu) it is the last line of the output; commentary appended after it is the observed failure mode, not a hypothetical one. Emitting it remains **mandatory**; `scripts/severity-tally.py` exists for the consumer that receives a report without it, recovering the counts from the `**Findings**:` summary line or from the section entries and naming which source answered. That is a repair on the reading side, never a licence to omit the comment — a recovered tally is labelled `summary`/`sections` precisely so a rising omission rate stays visible.
