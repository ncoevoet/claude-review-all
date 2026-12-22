"""Unit tests for skills/review-all/scripts/checkpoint.py: the key that decides what a run may resume.

What happens with the key (resume, invalidation, pruning) is in test_plan.py, what may be stored
under it in test_finalize.py.
"""
import os
import shutil
import tempfile
import unittest

import run_case  # noqa: F401 — puts the scripts directory on sys.path
import checkpoint

DIFF = b"diff --git a/src/x.ts b/src/x.ts\n+const x = 1;\n"


class TestKey(unittest.TestCase):
    """Runs on a copy of a skill tree: a persona edit has to change the key."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="review-all-checkpoint-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.skill = os.path.join(self.tmp, "skill")
        self.review_md = os.path.join(self.tmp, "REVIEW.md")
        self.config = os.path.join(self.tmp, "review-all.json")
        for name in ("SKILL.md", "agents/01-standards.md", "rules/python.md", "scripts/file-classes.json"):
            self.write(os.path.join(self.skill, name), "v1\n")

    def write(self, path, text):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(text)

    def key(self, head="sha1", diff=DIFF, previous=None):
        return checkpoint.run_key(self.skill, head, diff, [
            ("REVIEW.md", self.review_md), (".claude/review-all.json", self.config)], previous)

    def assert_changes_key(self, path):
        before = self.key()
        self.write(path, "v2\n")
        self.assertNotEqual(before, self.key(), path)

    def test_key_is_stable_across_invocations(self):
        self.assertEqual(self.key(), self.key())

    def test_key_changes_with_head(self):
        self.assertNotEqual(self.key(head="sha1"), self.key(head="sha2"))

    def test_key_changes_with_diff(self):
        self.assertNotEqual(self.key(), self.key(diff=DIFF + b"+const y = 2;\n"))

    def test_key_changes_with_every_file_that_steers_an_axis(self):
        for name in ("SKILL.md", "agents/01-standards.md", "rules/python.md", "scripts/file-classes.json"):
            with self.subTest(name):
                self.assert_changes_key(os.path.join(self.skill, name))

    def test_key_changes_with_a_new_persona(self):
        self.assert_changes_key(os.path.join(self.skill, "agents", "11-custom.md"))

    def test_key_changes_with_review_md(self):
        self.assert_changes_key(self.review_md)

    def test_key_changes_with_config(self):
        self.assert_changes_key(self.config)

    def test_a_follow_up_never_shares_a_key_with_a_first_review(self):
        self.assertNotEqual(self.key(), self.key(previous="k0"))
        self.assertNotEqual(self.key(previous="k0"), self.key(previous="k1"))


if __name__ == "__main__":
    unittest.main()
