"""Shared by test_plan.py and test_finalize.py: a scratch repository and the two scripts run on it."""
import json
import ntpath
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest

SCRIPTS = os.path.realpath(os.path.join(os.path.dirname(__file__), "..", "skills", "review-all", "scripts"))
sys.path.insert(0, SCRIPTS)

import finalize  # noqa: E402 — needs the path set just above

ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_SYSTEM": os.devnull,
       "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
SOURCE = "".join(f"line {n}\n" for n in range(1, 31))
# What a script's `os` answers about paths on Windows, for the functions that only compute them.
WINDOWS = types.SimpleNamespace(path=ntpath, sep="\\")


class RunCase(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="review-all-run-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.repo = os.path.join(self.tmp, "repo")
        os.mkdir(self.repo)
        self.git("init", "-q", "-b", "main")

    # --- the repository ---
    def git(self, *args, cwd=None):
        proc = subprocess.run(["git", *args], cwd=cwd or self.repo, env=ENV, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return proc.stdout.strip()

    def write(self, path, content, root=None):
        full = os.path.join(root or self.repo, path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as fh:
            fh.write(content if isinstance(content, bytes) else content.encode())

    def commit(self, files, message="c", root=None):
        for path, content in files.items():
            self.write(path, content, root)
            self.git("add", "--", path, cwd=root)
        self.git("commit", "-q", "-m", message, cwd=root)
        return self.git("rev-parse", "HEAD", cwd=root)

    def config(self, **keys):
        self.write(".claude/review-all.json", json.dumps(keys))

    # --- plan.py ---
    def plan_raw(self, *args, cwd=None, stdin=None):
        return subprocess.run([sys.executable, os.path.join(SCRIPTS, "plan.py"), *args], cwd=cwd or self.repo,
                              env=ENV, input=stdin, capture_output=True, encoding="utf-8")

    def plan(self, *args, cwd=None, stdin=None):
        proc = self.plan_raw(*args, cwd=cwd, stdin=stdin)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def plan_file(self, report, name="plan.json"):
        with open(os.path.join(report["runDir"], name), encoding="utf-8", errors="surrogateescape", newline="") as fh:
            return json.load(fh) if name.endswith(".json") else fh.read()

    # --- finalize.py ---
    def finalize(self, command, run_dir, *args, stdin=""):
        return subprocess.run([sys.executable, os.path.join(SCRIPTS, "finalize.py"), command, "--run-dir", run_dir,
                               *args], cwd=self.repo, env=ENV, input=stdin, capture_output=True,
                              encoding="utf-8")

    def ok(self, command, run_dir, *args, stdin="", code=0):
        proc = self.finalize(command, run_dir, *args, stdin=stdin)
        self.assertEqual(proc.returncode, code, proc.stderr + proc.stdout)
        return json.loads(proc.stdout)

    def put(self, run_dir, slot, items, *args):
        return self.ok("put", run_dir, "--slot", slot, *args, stdin=json.dumps(items))

    def fill(self, report, **by_axis):
        """Submit findings for the axes named (`a02=[…]`) and `[]` for every other slot, in this process."""
        given = {"gates": by_axis.pop("gates", [])}
        given |= {s["slot"]: by_axis.pop("a" + s["slot"][:2], []) for s in report["slots"]}
        self.assertEqual(by_axis, {}, "no such slot in this plan")
        for slot, findings in given.items():
            finalize.put(finalize.Run(report["runDir"]), slot, json.dumps(findings), "verifier")

    def verify(self, run_dir, batches, scores=None):
        """Answer every batch: score 90 for each finding unless `scores` maps its short id to another one."""
        for batch in batches:
            name = batch["slot"].split("/")[1]
            with open(os.path.join(run_dir, "verify", f"{name}.in.json"), encoding="utf-8") as fh:
                findings = json.load(fh)["findings"]
            finalize.put(finalize.Run(run_dir), batch["slot"], json.dumps([
                verdict(f["finding_id"], (scores or {}).get(f["finding_id"].split(":")[-1], 90))
                for f in findings]), "verifier")

    def review(self, *target, scores=None, close=(), **by_axis):
        """A whole run: plan, returns, collect, verdicts, close → (plan report, result.json)."""
        report = self.plan(*(target or ("--", "HEAD")))
        self.fill(report, **by_axis)
        self.verify(report["runDir"], self.ok("collect", report["runDir"])["batches"], scores)
        self.ok("close", report["runDir"], *close)
        return report, self.plan_file(report, "result.json")

    def gate(self, run_dir, *args):
        """Verdict of gate-verdict.py on a run, at the debt floor."""
        proc = subprocess.run([sys.executable, os.path.join(SCRIPTS, "gate-verdict.py"), "--run-dir", run_dir,
                               "--severity", "debt", *args], cwd=self.tmp, env=ENV, capture_output=True, text=True)
        self.assertIn(proc.returncode, (0, 1), proc.stderr)
        return json.loads(proc.stdout)

    def state(self):
        with open(os.path.join(self.repo, ".claude/review-all/state.json"), encoding="utf-8") as fh:
            return json.load(fh)["findings"]


def finding(number="F1", path="src/a.py", line=10, severity="IMPORTANT", symbol="load", **fields):
    return {"id": number, "root_cause_key": f"missing-null-check:{path}:{symbol}", "severity": severity,
            "confidence": "HIGH", "claim_class": "static", "file": path, "line": line, "title": "t",
            "impact": "i", "evidence": "e", "fix": "f", **fields}


def verdict(finding_id, score=90, **fields):
    band = "keep" if score >= 75 else "appendix" if score >= 50 else "drop"
    return {"finding_id": finding_id, "score": score, "verdict": band, "claim_class": "static", "reason": "r", **fields}
