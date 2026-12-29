"""Unit tests for skills/review-all/scripts/plan.py: one call from a target to ready agent prompts."""
import json
import os
import subprocess
import time
import unittest
from unittest import mock

from run_case import ENV, SOURCE, WINDOWS, RunCase, finding, finalize


def edited(line=10, source=SOURCE):
    return source.replace(f"line {line}\n", f"line {line} changed\n")


class TestTarget(RunCase):
    def paths(self, report):
        return [row.split("\t")[:2] for row in self.plan_file(report, "files.txt").splitlines()]

    def test_worktree_against_head_with_every_change_type(self):
        self.commit({"src/a.py": SOURCE, "src/old.py": SOURCE + "tail\n", "gone.py": "x\n", "logo.py": b"\0\1"})
        self.write("src/a.py", edited())
        self.git("mv", "src/old.py", "src/né w.py")
        self.git("rm", "-q", "gone.py")
        self.write("logo.py", b"\0\2")
        report = self.plan("--", "HEAD")
        self.assertEqual(sorted(self.paths(report)),
                         [["D", "gone.py"], ["M", "logo.py"], ["M", "src/a.py"], ["R", "src/né w.py"]])
        self.assertEqual(report["changeTypes"], {"D": 1, "M": 2, "R": 1})
        self.assertEqual(report["excluded"], {"binary": ["logo.py"]})
        self.assertEqual(report["tree"], "worktree")
        self.assertEqual(report["counts"]["reviewable"], 3)

    @unittest.skipIf(os.name == "nt", "git on Windows checks symlinks out as files")
    def test_a_type_change_is_one_file(self):
        self.commit({"src/a.py": SOURCE})
        os.symlink("src/a.py", os.path.join(self.repo, "link.py"))
        self.git("add", "link.py")
        self.git("commit", "-q", "-m", "link")
        os.unlink(os.path.join(self.repo, "link.py"))
        self.write("link.py", "text\n")
        self.assertEqual(self.paths(self.plan("--", "HEAD")), [["T", "link.py"]])

    def test_mode_only_change_and_empty_file(self):
        self.commit({"run me.sh": "x\n"})
        os.chmod(os.path.join(self.repo, "run me.sh"), 0o755)
        self.git("update-index", "--chmod=+x", "run me.sh")  # Windows has no executable bit on disk
        self.write("empty.py", "")
        self.git("add", "empty.py")
        self.assertEqual(sorted(self.paths(self.plan("--", "HEAD"))), [["A", "empty.py"], ["M", "run me.sh"]])

    def test_a_diff_that_changes_a_diff_file(self):
        """Lines that look like headers inside a hunk are content."""
        self.commit({"p.py": "a\n"})
        self.write("p.py", "a\n--- a/evil.py\n+++ b/evil.py\ndiff --git a/evil.py b/evil.py\n")
        report = self.plan("--", "HEAD")
        self.assertEqual(self.paths(report), [["M", "p.py"]])

    def test_untracked_files_are_reviewed_on_request(self):
        self.commit({"src/a.py": SOURCE})
        self.write("new one.py", "x = 1\n")
        self.write(".claude/review-all.json", "{}")
        self.assertIsNone(self.plan("--", "HEAD")["runDir"])
        report = self.plan("--untracked", "--", "HEAD")
        self.assertEqual(self.paths(report), [["A", "new one.py"]])
        self.assertIn("+x = 1", self.plan_file(report, "slices/01-standards.diff"))
        self.assertEqual(self.git("status", "--porcelain", "--", "new one.py"), '?? "new one.py"')

    def test_index_target_reads_the_index(self):
        self.commit({"src/a.py": SOURCE})
        self.write("src/a.py", edited())
        self.git("add", "src/a.py")
        self.write("src/a.py", edited(20))
        report = self.plan("--", "--cached")
        self.assertEqual(report["tree"], "index")
        self.assertIn("line 10 changed", self.plan_file(report, "slices/01-standards.diff"))
        self.assertNotIn("line 20 changed", self.plan_file(report, "slices/01-standards.diff"))
        self.assertIn("git show :<path>", self.plan_file(report, "spawn/01-standards.md"))

    def test_a_worktree_target_puts_the_index_out_of_scope(self):
        self.commit({"src/a.py": SOURCE})
        self.write("src/a.py", edited())
        self.git("add", "src/a.py")
        report = self.plan("--", "HEAD")
        self.assertIn("The reviewed code is the working tree", self.plan_file(report, "spawn/01-standards.md"))

    def test_since_a_commit_takes_commits_index_and_working_tree(self):
        since = self.commit({"a.py": SOURCE, "b.py": SOURCE, "c.py": SOURCE, "d.py": SOURCE})
        self.commit({"a.py": edited()})
        self.write("b.py", edited())
        self.git("add", "b.py")
        self.write("c.py", edited())
        self.write("new.py", "x = 1\n")
        report = self.plan("--", since)
        self.assertEqual((report["base"], report["tree"]), (since, "worktree"))
        self.assertEqual(self.paths(report), [["M", "a.py"], ["M", "b.py"], ["M", "c.py"]])

    def test_ranges_resolve_both_sides(self):
        base = self.commit({"src/a.py": SOURCE})
        self.git("checkout", "-q", "-b", "topic")
        tip = self.commit({"src/a.py": edited()})
        self.git("checkout", "-q", "main")
        other = self.commit({"src/b.py": "x\n"})
        for args, expected in ((("main...topic",), (base, tip)), (("main..topic",), (other, tip)),
                               (("main", "topic"), (other, tip)), (("--merge-base", "main", "topic"), (base, tip)),
                               (("topic^!",), (base, tip)), (("main...topic", "--", "src/a.py"), (base, tip))):
            with self.subTest(args):
                report = self.plan("--", *args)
                self.assertEqual((report["base"], report["head"], report["tree"]), (*expected, "commit"))
        self.assertIn(f"git show {tip}:<path>", self.plan_file(report, "spawn/01-standards.md"))

    def test_diff_file_with_and_without_its_commit(self):
        self.commit({"src/a.py": SOURCE})
        tip = self.commit({"src/a.py": edited()})
        diff = self.git("diff", "HEAD~1") + "\n"
        without = self.plan("--diff-file", "-", stdin=diff)
        self.assertEqual((without["tree"], without["base"]), ("none", None))
        self.assertIn("only proof", self.plan_file(without, "spawn/01-standards.md"))
        with_tree = self.plan("--diff-file", "-", "--tree", tip, stdin=diff)
        self.assertEqual((with_tree["tree"], with_tree["head"]), ("commit", tip))
        self.assertEqual(self.plan_raw("--diff-file", "-", "--tree", "0" * 40, stdin=diff).returncode, 2)

    def test_the_default_target_of_a_repository_without_commits(self):
        self.write("a.py", SOURCE)
        self.write("b.py", SOURCE)
        self.git("add", "a.py")
        report = self.plan("--untracked", "--", "HEAD")
        self.assertEqual((report["target"], report["counts"]["reviewable"]), ("HEAD", 2))

    def test_first_commit_of_a_repository(self):
        self.write("src/a.py", "x\n")
        self.git("add", "src/a.py")
        report = self.plan("--", "--cached")
        self.assertEqual((self.paths(report), report["head"]), ([["A", "src/a.py"]], None))

    def test_a_subdirectory_reviews_the_whole_diff_with_root_paths(self):
        self.commit({"app/a.py": "x\n", "lib/b.py": "x\n"})
        self.write("app/a.py", "y\n")
        self.write("lib/b.py", "y\n")
        self.git("config", "diff.relative", "true")
        report = self.plan("--", "HEAD", cwd=os.path.join(self.repo, "app"))
        self.assertEqual(self.paths(report), [["M", "app/a.py"], ["M", "lib/b.py"]])
        report = self.plan("--", "HEAD", "--", "a.py", cwd=os.path.join(self.repo, "app"))
        self.assertEqual(self.paths(report), [["M", "app/a.py"]])

    def test_user_diff_settings_do_not_leak_in(self):
        self.commit({"src/a.py": SOURCE})
        self.write("src/a.py", edited())
        for key, value in (("diff.noprefix", "true"), ("diff.mnemonicPrefix", "true"), ("color.ui", "always"),
                           ("diff.external", "false")):
            self.git("config", key, value)
        self.assertEqual(self.paths(self.plan("--", "HEAD")), [["M", "src/a.py"]])

    def test_empty_target_is_stated_and_leaves_nothing(self):
        self.commit({"src/a.py": SOURCE})
        report = self.plan("--", "HEAD")
        self.assertIsNone(report["runDir"])
        self.assertIn("nothing to review", " ".join(report["warnings"]))
        self.assertFalse(os.path.exists(os.path.join(self.repo, ".claude")))

    def test_a_scope_that_matches_nothing_is_an_error_not_an_empty_review(self):
        self.commit({"app/web/a.py": SOURCE, "lib/b.py": SOURCE})
        self.write("app/web/a.py", SOURCE + "x\n")
        for args in (("--paths", "ap/", "--", "HEAD"), ("--paths", "app/,web/", "--", "HEAD"),
                     ("--", "HEAD", "--", "ap/")):
            with self.subTest(args):
                proc = self.plan_raw(*args)
                self.assertEqual(proc.returncode, 2, proc.stdout)
                self.assertIn("matches nothing", proc.stderr)
        for args in (("--paths", "lib/", "--", "HEAD"), ("--", "HEAD", "--", "lib/")):
            with self.subTest(args):
                self.assertIsNone(self.plan(*args)["runDir"])
        self.assertIn("1 changed file", " ".join(self.plan("--paths", "lib/", "--", "HEAD")["warnings"]))

    def test_a_path_among_the_revisions_is_refused(self):
        self.commit({"src/a.py": SOURCE})
        self.write("src/a.py", SOURCE + "more\n")
        proc = self.plan_raw("--", "HEAD", "src/a.py")
        self.assertEqual(proc.returncode, 2)
        self.assertIn("src/a.py is not a revision", proc.stderr)

    def test_a_path_is_read_whatever_its_spelling(self):
        self.commit({"src/a.py": SOURCE, "lib/b.py": SOURCE, "package-lock.json": "{}\n"})
        self.write("src/a.py", SOURCE + "x\n")
        self.write("lib/b.py", SOURCE + "x\n")
        self.write("package-lock.json", "{ }\n")
        for prefix in ("src", "./src/", "src//", "src/../src", " src", self.repo + "/src", "src/a.py"):
            with self.subTest(prefix):
                self.assertEqual(self.paths(self.plan("--paths", prefix, "--", "HEAD")), [["M", "src/a.py"]])
                self.assertEqual(self.plan("--exclude", prefix, "--", "HEAD")["counts"]["reviewable"], 1)
        for prefix in (".", "./", self.repo):
            with self.subTest(prefix):
                self.assertEqual(self.plan("--paths", prefix, "--", "HEAD")["counts"]["reviewable"], 2)
        self.write("src/new.py", "x\n")
        for args in (("--paths", ".."), ("--paths", self.tmp), ("--exclude", "."), ("--paths", "src/new.py")):
            with self.subTest(args):
                self.assertEqual(self.plan_raw(*args, "--", "HEAD").returncode, 2)

    def test_a_new_file_named_by_the_scope_is_reviewed_though_generated(self):
        self.commit({"a.py": SOURCE})
        self.write("vendor/new.py", SOURCE)
        self.assertEqual(self.plan("--untracked", "--", "HEAD")["counts"]["reviewable"], 0)
        report = self.plan("--untracked", "--paths", "vendor/", "--", "HEAD")
        self.assertEqual(report["counts"]["reviewable"], 1)
        self.assertIn("+line 30", self.plan_file(report, "slices/01-standards.diff"))

    def test_unresolved_conflict_is_reported(self):
        self.commit({"src/a.py": "x\n"})
        self.git("checkout", "-q", "-b", "topic")
        self.commit({"src/a.py": "topic\n"})
        self.git("checkout", "-q", "main")
        self.commit({"src/a.py": "main\n"})
        subprocess.run(["git", "merge", "topic"], cwd=self.repo, env=ENV, capture_output=True)
        proc = self.plan_raw("--", "--cached")
        self.assertEqual(proc.returncode, 2, "nothing was reviewed: an empty review would pass a gate")
        self.assertIn("unresolved merge conflict, no diff to review: src/a.py", proc.stderr)
        self.assertEqual(self.paths(self.plan("--")), [["M", "src/a.py"]])

    def test_bad_input_exits_2(self):
        self.commit({"src/a.py": SOURCE})
        for args in ((), ("--", "no-such-ref"), ("--", "--stat", "HEAD"), ("--tree", "HEAD", "--", "HEAD"),
                     ("--diff-file", "/no/such/file"), ("--follow-up", self.tmp),
                     ("--repo", self.tmp, "--", "HEAD"), ("--codegraph", "[]", "--", "HEAD")):
            with self.subTest(args):
                proc = self.plan_raw(*args)
                self.assertEqual(proc.returncode, 2, proc.stdout)
                self.assertTrue(proc.stderr.startswith("plan: "), proc.stderr)


