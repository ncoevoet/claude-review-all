"""Unit tests for skills/review-all/scripts/finalize.py: put, collect, close and mark."""
import json
import os
import subprocess
import sys
import unittest

from run_case import ENV, SCRIPTS, SOURCE, RunCase, finding, verdict

import finalize
from common import load_sibling

KEY = "missing-null-check:src/a.py:load"


def edited(*lines):
    source = SOURCE
    for line in lines or (10,):
        source = source.replace(f"line {line}\n", f"line {line} changed\n")
    return source


class ReviewCase(RunCase):
    """src/a.py and src/b.py committed, both changed at line 10 in the working tree."""

    def setUp(self):
        super().setUp()
        self.base = self.commit({"src/a.py": SOURCE, "src/b.py": SOURCE})
        self.write("src/a.py", edited())
        self.write("src/b.py", edited())

    def entry(self, key=KEY):
        return self.state().get(key)

    def seed(self, key=KEY, **fields):
        """Store one history entry about src/a.py:10 as it is now, then change `fields`."""
        entry = {"status": "open", "severity": "IMPORTANT", "first_seen_sha": self.base, "last_seen_sha": self.base,
                 "last_seen_at": finalize.now_iso(), "file_line": "src/a.py:10", "miss_count": 0,
                 "verifier_version": self.verifier_version(), "code_hash": self.hash_at("src/a.py", 10), **fields}
        path = os.path.join(self.repo, ".claude/review-all/state.json")
        state = {"version": 1, "migrations": [], "findings": {}}
        if os.path.exists(path):
            with open(path) as fh:
                state = json.load(fh)
        state["findings"][key] = {name: value for name, value in entry.items() if value is not None}
        self.write(".claude/review-all/state.json", json.dumps(state))

    def hash_at(self, path, line):
        with open(os.path.join(self.repo, path), "rb") as fh:
            return finalize.hashing.window_hash(finalize.hashing.split_lines(fh.read()), line)

    def verifier_version(self):
        fields, _ = finalize.planning.frontmatter(os.path.join(SCRIPTS, "..", "agents", "verifier.md"))
        return int(fields["version"])

    def collected(self, *target, **by_axis):
        report = self.plan(*(target or ("--", "HEAD")))
        self.fill(report, **by_axis)
        return report, self.ok("collect", report["runDir"])


