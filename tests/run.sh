#!/usr/bin/env bash
# Run the full deterministic test suite (shell scripts + Python).
# No network / API key needed — safe for CI.
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"
rc=0

echo "== anonymization gate =="
bash "$HERE/check-anonymization.sh" || rc=1

echo
echo "== phase-4 menu invariants gate =="
bash "$HERE/check-phase4-menu.sh" || rc=1

echo
echo "== verifier-votes invariants gate =="
bash "$HERE/check-verifier-votes.sh" || rc=1

echo
echo "== dismissed-digest invariants gate =="
bash "$HERE/check-dismissed-digest.sh" || rc=1

echo
echo "== claim-class + provenance invariants gate =="
bash "$HERE/check-claim-class.sh" || rc=1

echo
echo "== config key sync gate =="
bash "$HERE/check-config-sync.sh" || rc=1

echo
echo "== REVIEW.md invariants gate =="
bash "$HERE/check-review-md.sh" || rc=1

echo
echo "== per-agent diff ordering gate =="
bash "$HERE/check-diff-order.sh" || rc=1

echo
echo "== gate-results + corroboration gate =="
bash "$HERE/check-gate-results.sh" || rc=1

echo
echo "== model pinning gate (axes + phase 4 + verifier) =="
bash "$HERE/check-agent-models.sh" || rc=1

echo
echo "== phase-2 checkpoint invariants gate =="
bash "$HERE/check-checkpoint.sh" || rc=1

echo
echo "== pre-dispatch selection invariants gate =="
bash "$HERE/check-agent-selection.sh" || rc=1

echo
echo "== language rule pack gate =="
bash "$HERE/check-rule-packs.sh" || rc=1

echo
echo "== run scripts gate =="
bash "$HERE/check-run-scripts.sh" || rc=1

echo
echo "== severity tally gate =="
bash "$HERE/check-severity-tally.sh" || rc=1

echo
echo "== eval schema validation =="
python3 "$HERE/../skills/review-all/scripts/validate-evals.py" || rc=1

echo
echo "== shell script tests =="
bash "$HERE/test_scripts.sh" || rc=1

echo
echo "== python unittests =="
( cd "$HERE" && python3 -m unittest discover -s . -p "test_*.py" -v ) || rc=1

echo
if [[ $rc -eq 0 ]]; then echo "ALL TESTS PASSED"; else echo "TESTS FAILED"; fi
exit $rc