class TestSelection(RunCase):
    def test_secret_content_never_reaches_the_run_directory(self):
        self.commit({"src/a.py": SOURCE, "conf/.env": "KEY=OLDSECRET\n"})
        self.write("src/a.py", edited())
        self.write("conf/.env", "KEY=TOPSECRET\n")
        self.write("id_rsa", "NEWSECRET\n")
        report = self.plan("--untracked", "--", "HEAD")
        self.assertEqual(report["excluded"], {"secret": ["conf/.env", "id_rsa"]})
        for directory, _, names in os.walk(report["runDir"]):
            for name in names:
                with open(os.path.join(directory, name), encoding="utf-8") as fh:
                    self.assertNotIn("SECRET", fh.read(), name)

    def test_paths_restricts_and_exclude_drops(self):
        self.commit({"a/x.py": "x\n", "b/y.py": "x\n", "a/gen/z.py": "x\n"})
        for path in ("a/x.py", "b/y.py", "a/gen/z.py"):
            self.write(path, "y\n")
        report = self.plan("--paths", "a/", "--exclude", "./a/gen/", "--", "HEAD")
        self.assertEqual(report["counts"]["reviewable"], 1)
        self.assertEqual(report["counts"]["outOfScope"], 1)
        self.assertEqual(report["excluded"], {"user_rule": ["a/gen/z.py"]})

    def test_oversized_file_and_no_limit(self):
        self.commit({"src/a.py": SOURCE})
        self.write("src/a.py", "x\n" * 500)
        self.config(maxFileDiffBytes=100)
        self.assertEqual(self.plan("--", "HEAD")["excluded"], {"too_large": ["src/a.py"]})
        self.config(maxFileDiffBytes=0)
        self.assertEqual(self.plan("--", "HEAD")["counts"]["reviewable"], 1)

    def test_selection_and_axes_equal_the_standalone_scripts(self):
        self.commit({"src/auth/login.ts": "x\n", "src/view.html": "x\n", "db/q.sql": "x\n", "a.test.ts": "x\n"})
        for path in ("src/auth/login.ts", "src/view.html", "db/q.sql", "a.test.ts"):
            self.write(path, "for (const x of y) { fetch(x) }\n")
        report = self.plan("--", "HEAD")
        numstat = subprocess.run(["git", "diff", "--numstat", "-z", "HEAD"], cwd=self.repo, env=ENV,
                                 capture_output=True, text=True).stdout
        plan = self.plan_file(report)
        planned = {slot["axis"] for slot in plan["slots"]}
        from common import load_sibling
        selection, spawning = load_sibling("select-files.py"), load_sibling("select-agents.py")
        rules = selection.load_classes(selection.DEFAULT_CLASSES_PATH)
        records = []
        for row in filter(None, numstat.split("\0")):
            plus, minus, path = row.split("\t")
            diff = subprocess.run(["git", "diff", "HEAD", "--", path], cwd=self.repo, env=ENV,
                                  capture_output=True, text=True).stdout
            records.append({"path": path, "status": "M", "insertions": int(plus), "deletions": int(minus),
                            "bytes": len(diff.encode()), "diff": diff})
        chosen = selection.select(records, selection.compile_rule_list(rules["secret"]), [], [],
                                  selection.compile_rule_list(rules["exclude"]), 160000,
                                  selection.compile_class_rules(rules["classes"]),
                                  selection.compile_content_signals(rules.get("content_signals", {})))
        agents = spawning.build_agents(chosen["reviewable"], [], [])
        self.assertEqual(planned, {axis for axis, a in agents.items() if a["spawn"]})
        for slot in plan["slots"]:
            self.assertEqual(sorted(slot["files"]), sorted(agents[slot["axis"]]["files"]), slot["slot"])