class TestPut(ReviewCase):
    def setUp(self):
        super().setUp()
        self.run_dir = self.plan("--", "HEAD")["runDir"]

    def submit(self, text, slot="01-standards"):
        return self.finalize("put", self.run_dir, "--slot", slot, stdin=text)

    def test_valid_empty_and_fenced_arrays(self):
        self.assertEqual(self.put(self.run_dir, "01-standards", []), {"slot": "01-standards", "stored": 0})
        reply = self.put(self.run_dir, "01-standards", [finding("F1"), finding("F2", severity="DEBT")])
        self.assertEqual(reply, {"slot": "01-standards", "stored": 2, "important": 1, "debt": 1})
        self.assertEqual(self.submit("```json\n" + json.dumps([finding()]) + "\n```\n").returncode, 0)

    def test_text_survives_unchanged(self):
        evidence = "`code` $HOME \"q\" 'q' \\n ``` <b> é"
        self.put(self.run_dir, "01-standards", [finding(evidence=evidence)])
        with open(os.path.join(self.run_dir, "findings", "01-standards.json"), encoding="utf-8") as fh:
            self.assertEqual(json.load(fh)["findings"][0]["evidence"], evidence)

    def test_harmless_variations_are_normalised(self):
        self.put(self.run_dir, "01-standards", [finding(
            severity="🟠 Important", confidence="high", line="10", file=os.path.join(self.repo, "src/a.py"))])
        with open(os.path.join(self.run_dir, "findings", "01-standards.json"), encoding="utf-8") as fh:
            stored = json.load(fh)["findings"][0]
        self.assertEqual((stored["severity"], stored["confidence"], stored["line"], stored["file"]),
                         ("IMPORTANT", "HIGH", 10, "src/a.py"))

    def test_rejections_name_the_field_and_store_nothing(self):
        without_fix = finding()
        del without_fix["fix"]
        for items, word in (
                ("I found nothing.", "JSON array"), ('Here: [{"id": 1}]', "JSON array"), ("{}", "JSON array"),
                ([without_fix], "fix"), ([finding(cwe="CWE-1")], "cwe"), ([finding(severity="HIGH")], "severity"),
                ([finding(confidence="LOW")], "confidence"), ([finding(claim_class="guess")], "claim_class"),
                ([finding(line=0)], "line"), ([finding(line="10-20")], "line"), ([finding(title=" ")], "title"),
                ([finding(file="../x.py")], "file"), ([finding(file="/etc/passwd")], "file"),
                ([finding(root_cause_key="load")], "root_cause_key"), ([finding(), finding()], "twice"),
                ([finding(provenance={"command": "x"})], "provenance")):
            with self.subTest(word=word, items=str(items)[:60]):
                proc = self.submit(items if isinstance(items, str) else json.dumps(items))
                self.assertEqual(proc.returncode, 2)
                self.assertIn(word, proc.stderr)
        self.assertEqual(os.listdir(os.path.join(self.run_dir, "findings")), [])

    def test_the_brief_is_free_text_and_starts_empty_on_every_plan(self):
        path = os.path.join(self.run_dir, "brief.md")
        self.assertEqual(self.submit(" \n", "brief").returncode, 2)
        self.assertFalse(os.path.exists(path))
        text = "<project_profile>\n`x` $HOME é\n</project_profile>\n"
        self.assertEqual(self.submit(text, "brief").returncode, 0)
        with open(path, encoding="utf-8") as fh:
            self.assertEqual(fh.read(), text)
        self.assertEqual(self.plan("--", "HEAD")["runDir"], self.run_dir)
        self.assertFalse(os.path.exists(path))

    def test_unknown_slots_are_refused(self):
        for slot in ("11-other", "../x", "verify/01-standards", "verify/../plan", "01-standards.c1", ""):
            with self.subTest(slot):
                self.assertEqual(self.submit("[]", slot).returncode, 2)
        self.assertEqual(self.finalize("put", self.tmp, "--slot", "gates", stdin="[]").returncode, 2)

    def test_a_verdict_must_be_complete_and_consistent(self):
        self.put(self.run_dir, "02-bugs-security", [finding("F1"), finding("F2", symbol="save")])
        for slot in ("gates", *(s["slot"] for s in self.plan("--", "HEAD")["slots"] if s["status"] == "spawn")):
            self.put(self.run_dir, slot, [])
        self.ok("collect", self.run_dir)
        one, two = "02-bugs-security:F1", "02-bugs-security:F2"
        for items, word in (
                ([verdict(one)], two), ([verdict(one), verdict(two), verdict("x")], "unknown"),
                ([verdict(one), verdict(two, score=101)], "score"),
                ([verdict(one), {**verdict(two), "verdict": "drop"}], "means `keep`"),
                ([verdict(one), {**verdict(two), "verdict": "unverified"}], "needs_observation")):
            with self.subTest(word):
                proc = self.submit(json.dumps(items), "verify/02-bugs-security")
                self.assertEqual(proc.returncode, 2)
                self.assertIn(word, proc.stderr)
        reply = self.put(self.run_dir, "verify/02-bugs-security", [verdict(one), verdict(two, 20)])
        self.assertEqual(reply, {"slot": "verify/02-bugs-security", "stored": 2, "keep": 1, "drop": 1})


