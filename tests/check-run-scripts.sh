#!/usr/bin/env bash
# check-run-scripts.sh — release gate for the steps the skill hands to scripts.
#
# A script the prose stops calling still passes its unit tests. Mined runs showed
# exactly that failure: helpers documented, tested, and skipped. This gate pins the
# call sites.
# Exit 0 = all present, 1 = an invariant is missing, 2 = misconfig.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
ROOT="$(cd "$HERE/.." && pwd)"
SKILL="$ROOT/skills/review-all/SKILL.md"
REPORT="$ROOT/skills/review-all/references/phase-3-report.md"
GATE="$ROOT/skills/review-all/references/phase-gate.md"
MENU="$ROOT/skills/review-all/references/phase-4-menu.md"

for f in "$SKILL" "$REPORT" "$GATE" "$MENU"; do
  [[ -f "$f" ]] || { echo "check-run-scripts: missing file $f" >&2; exit 2; }
done

rc=0
need() {  # need <file> <ERE> <label>
  if ! grep -qE "$2" "$1"; then
    echo "check-run-scripts: MISSING in $(basename "$1"): $3" >&2
    rc=1
  fi
}

echo "check-run-scripts: asserting that SKILL.md calls the run scripts"

# --- gates run in the workspace that owns the changed files ---
need "$SKILL" 'Once per entry of `workspaces`' "Phase 1 loops over the workspaces"
need "$SKILL" 'from inside that workspace' "gate commands run in the workspace directory"
need "$SKILL" 'SKIP\(workspace cap\)' "workspaces beyond the cap are reported"
need "$REPORT" 'SKIP\(workspace cap\)' "report shows workspaces beyond the cap"

# --- the rules cache is written by its script, never by hand ---
need "$SKILL" 'scripts/rules-cache\.py write' "rules cache written by the script"

# --- the run itself: plan, collect, close, in that order ---
# Only command lines count: prose naming a script is not a call site.
at() {  # at <ERE> : line of the first command matching it
  grep -nE "^[[:space:]]*(gh pr diff .*\| )?python3 scripts/$1" "$SKILL" | head -1 | cut -d: -f1
}
previous=0
for call in 'plan\.py' 'finalize\.py collect' 'finalize\.py close'; do
  line="$(at "$call")"
  if [[ -z "$line" ]]; then
    echo "check-run-scripts: MISSING in SKILL.md: command calling $call" >&2
    rc=1
  elif [[ "$line" -le "$previous" ]]; then
    echo "check-run-scripts: OUT OF ORDER in SKILL.md: $call (line $line)" >&2
    rc=1
  else
    previous="$line"
  fi
done
need "$SKILL" 'finalize\.py put' "results submitted with put"
need "$SKILL" 'A gate failure, a missing spec included, adds' "a missing spec is kept on its own proof"
need "$REPORT" 'result\.json' "report rendered from result.json"
need "$GATE" 'gate-verdict\.py --run-dir <runDir>' "gate verdict read from the closed run"
need "$GATE" 'Delete the verdict file of an earlier run' "an old pass cannot stand for a run that stopped"
need "$GATE" 'Exit 2 writes no verdict' "a refused verdict is not written by hand"
need "$GATE" 'a file edited after the reviewers read it' "unreviewed edits fail closed"
need "$MENU" 'finalize\.py mark .*--status' "dismissals recorded by the script"
need "$MENU" 'finalize\.py mark .*--outcome' "fix outcomes recorded by the script"
need "$MENU" 'plan\.py .*--follow-up' "delta review planned as a follow-up"

# --- gate --fix: what keeps an unattended fix honest ---
need "$SKILL" 'With \*\*`--fix`\*\*, gate mode also applies' "gate --fix reachable from the arguments"
need "$GATE" 'severity critical\|important\|debt' "gate --fix refuses to apply optional findings"
need "$GATE" '`applyRefused` in .* is not null' "gate --fix does not edit a tree it did not review"
need "$GATE" 'Record an outcome for every entry' "an entry without an outcome stays blocking"
need "$GATE" 'passed before the fixes and fails after them goes into the `gates` slot as `CRITICAL`' "a fix that breaks a gate stays blocked"
need "$GATE" 'never emit one on `\[\]` here' "gate --fix does not pass on an empty follow-up"
need "$SKILL" "that run's verdict stands" "an empty follow-up is not an empty target"
need "$GATE" 'At most 2 fix rounds' "gate --fix terminates"
need "$GATE" 'Never\*\*: commit, push, stage' "gate --fix leaves git alone"
need "$GATE" "is the user's decision, never this flow's" "gate --fix does not dismiss findings by itself"
need "$GATE" 'in doubt at another place whose lines are as the previous run saw them' "the rule for a doubt elsewhere is the script's"
need "$SKILL" 'since <ref> --staged' "a commit gate can review the index"

# --- helpers that plan.py and finalize.py now run: a direct call would do the work twice ---
removed='checkpoint\.py (load|save)|python3 scripts/(select-files|select-agents|agent-order|workspaces|dedupe|state-sweep)\.py'
if grep -rnE --include='*.md' "$removed" "$ROOT/skills/review-all" >&2; then
  echo "check-run-scripts: a removed call is back (above)" >&2
  rc=1
fi

if [[ $rc -eq 0 ]]; then
  echo "check-run-scripts: CLEAN"
else
  echo "check-run-scripts: FAIL — a call site is missing above." >&2
fi
exit $rc