class TestSlots(RunCase):
    def many(self, count):
        names = [f"src/f{n:03}.py" for n in range(count)]
        self.commit({name: "x\n" for name in names})
        for name in names:
            self.write(name, "y\n")
        return names

    def test_chunks_follow_git_order_and_cover_every_file_once(self):
        names = self.many(45)
        self.config(chunkMaxFiles=20)
        slots = [s for s in self.plan_file(self.plan("--", "HEAD"))["slots"] if s["axis"] == "01-standards"]
        self.assertEqual([s["slot"] for s in slots], ["01-standards.c1", "01-standards.c2", "01-standards.c3"])
        self.assertEqual([sorted(s["files"]) for s in slots], [names[:20], names[20:40], names[40:]])
        self.assertEqual(slots[0]["chunk"], "1 of 3")

    def test_chunks_by_size_and_disabled_limits(self):
        self.many(4)
        self.config(chunkMaxBytes=1)
        report = self.plan("--", "HEAD")
        self.assertEqual(sum(s["slot"].startswith("01-") for s in report["slots"]), 4)
        self.config(chunkMaxBytes=0, chunkMaxFiles=0)
        report = self.plan("--", "HEAD")
        self.assertEqual(sum(s["slot"].startswith("01-") for s in report["slots"]), 1)

    def test_axis_order_applies_inside_a_slice_of_three_or_more(self):
        self.many(12)
        slots = {s["axis"]: s["files"] for s in self.plan_file(self.plan("--", "HEAD"))["slots"]}
        self.assertNotEqual(slots["01-standards"], slots["02-bugs-security"])
        self.assertEqual(sorted(slots["01-standards"]), sorted(slots["02-bugs-security"]))

    def test_skip_and_extra_agents_and_effort(self):
        self.commit({"src/a.py": SOURCE})
        self.write("src/a.py", edited())
        self.config(skipAgents=["03-dry-smells"], extraAgents=["42-nothing"],
                    agentEffort={"01-standards": "low", "02-bugs-security": "turbo"}, verifierModel="gpt")
        report = self.plan("--", "HEAD")
        slots = {s["slot"]: s for s in report["slots"]}
        self.assertNotIn("03-dry-smells", slots)
        self.assertEqual(slots["01-standards"]["effort"], "low")
        self.assertEqual(slots["02-bugs-security"]["effort"], "xhigh")
        self.assertEqual(slots["02-bugs-security"]["model"], "opus")
        self.assertIn({"axis": "42-nothing", "reason": "no persona file"}, report["skippedAxes"])
        warnings = " ".join(report["warnings"])
        for word in ("42-nothing", "turbo", "gpt"):
            self.assertIn(word, warnings)

    def test_prompt_lists_existing_files_and_filled_placeholders(self):
        self.commit({"src/api/a.py": SOURCE})
        self.write("src/api/a.py", edited())
        self.write("REVIEW.md", "Only tenant scoping.\n")
        self.config(quotaDebt=0, quotaSuggested=7)
        report = self.plan("--codegraph", '{"callers": "mcp__x__callers"}', "--", "HEAD")
        prompt = self.plan_file(report, "spawn/02-bugs-security.md")
        listed = [line.split(". ", 1)[1].split(" — ")[0] for line in prompt.splitlines() if line[:1].isdigit()]
        self.assertEqual(listed[0], os.path.join(self.repo, "REVIEW.md"))
        self.assertTrue(listed[-1].endswith("slices/02-bugs-security.diff"))
        self.assertEqual([p for p in listed if not os.path.exists(p)], [os.path.join(report["runDir"], "brief.md")])
        self.assertRegex(prompt, r"finalize\.py'? put")  # quoted when the path needs it
        shared = self.plan_file(report, "prompts/_shared.md")
        self.assertIn("🟡 DEBT: no limit", shared)
        self.assertIn("🔵 SUGGESTED: max 7 per agent", shared)
        self.assertIn("mcp__x__callers", self.plan_file(report, "prompts/09-api-contract.md"))
        for name in os.listdir(os.path.join(report["runDir"], "prompts")):
            self.assertNotIn("${", self.plan_file(report, f"prompts/{name}"), name)

    def test_config_is_the_nearest_one_and_must_be_valid(self):
        self.commit({"app/a.py": "x\n"})
        self.write("app/a.py", "y\n")
        self.config(skipAgents=["01-standards"])
        self.write("app/.claude/review-all.json", '{"skipAgents": ["02-bugs-security"]}')
        slots = [s["slot"] for s in self.plan("--", "HEAD", cwd=os.path.join(self.repo, "app"))["slots"]]
        self.assertIn("01-standards", slots)
        self.assertNotIn("02-bugs-security", slots)
        for text in ("{not json", '{"chunkMaxFiles": "40"}', '{"skipAgents": "x"}', '{"quotaDebt": -1}', "[]"):
            with self.subTest(text):
                self.write(".claude/review-all.json", text)
                self.assertEqual(self.plan_raw("--", "HEAD").returncode, 2)