class TestCollect(ReviewCase):
    def test_missing_and_malformed_slots(self):
        report = self.plan("--", "HEAD")
        self.fill(report, a02=[finding()])
        os.unlink(os.path.join(report["runDir"], "findings", "gates.json"))
        with open(os.path.join(report["runDir"], "findings", "01-standards.json"), "w") as fh:
            fh.write('{"slot": "01-standards", "findings": [{"id": 1}]}')
        missing = {m["slot"]: m["reason"] for m in self.ok("collect", report["runDir"], code=3)["missing"]}
        self.assertEqual(sorted(missing), ["01-standards", "gates"])
        self.assertTrue(missing["01-standards"].startswith("malformed"))
        done = self.ok("collect", report["runDir"], "--partial")
        self.assertEqual((done["partial"], done["kept"]), (True, 1))

    def test_one_batch_per_reviewer_with_duplicates_merged(self):
        report, done = self.collected(
            a02=[finding("F1", evidence="long evidence")],
            a03=[finding("F1", root_cause_key="Missing-Null-Check:a.py:load"), finding("F2", symbol="other")])
        self.assertEqual([(b["slot"], b["findings"], b["status"]) for b in done["batches"]],
                         [("verify/02-bugs-security", 1, "spawn"), ("verify/03-dry-smells", 1, "spawn")])
        self.assertEqual(done["dropped"]["duplicate"], 1)
        batch = self.plan_file(report, "verify/02-bugs-security.in.json")["findings"][0]
        self.assertEqual((batch["finding_id"], batch["corroborating_agents"]), ("02-bugs-security:F1", 2))
        self.assertEqual(batch["other_reports"], [{"source_agent": "03-dry-smells", "evidence": "e"}])
        diff = self.plan_file(report, "verify/02-bugs-security.diff")
        self.assertIn("src/a.py", diff)
        self.assertNotIn("src/b.py", diff)

    def test_chunks_of_one_axis_share_a_batch(self):
        self.config(chunkMaxFiles=1)
        report = self.plan("--", "HEAD")
        for slot in [s["slot"] for s in report["slots"]] + ["gates"]:
            path = {"02-bugs-security.c1": "src/a.py", "02-bugs-security.c2": "src/b.py"}.get(slot)
            self.put(report["runDir"], slot, [finding(path=path)] if path else [])
        done = self.ok("collect", report["runDir"])
        self.assertEqual([(b["slot"], b["findings"]) for b in done["batches"]], [("verify/02-bugs-security", 2)])

    def test_global_caps(self):
        self.config(suggestedGlobalCap=1, questionGlobalCap=0)
        findings = [finding(f"F{n}", symbol=f"s{n}", severity=s) for n, s in
                    enumerate(["SUGGESTED"] * 3 + ["QUESTION"] * 3)]
        _, done = self.collected(a02=findings)
        self.assertEqual((done["kept"], done["dropped"]["cap"]), (4, 2))

    def test_wontfix_holds_while_its_code_is_there(self):
        self.seed(status="wontfix")
        self.assertEqual(self.collected(a02=[finding(severity="CRITICAL")])[1]["dropped"]["wontfix"], 1)
        self.write("src/a.py", "new first line\n" + edited())
        self.assertEqual(self.collected(a02=[finding(line=11)])[1]["dropped"]["wontfix"], 1, "moved, not changed")
        self.write("src/a.py", edited(10, 11))
        self.assertEqual(self.collected(a02=[finding()])[1]["dropped"]["wontfix"], 0)

    def test_snooze_holds_until_its_date(self):
        self.seed(status="snoozed", snoozed_until="2999-01-01", code_hash=None)
        self.assertEqual(self.collected(a02=[finding()])[1]["dropped"]["snoozed"], 1)
        self.seed(status="snoozed", snoozed_until="2001-01-01T00:00:00Z")
        self.assertEqual(self.collected(a02=[finding()])[1]["dropped"]["snoozed"], 0)

    def test_a_machine_rejection_is_bounded(self):
        self.seed(status="rejected", score=20)
        self.assertEqual(self.collected(a02=[finding()])[1]["dropped"]["rejected"], 1)
        self.assertEqual(self.collected(a02=[finding(severity="CRITICAL")])[1]["dropped"]["rejected"], 0)
        self.seed(status="rejected", score=20, verifier_version=self.verifier_version() - 1)
        self.assertEqual(self.collected(a02=[finding()])[1]["dropped"]["rejected"], 0)

    def test_an_open_verdict_is_reused_on_the_same_commit_only(self):
        self.seed(score=88, verdict="keep")
        done = self.collected(a02=[finding()])[1]
        self.assertEqual((done["reused"], done["batches"]), (1, []))
        for change in ({"verdict": None}, {"last_seen_sha": "0" * 40}, {"severity": "DEBT"}, {"code_hash": None}):
            with self.subTest(change):
                self.seed(**{"score": 88, "verdict": "keep", **change})
                self.assertEqual(self.collected(a02=[finding()])[1]["reused"], 0)

    def test_a_renamed_symbol_still_meets_its_dismissal(self):
        self.seed(status="wontfix")
        renamed = finding(symbol="UserService.load")
        self.assertEqual(self.collected(a02=[renamed])[1]["dropped"]["wontfix"], 1)
        self.assertEqual(self.collected(a02=[{**renamed, "severity": "CRITICAL"}])[1]["dropped"]["wontfix"], 0)
        self.seed(key="missing-null-check:src/a.py:twin", status="wontfix")
        self.assertEqual(self.collected(a02=[renamed])[1]["dropped"]["wontfix"], 0, "two candidates prove nothing")

    def test_a_gate_failure_skips_the_verifier_only_with_provenance(self):
        proof = {"command": "npm test", "exit": 1, "at": "2026-01-01T00:00:00Z"}
        gate = finding("G1", confidence="VERIFIED", provenance=proof)
        _, done = self.collected(gates=[gate], a02=[finding(evidence="a much longer explanation")])
        self.assertEqual((done["automatic"], done["kept"], done["batches"]), (1, 1, []))
        _, done = self.collected(gates=[{**gate, "provenance": {"command": "npm test"}}])
        self.assertEqual([b["slot"] for b in done["batches"]], ["verify/gates"])

    def test_repeating_collect_keeps_verdicts_of_identical_batches(self):
        report, done = self.collected(a02=[finding()], a03=[finding("F2", symbol="x")])
        self.verify(report["runDir"], done["batches"])
        self.put(report["runDir"], "03-dry-smells", [finding("F2", symbol="y")])
        again = self.ok("collect", report["runDir"])
        self.assertEqual([b["status"] for b in again["batches"]], ["resumed", "spawn"])
        self.put(report["runDir"], "03-dry-smells", [])
        self.assertEqual(len(self.ok("collect", report["runDir"])["batches"]), 1)
        self.assertFalse(os.path.exists(os.path.join(report["runDir"], "verify", "03-dry-smells.in.json")))


