"""common.py — helpers shared by the review-all run scripts.

Imported, never executed: workspaces.py, rules-cache.py, plan.py, finalize.py.
"""

import hashlib
import importlib.util
import json
import os
import subprocess
import tempfile

SCRIPTS_DIR = os.path.dirname(os.path.abspath(__file__))
SKILL_ROOT = os.path.dirname(SCRIPTS_DIR)


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    with open(path, "rb") as fh:
        return sha256_bytes(fh.read())


def write_atomic(path, content):
    """Write text, or any JSON-serialisable object, through a rename in the same directory."""
    directory = os.path.dirname(os.path.abspath(path))
    os.makedirs(directory, exist_ok=True)
    text = content if isinstance(content, str) else json.dumps(content, indent=2) + "\n"
    fd, tmp = tempfile.mkstemp(prefix=".review-all.", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", errors="surrogateescape", newline="") as fh:
            fh.write(text)
        os.replace(tmp, path)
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
    proc = subprocess.run(["git", "-C", cwd, *args], capture_output=True)
    if proc.returncode != 0:
        if check:
            message = proc.stderr.decode("utf-8", "replace").strip()
            raise RuntimeError(f"git {' '.join(args[:3])}: {message}")
        return None
    return proc.stdout
