#!/usr/bin/env python3
"""finalize.py — from the agents' returns to the numbered findings of the report.

Usage (D is the run directory printed by plan.py):
  finalize.py put     --run-dir D --slot S [--verified-by orchestrator]   JSON array on stdin
  finalize.py collect --run-dir D [--partial]        after the reviewers, before the verifiers
  finalize.py close   --run-dir D [--partial]        after the verifiers, before the report
  finalize.py mark    --run-dir D --id F3 --status wontfix|snoozed [--until DATE|<N>d] [--reason R]
  finalize.py mark    --run-dir D --id F3 --outcome applied|manual|skipped|guardrail-blocked
                      [--reason R] [--path FILE …]   FILE: where the fix went, when not the finding's file

Slots: <axis>, <axis>.cN (chunk), gates, verify/<axis>, verify/<axis>.vN (extra vote); `brief` takes
free text instead, the project profile every agent reads.

`put` is how a subagent returns its work: it checks every field, so the agent that made a mistake
corrects it. `collect` merges the slots, applies wontfix / snooze / rejection / reuse from
state.json, dedupes, and writes one verifier batch per reviewer. `close` applies the verdicts,
updates state.json and history.jsonl, and writes result.json (the report's content) and export.json
(input of gate-verdict.py and export-findings.py). The lifecycle rules are in references/state-file.md.

Exit: 0 done · 2 bad input · 3 returns are missing (re-spawn them, then --partial) · 4 extra votes to
spawn, then call `close` again.
"""

import argparse
import contextlib
import datetime
import glob
import json
import os
import re
import statistics
import sys

try:
    import fcntl
except ImportError:  # Windows: no advisory lock, writes stay atomic
    fcntl = None

import plan as planning
from common import (SCRIPTS_DIR, edited_since, file_digest, git, load_sibling, now_iso, read_content, read_json,
                    unreviewed, write_atomic)

hashing = load_sibling("code-hash.py")
deduping = load_sibling("dedupe.py")
lifecycle = load_sibling("state-sweep.py")
exporting = load_sibling("export-findings.py")

GATES = planning.GATES_SLOT
BRIEF = "brief"
SEVERITIES = exporting.SEVERITIES
CONFIDENCES = ("VERIFIED", "HIGH", "MEDIUM")
CLAIM_CLASSES = ("static", "runtime", "data", "rendering")
VERDICTS = ("keep", "appendix", "drop", "unverified")
OUTCOMES = ("applied", "manual", "skipped", "guardrail-blocked")
KEEP_SCORE, APPENDIX_SCORE, GATE_SCORE = 75, 50, 90
RECURRING_HEADS = 3
ESCALATED = {"SUGGESTED": "DEBT", "DEBT": "IMPORTANT", "IMPORTANT": "CRITICAL"}
SECTIONS = (*(name.lower() for name in SEVERITIES), "unverified", "appendix")

FINDING_REQUIRED = ("id", "root_cause_key", "severity", "confidence", "claim_class", "file", "line", "title",
                    "impact", "evidence", "fix")
FINDING_OPTIONAL = ("pre_existing",)
PROVENANCE = ("command", "exit", "at")
VERDICT_REQUIRED = ("finding_id", "score", "verdict", "claim_class", "reason")
VERDICT_OPTIONAL = ("root_cause_key", "needs_observation", "reread_evidence", "cross_confirmed_by")
FENCE_RE = re.compile(r"\s*```\w*\n(.*)\n```\s*", re.S)
VERIFY_SLOT_RE = re.compile(r"verify/(\w[\w.-]*)")
PLACE_RE = re.compile(r"(.+):(\d+)(?:-\d+)?")
MIGRATION = "snooze-v1"


class Stop(Exception):
    """Ends the command with an exit code; `report` goes to stdout, the message to stderr."""

    def __init__(self, code, message, report=None):
        super().__init__(message)
        self.code, self.report = code, report


# --- checking what an agent submits --------------------------------------------------------------

def parse_array(text):
    fenced = FENCE_RE.fullmatch(text)
    try:
        items = json.loads(fenced.group(1) if fenced else text)
    except ValueError as ex:
        raise Stop(2, f"the input must be one JSON array and nothing else: {ex}")
    if not isinstance(items, list) or not all(isinstance(item, dict) for item in items):
        raise Stop(2, "the input must be a JSON array of objects")
    return items


def one_of(item, field, allowed):
    """Case and decoration (`🔴 critical`) do not matter; the word does."""
    word = re.sub(r"[^A-Za-z]", "", str(item[field]))
    for value in allowed:
        if value.lower() == word.lower():
            return value
    raise ValueError(f"`{field}` must be one of {', '.join(allowed)}, not {item[field]!r}")


def text_field(item, field, empty=False):
    value = item[field]
    if not isinstance(value, str) or not (empty or value.strip()):
        raise ValueError(f"`{field}` must be a {'' if empty else 'non-empty '}string")
    return value


def check_fields(item, required, optional):
    missing = [field for field in required if field not in item]
    unknown = [field for field in item if field not in required and field not in optional]
    if missing:
        raise ValueError(f"missing `{'`, `'.join(missing)}`")
    if unknown:
        raise ValueError(f"unknown `{'`, `'.join(unknown)}`; allowed: {', '.join((*required, *optional))}")


def repo_path(root, path):
    """Repo-relative form of a path an agent wrote; ValueError when it leaves the repository."""
    relative = os.path.relpath(path, root) if os.path.isabs(path) else os.path.normpath(path)
    if relative == ".." or relative.startswith("../") or os.path.isabs(relative):
        raise ValueError(f"`file` must be inside the repository, not {path!r}")
    return relative