class TestClose(ReviewCase):
    def test_sections_numbers_and_tally(self):
        report, result = self.review(a02=[
            finding("F1", severity="DEBT", symbol="a"), finding("F2", severity="CRITICAL", symbol="b"),
            finding("F3", symbol="c"), finding("F4", symbol="d"), finding("F5", severity="QUESTION", symbol="e")],
            scores={"F3": 60, "F4": 10})
        self.assertEqual([(f["id"], f["section"], f["root_cause_key"].split(":")[-1]) for f in result["findings"]],
                         [("F1", "critical", "b"), ("F2", "debt", "a"), ("F3", "question", "e"), ("F4", "appendix", "c")])
        tally = load_sibling("severity-tally.py")
        self.assertEqual(tally.tally("text\n" + result["tally"] + "\n"), ([1, 0, 1, 0, 1], "comment"))
        self.assertEqual((result["highestNumber"], result["dropped"]["refuted"], result["partial"]), (4, 1, False))
        self.assertEqual([f["severity"] for f in self.plan_file(report, "export.json")],
                         ["CRITICAL", "DEBT", "QUESTION"])

    def test_unverified_is_shown_apart_and_not_stored(self):
        report, done = self.collected(a02=[finding()])
        self.put(report["runDir"], "verify/02-bugs-security", [verdict(
            "02-bugs-security:F1", 95, verdict="unverified", needs_observation="run it")])
        self.ok("close", report["runDir"])
        result = self.plan_file(report, "result.json")
        self.assertEqual([(f["section"], f["needs_observation"]) for f in result["findings"]], [("unverified", "run it")])
        self.assertEqual(result["counts"]["important"], 0)
        self.assertEqual(self.state(), {})

    def test_no_verifier_is_an_error_unless_the_orchestrator_says_so(self):
        report, done = self.collected(a02=[finding()], a03=[finding("F2", symbol="x")])
        for args in ((), ("--partial",)):
            proc = self.finalize("close", report["runDir"], *args)
            self.assertEqual(proc.returncode, 3)
            self.assertIn("0 of 2 batches", proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".claude/review-all/state.json")))
        self.put(report["runDir"], "verify/02-bugs-security", [verdict("02-bugs-security:F1")],
                 "--verified-by", "orchestrator")
        self.assertEqual(self.ok("close", report["runDir"], code=3)["missing"], ["verify/03-dry-smells"])
        self.ok("close", report["runDir"], "--partial")
        result = self.plan_file(report, "result.json")
        self.assertEqual((result["verifiedByOrchestrator"], result["partial"], result["incomplete"]),
                         (["02-bugs-security"], True, ["verify/03-dry-smells"]))
        self.assertEqual([f["section"] for f in result["findings"]], ["important", "unverified"])

    def test_close_needs_a_collect_since_the_last_plan(self):
        report, _ = self.review(a02=[])
        self.plan("--", "HEAD")
        self.assertEqual(self.finalize("close", report["runDir"]).returncode, 2)

    def test_extra_votes(self):
        self.config(verifierVotes=3)
        report, done = self.collected(a02=[finding("F1"), finding("F2", symbol="x", severity="DEBT")])
        self.verify(report["runDir"], done["batches"], {"F1": 80})
        asked = self.ok("close", report["runDir"], code=4)["batches"]
        self.assertEqual([(b["slot"], b["findings"]) for b in asked],
                         [("verify/02-bugs-security.v2", 1), ("verify/02-bugs-security.v3", 1)])
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".claude/review-all/state.json")))
        self.assertEqual(len(self.ok("close", report["runDir"], code=3)["missing"]), 2)
        self.verify(report["runDir"], asked, {"F1": 30})
        self.ok("close", report["runDir"])
        self.assertEqual([f["section"] for f in self.plan_file(report, "result.json")["findings"]], ["debt"])
        self.assertEqual(self.entry()["status"], "rejected")

    def test_votes_without_contested_findings_ask_for_nothing(self):
        self.config(verifierVotes=3)
        self.review(a02=[finding("F1", severity="DEBT"), finding("F2", symbol="x")], scores={"F2": 10})

    def test_vote_majorities(self):
        def decide(*scores):
            result = finalize.vote([verdict("x", score) for score in scores])
            return result["verdict"], result["score"]
        self.assertEqual(decide(90, 80, 10), ("keep", 80))
        self.assertEqual(decide(90, 60, 10), ("appendix", 60))
        self.assertEqual(decide(90, 10, 10), ("drop", 10))
        self.assertEqual(decide(90, 10), ("appendix", 50), "a tie never keeps")
        self.assertEqual(decide(90, 80), ("keep", 85))
        open_question = verdict("x", 90, verdict="unverified", needs_observation="run it")
        self.assertEqual(finalize.vote([verdict("x"), verdict("x"), open_question])["verdict"], "unverified")