class TestResume(RunCase):
    def setUp(self):
        super().setUp()
        self.commit({"src/a.py": SOURCE})
        self.write("src/a.py", edited())
        self.first = self.plan("--", "HEAD")
        self.put(self.first["runDir"], "02-bugs-security", [finding()])
        self.put(self.first["runDir"], "01-standards", [])
        self.put(self.first["runDir"], "gates", [])

    def resumed(self, *args, cwd=None):
        return {s["slot"] for s in self.plan(*(args or ("--", "HEAD")), cwd=cwd)["slots"] if s["status"] == "resumed"}

    def test_the_same_review_resumes_what_was_returned_but_never_the_gates(self):
        self.assertEqual(self.resumed(), {"01-standards", "02-bugs-security"})
        self.assertFalse(os.path.exists(os.path.join(self.first["runDir"], "findings", "gates.json")))
        missing = self.ok("collect", self.first["runDir"], code=3)["missing"]
        self.assertIn({"slot": "gates", "reason": "no return"}, missing)

    def test_one_byte_more_in_the_diff_resumes_nothing(self):
        self.write("src/a.py", edited() + "x")
        self.assertEqual(self.resumed(), set())

    def test_review_md_edit_seen_from_a_subdirectory_resumes_nothing(self):
        self.write("REVIEW.md", "Only security.\n")
        self.assertEqual(self.resumed(cwd=os.path.join(self.repo, "src")), set())

    def test_config_edit_and_new_commit_resume_nothing(self):
        self.config(quotaDebt=1)
        self.assertEqual(self.resumed(), set())
        os.unlink(os.path.join(self.repo, ".claude/review-all.json"))
        self.git("commit", "-q", "--allow-empty", "-m", "empty")
        self.assertEqual(self.resumed(), set())

    def test_a_damaged_return_is_not_resumed(self):
        with open(os.path.join(self.first["runDir"], "findings", "02-bugs-security.json"), "w") as fh:
            fh.write("{not json")
        self.assertEqual(self.resumed(), {"01-standards"})

    def test_old_runs_are_pruned_and_recent_ones_kept(self):
        directory = os.path.dirname(self.first["runDir"])
        old, recent = os.path.join(directory, "0" * 16), os.path.join(directory, "1" * 16)
        legacy, foreign = os.path.join(directory, "01-standards.json"), os.path.join(directory, "notes.json")
        for path in (os.path.join(old, "plan.json"), os.path.join(recent, "plan.json"), legacy, foreign):
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w") as fh:
                fh.write("{}")
        week_ago = time.time() - 8 * 86400
        for path in (os.path.join(old, "plan.json"), legacy, foreign, os.path.join(self.first["runDir"], "plan.json")):
            os.utime(path, (week_ago, week_ago))
        self.plan("--", "HEAD")
        self.assertEqual([os.path.exists(p) for p in (old, legacy, recent, foreign, self.first["runDir"])],
                         [False, False, True, True, True])

    def test_pruning_leaves_files_that_are_not_ours(self):
        self.config(checkpointDir="fixtures")
        self.commit({"src/a.py": SOURCE, "fixtures/01-users.json": "{}", "fixtures/0123456789abcdef/x.json": "{}"})
        for name in ("01-users.json", "0123456789abcdef"):
            os.utime(os.path.join(self.repo, "fixtures", name), (0, 0))
        self.write("src/a.py", SOURCE + "x\n")
        self.plan("--", "HEAD")
        self.assertTrue(os.path.exists(os.path.join(self.repo, "fixtures/01-users.json")))
        self.assertTrue(os.path.exists(os.path.join(self.repo, "fixtures/0123456789abcdef/x.json")))

    def test_a_directory_pruned_by_another_plan_is_no_error(self):
        with mock.patch.object(finalize.planning.os, "listdir", return_value=["0123456789abcdef", "01-x.json"]):
            finalize.planning.prune(os.path.join(self.repo, "gone"), set(), True)

    def test_output_is_ignored_by_git(self):
        self.assertEqual(self.git("status", "--porcelain"), "M src/a.py")


