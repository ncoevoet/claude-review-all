"""Unit tests for scripts/common.py: which files changed since a run was planned, and where history lives."""
import os
import types
import unittest
from unittest import mock

from run_case import RunCase

import common


class TestProgramPath(RunCase):
    def test_windows_never_runs_a_program_of_the_reviewed_repository(self):
        tools = os.path.join(self.tmp, "tools")
        system = os.path.join(self.tmp, "Windows", "System32")
        for name in ("bash.exe", "git.exe"):
            self.write(name, "planted\n")
        self.write("git.exe", "real\n", root=tools)
        self.write("bash.exe", "WSL's launcher\n", root=system)
        windows = types.SimpleNamespace(name="nt", path=os.path, pathsep=os.pathsep,
                                        environ={"PATH": os.pathsep.join((".", "", system, tools))})
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        find = common.program_path.__wrapped__
        with mock.patch.object(common, "os", windows):
            self.assertEqual(find("git"), os.path.join(tools, "git.exe"))
            with self.assertRaises(FileNotFoundError):
                find("bash")

    @unittest.skipUnless(os.name == "nt", "only Windows looks in the current directory")
    def test_git_calls_do_not_run_the_one_of_the_reviewed_repository(self):
        self.write("git.exe", "planted\n")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo)
        self.assertIn(b"git version", common.git(["--version"], self.repo))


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
    def refused(self, times, name="nt"):
        """write_atomic() while another process keeps the target open for `times` attempts → attempts made."""
        path = os.path.join(self.tmp, "state.json")
        replace, answers = os.replace, [PermissionError(13, "in use")] * times
        with mock.patch.object(common.os, "name", name), mock.patch.object(common.time, "sleep"), \
                mock.patch.object(common.os, "replace", side_effect=lambda *a: self.answer(answers, replace, a)) as calls:
            common.write_atomic(path, {"a": 1})
        self.assertEqual(common.read_json(path), {"a": 1})
        return calls.call_count

    @staticmethod
    def answer(answers, replace, args):
        if answers:
            raise answers.pop()
        return replace(*args)

    def test_windows_tries_again_while_the_target_is_open(self):
        self.assertEqual(self.refused(3), 4)

    def test_a_target_that_stays_closed_to_us_is_an_error(self):
        with self.assertRaises(PermissionError):
            self.refused(common.REPLACE_ATTEMPTS)
        with self.assertRaises(PermissionError):
            self.refused(1, name="posix")
        self.assertEqual(os.listdir(self.tmp), ["repo"])

    def test_a_failed_write_leaves_the_file_alone(self):
        path = os.path.join(self.repo, "x.json")
        common.write_atomic(path, {"a": 1})
        with self.assertRaises(TypeError):
            common.write_atomic(path, {"a": object()})
        self.assertEqual(common.read_json(path), {"a": 1})
        self.assertEqual(sorted(os.listdir(self.repo)), [".git", "x.json"])


if __name__ == "__main__":
    unittest.main()