class TestLifecycle(ReviewCase):
    """references/state-file.md, one test per rule."""

    def test_insert_refresh_and_fields_kept(self):
        self.review(a02=[finding()])
        entry = self.entry()
        self.assertEqual((entry["status"], entry["score"], entry["verdict"], entry["file_line"], entry["code_hash"]),
                         ("open", 90, "keep", "src/a.py:10", self.hash_at("src/a.py", 10)))
        self.seed(status="stale", first_seen_sha="abc", triaged="by hand", score=None)
        self.review(a02=[finding()])
        entry = self.entry()
        self.assertEqual((entry["status"], entry["first_seen_sha"], entry["triaged"], entry["score"]),
                         ("open", "abc", "by hand", 90))

    def test_only_files_of_this_run_are_swept(self):
        self.seed("k:lib/z.py:s", file_line="lib/z.py:1")
        self.seed("k:src/b.py:s", file_line="src/b.py:10", code_hash=self.hash_at("src/b.py", 10))
        for _ in range(3):
            self.review()
        self.assertEqual((self.entry("k:lib/z.py:s")["status"], self.entry("k:lib/z.py:s")["miss_count"]), ("open", 0))
        self.assertEqual(self.entry("k:src/b.py:s")["status"], "stale")

    def test_thirty_days_apply_everywhere(self):
        self.seed("k:lib/z.py:s", file_line="lib/z.py:1", last_seen_at="2020-01-01")
        self.review()
        self.assertEqual(self.entry("k:lib/z.py:s")["status"], "stale")

    def test_changed_code_is_fixed_and_moved_code_is_not(self):
        self.seed()
        self.write("src/a.py", "new first line\n" + edited())
        self.review()
        self.assertEqual((self.entry()["status"], self.entry()["miss_count"]), ("open", 1))
        self.write("src/a.py", edited(10, 11))
        self.review()
        self.assertEqual((self.entry()["status"], self.entry()["fix_commit_sha"]), ("fixed", self.base))

    def test_an_entry_without_a_hash_is_never_called_fixed(self):
        self.seed(code_hash=None)
        self.review()
        self.assertEqual(self.entry()["status"], "open")

    def test_a_partial_run_proves_nothing(self):
        self.seed(code_hash="0" * 64)
        report = self.plan("--", "HEAD")
        self.put(report["runDir"], "gates", [])
        self.ok("collect", report["runDir"], "--partial")
        self.ok("close", report["runDir"])
        self.assertEqual((self.entry()["status"], self.entry()["miss_count"]), ("open", 0))

    def test_wontfix_on_changed_code_is_decided_again(self):
        self.seed(status="wontfix")
        old = self.entry()["code_hash"]
        self.write("src/a.py", edited(10, 11))
        self.review(a02=[])
        self.assertEqual(self.entry()["status"], "wontfix", "not raised: the dismissal stays")
        self.review(a02=[finding()], scores={"F1": 10})
        self.assertEqual((self.entry()["status"], self.entry()["code_hash"]), ("wontfix", old))
        self.write("src/a.py", edited(10, 11, 12))
        self.review(a02=[finding()])
        self.assertEqual((self.entry()["status"], self.entry()["code_hash"]), ("open", self.hash_at("src/a.py", 10)))
        _, result = self.review(a02=[finding()])
        self.assertEqual(result["dropped"]["wontfix"], 0)

    def test_a_rejection_is_stored_and_stays_with_its_code(self):
        self.review(a02=[finding()], scores={"F1": 10})
        self.assertEqual((self.entry()["status"], self.entry()["score"]), ("rejected", 10))
        self.seed(status="rejected", verifier_version=1)
        self.review(a02=[finding()], scores={"F1": 10})
        self.assertEqual(self.entry()["verifier_version"], self.verifier_version())

    def test_another_branch_does_not_touch_this_ones_entries(self):
        self.git("checkout", "-q", "-b", "one")
        self.commit({"src/a.py": edited(), "src/b.py": SOURCE})
        self.review("--", "main...HEAD", a02=[finding()])
        before = self.entry()
        self.git("checkout", "-q", "main")
        self.git("checkout", "-q", "-b", "two")
        self.commit({"src/a.py": edited(12)})
        for _ in range(3):
            self.review("--", "main...HEAD")
        self.assertEqual(self.entry(), before)
        self.git("checkout", "-q", "one")
        self.commit({"src/a.py": edited(10, 11)})
        self.review("--", "main...HEAD")
        self.assertEqual(self.entry()["status"], "fixed")

    def test_a_file_edited_during_the_review_keeps_its_entries(self):
        self.seed()
        report, done = self.collected(a02=[finding("F2", symbol="new")], a03=[finding(path="src/b.py")])
        self.verify(report["runDir"], done["batches"])
        before = self.state()
        self.write("src/a.py", "rewritten\n")
        self.ok("close", report["runDir"])
        self.assertEqual(self.entry(), before[KEY])
        self.assertEqual(sorted(self.state()), [KEY, "missing-null-check:src/b.py:load"])

    def test_a_dismissal_made_during_the_review_wins(self):
        report, done = self.collected(a02=[finding()])
        self.verify(report["runDir"], done["batches"])
        self.seed(status="wontfix")
        self.ok("close", report["runDir"])
        self.assertEqual(self.entry()["status"], "wontfix")

    def test_a_dismissal_not_raised_survives_a_change_of_its_code(self):
        self.seed(status="rejected", code_hash="0" * 64)
        self.seed("k:src/a.py:s", status="wontfix", code_hash="0" * 64)
        self.review()
        self.assertEqual((self.entry()["status"], self.entry("k:src/a.py:s")["status"]), ("rejected", "wontfix"))

    def test_unknown_statuses_are_left_alone(self):
        self.seed(status="unclear", code_hash=None)
        self.review()
        self.assertEqual(self.entry()["status"], "unclear")

    def test_without_the_code_the_state_is_skipped_and_said(self):
        diff = self.git("diff", "HEAD") + "\n"
        report = self.plan("--diff-file", "-", stdin=diff)
        self.fill(report, a02=[finding()])
        self.verify(report["runDir"], self.ok("collect", report["runDir"])["batches"])
        done = self.ok("close", report["runDir"])
        self.assertIn("not in this clone", done["state"]["skipped"])
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".claude/review-all/state.json")))
        self.assertEqual(self.finalize("mark", report["runDir"], "--id", "F1", "--status", "wontfix").returncode, 2)

    def test_recurrence_counts_reviewed_commits_not_runs(self):
        for _ in range(4):
            _, result = self.review(a02=[finding(severity="DEBT")])
        self.assertEqual((result["findings"][0]["severity"], result["findings"][0]["recurring"]), ("DEBT", None))
        for _ in range(2):
            self.git("commit", "-q", "--allow-empty", "-m", "x")
            report, result = self.review(a02=[finding(severity="DEBT")])
        entry = result["findings"][0]
        self.assertEqual((entry["severity"], entry["verified_severity"], entry["recurring"]), ("IMPORTANT", "DEBT", 3))
        self.assertEqual(self.plan_file(report, "export.json")[0]["severity"], "DEBT")
        self.assertEqual(self.entry()["severity"], "DEBT")

    def test_older_history_lines_count_per_day(self):
        lines = [{"root_cause_key": "k", "timestamp": t} for t in
                 ("2026-01-01T10:00:00Z", "2026-01-01T11:00:00Z", "2026-01-02")]
        lines += [{"root_cause_key": "k"}, {"root_cause_key": "k", "timestamp": "2026-01-03", "head": "h"}]
        self.assertEqual(finalize.recurrences(lines, "now"), {"k": 4})
        self.write("h.jsonl", "\n".join(["{broken", '{"summary": 1}', "3", json.dumps(lines[0])]))
        self.assertEqual(finalize.read_history(os.path.join(self.repo, "h.jsonl")), lines[:1])

    def test_legacy_snoozes_are_imported_once(self):
        legacy = os.path.join(self.repo, ".claude/review-all/snooze.json")
        self.write(".claude/review-all/snooze.json", json.dumps({KEY: {"until": "2999-01-01"}}))
        self.review()
        self.assertEqual((self.entry()["status"], self.entry()["snoozed_until"]), ("snoozed", "2999-01-01"))
        self.assertTrue(os.path.exists(legacy))
        self.review()
        self.assertFalse(os.path.exists(legacy))

    def test_an_unreadable_history_is_never_overwritten(self):
        report, _ = self.collected()
        self.write(".claude/review-all/state.json", "{broken")
        self.assertEqual(self.finalize("close", report["runDir"]).returncode, 2)
        with open(os.path.join(self.repo, ".claude/review-all/state.json")) as fh:
            self.assertEqual(fh.read(), "{broken")

    def test_shapes_found_in_real_history_files_survive(self):
        odd = {
            "a:x:1": {"status": "stale", "file_line": "src/a.py:3-9", "last_seen_at": "2026-05-01", "effort": "S"},
            "a:x:2": {"status": "open", "file_line": None, "last_seen": "2026-05-01", "miss_count": None},
            "a:x:3": {"status": "open", "file_line": "src/a.py", "code_hash": "f" * 64, "last_seen_sha": self.base},
            "a:x:4": {"status": "gone"}, "a:x:5": "not an object"}
        self.write(".claude/review-all/state.json", json.dumps({"schemaVersion": 1, "findings": odd}))
        self.review()
        state = self.state()
        self.assertEqual({key: state[key] for key in odd if key not in ("a:x:2", "a:x:3")},
                         {key: odd[key] for key in odd if key not in ("a:x:2", "a:x:3")})
        self.assertEqual((state["a:x:2"]["status"], state["a:x:3"]["status"]), ("open", "open"))

    def test_concurrent_closes_lose_nothing(self):
        linked = []
        for n in range(4):
            path = os.path.join(self.tmp, f"w{n}")
            self.git("worktree", "add", "-q", "-b", f"b{n}", path)
            self.write("src/a.py", edited(), root=path)
            report = self.plan("--", "HEAD", cwd=path)
            self.fill(report, a02=[finding(symbol=f"s{n}")])
            self.verify(report["runDir"], self.ok("collect", report["runDir"])["batches"])
            linked.append(report["runDir"])
        running = [subprocess.Popen([sys.executable, os.path.join(SCRIPTS, "finalize.py"), "close", "--run-dir", d],
                                    env=ENV, stdout=subprocess.DEVNULL) for d in linked]
        self.assertEqual([proc.wait(60) for proc in running], [0] * 4)
        self.assertEqual(sorted(self.state()), [f"missing-null-check:src/a.py:s{n}" for n in range(4)])