class TestHistoryAndFollowUp(RunCase):
    def test_digest_lists_dismissed_findings_of_reviewed_files_first(self):
        self.commit({"src/a.py": SOURCE})
        self.write("src/a.py", edited())
        entry = {"severity": "DEBT", "last_seen_at": "2026-01-01"}
        entries = {f"style:other{n}.py:s": {**entry, "status": "wontfix", "file_line": f"other{n}.py:1",
                                            "last_seen_at": "2026-02-01"} for n in range(40)}
        entries |= {
            "a:src/a.py:1": {**entry, "status": "wontfix", "file_line": "src/a.py:3"},
            "a:src/a.py:2": {**entry, "status": "snoozed", "snoozed_until": "2999-01-01T00:00:00Z",
                             "file_line": "src/a.py:4-9"},
            "a:src/a.py:3": {**entry, "status": "snoozed", "snoozed_until": "2001-01-01", "file_line": "src/a.py:5"},
            "a:src/a.py:4": {**entry, "status": "rejected", "verifier_version": -1, "file_line": "src/a.py:6"},
            "a:src/a.py:5": {**entry, "status": "open", "file_line": None}}
        self.write(".claude/review-all/state.json", json.dumps({"version": 1, "findings": entries}))
        report = self.plan("--", "HEAD")
        lines = self.plan_file(report, "dismissed.md").splitlines()
        self.assertEqual(len(lines), 30)
        self.assertEqual(sorted(lines[:2]), [
            "[SNOOZED until 2999-01-01T00:00:00Z] a:src/a.py:2 @ src/a.py:4-9 (DEBT)",
            "[WONTFIX] a:src/a.py:1 @ src/a.py:3 (DEBT)"])
        self.assertIn("dismissed.md", self.plan_file(report, "spawn/01-standards.md"))

    def test_linked_worktree_shares_the_history_of_the_main_checkout(self):
        self.commit({"src/a.py": SOURCE})
        linked = os.path.join(self.tmp, "linked")
        self.git("worktree", "add", "-q", linked)
        self.write("src/a.py", edited(), root=linked)
        report = self.plan("--", "HEAD", cwd=linked)
        self.assertEqual(report["stateRoot"], self.repo)
        self.assertTrue(report["runDir"].startswith(linked + os.sep))

    def test_linked_worktree_takes_the_untracked_config_and_review_md_of_the_main_checkout(self):
        self.commit({"apps/web/a.py": SOURCE})
        linked = os.path.join(self.tmp, "linked")
        self.git("worktree", "add", "-q", linked)
        self.write("apps/web/a.py", edited(), root=linked)
        self.write("REVIEW.md", "main rules\n")
        self.config(skipAgents=["01-standards"])
        start = os.path.join(linked, "apps", "web")
        report = self.plan("--", "HEAD", cwd=start)
        self.assertEqual(report["config"], os.path.join(self.repo, ".claude/review-all.json"))
        self.assertEqual(report["reviewMd"]["path"], os.path.join(self.repo, "REVIEW.md"))
        self.assertIn({"axis": "01-standards", "reason": "skipAgents"}, report["skippedAxes"])
        self.assertIn(os.path.join(self.repo, "REVIEW.md"), self.plan_file(report, "spawn/02-bugs-security.md"))
        # the nearest folder of the main checkout wins over its root, and the worktree's own files over both
        self.write("apps/web/.claude/review-all.json", json.dumps({"skipAgents": ["07-performance"]}))
        report = self.plan("--", "HEAD", cwd=start)
        self.assertEqual(report["config"], os.path.join(self.repo, "apps", "web", ".claude/review-all.json"))
        self.write(".claude/review-all.json", "{}", root=linked)
        self.write("REVIEW.md", "own rules\n", root=linked)
        report = self.plan("--", "HEAD", cwd=start)
        self.assertEqual(report["config"], os.path.join(linked, ".claude/review-all.json"))
        self.assertEqual(report["reviewMd"]["path"], os.path.join(linked, "REVIEW.md"))

    def test_linked_worktree_ignores_the_tracked_files_of_the_main_checkout(self):
        self.commit({"src/a.py": SOURCE})
        linked = os.path.join(self.tmp, "linked")
        self.git("worktree", "add", "-q", linked)
        self.write("src/a.py", edited(), root=linked)
        self.commit({"REVIEW.md": "rules of the other branch\n", ".claude/review-all.json": '{"skipAgents": ["02-bugs-security"]}'})
        report = self.plan("--", "HEAD", cwd=linked)
        self.assertEqual((report["config"], report["reviewMd"]), (None, None))
        self.assertIn("02-bugs-security", [slot["slot"] for slot in report["slots"]])

    def test_no_config_and_no_review_md_anywhere(self):
        self.commit({"src/a.py": SOURCE})
        self.write("src/a.py", edited())
        report = self.plan("--", "HEAD")
        self.assertEqual((report["config"], report["reviewMd"]), (None, None))

    def test_prompts_name_the_claude_md_files_that_govern_the_slice(self):
        self.commit({"src/app/a.py": SOURCE, "CLAUDE.md": "root\n", "src/CLAUDE.md": "src\n", "lib/CLAUDE.md": "lib\n",
                     "src/.claude/CLAUDE.md": "more\n", "src/.claude/rules/web/r.md": "rule\n"})
        self.write("src/CLAUDE.local.md", "mine\n")
        self.write("src/app/a.py", edited())
        report, _ = self.review(a02=[finding(path="src/app/a.py")])
        for prompt in ("spawn/02-bugs-security.md", "spawn/verify-02-bugs-security.md"):
            with self.subTest(prompt):
                text = self.plan_file(report, prompt).replace("\\", "/")
                repo = self.repo.replace("\\", "/")
                self.assertIn("".join(f"- {repo}/{name}\n" for name in (
                    "CLAUDE.md", "src/CLAUDE.md", "src/.claude/CLAUDE.md", "src/CLAUDE.local.md",
                    "src/.claude/rules/web/r.md")), text)
                self.assertNotIn("lib/CLAUDE.md", text)

    def gate_axes(self, *args, **config):
        self.config(**config)
        report = self.plan("--gate", *args, "--", "HEAD")
        return report, [slot["slot"] for slot in report["slots"]]

    def test_gate_runs_the_axes_of_gate_agents_only(self):
        self.commit({"src/a.py": SOURCE, "tests/test_a.py": SOURCE})
        self.write("src/a.py", edited())
        chosen = ["02-bugs-security", "08-test-quality"]
        report, axes = self.gate_axes(gateAgents=chosen)
        self.assertEqual((axes, report["axisScope"]), (["02-bugs-security"], "gate"))
        self.assertIn({"axis": "01-standards", "reason": "gateAgents"}, report["skippedAxes"])
        self.assertIn({"axis": "08-test-quality", "reason": "no test files or added code files"}, report["skippedAxes"])
        full = self.plan("--", "HEAD")  # what `gate --full` and a normal review call
        self.assertEqual(full["axisScope"], "full")
        self.assertGreater(len(full["slots"]), len(axes))
        self.write("tests/test_a.py", edited())
        self.assertEqual(self.gate_axes(gateAgents=chosen)[1], chosen)
        self.assertEqual(self.gate_axes(gateAgents=chosen, skipAgents=["08-test-quality"])[1], chosen[:1])

    def test_gate_without_a_usable_axis_runs_all_of_them(self):
        self.commit({"src/a.py": SOURCE})
        self.write("src/a.py", edited())
        everything = [slot["slot"] for slot in self.plan("--", "HEAD")["slots"]]
        # an axis without a persona file is no axis to run: counting it would leave a gate that reads nothing
        for chosen, warned in (([], False), (["10-a11y-i18n"], True), (["11-custom"], True)):
            with self.subTest(chosen):
                report, axes = self.gate_axes(gateAgents=chosen, extraAgents=["11-custom"])
                self.assertEqual((axes, report["axisScope"]), (everything, "full"))
                self.assertEqual(any("gateAgents" in warning for warning in report["warnings"]), warned)

    def test_an_unknown_gate_axis_is_an_error(self):
        self.commit({"src/a.py": SOURCE})
        self.write("src/a.py", edited())
        for name in ("06-security", 1, None, ["02-bugs-security"]):
            with self.subTest(name):
                self.config(gateAgents=["02-bugs-security", name])
                proc = self.plan_raw("--gate", "--", "HEAD")
                self.assertEqual((proc.returncode, proc.stdout), (2, ""))
                self.assertIn(f"gateAgents: no such axis: {name}", proc.stderr)
                self.assertEqual(self.plan("--", "HEAD")["axisScope"], "full")

    def test_a_follow_up_never_widens_the_verdict_of_a_limited_gate(self):
        self.commit({"src/auth.py": SOURCE, "src/a.py": SOURCE})
        self.write("src/auth.py", edited())
        chosen = ["06-security-deep-dive"]
        self.config(gateAgents=chosen)
        first, _ = self.review("--gate", "--", "HEAD", a06=[finding(path="src/auth.py")])
        self.assertEqual([self.gate(first["runDir"])[key] for key in ("scope", "axes")], ["gate", chosen])
        self.write("src/a.py", edited())  # no file for the chosen axis: all of them read the fix, and only the fix
        for config in (chosen, []):
            with self.subTest(config):
                self.config(gateAgents=config)
                follow, _ = self.review("--follow-up", first["runDir"])
                self.assertGreater(len(follow["slots"]), 1)
                self.assertEqual([self.gate(follow["runDir"])[key] for key in ("scope", "axes")], ["gate", chosen])

    def test_follow_up_keeps_the_axes_of_the_run_it_follows(self):
        self.commit({"src/a.py": SOURCE})
        self.git("checkout", "-q", "-b", "topic")
        self.commit({"src/a.py": edited()})
        self.config(gateAgents=["02-bugs-security"])
        for flags, scope in ((["--gate"], "gate"), ([], "full")):
            with self.subTest(scope):
                self.write("src/a.py", edited())
                first, _ = self.review(*flags, "--", "main...HEAD", a02=[finding()])
                self.assertEqual(self.gate(first["runDir"])["scope"], scope)
                self.write("src/a.py", edited().replace("line 11\n", f"fixed {scope}\n"))
                follow = self.plan(*(["--gate"] if scope == "full" else []), "--follow-up", first["runDir"])
                self.assertEqual(follow["axisScope"], scope)
                self.assertEqual(len(follow["slots"]) == 1, scope == "gate")

    def test_follow_up_sees_an_uncommitted_fix_on_a_clean_branch(self):
        self.commit({"src/a.py": SOURCE, "src/b.py": SOURCE})
        self.git("checkout", "-q", "-b", "topic")
        self.commit({"src/a.py": edited(), "src/b.py": edited()})
        first, result = self.review("--", "main...HEAD", a02=[finding()])
        self.assertEqual(result["highestNumber"], 1)
        self.assertIsNone(self.plan("--follow-up", first["runDir"])["runDir"])
        self.write("src/a.py", edited().replace("line 11\n", "fixed\n"))
        self.write("src/new.py", "helper\n")
        report = self.plan("--follow-up", first["runDir"])
        plan = self.plan_file(report)
        self.assertEqual(sorted(plan["contentHashes"]), ["src/a.py", "src/new.py"])
        self.assertEqual((plan["tree"]["kind"], plan["firstNumber"]), ("worktree", 2))
        self.assertIn("+fixed", self.plan_file(report, "slices/01-standards.diff"))

    def test_follow_up_needs_a_finished_run_with_a_base(self):
        self.commit({"src/a.py": SOURCE})
        self.commit({"src/a.py": edited()})
        report = self.plan("--", "HEAD~1..HEAD")
        self.assertEqual(self.plan_raw("--follow-up", report["runDir"]).returncode, 2)
        diff = self.git("diff", "HEAD~1") + "\n"
        report = self.plan("--diff-file", "-", stdin=diff)
        self.fill(report)
        self.ok("collect", report["runDir"])
        self.ok("close", report["runDir"])
        self.assertEqual(self.plan_raw("--follow-up", report["runDir"]).returncode, 2)

    def test_follow_up_of_a_diff_file_starts_at_its_commit(self):
        self.commit({"src/a.py": SOURCE})
        tip = self.commit({"src/a.py": edited()})
        report = self.plan("--diff-file", "-", "--tree", tip, stdin=self.git("diff", "HEAD~1") + "\n")
        self.fill(report)
        self.ok("collect", report["runDir"])
        self.ok("close", report["runDir"])
        self.write("src/a.py", edited(20, edited()))
        follow = self.plan("--follow-up", report["runDir"])
        self.assertEqual((follow["base"], list(self.plan_file(follow)["contentHashes"])), (tip, ["src/a.py"]))


