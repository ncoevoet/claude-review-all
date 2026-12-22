"""Unit tests for skills/review-all/scripts/code-hash.py (state.json code_hash)."""
import hashlib
import os
import subprocess
import sys
import tempfile
import unittest

SCRIPT = os.path.join(
    os.path.dirname(__file__), "..", "skills", "review-all", "scripts", "code-hash.py")
sys.path.insert(0, os.path.dirname(SCRIPT))
from common import load_sibling  # noqa: E402 — needs the path set just above
code_hash = load_sibling("code-hash.py")


class TestCodeHash(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()

    def write(self, rel, text):
        path = os.path.join(self.d, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as fh:
            fh.write(text)
        return rel

    def run_hash(self, *args):
        p = subprocess.run([sys.executable, SCRIPT] + list(args),
                           capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return p.stdout.strip()

    def test_anchored_window_is_three_lines_either_side(self):
        rel = self.write("src/a.py", "\n".join("l%d" % i for i in range(1, 11)) + "\n")
        got = self.run_hash("anchored", self.d, rel + ":5")
        want = hashlib.sha256("\n".join("l%d" % i for i in range(2, 9)).encode()).hexdigest()
        self.assertEqual(got, want)

    def test_anchored_window_clamps_at_file_start(self):
        rel = self.write("src/b.py", "l1\nl2\nl3\nl4\n")
        got = self.run_hash("anchored", self.d, rel + ":1")
        want = hashlib.sha256("l1\nl2\nl3\nl4".encode()).hexdigest()
        self.assertEqual(got, want)

    def test_edit_at_flagged_line_changes_the_hash(self):
        rel = self.write("src/c.py", "a\nb\nTARGET\nd\ne\n")
        before = self.run_hash("anchored", self.d, rel + ":3")
        self.write("src/c.py", "a\nb\nCHANGED\nd\ne\n")
        self.assertNotEqual(before, self.run_hash("anchored", self.d, rel + ":3"))

    def test_edit_far_from_flagged_line_leaves_the_hash_alone(self):
        body = ["l%d" % i for i in range(1, 31)]
        rel = self.write("src/d.py", "\n".join(body) + "\n")
        before = self.run_hash("anchored", self.d, rel + ":5")
        body[25] = "unrelated edit"
        self.write("src/d.py", "\n".join(body) + "\n")
        self.assertEqual(before, self.run_hash("anchored", self.d, rel + ":5"))

    def test_missing_file_hashes_empty_and_never_matches(self):
        rel = self.write("src/e.py", "a\nb\nc\n")
        present = self.run_hash("anchored", self.d, rel + ":2")
        os.remove(os.path.join(self.d, rel))
        gone = self.run_hash("anchored", self.d, rel + ":2")
        self.assertEqual(gone, hashlib.sha256(b"").hexdigest())
        self.assertNotEqual(gone, present)

    def test_anchorless_is_the_identifying_tuple(self):
        got = self.run_hash("anchorless", "src/x.ts:0", "CRITICAL", "injection:src/x.ts:q")
        want = hashlib.sha256(b"src/x.ts:0|CRITICAL|injection:src/x.ts:q").hexdigest()
        self.assertEqual(got, want)

    def test_locate_follows_moved_code_and_nothing_else(self):
        lines = [f"l{n}" for n in range(1, 21)]
        digest = code_hash.window_hash(lines, 10)
        self.assertEqual(code_hash.locate(lines, 10, digest), 10)
        self.assertEqual(code_hash.locate(["new", "new"] + lines, 10, digest), 12)
        self.assertEqual(code_hash.locate(lines[3:], 10, digest), 7)
        self.assertIsNone(code_hash.locate(lines[:9] + ["edited"] + lines[10:], 10, digest))
        self.assertIsNone(code_hash.locate(["new"] + lines + lines, 10, digest), "two copies prove nothing")
        self.assertIsNone(code_hash.locate([], 10, digest))

    def test_locate_beyond_the_end_of_a_file(self):
        lines, nothing = [f"l{n}" for n in range(1, 21)], code_hash.window_hash([], 5)
        self.assertEqual(code_hash.window_hash(lines, 50), nothing)
        self.assertIsNone(code_hash.locate(lines, 50, nothing), "no code there: any other wrong line would match")
        self.assertEqual(code_hash.locate([], 5, nothing), 5, "a deleted file stays deleted")

    def test_locate_does_not_match_windows_cut_by_the_file_edge(self):
        digest = code_hash.window_hash(["a", "b", "c", "d"], 1)
        self.assertIsNone(code_hash.locate(["x", "x", "x", "a", "b", "c", "d"], 1, digest))

    def test_bad_usage_exits_nonzero(self):
        p = subprocess.run([sys.executable, SCRIPT, "anchored", self.d, "no-line-number"],
                           capture_output=True, text=True)
        self.assertNotEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main()