def check_finding(item, root, from_gate):
    check_fields(item, FINDING_REQUIRED, FINDING_OPTIONAL + (("provenance",) if from_gate else ()))
    checked = {
        "id": str(item["id"]).strip(),
        "root_cause_key": text_field(item, "root_cause_key").strip(),
        "severity": one_of(item, "severity", SEVERITIES),
        "confidence": one_of(item, "confidence", CONFIDENCES),
        "claim_class": one_of(item, "claim_class", CLAIM_CLASSES),
        "file": text_field(item, "file", empty=True).strip(),
        "line": item["line"],
        **{field: text_field(item, field, empty=field in ("impact", "fix"))
           for field in ("title", "impact", "evidence", "fix")},
        "pre_existing": item.get("pre_existing", False),
    }
    if not checked["id"]:
        raise ValueError("`id` must not be empty")
    if checked["root_cause_key"].count(":") < 2:
        raise ValueError("`root_cause_key` must be <category>:<file>:<symbol>")
    if isinstance(checked["line"], str) and checked["line"].isdigit():
        checked["line"] = int(checked["line"])
    line = checked["line"]
    if line is not None and (type(line) is not int or line < 1):
        raise ValueError("`line` must be a line number, or null for a finding without one")
    if checked["file"]:
        checked["file"] = repo_path(root, checked["file"])
    elif line is not None:
        raise ValueError("`file` is empty but `line` is set")
    if not isinstance(checked["pre_existing"], bool):
        raise ValueError("`pre_existing` must be true or false")
    if item.get("provenance") is not None:
        proof = item["provenance"]
        if not isinstance(proof, dict) or set(proof) - set(PROVENANCE):
            raise ValueError(f"`provenance` must be an object with {', '.join(PROVENANCE)}")
        checked["provenance"] = proof
    return checked


def check_verdict(item):
    check_fields(item, VERDICT_REQUIRED, VERDICT_OPTIONAL)
    score = item["score"]
    if type(score) not in (int, float) or not 0 <= score <= 100:
        raise ValueError("`score` must be a number from 0 to 100")
    checked = {"finding_id": str(item["finding_id"]), "score": round(score),
               "verdict": one_of(item, "verdict", VERDICTS),
               "claim_class": one_of(item, "claim_class", CLAIM_CLASSES),
               "reason": text_field(item, "reason"),
               "needs_observation": item.get("needs_observation"),
               "reread_evidence": item.get("reread_evidence"),
               "cross_confirmed_by": item.get("cross_confirmed_by") or []}
    if checked["verdict"] == "unverified":
        if not isinstance(checked["needs_observation"], str) or not checked["needs_observation"].strip():
            raise ValueError("`needs_observation` must name the check that would settle an unverified finding")
    elif checked["verdict"] != band(checked["score"]):
        raise ValueError(f"score {checked['score']} means `{band(checked['score'])}`, not `{checked['verdict']}`")
    return checked


def check_all(items, id_field, check):
    checked, problems, seen = [], [], set()
    for number, item in enumerate(items, 1):
        try:
            entry = check(item)
            if entry[id_field] in seen:
                raise ValueError(f"`{id_field}` is used twice")
            seen.add(entry[id_field])
            checked.append(entry)
        except ValueError as ex:
            problems.append(f"item {number} ({item.get(id_field, 'no id')}): {ex}")
    if problems:
        raise Stop(2, "rejected, nothing stored. Correct and submit the whole array again:\n" + "\n".join(problems[:20]))
    return checked


def check_verdicts(items, batch):
    checked = check_all(items, "finding_id", check_verdict)
    expected, found = {f["finding_id"] for f in batch}, {v["finding_id"] for v in checked}
    if expected != found:
        raise Stop(2, "rejected, nothing stored. One entry per input finding is needed: "
                      f"missing {sorted(expected - found)}, unknown {sorted(found - expected)}")
    return checked


def band(score):
    return "keep" if score >= KEEP_SCORE else "appendix" if score >= APPENDIX_SCORE else "drop"


# --- the run directory ---------------------------------------------------------------------------

