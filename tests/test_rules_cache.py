"""Unit tests for rules-cache.py — a HIT must mean "the sources of these rules did not change"."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

from run_case import WINDOWS

import common

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills", "review-all", "scripts")
SCRIPT = os.path.join(SCRIPTS, "rules-cache.py")
rules_cache = common.load_sibling("rules-cache.py")


class TestRulesCache(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = os.path.join(tmp.name, "repo")
        self.write("CLAUDE.md", "# rules\n")
        self.write("docs/guide.md", "guide\n")
        self.write("module/CLAUDE.md", "module\n")
        self.cache = os.path.join(self.root, ".claude", "cache", "review-all-profile.json")

    def write(self, path, content):
        target = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w") as f:
            f.write(content)

    def run_script(self, command, *args, stdin=""):
        return subprocess.run([sys.executable, SCRIPT, command, "--root", self.root, *args],
                              input=stdin, capture_output=True, text=True)

    def save(self, *sources, text="never eval"):
        args = [a for s in sources for a in ("--source", s)]
        p = self.run_script("write", *args, stdin=text)
        self.assertEqual(p.returncode, 0, p.stderr)

    def check(self):
        out = json.loads(self.run_script("check").stdout)
        return out["cache"]["reason"] or out["cache"]["status"], out["cachedProfile"]

    def test_roundtrip(self):
        self.assertEqual(self.check(), ("no-cache", None))
        self.save("CLAUDE.md", "docs/guide.md")
        status, profile = self.check()
        self.assertEqual((status, profile["rules"]["global"]), ("HIT", "never eval"))
        self.assertEqual(sorted(profile["sources"]), ["CLAUDE.md", "docs/guide.md"])

    def test_a_byte_that_is_not_utf8_is_kept(self):
        p = subprocess.run([sys.executable, SCRIPT, "write", "--root", self.root], input=b"caf\xe9", capture_output=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(self.check()[1]["rules"]["global"], "caf\udce9")

    def test_a_source_on_another_drive_keeps_its_path(self):
        with mock.patch.object(rules_cache, "os", WINDOWS):
            self.assertEqual(rules_cache.source_key("D:\\repo", "C:\\shared\\rules.md"), "C:\\shared\\rules.md")
            self.assertEqual(rules_cache.source_key("D:\\repo", "docs\\guide.md"), "docs/guide.md")

    def test_module_claude_md_edit_keeps_the_hit(self):
        self.save("CLAUDE.md")
        self.write("module/CLAUDE.md", "edited\n")
        self.assertEqual(self.check()[0], "HIT")

    def test_source_edits_miss(self):
        for path in ("CLAUDE.md", "docs/guide.md"):
            with self.subTest(path):
                self.save("CLAUDE.md", "docs/guide.md")
                self.write(path, f"edited {time.time_ns()}\n")
                self.assertEqual(self.check(), ("source-changed", None))

    def test_deleted_source_misses(self):
        self.save("CLAUDE.md", "docs/guide.md")
        os.remove(os.path.join(self.root, "docs/guide.md"))
        self.assertEqual(self.check()[0], "source-changed")

    def test_new_root_file_misses(self):
        self.save("CLAUDE.md")
        self.write("CLAUDE.local.md", "mine\n")
        self.assertEqual(self.check()[0], "source-changed")

    def test_unlisted_root_file_is_recorded(self):
        self.write("CLAUDE.local.md", "mine\n")
        self.save("CLAUDE.md")
        self.assertEqual(self.check()[0], "HIT")

    def test_source_outside_the_repository(self):
        self.write("../shared.md", "shared\n")
        self.save("CLAUDE.md", "../shared.md")
        self.assertEqual(self.check()[0], "HIT")
        self.write("../shared.md", "changed\n")
        self.assertEqual(self.check()[0], "source-changed")

    def test_expired(self):
        self.save("CLAUDE.md")
        old = time.time() - 7 * 86400 - 60
        os.utime(self.cache, (old, old))
        self.assertEqual(self.check()[0], "expired")

    def test_corrupt_and_foreign_files(self):
        cases = [("{broken", "unreadable"), ("[]", "schema"), ('{"claudeMdHash":"x"}', "schema"),
                 ('{"schemaVersion":2,"cacheKey":"k","rules":{"global":"x"}}', "schema"),
                 ('{"schemaVersion":3,"rules":{"global":"x"}}', "schema"),
                 ('{"schemaVersion":3,"sources":{},"rules":"x"}', "schema")]
        for text, reason in cases:
            with self.subTest(text):
                self.write(".claude/cache/review-all-profile.json", text)
                self.assertEqual(self.check(), (reason, None))

    def test_write_refuses_missing_source_and_empty_rules(self):
        self.assertEqual(self.run_script("write", "--source", "nope.md", stdin="x").returncode, 2)
        self.assertEqual(self.run_script("write", "--source", "CLAUDE.md", stdin=" \n").returncode, 2)
        self.assertFalse(os.path.exists(self.cache))


if __name__ == "__main__":
    unittest.main()