@mock.patch.object(finalize.planning, "os", WINDOWS)
class TestWindowsPaths(unittest.TestCase):
    """Paths are compared with the ones git prints, which use `/` on Windows too."""

    def test_scope_prefixes(self):
        self.assertEqual(finalize.planning.scope_prefixes("src/app/,src\\lib\\,C:\\repo\\docs,.", "C:\\repo", "--paths"),
                         ["src/app/", "src/lib/", "docs", ""])
        with self.assertRaises(finalize.planning.PlanError):
            finalize.planning.scope_prefixes("..\\other", "C:\\repo", "--paths")
        with self.assertRaisesRegex(finalize.planning.PlanError, "outside the repository"):
            finalize.planning.scope_prefixes("D:\\other", "C:\\repo", "--paths")

    def test_own_files(self):
        settings = {"stateFile": ".claude/review-all/state.json", "historyFile": ".claude/review-all/history.jsonl",
                    "snoozeFile": ".claude/review-all/snooze.json", "checkpointDir": ".claude/review-all/checkpoints",
                    "gateVerdictFile": ".claude/review-all/gate-verdict.json", "outputDir": ".claude/reports"}
        _, own = finalize.planning.output_locations(settings, "C:\\repo", "C:\\repo", "C:\\repo\\.claude\\review-all.json")
        self.assertEqual(own["dirs"], [".claude/review-all/checkpoints/", ".claude/reports/"])
        self.assertEqual(own["files"], [".claude/review-all/state.json", ".claude/review-all/history.jsonl",
                                        ".claude/review-all/snooze.json", ".claude/review-all/gate-verdict.json",
                                        ".claude/review-all.json"])
        where, own = finalize.planning.output_locations(settings, "C:\\repo", "D:\\main", None)
        self.assertEqual(where["snoozeFile"], "D:\\main\\.claude\\review-all\\snooze.json")
        self.assertEqual(own["files"][-1], ".claude/review-all/gate-verdict.json")


if __name__ == "__main__":
    unittest.main()
