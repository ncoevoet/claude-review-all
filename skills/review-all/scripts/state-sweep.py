#!/usr/bin/env python3
"""state-sweep.py — Phase 2.5 state.json lifecycle sweep.

Applies the rules from references/state-file.md to an existing state.json
given the set of root_cause_keys observed in the current run.

Usage:
  state-sweep.py STATE_FILE HEAD_SHA SEEN_KEYS_JSON

Where SEEN_KEYS_JSON is the path to a JSON array of root_cause_keys that
the current run flagged (post-verification, kept + appendix). Reads the
existing state.json, applies the open/fixed/stale/snoozed transitions,
writes the file atomically, and prints a one-line summary on stdout.

Transitions implemented:
  - snoozed → open when snoozed_until is in the past
  - open → stale when not re-seen AND miss_count >= 2 (incremented this run)
  - open with last_seen_at > 30 days → stale
  - open whose code_hash no longer matches current file → fixed
    (this script can't read code; the caller passes a separate JSON of
    keys-whose-code-changed via env var STATE_SWEEP_CHANGED_KEYS=path)
  - wontfix whose code_hash no longer matches → open
  - rejected whose code_hash no longer matches → open (the refuted code is gone;
    the next run that surfaces a finding there re-adjudicates it)
  - fixed/stale → open when the key is seen again this run (regression):
    a previously-resolved finding that re-surfaces is reopened and
    fix_commit_sha is cleared.

Scope / contract: this script sweeps EXISTING entries only. It applies the
lifecycle transitions above and refreshes last_seen_sha/last_seen_at/
miss_count for re-seen entries. It intentionally does NOT:
  - insert entries for brand-new root_cause_keys seen this run, nor
  - compute code hashes or refresh severity/file_line.
Those require per-finding metadata the script is not given. The orchestrator
owns new-entry insertion and code_hash/metadata refresh (references/
state-file.md step 3); this script owns the sweep (step 4).
"""

import json
import os
import sys
import tempfile
from datetime import datetime, timezone, timedelta

STALE_DAYS = 30
MISS_LIMIT = 2

def now_iso():
    return datetime.now(tz=timezone.utc).isoformat()

def parse_iso(s):
    if not isinstance(s, str):
        return None
    try:
        parsed = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    # Older entries hold a bare date; comparing it with an aware "now" would raise.
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)

def write_atomic(path, obj):
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".state.", dir=d)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(obj, f, indent=2)
        os.replace(tmp, path)
    except Exception:
        os.unlink(tmp)
        raise

def sweep(findings, head_sha, seen_keys, changed_keys, in_scope=None):
    """Apply the lifecycle transitions to `findings` in place and return how many of each.

    `in_scope(key, entry)` says whether this run could have seen the entry at all: outside it
    an unseen entry only ages (30 days), it is neither missed nor fixed. None = every entry.
    """
    now = datetime.now(tz=timezone.utc)
    transitions = {"snoozed_to_open": 0, "open_to_fixed": 0,
                   "open_to_stale": 0, "wontfix_to_open": 0,
                   "rejected_to_open": 0,
                   "reopened_on_resight": 0}

    for key, entry in findings.items():
        status = entry.get("status", "open")
        snoozed_until = parse_iso(entry.get("snoozed_until"))
        last_seen_at = parse_iso(entry.get("last_seen_at"))
        seen_this_run = key in seen_keys
        code_changed = key in changed_keys

        # "Wake-up" transitions return a suppressed finding to the normal
        # lifecycle; per state-file.md it is re-evaluated on the NEXT run, so do
        # not let them cascade into the open-sweep below in the same pass (e.g.
        # wontfix -> open must not immediately become "fixed" this run).
        if status == "snoozed" and snoozed_until and snoozed_until < now:
            entry["status"] = "open"
            transitions["snoozed_to_open"] += 1
            continue

        if status == "wontfix" and code_changed:
            entry["status"] = "open"
            entry["fix_commit_sha"] = None
            transitions["wontfix_to_open"] += 1
            continue

        if status == "rejected" and code_changed:
            entry["status"] = "open"
            entry["fix_commit_sha"] = None
            transitions["rejected_to_open"] += 1
            continue

        if status == "open" and not seen_this_run:
            reviewed = in_scope is None or in_scope(key, entry)
            if reviewed and code_changed:
                entry["status"] = "fixed"
                entry["fix_commit_sha"] = head_sha
                transitions["open_to_fixed"] += 1
            else:
                if reviewed:
                    missed = entry.get("miss_count")
                    entry["miss_count"] = (missed if isinstance(missed, int) else 0) + 1
                if reviewed and entry["miss_count"] >= MISS_LIMIT:
                    entry["status"] = "stale"
                    transitions["open_to_stale"] += 1
                elif last_seen_at and (now - last_seen_at) > timedelta(days=STALE_DAYS):
                    entry["status"] = "stale"
                    transitions["open_to_stale"] += 1

        if seen_this_run and status in ("fixed", "stale"):
            entry["status"] = "open"
            entry["fix_commit_sha"] = None
            transitions["reopened_on_resight"] += 1
            status = "open"

        if seen_this_run and status == "open":
            entry["last_seen_sha"] = head_sha
            entry["last_seen_at"] = now_iso()
            entry["miss_count"] = 0
    return transitions


def main():
    if len(sys.argv) != 4:
        print(f"usage: {sys.argv[0]} STATE_FILE HEAD_SHA SEEN_KEYS_JSON", file=sys.stderr)
        sys.exit(2)
    state_path, head_sha, seen_path = sys.argv[1:]

    if os.path.exists(state_path):
        with open(state_path) as f:
            state = json.load(f)
    else:
        state = {"version": 1, "migrations": [], "findings": {}}

    state.setdefault("findings", {})
    state.setdefault("migrations", [])

    with open(seen_path) as f:
        seen_keys = set(json.load(f))

    changed_path = os.environ.get("STATE_SWEEP_CHANGED_KEYS")
    changed_keys = set()
    if changed_path and os.path.exists(changed_path):
        with open(changed_path) as f:
            changed_keys = set(json.load(f))

    transitions = sweep(state["findings"], head_sha, seen_keys, changed_keys)
    write_atomic(state_path, state)

    summary = ", ".join(f"{k}={v}" for k, v in transitions.items() if v)
    print(f"state-sweep: {summary or 'no transitions'}")

if __name__ == "__main__":
    main()
