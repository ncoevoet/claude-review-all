#!/usr/bin/env python3
"""plan.py — everything a review needs before its first agent, in one call.

The target is resolved by the orchestrator (its scope prompts need the user); from there on
nothing is left to judgment: diff → file selection → axes → workspaces → run key → dismissed
digest → per-axis order and chunks → one ready prompt file per agent to spawn.

Usage:
  plan.py [options] -- <git diff arguments>     HEAD | --cached | main...HEAD | HEAD~1..HEAD -- src
  plan.py [options] --diff-file F [--tree SHA]  a diff from elsewhere (`gh pr diff 42 | … --diff-file -`)
  plan.py [options] --follow-up RUN_DIR         what changed in the working tree since that run

Options: --repo DIR, --paths a,b and --exclude x,y (repo-relative prefixes), --untracked (new files
too), --gate (only the axes of the `gateAgents` key), --codegraph JSON ({"callers": "<tool name>", …}).

Creates <checkpointDir>/<runKey[:16]>/ with
  plan.json    what finalize.py needs later        files.txt    status, path, workspace of every file
  spawn/       one prompt per agent                slices/      the diff each of them reviews
  prompts/     personas, placeholders filled       findings/    where `finalize.py put` stores returns
  dismissed.md findings already decided on

The same review planned twice lands in the same directory: a slot that already holds findings is
reported `resumed` and must not be spawned again. The `gates` slot never resumes, because a gate
result needs a command run in this session.

stdout: one JSON object. Exit 0 (an empty target included, `runDir` null), 2 on bad input.
"""

import argparse
import contextlib
import glob
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time

from checkpoint import run_key
from common import (SCRIPTS_DIR, SKILL_ROOT, edited_since, fs_path, git, is_own, load_sibling, now_iso,
                    program_path, read_content, read_json, sha256_bytes, snapshot, state_root, unreviewed, write_atomic)
from workspaces import Workspaces

selection = load_sibling("select-files.py")
spawning = load_sibling("select-agents.py")
ordering = load_sibling("agent-order.py")
hashing = load_sibling("code-hash.py")

CONFIG_FILE = ".claude/review-all.json"
OUTPUT_DIR = ".claude/review-all"
REVIEW_MD = "REVIEW.md"
GATES_SLOT = "gates"
DEFAULTS = {
    "extraAgents": [], "skipAgents": [], "gateAgents": [], "extraFileClasses": {}, "agentEffort": {},
    "outputDir": ".claude/reports",
    "snoozeFile": f"{OUTPUT_DIR}/snooze.json",
    "historyFile": f"{OUTPUT_DIR}/history.jsonl",
    "stateFile": f"{OUTPUT_DIR}/state.json",
    "gateVerdictFile": f"{OUTPUT_DIR}/gate-verdict.json",
    "checkpointDir": f"{OUTPUT_DIR}/checkpoints",
    "verifierModel": "haiku", "verifierEffort": "high", "verifierVotes": 1,
    "chunkMaxFiles": 40, "chunkMaxBytes": 200000, "maxFileDiffBytes": 160000,
    "languageRules": True, "suggestedGlobalCap": 10, "questionGlobalCap": 8,
    "quotaDebt": 5, "quotaSuggested": 3, "quotaQuestion": 2,
}
MODELS = ("haiku", "sonnet", "opus")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
DEFAULT_AXIS_MODEL, DEFAULT_AXIS_EFFORT = "sonnet", "high"
MIN_FILES_TO_REORDER = 3
DIGEST_LIMIT = 30
PRUNE_DAYS = 7
PLACE_RE = re.compile(r"(.+):(\d+)(?:-\d+)?")
RUN_DIR_RE = re.compile(r"^[0-9a-f]{16}$")
OLD_CHECKPOINT_RE = re.compile(r"^\d\d-[a-z0-9-]+\.json$")

DIFF_FLAGS = ["--no-ext-diff", "--no-textconv", "--no-color", "-M", "--src-prefix=a/", "--dst-prefix=b/",
              "--submodule=short"]
DIFF_OPTIONS = ("--cached", "--staged", "--merge-base")
SECTION_RE = re.compile(r"(?m)^diff --(git|cc|combined) (.*)$")
UNMERGED_RE = re.compile(r"(?m)^\* Unmerged path .*\n?")  # git's own note; no line of a hunk starts with `*`
C_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13, '"': 34, "\\": 92}


class PlanError(Exception):
    """Bad input; the message is all the caller needs."""


# --- configuration -----------------------------------------------------------------------------

def usable(path, top, root):
    """True when a run in `root` may read `path`, a file of the checkout `top`.

    A linked worktree takes from the main checkout the files that git does not copy, the untracked ones: a
    tracked one belongs to the branch checked out there.
    """
    if not os.path.isfile(path):
        return False
    return top == root or git(["ls-files", "--error-unmatch", "--", path], top, check=False) is None


def find_config(start, root, main):
    """Nearest .claude/review-all.json from the invocation directory up to the repository root, else of `main`."""
    for top in dict.fromkeys((root, main)):
        current = os.path.normpath(os.path.join(top, os.path.relpath(start, root)))
        while True:
            path = os.path.join(current, CONFIG_FILE)
            if usable(path, top, root):
                return path
            if current == top or os.path.dirname(current) == current:
                break
            current = os.path.dirname(current)
    return None


def load_settings(path):
    """Defaults overlaid with the config file; a wrong type is an error, not a silent default."""
    try:
        config = read_json(path, {}) if path else {}
    except ValueError as ex:
        raise PlanError(f"{path} is not valid JSON: {ex}")
    if not isinstance(config, dict):
        raise PlanError(f"{path} must hold a JSON object")
    settings = {}
    for key, default in DEFAULTS.items():
        value = config.get(key, default)
        numeric = isinstance(default, int) and not isinstance(default, bool)
        if type(value) is not type(default) or (numeric and value < 0):
            wanted = "a number ≥ 0" if numeric else type(default).__name__
            raise PlanError(f"{path}: `{key}` must be {wanted}")
        settings[key] = value
    return settings