class Run:
    def __init__(self, directory):
        self.dir = os.path.abspath(directory)
        self.plan = self.load("plan.json")
        if self.plan is None:
            raise Stop(2, f"{self.dir} is not a run directory: no plan.json")
        self.root, self.tree, self.settings = (self.plan[key] for key in ("repoRoot", "tree", "settings"))
        self.axis_of = {slot["slot"]: slot["axis"] for slot in self.plan["slots"]} | {GATES: GATES}
        self.lines = {}

    def path(self, *parts):
        return os.path.join(self.dir, *parts)

    def load(self, *parts):
        try:
            return read_json(self.path(*parts))
        except ValueError as ex:
            raise Stop(2, f"{self.path(*parts)} is not valid JSON: {ex}")

    def lines_of(self, path):
        """Lines of a file in the reviewed tree; empty when it does not exist there."""
        if path not in self.lines:
            self.lines[path] = hashing.split_lines(read_content(self.root, self.tree, path) if path else None)
        return self.lines[path]

    def has_code(self):
        return self.tree["kind"] != "none"

    def findings(self, slot):
        """(checked findings, None) of a slot, or (None, why it does not count as returned)."""
        path = self.path("findings", f"{slot}.json")
        if not os.path.exists(path):
            return None, "no return"
        try:
            items = read_json(path)["findings"]
            return check_all(items, "id", lambda item: check_finding(item, self.root, slot == GATES)), None
        except (ValueError, KeyError, TypeError, AttributeError, Stop) as ex:
            return None, f"malformed: {ex}"

    def verdicts(self, name):
        """({finding id: verdict}, submitted by) of a batch; None when it did not come back."""
        batch, doc = self.load("verify", f"{name}.in.json"), None
        try:
            doc = read_json(self.path("verify", f"{name}.json"))
            return {v["finding_id"]: v for v in check_verdicts(doc["verdicts"], batch["findings"])}, doc["verifiedBy"]
        except (ValueError, KeyError, TypeError, AttributeError, Stop):
            return None, None

    def sections(self):
        """Diff section of every reviewed file, read back from the slices."""
        return {record["path"]: record["diff"] for path in sorted(glob.glob(self.path("slices", "*.diff")))
                for record in planning.parse_diff(read_text(path))}

    def write_batch(self, name, axis, findings, sections):
        """One verifier batch. An answer already given to exactly this batch stays valid."""
        content = json.dumps({"batch": name, "axis": axis, "findings": findings}, indent=2) + "\n"
        batch, answer = self.path("verify", f"{name}.in.json"), self.path("verify", f"{name}.json")
        changed = not os.path.exists(batch) or read_text(batch) != content
        if changed:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(answer)
            write_atomic(batch, content)
        files = dict.fromkeys(finding["file"] for finding in findings)
        write_atomic(self.path("verify", f"{name}.diff"), "".join(sections.get(path, "") for path in files))
        prompt = self.path("spawn", f"verify-{name}.md")
        write_atomic(prompt, self.verifier_prompt(name, axis))
        return changed, {
            "slot": f"verify/{name}", "status": "spawn" if self.verdicts(name)[0] is None else "resumed",
            "findings": len(findings), "model": self.settings["verifierModel"],
            "effort": self.settings["verifierEffort"], "prompt": prompt}

    def verifier_prompt(self, name, axis):
        files = [(self.plan["reviewMd"], "<review_instructions>")] if self.plan["reviewMd"] else []
        files += [(self.path("prompts", "verifier.md"), "<persona>: how you verify"),
                  (self.path("prompts", "_shared.md"), "the rules the findings were made under (claim classes, severities)"),
                  (self.path("brief.md"), "<project_profile> and, when a gate failed, <gate_results>"),
                  (self.path("verify", f"{name}.in.json"), "the findings to verify"),
                  (self.path("verify", f"{name}.diff"), "the diff of the files they are in")]
        listing = "\n".join(f"{n}. {path} — {what}" for n, (path, what) in enumerate(files, 1))
        where = planning.tree_note(self.tree)
        return "\n".join([
            f"You verify the findings of reviewer {axis}. Repository: {self.root}", "",
            "Read these files completely, in this order. They are your instructions and your input:", "", listing, "",
            *([where] if where else []),
            "Do the work yourself; do not spawn other agents. Change no file.", "",
            "Finish by submitting your verdicts, one per finding. The script checks them; when it rejects the array, "
            "correct it and submit again. Its one-line reply is your whole final message.", "",
            f"python3 {SCRIPTS_DIR}/finalize.py put --run-dir {self.dir} --slot verify/{name} <<'JSON'",
            "[ … ]", "JSON", ""])

    def drop_batches(self, keep):
        """Remove batches of an earlier collect that are not needed any more."""
        for path in glob.glob(self.path("verify", "*.in.json")):
            name = os.path.basename(path)[:-len(".in.json")]
            if name not in keep:
                for leftover in (path, self.path("verify", f"{name}.json"), self.path("verify", f"{name}.diff")):
                    with contextlib.suppress(FileNotFoundError):
                        os.unlink(leftover)


def read_text(path):
    with open(path, encoding="utf-8", errors="surrogateescape", newline="") as fh:
        return fh.read()


# --- finding history -----------------------------------------------------------------------------

@contextlib.contextmanager
def locked(state_file):
    """Sessions in several worktrees share one history: read, change and write under one lock."""
    os.makedirs(os.path.dirname(state_file), exist_ok=True)
    with open(state_file + ".lock", "w", encoding="utf-8") as fh:
        if fcntl:
            fcntl.flock(fh, fcntl.LOCK_EX)
        yield


def load_state(path):
    try:
        state = read_json(path)
    except ValueError as ex:
        raise Stop(2, f"{path} is not valid JSON: {ex}. Repair or remove it; nothing was changed")
    if state is None:
        return {"version": 1, "migrations": [], "findings": {}}
    if not isinstance(state, dict) or not isinstance(state.get("findings", {}), dict):
        raise Stop(2, f"{path} does not hold a finding history; nothing was changed")
    state.setdefault("findings", {})
    state.setdefault("migrations", [])
    return state


def entries_of(state):
    return {key: entry for key, entry in state["findings"].items() if isinstance(entry, dict)}


def place(entry):
    """(path, line or None) of a stored `file_line`; older entries hold ranges, or no line."""
    text = str(entry.get("file_line") or "")
    match = PLACE_RE.fullmatch(text)
    return (match.group(1), int(match.group(2))) if match else (text, None)


def intact(run, key, entry):
    """Is the code this entry was decided on still there? None when the entry cannot tell."""
    digest = entry.get("code_hash")
    if not digest:
        return None
    path, line = place(entry)
    if line is None:
        same = digest == hashing.anchorless(entry.get("file_line") or "", entry.get("severity"), key)
        return True if same else None
    return hashing.locate(run.lines_of(path), line, digest) is not None


