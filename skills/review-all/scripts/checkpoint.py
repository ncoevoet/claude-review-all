"""checkpoint.py — the key that says two reviews are the same review.

Imported, never executed: plan.py names a run directory after `run_key()`, so an interrupted
review resumes by finding that directory again. Every slot whose findings are already in it
is not spawned a second time. Observed cost of one review run twice without this: ~285K output
+ 14.3M cache-read tokens, to reach the same conclusions.

Reuse is only safe when the next run reviews *exactly* the same thing with *exactly* the same
reviewer definitions, so the key is broad:

  runKey = sha256(
      "review-all-checkpoint-v1"
    + skillFingerprint   # sha256 manifest of SKILL.md, agents/*.md, rules/*.md, file-classes.json
    + headSha            # reviewed commit
    + diffHash           # sha256 of the exact diff the agents receive
    + promptInputsHash   # sha256 manifest of REVIEW.md + the config file
  )

Any of: a new commit, an edited working tree, a narrowed `--paths` scope, an edited agent
persona, an edited REVIEW.md or config → different key → another run directory. There is no
partial reuse and no "close enough" match. `promptInputsHash` is in the key because REVIEW.md
and the config shape every agent prompt and can change without touching HEAD or the diff.

`skillFingerprint` is derived from file contents rather than a hand-maintained version constant:
a constant that must be bumped by hand is a constant that will not be.
"""

import os

from common import sha256_bytes, sha256_file

KEY_PREFIX = "review-all-checkpoint-v1"
# Files whose content defines what a reviewer axis does or which files it receives. An edit to
# any of them can change that axis's findings, so it must change the key.
SKILL_FILES = ("SKILL.md", "scripts/file-classes.json")
SKILL_DIRS = ("agents", "rules")


def manifest_hash(entries):
    """Hash a sorted "<name> <sha256>" manifest — not concatenated contents.

    A manifest makes renames and added empty files change the hash, which a
    concatenation would silently absorb.
    """
    lines = "".join(f"{name} {digest}\n" for name, digest in sorted(entries))
    return sha256_bytes(lines.encode())


def skill_fingerprint(skill_root):
    entries = []
    for name in SKILL_FILES:
        path = os.path.join(skill_root, name)
        if os.path.isfile(path):
            entries.append((name, sha256_file(path)))
    for subdir in SKILL_DIRS:
        directory = os.path.join(skill_root, subdir)
        if not os.path.isdir(directory):
            continue
        for entry in os.listdir(directory):
            path = os.path.join(directory, entry)
            if entry.endswith(".md") and os.path.isfile(path):
                entries.append((f"{subdir}/{entry}", sha256_file(path)))
    return manifest_hash(entries)


def prompt_inputs_hash(prompt_inputs):
    return manifest_hash([(name, sha256_file(path))
                          for name, path in prompt_inputs if path and os.path.isfile(path)])


def run_key(skill_root, head, diff_bytes, prompt_inputs, previous_key=None):
    """Key of one review. `prompt_inputs` is [(name, resolved path)] for REVIEW.md and the config.

    `previous_key` belongs to a follow-up review: it must never share a run directory with a
    first review that happens to cover the same bytes, because its finding numbers continue.
    """
    parts = [KEY_PREFIX, skill_fingerprint(skill_root), head,
             sha256_bytes(diff_bytes), prompt_inputs_hash(prompt_inputs)]
    if previous_key:
        parts.append(previous_key)
    return sha256_bytes("\n".join(parts).encode())