def checked(settings, key, allowed, warnings):
    if settings[key] not in allowed:
        warnings.append(f"`{key}`: {settings[key]!r} is not one of {'/'.join(allowed)}; "
                        f"using {DEFAULTS[key]!r}")
        settings[key] = DEFAULTS[key]


# --- the diff ----------------------------------------------------------------------------------

def unquote(name):
    """Undo git's C-style quoting of a path; other names only lose the tab git adds after a space."""
    if not (name.startswith('"') and name.rstrip("\t").endswith('"')):
        return name[:-1] if name.endswith("\t") else name
    out, body, i = bytearray(), name.rstrip("\t")[1:-1], 0
    while i < len(body):
        if body[i] != "\\":
            out += body[i].encode("utf-8", "surrogateescape")
            i += 1
        elif body[i + 1] in C_ESCAPES:
            out.append(C_ESCAPES[body[i + 1]])
            i += 2
        else:
            out.append(int(body[i + 1:i + 4], 8))
            i += 4
    return fs_path(bytes(out))


def header_path(kind, rest):
    """Path named by the `diff --…` line itself: the only source for an empty or mode-only change."""
    if kind != "git":
        return unquote(rest)
    if rest.startswith('"'):
        return unquote(rest[rest.rindex(' "') + 1:])[2:]
    # Both halves are the same path here, so the line is `a/P b/P` whatever spaces P holds.
    return rest[(len(rest) + 1) // 2:][2:]


def parse_section(kind, rest, text):
    head, separator, body = text.partition("\n@@")
    path, status, binary = None, "M", "\nGIT binary patch" in head
    for line in head.split("\n")[1:]:
        if line.startswith(("+++ ", "--- ")):
            name = unquote(line[4:])
            if name != "/dev/null" and (line[0] == "+" or path is None):
                path = name[2:]
        elif line.startswith("rename to "):
            path, status = unquote(line[len("rename to "):]), "R"
        elif line.startswith("copy to "):
            path, status = unquote(line[len("copy to "):]), "A"
        elif line.startswith("new file mode"):
            status = "A"
        elif line.startswith("deleted file mode"):
            status = "D"
        elif line.startswith("Binary files "):
            binary = True
    columns = 1 if kind == "git" else 2
    insertions = deletions = 0
    for line in (separator + body).split("\n")[2:] if separator else ():
        mark = line[:columns]
        insertions += "+" in mark
        deletions += "-" in mark
    return {"path": path or header_path(kind, rest), "status": status,
            "insertions": None if binary else insertions, "deletions": None if binary else deletions,
            "bytes": len(text.encode("utf-8", "surrogateescape")), "diff": text}


def parse_diff(text):
    """One record per changed file, in the order of the diff."""
    text = UNMERGED_RE.sub("", text)
    marks = list(SECTION_RE.finditer(text))
    if text.strip() and not marks:
        raise PlanError("the diff has no `diff --git` section")
    records = {}
    last = None
    for index, mark in enumerate(marks):
        end = marks[index + 1].start() if index + 1 < len(marks) else len(text)
        record = parse_section(mark.group(1), mark.group(2), text[mark.start():end])
        path = record["path"]
        if path not in records:
            records[path] = record
        elif last == path:
            # A type change (file → symlink) is a deletion followed by an addition of one path.
            first = records[path]
            first["status"] = "T"
            first["diff"] += record["diff"]
            first["bytes"] += record["bytes"]
            for key in ("insertions", "deletions"):
                known = first[key] is not None and record[key] is not None
                first[key] = first[key] + record[key] if known else None
        else:
            raise PlanError(f"the diff has two separate sections for {path}")
        last = path
    return list(records.values())


def text_of(raw):
    return raw.decode("utf-8", "surrogateescape")


def git_or_fail(args, cwd):
    try:
        return git(args, cwd)
    except RuntimeError as ex:
        raise PlanError(str(ex))


def git_records(diff_args, cwd):
    """Records of `git diff <diff_args>`, checked against git's own list of changed files."""
    options = ["-c", "core.quotePath=false", "-c", "diff.relative=false", "diff"]
    records = parse_diff(text_of(git_or_fail([*options, *DIFF_FLAGS, *diff_args], cwd)))
    names = git_or_fail([*options, "-M", "--name-only", "-z", *diff_args], cwd)
    unmerged = git_or_fail([*options, "--name-only", "-z", "--diff-filter=U", *diff_args], cwd)
    expected = {fs_path(raw) for raw in names.split(b"\0") if raw}
    without_diff = {fs_path(raw) for raw in unmerged.split(b"\0") if raw} - {r["path"] for r in records}
    found = {record["path"] for record in records}
    if found != expected - without_diff:
        odd = sorted(found ^ (expected - without_diff))[:5]
        raise PlanError(f"git lists {len(expected)} changed files, its diff holds {len(found)}: {odd}")
    return records, sorted(without_diff)


def untracked_records(root, skip, max_bytes, exclude, include, exclude_rules, secret_rules, only=None):
    """New files git does not know yet. Content is read only for those that can be reviewed."""
    records, warnings = [], []
    listing = git_or_fail(["ls-files", "--others", "--exclude-standard", "-z"], root)
    for path in sorted(fs_path(raw) for raw in listing.split(b"\0") if raw):
        if skip(path) or (only is not None and path not in only):
            continue
        if path.endswith("/"):
            warnings.append(f"{path} is a nested repository; not reviewed")
            continue
        full = os.path.join(root, path)
        size = os.lstat(full).st_size
        record = {"path": path, "status": "A", "insertions": 0, "deletions": 0, "bytes": size, "diff": None}
        # Same tests as select(), which will give the reason: nothing to read for these.
        generated = selection.first_match(exclude_rules, path) and not selection.match_prefix(include, path)
        unread = (size > max_bytes or selection.match_prefix(exclude, path) or generated
                  or selection.first_match(secret_rules, path))
        if not unread:
            proc = git_no_index(root, path)
            if proc is None:
                warnings.append(f"{path} could not be read; not reviewed")
                continue
            record = {**parse_diff(proc)[0], "path": path, "status": "A"}
        records.append(record)
    return records, warnings


def git_no_index(root, path):
    """`git diff --no-index` exits 1 when files differ, which common.git() would report as a failure."""
    proc = subprocess.run([program_path("git"), "-C", root, "-c", "core.quotePath=false", "diff", "--no-index",
                           *DIFF_FLAGS, "--", os.devnull, path], capture_output=True)
    return text_of(proc.stdout) if proc.returncode in (0, 1) and proc.stdout else None


# --- the target --------------------------------------------------------------------------------

def head_commit(root):
    raw = git(["rev-parse", "--verify", "-q", "HEAD"], root, check=False)
    return raw.decode().strip() if raw else None


def empty_tree(root):
    return git(["hash-object", "-t", "tree", os.devnull], root).decode().strip()


def git_target(root, start, diff_args, label):
    """Where the two sides of `git diff <diff_args>` are: base commit, reviewed commit, content source."""
    cut = diff_args.index("--") if "--" in diff_args else len(diff_args)
    options = [arg for arg in diff_args[:cut] if arg.startswith("-")]
    unknown = sorted(set(options) - set(DIFF_OPTIONS))
    if unknown:
        raise PlanError(f"unsupported git diff option {unknown[0]}; allowed: {', '.join(DIFF_OPTIONS)}")
    operands = [arg for arg in diff_args[:cut] if not arg.startswith("-")]
    listed = git_or_fail(["rev-parse", "--revs-only", *operands], start).decode().split() if operands else []
    for operand in operands:  # git would take it for a path, and the pinned comparison would lose it
        if not git(["rev-parse", "--revs-only", operand], start, check=False):
            raise PlanError(f"{operand} is not a revision; a path goes after its own `--`")
    # git prints `B A ^base` for A...B, `B ^A` for A..B, `A B` for two arguments.
    bases = [rev[1:] for rev in listed if rev.startswith("^")]
    tips = [rev for rev in listed if not rev.startswith("^")]
    head = head_commit(root)
    right = None
    if bases:
        base, right = bases[0], tips[0]
    elif len(tips) >= 2:
        base, right = tips[0], tips[1]
    else:
        base = tips[0] if tips else head
    if "--merge-base" in options and base:
        base = git_or_fail(["merge-base", base, right or "HEAD"], root).decode().strip()
    if right:
        commit = git_or_fail(["rev-parse", f"{right}^{{commit}}"], root).decode().strip()
        tree = {"kind": "commit", "sha": commit}
    else:
        tree = {"kind": "index" if {"--cached", "--staged"} & set(options) else "worktree", "sha": None}
    base = base or empty_tree(root)
    # The same comparison with its base pinned: `finalize.py close` repeats it to see what joined the target.
    pinned = ["--cached"] if tree["kind"] == "index" else []
    pinned += [base] if operands or pinned or "--merge-base" in options else []
    scope = {"diffArgs": [*pinned, *diff_args[cut:]], "start": start} if not right else None
    return {"kind": "git", "label": label, "base": base, "head": right or head, "tree": tree, "scope": scope}


def scope_prefixes(text, root, option):
    """Prefixes of --paths or --exclude, relative to the root however they were spelled; '' is all of it."""
    prefixes = []
    for given in filter(None, (part.strip() for part in text.split(","))):
        try:
            path = os.path.relpath(os.path.join(root, given), root)
            if path.split(os.sep)[0] == ".." and os.path.isabs(given):
                path = os.path.relpath(os.path.realpath(given), root)
        except ValueError:  # another drive on Windows
            path = ".."
        if path.split(os.sep)[0] == "..":
            raise PlanError(f"{option} {given} is outside the repository; prefixes start at its root")
        prefixes.append("" if path == "." else path.replace(os.sep, "/") + "/" * given.endswith(("/", os.sep)))
    return prefixes


def check_scope(root, start, include, diff_args, changed):
    """A mistyped path selects nothing, and an empty review would read as a clean one."""
    tracked = [fs_path(raw) for raw in git_or_fail(["ls-files", "-z"], root).split(b"\0")] if include else []
    for prefix in include:
        if not any(path.startswith(prefix) for path in (*changed, *tracked)):
            raise PlanError(f"--paths {prefix} matches nothing; prefixes start at the repository root, and new files "
                            "need --untracked")
    cut = diff_args.index("--") if "--" in diff_args else len(diff_args)
    for spec in diff_args[cut + 1:]:
        if not (git_or_fail(["ls-files", "--cached", "--others", "--exclude-standard", "--", spec], start)
                or git_or_fail(["diff", "--name-only", *diff_args[:cut], "--", spec], start)):
            raise PlanError(f"the path {spec} matches nothing")


def file_target(root, path, sha):
    if path == "-":
        raw = sys.stdin.buffer.read()
    else:
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except OSError as ex:
            raise PlanError(f"cannot read the diff: {ex}")
    tree, head = {"kind": "none", "sha": None}, f"diff-{sha256_bytes(raw)}"
    if sha:
        resolved = git(["rev-parse", "--verify", "-q", f"{sha}^{{commit}}"], root, check=False)
        if resolved is None:
            raise PlanError(f"--tree {sha} is not a commit of this clone; fetch it, or leave --tree out")
        head = resolved.decode().strip()
        tree = {"kind": "commit", "sha": head}
    target = {"kind": "diff-file", "label": "diff file", "base": None, "head": head, "tree": tree, "scope": None}
    return target, parse_diff(text_of(raw))


def follow_up_target(root, run_dir):
    run_dir = os.path.abspath(run_dir)
    previous = read_json(os.path.join(run_dir, "plan.json"))
    result = read_json(os.path.join(run_dir, "result.json"))
    if not previous or not result:
        raise PlanError(f"{run_dir} is not a finished run (plan.json and result.json are both needed)")
    if not os.path.exists(os.path.join(run_dir, "export.json")):
        raise PlanError(f"{run_dir} has a return its result does not hold: run `collect` and `close` there first")
    if previous["repoRoot"] != root:
        raise PlanError(f"{run_dir} reviewed another checkout: {previous['repoRoot']}")
    base = previous["base"] or previous["tree"]["sha"]
    if not base:
        raise PlanError("the previous run reviewed a diff file without its commit: there is nothing to compare the tree with")
    target = {"kind": "follow-up", "label": f"follow-up of {previous['label']}", "base": base,
              "head": head_commit(root), "tree": {"kind": "worktree", "sha": None}, "scope": previous["scope"]}
    return target, previous, result


# --- slots -------------------------------------------------------------------------------------

def frontmatter(path):
    """Scalar fields of a persona's YAML header."""
    with open(path, encoding="utf-8") as fh:
        text = fh.read()
    match = re.match(r"---\n(.*?)\n---\n", text, re.S)
    pairs = (line.split(":", 1) for line in match.group(1).split("\n") if ":" in line) if match else ()
    return {key.strip(): value.strip() for key, value in pairs}, text


def fill(text, settings, codegraph):
    """Replace the quota and codegraph placeholders of a persona or of the shared rules."""
    for name, key in (("debt", "quotaDebt"), ("suggested", "quotaSuggested"), ("question", "quotaQuestion")):
        cap = settings[key]
        text = text.replace(f"max ${{quota.{name}}} per agent", f"max {cap} per agent" if cap else "no limit")
        text = text.replace(f"${{quota.{name}}}", str(cap) if cap else "no limit")
    return re.sub(r"\$\{codegraphTools\.(\w+)\}", lambda m: codegraph.get(m.group(1), "not available"), text)


def chunks_of(paths, sizes, max_files, max_bytes):
    """Split a slice in git order; a file never spans two chunks."""
    chunks, current, size = [], [], 0
    for path in paths:
        full = max_files and len(current) >= max_files
        if current and (full or (max_bytes and size + sizes[path] > max_bytes)):
            chunks.append(current)
            current, size = [], 0
        current.append(path)
        size += sizes[path]
    return chunks + [current] if current else chunks


def ordered(paths, axis, slice_size):
    if slice_size < MIN_FILES_TO_REORDER:
        return paths
    number = axis[:2]
    return ordering.order_for_agent(paths, str(int(number)) if number.isdigit() else axis)


def stored_findings(path, slot):
    """True when `finalize.py put` already stored a return for this slot."""
    try:
        doc = read_json(path)
    except ValueError:
        return False
    return isinstance(doc, dict) and doc.get("slot") == slot and isinstance(doc.get("findings"), list)


def tree_note(tree):
    """Which copy of the code is under review, and where an agent reads it."""
    if tree["kind"] == "commit":
        return (f"The reviewed code is commit {tree['sha']}: read it with `git show {tree['sha']}:<path>`, the working "
                "tree may differ.")
    return {"worktree": "The reviewed code is the working tree. What is staged or committed is not under review: a "
                        "difference between the index and the working tree is not a finding.",
            "index": "The reviewed code is the index: read it with `git show :<path>`, the working tree may differ.",
            "none": "The reviewed commit is not in this clone: the diff is the only proof of what changed, the working "
                    "tree may differ."}.get(tree["kind"])


def put_command(run_dir, slot):
    """The shell line with which an agent submits its return."""
    return f"python3 {shlex.quote(SCRIPTS_DIR + '/finalize.py')} put --run-dir {shlex.quote(run_dir)} --slot {slot} <<'JSON'"


def rules_note(root, files):
    """Prompt lines naming the project rules that govern `files`: a reviewer does not get them by itself."""
    folders = {""}
    for path in files:
        while path := os.path.dirname(path):
            folders.add(path)
    listing = []
    for folder in (os.path.join(root, folder) for folder in sorted(folders)):
        named = (os.path.join(folder, name) for name in ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md"))
        rules = sorted(glob.glob(os.path.join(glob.escape(folder), ".claude", "rules", "**", "*.md"), recursive=True))
        listing += [f"- {path}" for path in (*filter(os.path.isfile, named), *rules)]
    return ["Project rules for these files. Read the ones you need before you judge a convention or a contract:", "",
            *listing, ""] if listing else []


def axis_prompt(run_dir, root, tree, slot, review_md, packs, dismissed):
    """The whole prompt of one agent: which files to read, in the canonical block order, then `put`."""
    axis = slot["axis"]
    blocks = []
    if review_md:
        blocks.append((review_md, "<review_instructions>: the repository's own rules, highest priority"))
    blocks.append((os.path.join(run_dir, "prompts", f"{axis}.md"), "<persona>: what you look for"))
    blocks.append((os.path.join(run_dir, "prompts", "_shared.md"), "<shared_rules>: severities, quotas, "
                   "evidence rules, output format"))
    blocks += [(os.path.join(SKILL_ROOT, "rules", pack), "<language_rules>") for pack in packs]
    blocks.append((os.path.join(run_dir, "brief.md"), "<project_profile> and, when a gate failed, <gate_results>"))
    if dismissed:
        blocks.append((os.path.join(run_dir, "dismissed.md"), "<previously_dismissed>"))
    blocks.append((os.path.join(run_dir, slot["slice"]), "<diff>: the change you review, complete for your files"))
    listing = "\n".join(f"{n}. {path} — {what}" for n, (path, what) in enumerate(blocks, 1))
    lines = [f"You are reviewer {axis} of a code review. Repository: {root}", "",
             "Read these files completely, in this order. They are your instructions and your input:", "",
             listing, "", *rules_note(root, slot["files"])]
    if slot["chunk"]:
        lines.append(f"This is chunk {slot['chunk']}: review only the files in this diff and do NOT speculate "
                     "about the omitted ones.")
    lines += [tree_note(tree), "Do the work yourself; do not spawn other agents. Change no file.", "",
              "Finish by submitting your findings, `[]` when there are none. The script checks them; when it "
              "rejects the array, correct it and submit again. Its one-line reply is your whole final message.", "",
              put_command(run_dir, slot["slot"]),
              "[ … ]", "JSON", ""]
    return "\n".join(lines)


# --- finding history ---------------------------------------------------------------------------

def decisions(entry):
    """A history entry, then the `wontfix` decisions on the same key at other places."""
    others = entry.get("also")
    return [entry, *(one for one in (others if isinstance(others, list) else ()) if isinstance(one, dict))]


def place(entry):
    """(path, line or None) of a stored `file_line`; older entries hold ranges, or no line."""
    text = str(entry.get("file_line") or "")
    match = PLACE_RE.fullmatch(text)
    return (match.group(1), int(match.group(2))) if match else (text, None)


def dismissed_digest(state, reviewed, verifier_version, root, tree):
    """Lines about findings already decided on, those in reviewed files first, then the most recent."""
    now, picked, contents = now_iso(), [], {}

    def gone(entry):
        """The code it was about is not in the reviewed tree: it says nothing about what is there now."""
        path, line = place(entry)
        if line is None or not entry.get("code_hash") or tree["kind"] == "none":
            return False
        if path not in contents:
            contents[path] = hashing.split_lines(read_content(root, tree, path))
        return hashing.locate(contents[path], line, entry["code_hash"]) is None

    entries = [(key, entry) for key, entry in (state.get("findings") or {}).items() if isinstance(entry, dict)]
    for key, entry in [(key, one) for key, entry in entries for one in decisions(entry)]:
        status = entry.get("status")
        if status in ("wontfix", "rejected") and gone(entry):
            continue
        if status == "wontfix":
            label = "WONTFIX"
        elif status == "snoozed" and str(entry.get("snoozed_until") or "") > now:
            label = f"SNOOZED until {entry['snoozed_until']}"
        elif status == "rejected" and entry.get("verifier_version") == verifier_version:
            label = f"REJECTED score {entry.get('score', '?')}"
        else:
            continue
        where = str(entry.get("file_line") or "no location")
        picked.append((where.rsplit(":", 1)[0] in reviewed, str(entry.get("last_seen_at") or ""),
                       f"[{label}] {key} @ {where} ({entry.get('severity')})"))
    picked.sort(key=lambda item: item[:2], reverse=True)
    return [line for _, _, line in picked[:DIGEST_LIMIT]]


def ignore_output(root):
    """Keep the skill's output out of the reviewed repository's `git status`."""
    path = os.path.join(root, OUTPUT_DIR, ".gitignore")
    if not os.path.exists(path):
        write_atomic(path, "*\n")


def prune(directory, keep, ours):
    """Drop run directories, and checkpoint files of older versions, unused for a week.

    `ours` is off for a configured directory: it may hold files of the project, so only what is
    certainly a run goes. Plans running at the same time prune the same names.
    """
    limit = time.time() - PRUNE_DAYS * 86400
    for name in os.listdir(directory):
        path = os.path.join(directory, name)
        if path in keep:
            continue
        with contextlib.suppress(FileNotFoundError):
            if RUN_DIR_RE.match(name) and os.path.isdir(path):
                marker = os.path.join(path, "plan.json")
                planned = os.path.exists(marker)
                if (planned or ours) and os.path.getmtime(marker if planned else path) < limit:
                    shutil.rmtree(path, ignore_errors=True)
            elif ours and OLD_CHECKPOINT_RE.match(name) and os.path.getmtime(path) < limit:
                os.unlink(path)


# --- main --------------------------------------------------------------------------------------

def resolve_target(args, diff_args, root, start):
    """(target, records, unmerged paths, previous plan, previous result, edited paths)."""
    if args.follow_up:
        target, previous, result = follow_up_target(root, args.follow_up)
        # Files that run could not review, or not as they were at its end, are still to be reviewed.
        edited = {*edited_since(root, previous["snapshot"], unreviewed(previous["own"])), *result["unreviewed"],
                  *joined(previous)}
        records, unmerged = git_records([target["base"]], root)
        if previous["scope"]:  # the target stays the one that was asked for
            target["scope"] = {**previous["scope"], "known": sorted({*previous["scope"]["known"], *edited})}
        else:
            target["scope"] = {"diffArgs": [target["base"]], "start": root,
                               "known": sorted({*edited, *(record["path"] for record in records)})}
        return target, [r for r in records if r["path"] in edited], unmerged, previous, result, edited
    if args.diff_file:
        target, records = file_target(root, args.diff_file, args.tree)
        return target, records, [], None, None, None
    label = " ".join(diff_args) or "unstaged changes"
    if head_commit(root) is None:  # no commit yet: HEAD, the default target, is everything there is
        diff_args = [empty_tree(root) if arg == "HEAD" else arg for arg in diff_args]
    target = git_target(root, start, diff_args, label)
    records, unmerged = git_records(diff_args, start)
    return target, records, unmerged, None, None, None


def select_records(records, scope, settings):
    """(records below the scope's prefixes, their selection by select-files.py)."""
    rules = selection.load_classes(selection.DEFAULT_CLASSES_PATH)
    extra = selection.parse_extra_classes(json.dumps(settings["extraFileClasses"]))
    if scope["include"]:
        records = [record for record in records if selection.match_prefix(scope["include"], record["path"])]
    return records, selection.select(
        records, selection.compile_rule_list(rules["secret"]), scope["exclude"], scope["exempt"],
        selection.compile_rule_list(rules["exclude"]), settings["maxFileDiffBytes"] or sys.maxsize,
        selection.compile_class_rules(rules["classes"]) + selection.compile_class_rules(extra),
        selection.compile_content_signals(rules.get("content_signals", {})))


def joined(plan):
    """Tracked files that became part of the target after it was planned: no agent was given them."""
    scope = plan["scope"]
    if scope is None:  # a commit or a diff file: it cannot change
        return []
    records, _ = git_records(scope["diffArgs"], scope["start"])
    _, selected = select_records(records, scope, plan["settings"])
    return sorted({entry["path"] for entry in selected["reviewable"] if not is_own(entry["path"], plan["own"])}
                  - set(scope["known"]))


def output_locations(settings, root, history_root, config_path):
    """Absolute output paths, and which repo-relative paths are the skill's own files."""
    where = {key: os.path.join(history_root, settings[key]) for key in ("stateFile", "historyFile", "snoozeFile")}
    where |= {key: os.path.join(root, settings[key]) for key in ("checkpointDir", "gateVerdictFile", "outputDir")}
    where = {key: os.path.normpath(path) for key, path in where.items()}

    def from_root(path):
        try:
            return os.path.relpath(path, root).replace(os.sep, "/")
        except ValueError:  # another drive on Windows: the main checkout of a linked worktree
            return path
    relative = {key: from_root(path) for key, path in where.items()}
    dirs = [relative[key] + "/" for key in ("checkpointDir", "outputDir") if relative[key] != "."]
    files = [relative[key] for key in ("stateFile", "historyFile", "snoozeFile", "gateVerdictFile")]
    if config_path:
        files.append(from_root(config_path))
    # A linked history stays a link: writing replaces the file the path names.
    where |= {key: os.path.realpath(where[key]) for key in ("stateFile", "historyFile")}
    return where, {"dirs": dirs, "files": files}


def build(args, diff_args):
    start = os.path.realpath(args.repo)
    raw_root = git(["rev-parse", "--show-toplevel"], start, check=False) if os.path.isdir(start) else None
    if raw_root is None:
        raise PlanError(f"{args.repo} is not in a git repository")
    root = os.path.realpath(fs_path(raw_root.rstrip(b"\n")))
    history_root = state_root(root)
    warnings = []

    config_path = find_config(start, root, history_root)
    settings = load_settings(config_path)
    checked(settings, "verifierModel", MODELS, warnings)
    checked(settings, "verifierEffort", EFFORTS, warnings)
    where, own = output_locations(settings, root, history_root, config_path)
    try:
        selection.parse_extra_classes(json.dumps(settings["extraFileClasses"]))
        codegraph = json.loads(args.codegraph) if args.codegraph else {}
    except ValueError as ex:
        raise PlanError(str(ex))
    if not isinstance(codegraph, dict) or not all(isinstance(v, str) for v in codegraph.values()):
        raise PlanError("--codegraph must be a JSON object: capability → tool name")

    rules = selection.load_classes(selection.DEFAULT_CLASSES_PATH)
    exclude_rules = selection.compile_rule_list(rules["exclude"])
    secret_rules = selection.compile_rule_list(rules["secret"])
    include = scope_prefixes(args.paths, root, "--paths")
    include = [] if "" in include else include
    exclude = scope_prefixes(args.exclude, root, "--exclude")
    if "" in exclude:
        raise PlanError("--exclude names the whole repository")
    max_bytes = settings["maxFileDiffBytes"] or sys.maxsize

    target, records, unmerged, previous, result, edited = resolve_target(args, diff_args, root, start)
    # A follow-up reviews every edit. What the first scope named explicitly stays reviewable in it.
    exempt = previous["paths"] if previous else include
    if args.untracked or args.follow_up:
        extra, notes = untracked_records(root, lambda path: is_own(path, own), max_bytes, exclude, exempt,
                                         exclude_rules, secret_rules, edited)
        records += extra
        warnings += notes
    if unmerged:
        conflict = f"unresolved merge conflict, no diff to review: {', '.join(unmerged)}"
        if not records:
            raise PlanError(conflict)
        warnings.append(conflict)
    changed = [record["path"] for record in records]
    check_scope(root, start, include, diff_args, changed)
    total = len(records)
    scope = {"include": include, "exclude": exclude, "exempt": exempt}
    records, selected = select_records(records, scope, settings)
    reviewable = selected["reviewable"]
    paths = [entry["path"] for entry in reviewable]
    sections = {record["path"]: record["diff"] for record in records if record["path"] in set(paths)}
    sizes = {entry["path"]: entry["bytes"] for entry in reviewable}

    report = {
        "runDir": None, "target": target["label"], "head": target["head"], "base": target["base"],
        "tree": target["tree"]["kind"], "counts": {**selected["counts"], "total": total,
                                                    "outOfScope": total - len(records)},
        "changeTypes": count_by(records, "status"),
        "excluded": {reason: [e["path"] for e in selected["excluded"] if e["reason"] == reason]
                     for reason, count in selected["counts"]["excluded"].items() if count},
        "warnings": warnings,
    }
    if not records and not edited:
        report["warnings"].append(
            "no file changed since the run followed: its verdict stands" if previous
            else f"nothing to review: {total} changed file{'s' * (total > 1)}, none below --paths" if total
            else "nothing to review: the target has no changed file")
        return report

    review_md = next((os.path.join(top, REVIEW_MD) for top in (root, history_root)
                      if usable(os.path.join(top, REVIEW_MD), top, root)), None)
    diff_bytes = "".join(sections[path] for path in paths).encode("utf-8", "surrogateescape")
    key = run_key(SKILL_ROOT, target["head"] or "unborn", diff_bytes,
                  [(REVIEW_MD, review_md), (CONFIG_FILE, config_path)], previous["key"] if previous else None)
    run_dir = os.path.join(where["checkpointDir"], key[:16])
    for name in ("slices", "findings", "verify", "prompts", "spawn"):
        os.makedirs(os.path.join(run_dir, name), exist_ok=True)
    ignore_output(root)
    ignore_output(history_root)
    prune(where["checkpointDir"], {run_dir, previous["runDir"] if previous else None},
          settings["checkpointDir"] == DEFAULTS["checkpointDir"])

    verifier_fields, verifier_text = frontmatter(os.path.join(SKILL_ROOT, "agents", "verifier.md"))
    verifier_version = int(verifier_fields["version"])
    try:
        state = read_json(where["stateFile"], {}) or {}
    except ValueError as ex:
        raise PlanError(f"{where['stateFile']} is not valid JSON: {ex}")
    if not isinstance(state, dict):
        raise PlanError(f"{where['stateFile']} does not hold a finding history")
    digest = dismissed_digest(state, set(paths), verifier_version, root, target["tree"])
    write_atomic(os.path.join(run_dir, "dismissed.md"), "".join(line + "\n" for line in digest))

    slots, skipped, personas = [], [], {}
    agents = spawning.build_agents(reviewable, settings["extraAgents"], settings["skipAgents"])
    for axis, decision in agents.items():
        if decision["spawn"] and not os.path.isfile(os.path.join(SKILL_ROOT, "agents", f"{axis}.md")):
            warnings.append(f"extraAgents: no persona agents/{axis}.md")
            agents[axis] = {"spawn": False, "reason": "no persona file"}
    # A follow-up looks at the fixes with the axes that asked for them. It reads the fixes only, so whatever
    # runs on them, the scope and the axes on record stay those of the run it follows.
    axis_scope = previous.get("axisScope", "full") if previous else "gate" if args.gate else "full"
    if axis_scope == "gate":
        agents, narrowed = gate_axes(agents, settings["gateAgents"], warnings)
        axis_scope = "gate" if previous else narrowed
    pack_rules = [(pattern, selection.compile_glob(pattern), pack) for pattern, pack in rules["rule_packs"].items()]
    packs = spawning.group_by_pack(reviewable, pack_rules) if settings["languageRules"] else {}
    for axis, decision in sorted(agents.items()):
        if not decision["spawn"]:
            skipped.append({"axis": axis, "reason": decision["reason"]})
            continue
        fields, personas[axis] = frontmatter(os.path.join(SKILL_ROOT, "agents", f"{axis}.md"))
        effort = fields.get("effort", DEFAULT_AXIS_EFFORT)
        override = settings["agentEffort"].get(axis)
        if override in EFFORTS:
            effort = override
        elif override is not None:
            warnings.append(f"agentEffort.{axis}: {override!r} is not one of {'/'.join(EFFORTS)}; using {effort}")
        parts = chunks_of(decision["files"], sizes, settings["chunkMaxFiles"], settings["chunkMaxBytes"])
        for number, part in enumerate(parts, 1):
            slot = axis if len(parts) == 1 else f"{axis}.c{number}"
            files = ordered(part, axis, len(decision["files"]))
            slots.append({
                "slot": slot, "axis": axis, "chunk": f"{number} of {len(parts)}" if len(parts) > 1 else None,
                "model": fields.get("model", DEFAULT_AXIS_MODEL), "effort": effort, "files": files,
                "slice": f"slices/{slot}.diff",
                "rulePacks": [pack for pack, members in packs.items() if set(members) & set(files)]})

    write_atomic(os.path.join(run_dir, "prompts", "verifier.md"), fill(verifier_text, settings, codegraph))
    with open(os.path.join(SKILL_ROOT, "agents", "_shared.md"), encoding="utf-8") as fh:
        write_atomic(os.path.join(run_dir, "prompts", "_shared.md"), fill(fh.read(), settings, codegraph))
    for axis, text in personas.items():
        write_atomic(os.path.join(run_dir, "prompts", f"{axis}.md"), fill(text, settings, codegraph))
    for slot in slots:
        write_atomic(os.path.join(run_dir, slot["slice"]), "".join(sections[path] for path in slot["files"]))
        write_atomic(os.path.join(run_dir, "spawn", f"{slot['slot']}.md"),
                     axis_prompt(run_dir, root, target["tree"], slot, review_md, slot["rulePacks"], digest))
        done = stored_findings(os.path.join(run_dir, "findings", f"{slot['slot']}.json"), slot["slot"])
        slot["status"] = "resumed" if done else "spawn"
    # A gate result needs a command run in this session, and `collect` has to run again to take it in.
    # Until `close` has, there is no result: an earlier one must not pass for this review's.
    for leftover in (os.path.join("findings", f"{GATES_SLOT}.json"), "brief.md", "collected.json", "result.json",
                     "export.json"):
        if os.path.exists(os.path.join(run_dir, leftover)):
            os.unlink(os.path.join(run_dir, leftover))

    # A fix that restores the base leaves no diff, and its workspace still has gate commands to run again.
    groups = Workspaces(root).group(sorted({*paths, *edited}) if edited else paths)
    owner = {path: entry["path"] or "." for entry in groups["workspaces"] + groups["skipped"] for path in entry["files"]}
    dropped = {entry["path"]: entry["reason"] for entry in selected["excluded"]}
    write_atomic(os.path.join(run_dir, "files.txt"), "".join(
        f"{r['status']}\t{r['path']}\t{owner.get(r['path'], 'excluded: ' + dropped.get(r['path'], ''))}\n"
        for r in records))
    write_atomic(os.path.join(run_dir, "plan.json"), {
        "version": 1, "createdAt": now_iso(), "key": key, "runDir": run_dir, "repoRoot": root,
        "label": target["label"], "base": target["base"], "head": target["head"], "tree": target["tree"],
        "scope": {**scope, "known": changed, **target["scope"]} if target["scope"] else None,
        "previousRun": previous["runDir"] if previous else None,
        "firstNumber": result["highestNumber"] + 1 if result else 1,
        "settings": settings, "stateFile": where["stateFile"], "historyFile": where["historyFile"],
        "snoozeFile": where["snoozeFile"], "gateVerdictFile": where["gateVerdictFile"], "own": own,
        "paths": exempt, "reviewed": sorted({*paths, *(previous["reviewed"] if previous else ())}),
        "unmerged": unmerged, "notReviewed": sorted({*changed, *unmerged} - set(paths)),
        "verifierVersion": verifier_version, "reviewMd": review_md, "slots": slots, "skippedAxes": skipped,
        "axisScope": axis_scope,
        "axes": previous.get("axes", []) if previous else sorted({slot["axis"] for slot in slots}),
        "contentHashes": content_hashes(root, target["tree"], paths),
        "snapshot": snapshot(root, unreviewed(own)),
    })
    report |= {
        "runDir": run_dir, "stateRoot": history_root, "config": config_path, "axisScope": axis_scope,
        "previousRun": previous["runDir"] if previous else None,
        "reviewMd": review_md_facts(review_md, records), "dismissed": len(digest),
        "workspaces": [{**entry, "files": len(entry["files"])} for entry in groups["workspaces"]],
        "skippedWorkspaces": [{**entry, "files": len(entry["files"])} for entry in groups["skipped"]],
        "slots": [{"slot": s["slot"], "status": s["status"], "model": s["model"], "effort": s["effort"],
                   "files": len(s["files"]), "prompt": f"{run_dir}/spawn/{s['slot']}.md"} for s in slots],
        "skippedAxes": skipped,
    }
    return report


def gate_axes(agents, wanted, warnings):
    """(spawn decisions limited to the axes of `gateAgents`, scope): all axes when the key would leave none."""
    if not wanted:
        return agents, "full"
    unknown = [str(axis) for axis in wanted if not isinstance(axis, str) or axis not in agents]
    if unknown:  # a gate that quietly drops an axis passes on what nobody read
        raise PlanError(f"gateAgents: no such axis: {', '.join(unknown)}")
    spawning_axes = {axis for axis, decision in agents.items() if decision["spawn"]}
    if spawning_axes and not spawning_axes & set(wanted):
        warnings.append("gateAgents: none of its axes has a file to review here; all axes run")
        return agents, "full"
    skip = {"spawn": False, "files": [], "reason": "gateAgents"}
    return {axis: skip if axis in spawning_axes - set(wanted) else decision for axis, decision in agents.items()}, "gate"


def content_hashes(root, tree, paths):
    hashes = {}
    for path in paths:
        content = read_content(root, tree, path)
        hashes[path] = sha256_bytes(content) if content is not None else None
    return hashes


def count_by(records, key):
    counts = {}
    for record in records:
        counts[record[key]] = counts.get(record[key], 0) + 1
    return counts


def review_md_facts(path, records):
    if not path:
        return None
    with open(path, "rb") as fh:
        content = fh.read()
    return {"path": path, "lines": content.count(b"\n"), "bytes": len(content),
            "changedInDiff": any(record["path"] == REVIEW_MD for record in records)}


def main(argv):
    cut = argv.index("--") if "--" in argv else None
    parser = argparse.ArgumentParser(description="Prepare a /review-all run.")
    parser.add_argument("--repo", default=".", help="directory the review was invoked in")
    parser.add_argument("--paths", default="", help="only files below these prefixes (comma-separated)")
    parser.add_argument("--exclude", default="", help="no files below these prefixes (comma-separated)")
    parser.add_argument("--untracked", action="store_true", help="review new, untracked files too")
    parser.add_argument("--gate", action="store_true", help="only the axes of `gateAgents`, when the config names some")
    parser.add_argument("--codegraph", default="", help="JSON object: capability → MCP tool name")
    parser.add_argument("--diff-file", help="read the diff from this file, - for stdin")
    parser.add_argument("--tree", help="with --diff-file: commit holding the reviewed content")
    parser.add_argument("--follow-up", metavar="RUN_DIR", help="review what changed since this run")
    args = parser.parse_args(argv[:cut] if cut is not None else argv)
    try:
        if sum((cut is not None, bool(args.diff_file), bool(args.follow_up))) != 1:
            raise PlanError("give exactly one target: -- <git diff arguments>, --diff-file or --follow-up")
        if args.tree and not args.diff_file:
            raise PlanError("--tree only goes with --diff-file")
        report = build(args, argv[cut + 1:] if cut is not None else [])
    except PlanError as ex:
        print(f"plan: {ex}", file=sys.stderr)
        return 2
    print(json.dumps(report, separators=(",", ":")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