def snoozed(entry):
    until = lifecycle.parse_iso(entry.get("snoozed_until"))
    return entry.get("status") == "snoozed" and bool(until) and until > datetime.datetime.now(datetime.timezone.utc)


def migrate_snoozes(state, path):
    """One-shot import of the pre-state.json snooze file; its next run deletes the file."""
    if MIGRATION in state["migrations"]:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
        return None
    try:
        legacy = read_json(path, {})
    except ValueError:
        return f"{path} is not valid JSON; not migrated"
    if isinstance(legacy, dict):
        legacy = legacy.get("findings", legacy)
    items = legacy.items() if isinstance(legacy, dict) else [
        (item.get("root_cause_key"), item) for item in legacy if isinstance(item, dict)]
    unread = 0
    for key, item in items:
        until = item if isinstance(item, str) else next(
            (item[name] for name in ("snoozed_until", "until", "expires", "expiry") if item.get(name)),
            None) if isinstance(item, dict) else None
        if not key or not lifecycle.parse_iso(until):
            unread += 1
            continue
        entry = state["findings"].setdefault(key, {})
        entry |= {"status": "snoozed", "snoozed_until": until}
    if unread:
        return f"{path}: {unread} entries without a readable key and expiry; the file is kept"
    state["migrations"].append(MIGRATION)
    return None


def read_history(path):
    try:
        lines = read_text(path).split("\n")
    except FileNotFoundError:
        return []
    entries = []
    for line in lines:
        with contextlib.suppress(ValueError):
            entries.append(json.loads(line))
    return [entry for entry in entries if isinstance(entry, dict) and entry.get("root_cause_key")]


def recurrences(history, head):
    """{key: number of distinct reviewed commits that raised it}, the current one included."""
    seen = {}
    for entry in history:
        when = entry.get("head") or str(entry.get("timestamp") or "")[:10]
        if when:
            seen.setdefault(entry["root_cause_key"], {head}).add(when)
    return {key: len(heads) for key, heads in seen.items()}


# --- collect -------------------------------------------------------------------------------------

def canonical_key(key, path):
    """Lower-case category, and the finding's own path when the key names the same file differently."""
    category, file, symbol = key.split(":", 2)
    file = os.path.normpath(file) if file else file
    if path and (file == path or path.endswith("/" + file) or file.endswith("/" + path)):
        file = path
    return f"{category.strip().lower()}:{file}:{symbol.strip()}"


def file_line(finding):
    return f"{finding['file']}:{finding['line']}" if finding["line"] else finding["file"]


def code_hash(run, finding):
    if not run.has_code():
        return None
    if finding["line"] is None:
        return hashing.anchorless(file_line(finding), finding["severity"], finding["root_cause_key"])
    return hashing.window_hash(run.lines_of(finding["file"]), finding["line"])


def adopt_key(finding, entries):
    """Agents name symbols differently from run to run: same file, category and code is the same finding."""
    key = finding["root_cause_key"]
    if key in entries or finding["severity"] == "CRITICAL" or finding["line"] is None:
        return key
    category = key.split(":", 1)[0]
    same = [other for other, entry in entries.items()
            if entry.get("code_hash") == finding["code_hash"] and place(entry)[0] == finding["file"]
            and other.split(":", 1)[0] == category]
    return same[0] if len(same) == 1 else key


def known_verdict(run, finding, entry):
    """What the history already says: a reason to drop the finding, `reuse`, or None (verify it)."""
    status, unchanged = entry.get("status"), intact(run, finding["root_cause_key"], entry)
    if snoozed(entry):
        return "snoozed"
    if status == "wontfix" and unchanged:
        return "wontfix"
    same_verifier = unchanged and entry.get("verifier_version") == run.plan["verifierVersion"]
    if status == "rejected" and same_verifier and finding["severity"] != "CRITICAL":
        return "rejected"
    if (status == "open" and same_verifier and entry.get("last_seen_sha") == run.plan["head"]
            and entry.get("severity") == finding["severity"]
            and entry.get("score") is not None and entry.get("verdict") in ("keep", "appendix")):
        return "reuse"
    return None


def proven_by_gate(finding):
    proof = finding.get("provenance") or {}
    return finding["source_agent"] == GATES and all(proof.get(field) not in (None, "") for field in PROVENANCE)


def gather(run):
    """(findings of every slot with run-wide ids, slots that did not return)."""
    findings, missing = [], []
    for slot, axis in run.axis_of.items():
        items, problem = run.findings(slot)
        if problem:
            missing.append({"slot": slot, "reason": problem})
            continue
        for item in items:
            finding = {**item, "id": f"{slot}:{item['id']}", "source_agent": axis}
            finding["root_cause_key"] = canonical_key(finding["root_cause_key"], finding["file"])
            finding["code_hash"] = code_hash(run, finding)
            findings.append(finding)
    return findings, missing


