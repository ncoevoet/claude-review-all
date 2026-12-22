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

for f in "$SKILL" "$REPORT"; do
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
need "$SKILL" 'scripts/workspaces\.py --root' "workspaces resolved from the changed files"
need "$SKILL" 'Once per entry of `workspaces`' "Phase 1 loops over the workspaces"
need "$SKILL" 'from inside that workspace' "gate commands run in the workspace directory"
need "$SKILL" 'SKIP\(workspace cap\)' "workspaces beyond the cap are reported"
need "$REPORT" 'SKIP\(workspace cap\)' "report shows workspaces beyond the cap"

# --- the rules cache is written by its script, never by hand ---
need "$SKILL" 'scripts/rules-cache\.py write' "rules cache written by the script"

if [[ $rc -eq 0 ]]; then
  echo "check-run-scripts: CLEAN"
else
  echo "check-run-scripts: FAIL — a call site is missing above." >&2
fi
exit $rc
