#!/usr/bin/env python3
"""workspaces.py — which workspace owns a path, and which gate commands it has.

A repository root rarely describes the code under review: a monorepo with a
`pom.xml` at the top and a web app below it reports `mvn test` for a change that
only touches the web app. This script maps paths to the workspace that owns them
and probes the toolchain there.

Rule, walking up from the path to the repository root:
  1. the nearest directory whose toolchain has a test, lint or typecheck command
     sets the ecosystem (a nested library holding only a manifest does not);
  2. among its ancestors of the SAME ecosystem, the one with the most of those
     three commands owns the path; a tie goes to the nearest.
Rule 2 is what sends a file of a nested library, whose manifest yields only a
typecheck, to the application that carries its lint and tests.

Usage:
  workspaces.py --root R --dir D       one object: {"workspace", "toolchain", "testPattern"}
  workspaces.py --root R --files -     repo-relative paths on stdin, one per line:
      {"workspaces": [{"path", "files", "toolchain", "testPattern"}],
       "skipped":    [{"path", "files", "reason"}]}

`path` is relative to R, "." for the root itself, "" when no ancestor has a gate
command (its gates self-skip). `workspaces` is ordered by number of files and
capped at --max; the rest is listed in `skipped`, never dropped silently.

Exit 0 on success. Exit 2 on bad arguments.
"""

import argparse
import glob
import json
import os
import subprocess
import sys

from common import SCRIPTS_DIR, program_path

GATE_KEYS = ("test", "lint", "typecheck")
DEFAULT_MAX_WORKSPACES = 4
CAP_REASON = "workspace cap"
# What detect-toolchain.sh recognises. A directory without any of these is not worth a probe.
MANIFESTS = ("package.json", "pyproject.toml", "setup.cfg", "requirements.txt", "Cargo.toml", "go.mod",
             "pom.xml", "build.gradle", "build.gradle.kts", "Gemfile", "composer.json")
MANIFEST_GLOBS = ("*.sln", "*.csproj")


def has_manifest(directory):
    return (any(os.path.isfile(os.path.join(directory, name)) for name in MANIFESTS)
            or any(glob.glob(os.path.join(glob.escape(directory), pattern)) for pattern in MANIFEST_GLOBS))


def run_probe(script, directory):
    proc = subprocess.run([program_path("bash"), os.path.join(SCRIPTS_DIR, script), directory],
                          capture_output=True, text=True)
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError:
        return {}


class Workspaces:
    """Resolves owners for one repository; every directory is probed at most once."""

    def __init__(self, root):
        self.root = os.path.realpath(root)
        self._toolchains = {}
        self._owners = {}

    def toolchain(self, directory):
        if directory not in self._toolchains:
            self._toolchains[directory] = (
                run_probe("detect-toolchain.sh", directory) if has_manifest(directory) else {})
        return self._toolchains[directory]

    def ancestors(self, directory):
        current = os.path.normpath(os.path.join(self.root, directory))
        while current == self.root or current.startswith(self.root + os.sep):
            yield current
            if current == self.root:
                return
            current = os.path.dirname(current)

    def owner(self, directory):
        """Repo-relative path of the workspace owning `directory`, "" when there is none."""
        if directory not in self._owners:
            self._owners[directory] = self._find_owner(directory)
        return self._owners[directory]

    def _find_owner(self, directory):
        ecosystem, best, best_count = None, "", 0
        for candidate in self.ancestors(directory):
            toolchain = self.toolchain(candidate)
            count = sum(1 for key in GATE_KEYS if toolchain.get(key))
            if not count or (ecosystem and toolchain["ecosystem"] != ecosystem):
                continue
            ecosystem = toolchain["ecosystem"]
            if count > best_count:
                best, best_count = os.path.relpath(candidate, self.root).replace(os.sep, "/"), count
        return best

    def describe(self, workspace):
        directory = os.path.join(self.root, workspace) if workspace else self.root
        directory = os.path.normpath(directory)
        toolchain = self.toolchain(directory) or run_probe("detect-toolchain.sh", directory)
        return {"toolchain": toolchain, "testPattern": run_probe("test-pattern-probe.sh", directory)}

    def group(self, paths, maximum=DEFAULT_MAX_WORKSPACES):
        by_owner = {}
        for path in paths:
            by_owner.setdefault(self.owner(os.path.dirname(path)), []).append(path)
        ordered = sorted(by_owner.items(), key=lambda item: (-len(item[1]), item[0]))
        kept, skipped = [], []
        for workspace, files in ordered:
            # A path without a workspace has nothing to run, so it does not use up a place.
            if workspace and sum(1 for entry in kept if entry["path"]) >= maximum:
                skipped.append({"path": workspace, "files": files, "reason": CAP_REASON})
            else:
                kept.append({"path": workspace, "files": files, **self.describe(workspace)})
        return {"workspaces": kept, "skipped": skipped}


def main():
    parser = argparse.ArgumentParser(description="Map paths to the workspace that owns their gate commands.")
    parser.add_argument("--root", required=True, help="repository root")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--dir", help="resolve this one directory")
    source.add_argument("--files", choices=["-"], help="read repo-relative paths on stdin")
    parser.add_argument("--max", type=int, default=DEFAULT_MAX_WORKSPACES, help="workspaces that get gates")
    args = parser.parse_args()

    if not os.path.isdir(args.root):
        print(f"workspaces: no such directory: {args.root}", file=sys.stderr)
        return 2
    resolver = Workspaces(args.root)
    if args.dir is not None:
        try:
            relative = os.path.relpath(os.path.realpath(os.path.join(args.root, args.dir)), resolver.root)
        except ValueError:  # another drive on Windows, outside the root like ../
            relative = "."
        workspace = resolver.owner("" if relative == "." else relative)
        result = {"workspace": workspace, **resolver.describe(workspace)}
    else:
        result = resolver.group([line for line in sys.stdin.read().split("\n") if line], args.max)
    print(json.dumps(result, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main())
