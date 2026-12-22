"""Unit tests for scripts/common.py: which files changed since a run was planned, and where history lives."""
import os
import unittest

from run_case import RunCase

import common


class TestSnapshot(RunCase):
    def setUp(self):
        super().setUp()
        self.commit({"a.py": "a\n", "b.py": "b\n", "c.py": "c\n"})
        self.write("b.py", "dirty\n")
        self.before = common.snapshot(self.repo)

    def edited(self, **kw):
        return sorted(common.edited_since(self.repo, self.before, **kw))

    def test_nothing_changed(self):
        self.assertEqual(self.edited(), [])
        os.utime(os.path.join(self.repo, "a.py"), (1, 1))
        self.assertEqual(self.edited(), [])

    def test_edits_of_clean_dirty_new_and_deleted_files(self):
        self.write("a.py", "changed\n")
        self.write("b.py", "dirty again\n")
        os.unlink(os.path.join(self.repo, "c.py"))
        self.write("dir/né w.py", "new\n")
        self.assertEqual(self.edited(), ["a.py", "b.py", "c.py", "dir/né w.py"])
        self.assertEqual(self.edited(ignored=lambda path: path.startswith("dir/")), ["a.py", "b.py", "c.py"])

    def test_committing_is_not_editing(self):
        self.git("add", "b.py")
        self.git("commit", "-q", "-m", "b")
        self.assertEqual(self.edited(), [])
        self.commit({"a.py": "changed and committed\n"})
        self.assertEqual(self.edited(), ["a.py"])

    def test_restoring_a_dirty_file_is_an_edit(self):
        self.git("checkout", "--", "b.py")
        self.assertEqual(self.edited(), ["b.py"])

    def test_symlinks_are_not_followed(self):
        self.write("outside", "x\n", root=self.tmp)
        link = os.path.join(self.repo, "link")
        os.symlink(os.path.join(self.tmp, "outside"), link)
        self.before = common.snapshot(self.repo)
        self.write("outside", "changed\n", root=self.tmp)
        self.assertEqual(self.edited(), [])
        os.unlink(link)
        os.symlink("a.py", link)
        self.assertEqual(self.edited(), ["link"])


class TestStateRoot(RunCase):
    def test_main_checkout_linked_worktree_and_submodule(self):
        self.commit({"a.py": "a\n"})
        self.assertEqual(common.state_root(self.repo), self.repo)
        linked = os.path.join(self.tmp, "linked")
        self.git("worktree", "add", "-q", linked)
        self.assertEqual(common.state_root(linked), self.repo)
        outer = os.path.join(self.tmp, "outer")
        os.mkdir(outer)
        self.git("init", "-q", cwd=outer)
        self.git("-c", "protocol.file.allow=always", "submodule", "add", "-q", self.repo, "sub", cwd=outer)
        self.assertEqual(common.state_root(os.path.join(outer, "sub")), os.path.join(outer, "sub"))


class TestWriteAtomic(RunCase):
    def test_a_failed_write_leaves_the_file_alone(self):
        path = os.path.join(self.repo, "x.json")
        common.write_atomic(path, {"a": 1})
        with self.assertRaises(TypeError):
            common.write_atomic(path, {"a": object()})
        self.assertEqual(common.read_json(path), {"a": 1})
        self.assertEqual(sorted(os.listdir(self.repo)), [".git", "x.json"])


if __name__ == "__main__":
    unittest.main()