def collect(run, partial):
    findings, missing = gather(run)
    if missing and not partial:
        raise Stop(3, "slots without a valid return: " + ", ".join(m["slot"] for m in missing), {"missing": missing})
    entries = entries_of(load_state(run.plan["stateFile"])) if run.has_code() else {}
    dropped = dict.fromkeys(("wontfix", "snoozed", "rejected", "duplicate", "cap"), 0)
    candidates, reports = [], {}
    for finding in findings:
        finding["root_cause_key"] = key = adopt_key(finding, entries)
        known = known_verdict(run, finding, entries[key]) if key in entries else None
        if known in dropped:
            dropped[known] += 1
            continue
        if known == "reuse":
            finding["reused"] = {"score": entries[key]["score"], "verdict": entries[key]["verdict"]}
        candidates.append(finding)
        reports.setdefault(key, []).append(finding)
    kept, capped = deduping.dedupe(candidates, run.settings["suggestedGlobalCap"], run.settings["questionGlobalCap"])
    dropped["cap"] = len(capped)
    dropped["duplicate"] = len(candidates) - len(kept) - len(capped)
    by_id = {finding["id"]: finding for finding in candidates}
    final, batches = [], {}
    for finding in kept:
        group = reports[finding["root_cause_key"]]
        # The tool's own report is the proof: it stays the finding, whoever explained it at more length.
        proven = next((f for f in group if proven_by_gate(f)), None)
        if proven:
            others = sorted({f["source_agent"] for f in group} - {GATES})
            finding = {**proven, "confirmed_by": others, "corroborating_agents": finding["corroborating_agents"]}
            finding["automatic"] = {"score": GATE_SCORE, "verdict": "keep"}
        final.append(finding)
        if "automatic" not in finding and "reused" not in finding:
            batches.setdefault(finding["source_agent"], []).append(batch_entry(finding, group))
    run.drop_batches(batches)
    sections = run.sections() if batches else {}
    spawn = [run.write_batch(axis, axis, items, sections)[1] for axis, items in sorted(batches.items())]
    write_atomic(run.path("collected.json"), {
        "partial": bool(missing), "missing": missing, "findings": final, "dropped": dropped,
        "cappedKeys": [by_id[item]["root_cause_key"] for item in capped], "batches": sorted(batches)})
    return {"findings": len(findings), "kept": len(final), "dropped": dropped,
            "reused": sum("reused" in f for f in final), "automatic": sum("automatic" in f for f in final),
            "partial": bool(missing), "missing": missing, "batches": spawn}


def batch_entry(finding, group):
    fields = ("root_cause_key", "severity", "confidence", "claim_class", "file", "line", "title", "impact",
              "evidence", "fix", "pre_existing", "corroborating_agents")
    return {"finding_id": finding["id"], **{field: finding[field] for field in fields},
            "other_reports": [{"source_agent": f["source_agent"], "evidence": f["evidence"]}
                              for f in group if f["id"] != finding["id"]]}


# --- close ---------------------------------------------------------------------------------------

def vote(verdicts):
    """Majority decision over independent passes; one `unverified` is enough, a tie never keeps."""
    score = round(statistics.median(v["score"] for v in verdicts))
    unverified = next((v for v in verdicts if v["verdict"] == "unverified"), None)
    if unverified:
        return {**unverified, "score": score}
    kept = sum(v["verdict"] == "keep" for v in verdicts)
    not_dropped = sum(v["verdict"] != "drop" for v in verdicts)
    outcome = "keep" if 2 * kept > len(verdicts) else "appendix" if 2 * not_dropped >= len(verdicts) else "drop"
    speaker = next((v for v in verdicts if v["verdict"] == outcome), verdicts[0])
    return {**speaker, "score": score, "verdict": outcome}


def first_pass(run, collected, partial):
    """{finding id: verdict} of the batches, who submitted them, and the batches that did not return."""
    verdicts, submitted, missing = {}, {}, []
    for axis in collected["batches"]:
        answers, submitter = run.verdicts(axis)
        if answers is None:
            missing.append(f"verify/{axis}")
            continue
        verdicts |= answers
        submitted[axis] = submitter
    if missing and not submitted:
        raise Stop(3, f"0 of {len(missing)} batches returned: spawn the verifiers, or submit your own verdicts with "
                      "`put --verified-by orchestrator`", {"missing": missing})
    if missing and not partial:
        raise Stop(3, "batches without a valid return: " + ", ".join(missing), {"missing": missing})
    return verdicts, submitted, missing


def extra_votes(run, collected, verdicts, partial):
    """Ask for, then count, the extra passes over 🔴/🟠 survivors. Changes `verdicts` in place."""
    passes = run.settings["verifierVotes"]
    contested = {}
    if passes > 1:
        for finding in collected["findings"]:
            verdict = verdicts.get(finding["id"])
            if finding["severity"] in ("CRITICAL", "IMPORTANT") and verdict and verdict["verdict"] in ("keep", "appendix"):
                contested.setdefault(finding["source_agent"], []).append(finding["id"])
    names = {f"{axis}.v{n}": axis for axis in contested for n in range(2, passes + 1)}
    run.drop_batches([*collected["batches"], *names])
    sections = run.sections() if names else {}
    asked_now, waiting = False, []
    for name, axis in names.items():
        batch = [f for f in run.load("verify", f"{axis}.in.json")["findings"] if f["finding_id"] in contested[axis]]
        changed, entry = run.write_batch(name, axis, batch, sections)
        asked_now |= changed
        if entry["status"] == "spawn":
            waiting.append(entry)
    if asked_now:
        raise Stop(4, f"{len(waiting)} extra votes to spawn, then call close again", {"batches": waiting})
    if waiting and not partial:
        missing = [entry["slot"] for entry in waiting]
        raise Stop(3, "votes without a valid return: " + ", ".join(missing), {"missing": missing})
    for axis, ids in contested.items():
        answers = [run.verdicts(name)[0] for name, owner in names.items() if owner == axis]
        for finding_id in ids:
            verdicts[finding_id] = vote([verdicts[finding_id], *(a[finding_id] for a in answers if a)])
    return [entry["slot"] for entry in waiting]