class TestMark(ReviewCase):
    def test_dismissals_reach_the_next_review(self):
        report, _ = self.review(a02=[finding("F1"), finding("F2", symbol="x")])
        self.ok("mark", report["runDir"], "--id", "F1", "--status", "wontfix", "--reason", "by design")
        self.ok("mark", report["runDir"], "--id", "#2", "--status", "snoozed", "--until", "30d")
        self.assertEqual((self.entry()["status"], self.entry()["wontfix_reason"]), ("wontfix", "by design"))
        again = self.plan("--", "HEAD")
        self.assertEqual(again["dismissed"], 2)
        self.put(again["runDir"], "gates", [])
        dropped = self.ok("collect", again["runDir"])["dropped"]
        self.assertEqual((dropped["wontfix"], dropped["snoozed"]), (1, 1))

    def test_a_dismissal_covers_the_code_that_was_reviewed(self):
        report, result = self.review(a02=[finding()])
        self.write("src/a.py", edited(10, 11))
        self.ok("mark", report["runDir"], "--id", "F1", "--status", "wontfix")
        self.assertEqual(self.entry()["code_hash"], result["findings"][0]["code_hash"])
        self.assertEqual(self.collected(a02=[finding()])[1]["dropped"]["wontfix"], 0)

    def test_bad_dismissals(self):
        report, _ = self.review(a02=[finding()])
        for args in (("--id", "F9", "--status", "wontfix"), ("--id", "F1", "--status", "snoozed"),
                     ("--id", "F1", "--status", "snoozed", "--until", "2001-01-01"),
                     ("--id", "F1", "--status", "snoozed", "--until", "soon"), ("--id", "F1")):
            with self.subTest(args):
                self.assertEqual(self.finalize("mark", report["runDir"], *args).returncode, 2)

    def test_applied_needs_a_changed_file(self):
        report, _ = self.review(a02=[finding()])
        run_dir = report["runDir"]
        self.assertEqual(self.finalize("mark", run_dir, "--id", "F1", "--outcome", "applied").returncode, 2)
        self.write("src/helper.py", "x\n")
        self.assertEqual(self.finalize("mark", run_dir, "--id", "F1", "--outcome", "applied").returncode, 2)
        self.ok("mark", run_dir, "--id", "F1", "--outcome", "applied", "--path", "src/helper.py")
        self.write("src/a.py", SOURCE)
        self.ok("mark", run_dir, "--id", "F1", "--outcome", "applied")
        self.ok("mark", run_dir, "--id", "F1", "--outcome", "manual", "--reason", "cross-file")
        outcome = self.plan_file(report, "result.json")["findings"][0]["outcome"]
        self.assertEqual((outcome["status"], outcome["reason"]), ("manual", "cross-file"))


