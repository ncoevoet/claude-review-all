"""common.py — helpers shared by the review-all run scripts.

Imported, never executed: workspaces.py, rules-cache.py, checkpoint.py, plan.py, finalize.py.
"""

import datetime
import functools
import hashlib
import importlib.util
import json
import os
import subprocess
import tempfile
import time

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(SCRIPTS_DIR)
REPLACE_ATTEMPTS = 50
REPLACE_PAUSE_SECONDS = 0.02
# What the skill writes next to the reviewed code. Older versions wrote it below the invocation directory.
OWN_PARTS = (".claude/review-all.json", ".claude/review-all/", ".claude/cache/", ".claude/reports/")


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    with open(path, "rb") as fh:
        return sha256_bytes(fh.read())


def replace_file(source, target):
    """os.replace(), tried again while Windows refuses it because another process has the target open."""
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if os.name != "nt" or attempt == REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(REPLACE_PAUSE_SECONDS)


@functools.cache
def program_path(name):
    """The program on PATH. Windows, given a bare name, first looks in the current directory, the reviewed
    repository, and in System32, where bash is WSL's launcher; shutil.which() there does the first too."""
    if os.name != "nt":
        return name
    for folder in filter(os.path.isabs, os.environ.get("PATH", "").split(os.pathsep)):
        path = os.path.join(folder, name + ".exe")
        if os.path.basename(os.path.normpath(folder)).lower() != "system32" and os.path.isfile(path):
            return path
    raise FileNotFoundError(f"{name}.exe is not on PATH")


def write_atomic(path, content):
    """Write text, or any JSON-serialisable object, through a rename in the same directory."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    text = content if isinstance(content, str) else json.dumps(content, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".review-all.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as fh:
            fh.write(text)
        replace_file(tmp, path)
    except BaseException:
        os.unlink(tmp)
        raise


def load_sibling(filename):
    """Import a script of this directory by file name; the hyphens rule out a plain import."""
    path = os.path.join(SCRIPTS_DIR, filename)
    name = "_review_all_" + filename.replace("-", "_").removesuffix(".py")
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def git(args, cwd, check=True):
    """Run git in `cwd` and return its stdout as bytes; None when it fails and `check` is off."""
    proc = subprocess.run([program_path("git"), "-C", cwd, *args], capture_output=True)
    if proc.returncode != 0:
        if check:
            message = proc.stderr.decode("utf-8", "replace").strip()
            raise RuntimeError(f"git {' '.join(args[:3])}: {message}")
        return None
    return proc.stdout


def fs_path(raw):
    """Path bytes from git as a str that round-trips to the same file name."""
    return raw.decode("utf-8", "surrogateescape")


def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def read_json(path, default=None):
    """Parsed JSON file; `default` when it does not exist. A corrupt file raises ValueError."""
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as fh:
            return json.load(fh)
    except FileNotFoundError:
        return default


def state_root(repo_root):
    """Checkout holding the finding history: the main one when `repo_root` is a linked worktree."""
    raw = git(["rev-parse", "--git-common-dir"], repo_root, check=False)
    if raw is None:
        return repo_root
    common = os.path.realpath(os.path.join(repo_root, fs_path(raw.rstrip(b"\n"))))
    return os.path.dirname(common) if os.path.basename(common) == ".git" else repo_root


def file_digest(root, path):
    """sha256 of a working-tree file (of the target path for a symlink); None when there is no such file."""
    full = os.path.join(root, path)
    if os.path.islink(full):
        return sha256_bytes(os.fsencode(os.readlink(full)))
    try:
        return sha256_file(full) if os.path.isfile(full) else None
    except OSError:
        return None


def snapshot(root, ignored=lambda path: False):
    """The working tree as it is now: HEAD plus a digest of every file that differs from it."""
    head = git(["rev-parse", "--verify", "-q", "HEAD"], root, check=False)
    raw = git(["status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all"], root)
    paths = [fs_path(entry[3:]) for entry in raw.split(b"\0") if entry]
    return {"head": head.decode().strip() if head else None,
            "dirty": {path: file_digest(root, path) for path in paths
                      if not path.endswith("/") and not ignored(path)}}


def edited_since(root, before, ignored=lambda path: False):
    """Paths whose working-tree content differs from what `before` (a snapshot) recorded."""
    after = snapshot(root, ignored)
    candidates = set(before["dirty"]) | set(after["dirty"])
    if before["head"] != after["head"] and before["head"] and after["head"]:
        moved = git(["diff", "--name-only", "--no-renames", "-z", before["head"], after["head"]], root)
        candidates |= {fs_path(raw) for raw in moved.split(b"\0") if raw}
    edited = []
    for path in sorted(candidates):
        if ignored(path):
            continue
        if path in before["dirty"]:
            old = before["dirty"][path]
        elif before["head"] == after["head"]:
            edited.append(path)
            continue
        else:
            blob = git(["show", f"{before['head']}:{path}"], root, check=False)
            old = sha256_bytes(blob) if blob is not None else None
        if file_digest(root, path) != old:
            edited.append(path)
    return edited


def read_content(root, tree, path):
    """Bytes of `path` in the reviewed tree; None when it does not exist there."""
    kind = tree["kind"]
    if kind == "worktree":
        full = os.path.join(root, path)
        if os.path.islink(full) or not os.path.isfile(full):
            return None
        with open(full, "rb") as fh:
            return fh.read()
    if kind == "none":
        return None
    prefix = "" if kind == "index" else tree["sha"]
    return git(["show", f"{prefix}:{path}"], root, check=False)


def is_own(path, own):
    """True for the skill's own output, in the repository root or below any directory."""
    return (path in own["files"] or path.startswith(tuple(own["dirs"]))
            or any("/" + part in "/" + path for part in OWN_PARTS))


def unreviewed(own):
    """Predicate for the files no review looks at: the skill's own output and secret paths."""
    selection = load_sibling("select-files.py")
    rules = selection.compile_rule_list(selection.load_classes(selection.DEFAULT_CLASSES_PATH)["secret"])
    return lambda path: is_own(path, own) or selection.first_match(rules, path) is not None