def decided(collected, verdicts):
    """Every collected finding with its final score, verdict and the verifier's words."""
    findings = []
    for finding in collected["findings"]:
        given = finding.get("automatic") or finding.get("reused") or verdicts.get(finding["id"]) or {
            "score": None, "verdict": "unverified",
            "needs_observation": "the verifier of this finding did not return: re-read the cited code",
            "reason": "not verified"}
        findings.append({**finding, "verified_severity": finding["severity"], **{
            field: given.get(field) for field in ("score", "verdict", "reason", "needs_observation", "reread_evidence")}})
    return findings


def edited_files(run):
    """Files whose reviewed content is not there any more: what is stored about them stays as it is."""
    if run.tree["kind"] == "worktree":
        return set(edited_since(run.root, run.plan["snapshot"], unreviewed(run.plan["own"])))
    if run.tree["kind"] == "index":
        now = planning.content_hashes(run.root, run.tree, run.plan["contentHashes"])
        return {path for path, digest in run.plan["contentHashes"].items() if now[path] != digest}
    return set()


def store(run, entries, finding):
    """Insert, refresh or reject the entry of one verified finding (state-file.md, rule 3)."""
    key, verdict, head = finding["root_cause_key"], finding["verdict"], run.plan["head"]
    entry = entries.get(key)
    status = entry.get("status") if entry else None
    unchanged = bool(entry) and intact(run, key, entry)
    if entry and (snoozed(entry) or (status == "wontfix" and unchanged)):
        return  # dismissed by another session since `collect`
    if verdict == "drop" and (status in ("wontfix", "snoozed") or (status == "rejected" and not unchanged)):
        return  # the dismissal of the other code stands, and must not come to cover this one
    if entry is None:
        entry = entries[key] = {"first_seen_sha": head, "snoozed_until": None}
    entry |= {"status": "rejected" if verdict == "drop" else "open", "severity": finding["verified_severity"],
              "last_seen_sha": head, "last_seen_at": now_iso(), "file_line": file_line(finding),
              "code_hash": finding["code_hash"], "fix_commit_sha": None, "miss_count": 0,
              "verifier_version": run.plan["verifierVersion"], "score": finding["score"], "verdict": verdict}


def update_history(run, collected, findings, partial):
    """Write state.json and history.jsonl; return (recurrence counts, what happened to the state)."""
    head = run.plan["head"] or "unborn"
    with locked(run.plan["stateFile"]):
        history = read_history(run.plan["historyFile"])
        counted = recurrences(history, head)
        summary = {"skipped": "the reviewed commit is not in this clone"}
        if run.has_code():
            state = load_state(run.plan["stateFile"])
            warning = migrate_snoozes(state, run.plan["snoozeFile"])
            summary = sweep(run, state, collected, findings, partial)
            if warning:
                summary["warning"] = warning
            write_atomic(run.plan["stateFile"], state)
        lines = "".join(json.dumps({
            "timestamp": now_iso(), "head": head, "target": run.plan["label"], "root_cause_key": f["root_cause_key"],
            "severity": f["verified_severity"], "file_line": file_line(f), "score": f["score"]}) + "\n"
            for f in findings if f["verdict"] in ("keep", "appendix"))
        if lines:
            os.makedirs(os.path.dirname(run.plan["historyFile"]), exist_ok=True)
            with open(run.plan["historyFile"], "a", encoding="utf-8") as fh:
                fh.write(lines)
    return counted, summary


def sweep(run, state, collected, findings, partial):
    edited, reviewed = edited_files(run), run.plan["contentHashes"]
    ancestors = {}

    def on_this_branch(sha):
        if sha not in ancestors:
            ancestors[sha] = bool(sha and run.plan["head"]) and git(
                ["merge-base", "--is-ancestor", str(sha), run.plan["head"]], run.root, check=False) is not None
        return ancestors[sha]

    def in_scope(key, entry):
        path = place(entry)[0]
        return not partial and path in reviewed and path not in edited and on_this_branch(entry.get("last_seen_sha"))

    for finding in findings:
        if finding["verdict"] != "unverified" and finding["file"] not in edited:
            store(run, state["findings"], finding)
    entries = entries_of(state)
    raised = {f["root_cause_key"] for f in findings} | set(collected["cappedKeys"])
    seen = {key for key in raised & set(entries)
            if entries[key].get("status") == "open" and place(entries[key])[0] not in edited}
    # Open entries only: a dismissal is compared with its code when it is used, so that one branch
    # cannot erase another's.
    changed = {key for key, entry in entries.items()
               if entry.get("status", "open") == "open" and key not in seen and in_scope(key, entry)
               and intact(run, key, entry) is False}
    moves = lifecycle.sweep(entries, run.plan["head"], seen, changed, in_scope)
    return {name: count for name, count in moves.items() if count}