class TestFollowUp(ReviewCase):
    """What the first run found and the follow-up does not show to be resolved is carried over."""

    def setUp(self):
        super().setUp()
        self.first, _ = self.review(a02=[finding("F1"), finding("F2", path="src/b.py", severity="DEBT")])
        self.write("src/a.py", edited(10, 11))

    def follow(self, run=None, **by_axis):
        report, result = self.review("--follow-up", (run or self.first)["runDir"], **by_axis)
        return report, {f["id"]: f["carryReason"] for f in result["carried"]}, result

    def mark(self, number, outcome, *args, run=None):
        self.ok("mark", (run or self.first)["runDir"], "--id", number, "--outcome", outcome, *args)

    def test_applied_and_gone_leaves_the_list(self):
        self.mark("F1", "applied")
        self.mark("F2", "manual", "--reason", "cross-file")
        report, carried, result = self.follow()
        self.assertEqual(carried, {"F2": "manual: cross-file"})
        self.assertEqual([f["id"] for f in self.plan_file(report, "export.json")], ["F2"])
        self.assertEqual(result["highestNumber"], 2)

    def test_raised_again_or_in_doubt_stays(self):
        self.mark("F1", "applied")
        self.mark("F2", "skipped")
        report, carried, result = self.follow(a02=[finding("F1", line=11)])
        self.assertEqual((sorted(carried), [f["id"] for f in result["findings"]]), (["F2"], ["F3"]))
        os.unlink(os.path.join(report["runDir"], "result.json"))
        self.write("src/a.py", edited(10, 11, 13))
        _, carried, _ = self.follow(a02=[finding("F1", symbol="renamed", line=11)], scores={"F1": 60})
        self.assertEqual(carried["F1"], "raised again after the fix (appendix)")

    def test_a_fix_undone_after_it_was_marked_stays(self):
        self.mark("F1", "applied")
        self.mark("F2", "skipped")
        self.write("src/a.py", edited())
        self.write("src/b.py", edited(10, 11))
        self.assertEqual(self.follow()[1]["F1"], "marked applied, but the file is as it was")

    def test_no_outcome_stays(self):
        self.assertEqual(self.follow()[1], {"F1": "no outcome recorded", "F2": "no outcome recorded"})

    def test_a_dismissed_finding_is_not_carried(self):
        self.ok("mark", self.first["runDir"], "--id", "F2", "--status", "wontfix")
        self.mark("F1", "applied")
        self.assertEqual(self.follow()[1], {})

    def test_a_new_finding_of_the_fix_is_listed_and_a_second_round_continues(self):
        self.mark("F1", "applied")
        second, carried, result = self.follow(a02=[finding("N", symbol="fresh", line=11)])
        self.assertEqual(([f["id"] for f in result["findings"]], sorted(carried)), (["F3"], ["F2"]))
        self.write("src/b.py", edited(10, 11))
        self.mark("F2", "applied", run=second)
        _, carried, result = self.follow(second)
        self.assertEqual(carried, {"F3": "no outcome recorded"})

    def test_a_fix_that_restores_the_base_leaves_no_diff_but_is_still_judged(self):
        self.write("src/a.py", SOURCE)
        self.mark("F1", "applied")
        self.mark("F2", "manual", "--reason", "cross-file")
        report, carried, _ = self.follow()
        self.assertEqual((report["slots"], carried), ([], {"F2": "manual: cross-file"}))
        self.assertEqual([entry["path"] for entry in report["workspaces"]], [""])
        self.assertEqual([f["id"] for f in self.plan_file(report, "export.json")], ["F2"])

    def test_nothing_edited_gives_no_run_to_judge(self):
        self.write("src/a.py", edited())
        report = self.plan("--follow-up", self.first["runDir"])
        self.assertIsNone(report["runDir"])
        self.assertIn("its verdict stands", " ".join(report["warnings"]))

    def test_the_run_followed_is_not_pruned(self):
        os.utime(os.path.join(self.first["runDir"], "plan.json"), (0, 0))
        self.follow()
        self.assertTrue(os.path.exists(os.path.join(self.first["runDir"], "result.json")))

    def test_a_partial_first_run_stays_partial(self):
        path = os.path.join(self.first["runDir"], "result.json")
        with open(path) as fh:
            result = json.load(fh)
        with open(path, "w") as fh:
            json.dump({**result, "partial": True}, fh)
        self.assertTrue(self.follow()[2]["partial"])


class TestApplyRefused(ReviewCase):
    """gate --fix edits the working tree only when that is what was reviewed."""

    def reason(self, *target):
        return self.review(*target)[1]["applyRefused"]

    def test_working_tree_and_clean_head_are_fixable(self):
        self.assertIsNone(self.reason("--", "HEAD"))
        self.commit({"src/a.py": edited(), "src/b.py": edited()})
        self.assertIsNone(self.reason("--", "HEAD~1..HEAD"))
        self.write("src/other.py", "unrelated\n")
        self.assertIsNone(self.reason("--", "HEAD~1..HEAD"))

    def test_other_content_is_not(self):
        self.git("add", "src/a.py")
        self.write("src/a.py", edited(10, 20))
        self.assertIn("src/a.py", self.reason("--", "--cached"))
        self.commit({"src/a.py": edited(), "src/b.py": edited()})
        self.commit({"src/a.py": edited(10, 12)})
        self.assertIn("does not end at HEAD", self.reason("--", "HEAD~2..HEAD~1"))
        self.write("src/a.py", edited(10, 12, 14))
        self.assertIn("src/a.py", self.reason("--", "HEAD~1..HEAD"))


if __name__ == "__main__":
    unittest.main()
