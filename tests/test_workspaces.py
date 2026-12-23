"""Unit tests for workspaces.py — which workspace owns a changed file."""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from run_case import WINDOWS

import workspaces

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "skills", "review-all", "scripts")
SCRIPT = os.path.join(SCRIPTS, "workspaces.py")
APP = {"scripts": {"test": "vitest", "lint": "eslint .", "typecheck": "tsc --noEmit"}}


class TestWorkspaces(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = tmp.name

    def write(self, path, content=""):
        target = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(target), exist_ok=True)
        with open(target, "w") as f:
            f.write(content if isinstance(content, str) else json.dumps(content))

    def run_script(self, *args, stdin=""):
        p = subprocess.run([sys.executable, SCRIPT, "--root", self.root, *args],
                           input=stdin, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        return json.loads(p.stdout)

    def group(self, *paths, extra=()):
        return self.run_script("--files", "-", *extra, stdin="\n".join(paths) + "\n")

    def owners(self, *paths):
        return {path: ws["path"] for ws in self.group(*paths)["workspaces"] for path in ws["files"]}

    def test_java_root_with_js_app(self):
        self.write("pom.xml")
        self.write("apps/web/package.json", APP)
        result = self.group("apps/web/src/a.ts", "apps/web/src/b.ts", "core/src/A.java")
        self.assertEqual([(w["path"], w["toolchain"]["ecosystem"]) for w in result["workspaces"]],
                         [("apps/web", "js"), (".", "java")])
        self.assertEqual(result["workspaces"][0]["toolchain"]["lint"], "eslint .")

    def test_nested_library_goes_to_the_app_that_has_the_gates(self):
        self.write("pom.xml")
        self.write("web/package.json", APP)
        self.write("web/libs/ui/package.json", {"name": "ui"})
        self.write("web/libs/ui/tsconfig.json", {})
        self.assertEqual(self.owners("web/libs/ui/src/x.ts"), {"web/libs/ui/src/x.ts": "web"})

    def test_two_java_modules_keep_their_own(self):
        for path in ("pom.xml", "a/pom.xml", "b/pom.xml"):
            self.write(path)
        self.assertEqual(self.owners("a/src/A.java", "b/src/B.java"), {"a/src/A.java": "a", "b/src/B.java": "b"})

    def test_go_root_with_js_client(self):
        self.write("go.mod", "module x\n")
        self.write("client/package.json", APP)
        self.assertEqual(self.owners("main.go", "client/a.ts"), {"main.go": ".", "client/a.ts": "client"})

    def test_no_manifest_has_no_workspace(self):
        result = self.group("src/a.c")
        self.assertEqual(result["workspaces"][0]["path"], "")
        self.assertEqual(result["workspaces"][0]["toolchain"]["test"], "")

    def test_deleted_directory_still_resolves(self):
        self.write("web/package.json", APP)
        self.assertEqual(self.owners("web/gone/deep/x.ts"), {"web/gone/deep/x.ts": "web"})

    def test_cap_reports_the_rest(self):
        for name in "abcde":
            self.write(f"{name}/pom.xml")
        files = [f"{name}/{i}.java" for i, name in enumerate("abcde")] + ["e/second.java", "loose.txt"]
        result = self.group(*files)
        self.assertEqual([w["path"] for w in result["workspaces"]], ["e", "", "a", "b", "c"])
        self.assertEqual(result["skipped"], [{"path": "d", "files": ["d/3.java"], "reason": "workspace cap"}])

    def test_dir_mode(self):
        self.write("pom.xml")
        self.write("web/package.json", APP)
        os.makedirs(os.path.join(self.root, "web/src"))
        self.assertEqual(self.run_script("--dir", os.path.join(self.root, "web/src"))["workspace"], "web")
        self.assertEqual(self.run_script("--dir", self.root)["workspace"], ".")

    def test_paths_with_spaces_and_non_ascii(self):
        self.write("mon app/package.json", APP)
        self.assertEqual(self.owners("mon app/src/é t.ts"), {"mon app/src/é t.ts": "mon app"})

    def test_bad_root_exits_2(self):
        p = subprocess.run([sys.executable, SCRIPT, "--root", "/nonexistent-x", "--files", "-"],
                           input="", capture_output=True, text=True)
        self.assertEqual(p.returncode, 2)

    @mock.patch.object(workspaces, "os", WINDOWS)
    def test_windows_workspace_is_spelled_as_git_spells_it(self):
        resolver = workspaces.Workspaces("C:\\repo")
        resolver._toolchains["C:\\repo\\apps\\web"] = {"ecosystem": "js", "test": "vitest"}
        self.assertEqual(resolver.owner("apps/web/src"), "apps/web")


if __name__ == "__main__":
    unittest.main()