def carried_over(run, findings):
    """Findings of the run this one follows that are not shown to be resolved, with the reason."""
    if not run.plan["previousRun"]:
        return [], False
    previous = read_json(os.path.join(run.plan["previousRun"], "result.json"))
    if previous is None:
        raise Stop(2, f"{run.plan['previousRun']}/result.json is gone")
    snapshot = read_json(os.path.join(run.plan["previousRun"], "plan.json"))["snapshot"]
    edited = set(edited_since(run.root, snapshot, unreviewed(run.plan["own"])))
    main = {f["root_cause_key"] for f in findings if f["verdict"] == "keep"}
    doubtful = [f for f in findings if f["verdict"] in ("appendix", "unverified")]
    known = {f["root_cause_key"] for f in previous["findings"] + previous["carried"]}
    carried = []
    for old in [f for f in previous["findings"] if f["section"] in SECTIONS[:len(SEVERITIES)]] + previous["carried"]:
        key, outcome = old["root_cause_key"], old.get("outcome") or {}
        if key in main or old.get("dismissed"):
            continue
        again = next((f for f in doubtful if f["root_cause_key"] == key or (
            f["root_cause_key"] not in known and f["file"] == old["file"]
            and f["root_cause_key"].split(":", 1)[0] == key.split(":", 1)[0])), None)
        if not outcome:
            reason = "no outcome recorded"
        elif outcome["status"] != "applied":
            reason = outcome["status"] + (f": {outcome['reason']}" if outcome.get("reason") else "")
        elif not edited & {old["file"], *outcome.get("paths", [])}:
            reason = "marked applied, but the file is as it was"
        elif again:
            reason = f"raised again after the fix ({again['verdict']})"
        else:
            continue
        carried.append({**{k: v for k, v in old.items() if k != "outcome"}, "carryReason": reason})
    return carried, previous["partial"]


def apply_refused(run):
    """Why fixes must not be written to the working tree, or None when it holds the reviewed code."""
    kind = run.tree["kind"]
    if kind == "worktree":
        return None
    if kind == "none":
        return "the reviewed commit is not in this clone"
    if kind == "commit" and run.tree["sha"] != planning.head_commit(run.root):
        return "the reviewed range does not end at HEAD"
    differing = [path for path, digest in run.plan["contentHashes"].items() if file_digest(run.root, path) != digest]
    return f"local edits that were not reviewed: {', '.join(differing[:5])}" if differing else None


def section_of(finding):
    return {"keep": finding["severity"].lower()}.get(finding["verdict"], finding["verdict"])


def report_entry(finding, number):
    fields = ("severity", "verified_severity", "confidence", "claim_class", "score", "file", "line", "title", "impact",
              "evidence", "fix", "pre_existing", "root_cause_key", "source_agent", "confirmed_by",
              "corroborating_agents", "reason", "needs_observation", "recurring", "code_hash")
    return {"id": f"F{number}", "section": section_of(finding), **{field: finding.get(field) for field in fields}}


def close(run, partial):
    collected = run.load("collected.json")
    if collected is None:
        raise Stop(2, "collect has not run since the last plan")
    verdicts, submitted, missing = first_pass(run, collected, partial)
    lost_votes = extra_votes(run, collected, verdicts, partial)
    findings = decided(collected, verdicts)
    incomplete = [m["slot"] for m in collected["missing"]] + missing + lost_votes
    carried, previous_partial = carried_over(run, findings)
    refused = apply_refused(run)
    counted, state = update_history(run, collected, findings, bool(incomplete))
    for finding in findings:
        times = counted.get(finding["root_cause_key"], 1)
        if finding["verdict"] == "keep" and times >= RECURRING_HEADS:
            finding["recurring"] = times
            finding["severity"] = ESCALATED.get(finding["severity"], finding["severity"])
    shown = sorted((f for f in findings if f["verdict"] != "drop"),
                   key=lambda f: (SECTIONS.index(section_of(f)), -(f["score"] or 0), f["file"], f["line"] or 0))
    first = run.plan["firstNumber"]
    listed = [report_entry(finding, number) for number, finding in enumerate(shown, first)]
    counts = {name: sum(f["section"] == name for f in listed) for name in SECTIONS}
    tally = json.dumps({name: counts[name] for name in SECTIONS[:len(SEVERITIES)]}, separators=(",", ":"))
    result = {
        "version": 1, "runDir": run.dir, "target": run.plan["label"], "head": run.plan["head"],
        "previousRun": run.plan["previousRun"], "partial": bool(incomplete) or previous_partial,
        "incomplete": incomplete, "resumed": [s["slot"] for s in run.plan["slots"] if s["status"] == "resumed"],
        "verifiedByOrchestrator": sorted(axis for axis, who in submitted.items() if who == "orchestrator"),
        "dropped": {**collected["dropped"], "refuted": sum(f["verdict"] == "drop" for f in findings)},
        "reused": sum("reused" in f for f in findings), "state": state, "applyRefused": refused,
        "counts": counts, "tally": f"<!-- review-all-severity: {tally} -->",
        "highestNumber": first + len(listed) - 1, "findings": listed, "carried": carried,
    }
    write_atomic(run.path("result.json"), result)
    write_atomic(run.path("export.json"), [
        {**exporting.normalize({**f, "severity": f["verified_severity"]}), "confidence": f["score"]}
        for f in [f for f in listed if f["section"] in SECTIONS[:len(SEVERITIES)]] + carried])
    return {"result": run.path("result.json"), "export": run.path("export.json"),
            **{key: result[key] for key in ("counts", "partial", "incomplete", "state", "applyRefused", "tally")},
            "carried": len(carried)}


# --- put and mark --------------------------------------------------------------------------------

