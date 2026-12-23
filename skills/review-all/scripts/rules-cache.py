#!/usr/bin/env python3
"""rules-cache.py — the cache of LLM-extracted project rules.

The entry records a hash of every file the rules were extracted from, so it stays
valid until one of THOSE files changes. (Schema v2 hashed every CLAUDE.md of the
repository although only the root rules are stored: in a large monorepo an edit in
any module emptied the cache, and it practically never hit.)

  rules-cache.py check --root R
      -> {"cache": {"status": "HIT"|"MISS", "reason"}, "cachedProfile": {...}|null}
  rules-cache.py write --root R --source CLAUDE.md [--source docs/rules.md ...]   < rules text

A HIT needs all of: readable JSON, schemaVersion 3, every recorded source present
with the same hash, no root CLAUDE.md / CLAUDE.local.md missing from the record,
and an entry of at most 7 days. MISS reasons: no-cache, unreadable, schema,
source-changed, expired.

`write` always records the root CLAUDE.md and CLAUDE.local.md when they exist,
listed or not: leaving one out would make every later check a MISS. A source outside
the repository is recorded under its absolute path. ~/.claude/CLAUDE.md is user
memory, not project conventions: do not pass it.

Exit 0 on success (a MISS included). Exit 2 on bad arguments or a missing source.
"""

import argparse
import datetime
import json
import os
import sys
import time

from common import sha256_file, write_atomic

SCHEMA_VERSION = 3
MAX_AGE_SECONDS = 7 * 24 * 3600
CACHE_FILE = os.path.join(".claude", "cache", "review-all-profile.json")
ROOT_SOURCES = ("CLAUDE.md", "CLAUDE.local.md")


def cache_path(root):
    return os.path.join(root, CACHE_FILE)


def root_sources(root):
    return [name for name in ROOT_SOURCES if os.path.isfile(os.path.join(root, name))]


def source_key(root, source):
    absolute = os.path.normpath(os.path.join(root, os.path.expanduser(source)))
    try:
        relative = os.path.relpath(absolute, root)
    except ValueError:  # another drive on Windows
        return absolute
    return absolute if relative == ".." or relative.startswith(".." + os.sep) else relative.replace(os.sep, "/")


def source_unchanged(root, key, digest):
    try:
        return sha256_file(os.path.join(root, key)) == digest
    except OSError:
        return False


def check(root):
    """Return (reason, profile); reason is None on a HIT."""
    path = cache_path(root)
    if not os.path.isfile(path):
        return "no-cache", None
    try:
        with open(path, encoding="utf-8") as fh:
            profile = json.load(fh)
    except (OSError, ValueError):
        return "unreadable", None
    if not isinstance(profile, dict) or profile.get("schemaVersion") != SCHEMA_VERSION:
        return "schema", None
    sources, rules = profile.get("sources"), profile.get("rules")
    if not isinstance(sources, dict) or not isinstance(rules, dict) or not isinstance(rules.get("global"), str):
        return "schema", None
    if any(name not in sources for name in root_sources(root)):
        return "source-changed", None
    if not all(source_unchanged(root, key, digest) for key, digest in sources.items()):
        return "source-changed", None
    if time.time() - os.path.getmtime(path) > MAX_AGE_SECONDS:
        return "expired", None
    return None, profile


def cmd_check(args):
    reason, profile = check(args.root)
    status = "MISS" if reason else "HIT"
    print(json.dumps({"cache": {"status": status, "reason": reason}, "cachedProfile": profile},
                     separators=(",", ":")))
    return 0


def cmd_write(args):
    rules = sys.stdin.buffer.read().decode("utf-8", "surrogateescape")  # not the code page Windows gives stdin
    if not rules.strip():
        print("rules-cache: empty rules text on stdin", file=sys.stderr)
        return 2
    sources = {}
    for source in [*args.source, *root_sources(args.root)]:
        key = source_key(args.root, source)
        try:
            sources[key] = sha256_file(os.path.join(args.root, key))
        except OSError as ex:
            print(f"rules-cache: cannot read source {source}: {ex.strerror}", file=sys.stderr)
            return 2
    created = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    write_atomic(cache_path(args.root), {
        "schemaVersion": SCHEMA_VERSION, "createdAt": created,
        "rules": {"global": rules}, "sources": dict(sorted(sources.items()))})
    print(f"rules-cache: saved {len(rules)} characters from {len(sources)} source(s): {', '.join(sorted(sources))}")
    return 0


def main():
    parser = argparse.ArgumentParser(description="Cache of extracted project rules.")
    commands = parser.add_subparsers(dest="command", required=True)
    check_parser = commands.add_parser("check", help="report HIT or MISS")
    check_parser.set_defaults(func=cmd_check)
    write_parser = commands.add_parser("write", help="store the rules text read on stdin")
    write_parser.add_argument("--source", action="append", default=[], help="file the rules came from")
    write_parser.set_defaults(func=cmd_write)
    for sub in (check_parser, write_parser):
        sub.add_argument("--root", required=True, help="repository root")
    args = parser.parse_args()
    args.root = os.path.realpath(args.root)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