def put(run, slot, text, submitter):
    if slot == BRIEF:
        if not text.strip():
            raise Stop(2, "the brief is empty")
        write_atomic(run.path("brief.md"), text)
        return {"slot": slot, "stored": len(text)}
    items = parse_array(text)
    if slot in run.axis_of:
        findings = check_all(items, "id", lambda item: check_finding(item, run.root, slot == GATES))
        write_atomic(run.path("findings", f"{slot}.json"),
                     {"slot": slot, "submittedAt": now_iso(), "findings": findings})
        return {"slot": slot, "stored": len(findings), **{
            name.lower(): count for name in SEVERITIES
            if (count := sum(f["severity"] == name for f in findings))}}
    match = VERIFY_SLOT_RE.fullmatch(slot)
    batch = run.load("verify", f"{match.group(1)}.in.json") if match else None
    if batch is None:
        raise Stop(2, f"unknown slot {slot!r}; this run has {BRIEF}, {', '.join(run.axis_of)} and the verify/ slots "
                      "`collect` and `close` print")
    verdicts = check_verdicts(items, batch["findings"])
    write_atomic(run.path("verify", f"{match.group(1)}.json"),
                 {"slot": slot, "submittedAt": now_iso(), "verifiedBy": submitter, "verdicts": verdicts})
    return {"slot": slot, "stored": len(verdicts), **{
        name: count for name in VERDICTS if (count := sum(v["verdict"] == name for v in verdicts))}}


def expiry(text):
    """ISO time of `30d` or of a date; it has to be in the future."""
    now = datetime.datetime.now(datetime.timezone.utc)
    days = re.fullmatch(r"(\d+)d", text or "")
    until = now + datetime.timedelta(days=int(days.group(1))) if days else lifecycle.parse_iso(text)
    if until is None or until <= now:
        raise Stop(2, "--until needs a future date (2027-01-31) or a number of days (30d)")
    return until.strftime("%Y-%m-%dT%H:%M:%SZ")


def mark(run, args):
    result = run.load("result.json")
    if result is None:
        raise Stop(2, "this run has no result.json: close it first")
    number = "F" + args.id.lstrip("#Ff")
    finding = next((f for f in result["findings"] + result["carried"] if f["id"] == number), None)
    if finding is None:
        raise Stop(2, f"no finding {args.id} in this run")
    if args.status:
        dismiss(run, finding, args)
    else:
        paths = [repo_path(run.root, path) for path in args.path]
        if args.outcome == "applied":
            edited = set(edited_since(run.root, run.plan["snapshot"], unreviewed(run.plan["own"])))
            if not edited & set(paths or [finding["file"]]):
                raise Stop(2, f"{number}: {', '.join(paths) or finding['file']} has not changed since the review; name "
                              "the file the fix is in with --path, or record manual or skipped")
        finding["outcome"] = {"status": args.outcome, "reason": args.reason, "paths": paths, "at": now_iso()}
    write_atomic(run.path("result.json"), result)
    return {"id": number, "recorded": args.status or args.outcome}


def dismiss(run, finding, args):
    if not finding["code_hash"]:
        raise Stop(2, "the reviewed commit is not in this clone: a dismissal could not be tied to its code")
    if args.status == "snoozed" and not args.until:
        raise Stop(2, "snoozed needs --until")
    until = expiry(args.until) if args.status == "snoozed" else None
    with locked(run.plan["stateFile"]):
        state = load_state(run.plan["stateFile"])
        entry = state["findings"].setdefault(finding["root_cause_key"], {
            "first_seen_sha": run.plan["head"], "fix_commit_sha": None, "miss_count": 0})
        entry |= {"status": args.status, "snoozed_until": until, "severity": finding["verified_severity"],
                  "last_seen_sha": run.plan["head"], "last_seen_at": now_iso(), "file_line": file_line(finding),
                  "code_hash": finding["code_hash"], "score": finding["score"],
                  "verifier_version": run.plan["verifierVersion"]}
        if args.reason:
            entry[f"{args.status}_reason"] = args.reason
        write_atomic(run.plan["stateFile"], state)
    finding["dismissed"] = args.status


# --- main ----------------------------------------------------------------------------------------

def main(argv):
    parser = argparse.ArgumentParser(description="Turn agent returns into the findings of the report.")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("put", "collect", "close", "mark"):
        command = commands.add_parser(name)
        command.add_argument("--run-dir", required=True)
        if name in ("collect", "close"):
            command.add_argument("--partial", action="store_true", help="go on without the missing returns")
        elif name == "put":
            command.add_argument("--slot", required=True)
            command.add_argument("--verified-by", choices=("verifier", "orchestrator"), default="verifier")
        else:
            command.add_argument("--id", required=True)
            what = command.add_mutually_exclusive_group(required=True)
            what.add_argument("--status", choices=("wontfix", "snoozed"))
            what.add_argument("--outcome", choices=OUTCOMES)
            command.add_argument("--until")
            command.add_argument("--reason", default="")
            command.add_argument("--path", action="append", default=[])
    args = parser.parse_args(argv)
    try:
        run = Run(args.run_dir)
        if args.command == "put":
            text = sys.stdin.buffer.read().decode("utf-8", "surrogateescape")
            report = put(run, args.slot, text, args.verified_by)
        elif args.command == "mark":
            report = mark(run, args)
        else:
            report = {"collect": collect, "close": close}[args.command](run, args.partial)
    except Stop as ex:
        if ex.report:
            print(json.dumps(ex.report, separators=(",", ":")))
        print(f"finalize: {ex}", file=sys.stderr)
        return ex.code
    except (RuntimeError, ValueError) as ex:
        print(f"finalize: {ex}", file=sys.stderr)
        return 2
    print(json.dumps(report, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
