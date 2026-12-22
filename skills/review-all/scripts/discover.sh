#!/usr/bin/env bash
# discover.sh — Phase 0.0 one-call project discovery.
# Composes preflight.sh + workspaces.py (detect-toolchain.sh + test-pattern-probe.sh)
# + rules-cache.py, so Phase 0 costs exactly one tool round trip on every run
# regardless of cache state. Toolchain data is always probed fresh — only the
# LLM-extracted global rules (step 0.5) are ever cached.
#
# Usage: discover.sh [DIR]      DIR defaults to the current directory
#
# Emits one JSON object:
# {
#   "schemaVersion": 3,
#   "available": {"git":true,...},            // preflight.sh output, verbatim
#   "repoRoot": "/abs/checkout",              // git toplevel (DIR itself outside a repo)
#   "stateRoot": "/abs/main-checkout",        // where state.json/history.jsonl live; see below
#   "workspace": "apps/web",                  // workspace owning DIR, relative to repoRoot;
#                                             // "." = the root, "" = no gate command found
#   "toolchain": {"ecosystem":...,"test":...},// detect-toolchain.sh output for that workspace
#   "testPattern": {"pattern":...},           // test-pattern-probe.sh output for that workspace
#   "codegraphIndex": true|false,             // .codegraph/ directory present
#   "cacheFile": "/abs/.claude/cache/review-all-profile.json",
#   "cache": {"status":"HIT"|"MISS","reason":null|"no-cache|unreadable|schema|source-changed|expired"},
#   "cachedProfile": {...}|null               // profile file contents iff HIT
# }
#
# The workspace is detected from DIR *before* moving to the toplevel: in a monorepo
# the root manifest describes another project than the one being worked on. It is the
# best guess while the changed files are unknown; step 0.8 resolves them for real.
#
# stateRoot is the main checkout when DIR is in a linked worktree, so the finding
# history survives `git worktree remove`. A submodule, a worktree of a bare repo and
# a non-git directory keep it in repoRoot.
#
# Without python3 the toolchain is probed at the root and the cache always MISSes.
#
# Exit codes: 0 normal, 2 git binary missing (preflight abort contract).

set -u

SCHEMA_VERSION=3
SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)

cd "${1:-.}" || exit 1

preflight_json=$(bash "$SCRIPT_DIR/preflight.sh")
preflight_rc=$?
if [[ $preflight_rc -eq 2 ]]; then
  printf '{"schemaVersion":%s,"available":%s,"error":"git missing"}\n' \
    "$SCHEMA_VERSION" "$preflight_json"
  exit 2
fi

json_str() {
  local s=${1//\\/\\\\}
  printf '"%s"' "${s//\"/\\\"}"
}

invocation_dir=$(pwd -P)
repo_root=$invocation_dir
state_root=$invocation_dir
# Operate from the repo toplevel so subdir and worktree invocations agree on
# paths and on the .claude/cache location. Outside a git repo, stay in cwd —
# the skill fails later at diff resolution with its own clear error.
if top=$(git rev-parse --show-toplevel 2>/dev/null) && [[ -n $top ]]; then
  common_dir=$(cd "$(git rev-parse --git-common-dir)" 2>/dev/null && pwd -P)
  cd "$top" || exit 1
  repo_root=$(pwd -P)
  state_root=$repo_root
  [[ ${common_dir##*/} == .git ]] && state_root=${common_dir%/.git}
fi

codegraph=false
[[ -d .codegraph ]] && codegraph=true

CACHE_FILE="$repo_root/.claude/cache/review-all-profile.json"

# Both helpers print one JSON object; its members are spliced into the output.
workspace_json=""
cache_json=""
if command -v python3 >/dev/null 2>&1; then
  workspace_json=$(python3 "$SCRIPT_DIR/workspaces.py" --root "$repo_root" --dir "$invocation_dir") || workspace_json=""
  cache_json=$(python3 "$SCRIPT_DIR/rules-cache.py" check --root "$repo_root") || cache_json=""
fi
if [[ -z $workspace_json ]]; then
  workspace_json="{\"workspace\":\".\",\"toolchain\":$(bash "$SCRIPT_DIR/detect-toolchain.sh" "$PWD"),\"testPattern\":$(bash "$SCRIPT_DIR/test-pattern-probe.sh" "$PWD")}"
fi
if [[ -z $cache_json ]]; then
  reason=no-cache
  [[ -f $CACHE_FILE ]] && reason=unreadable
  cache_json="{\"cache\":{\"status\":\"MISS\",\"reason\":\"$reason\"},\"cachedProfile\":null}"
fi
workspace_members=${workspace_json#\{}
cache_members=${cache_json#\{}

printf '{"schemaVersion":%s,"available":%s,"repoRoot":%s,"stateRoot":%s,%s,"codegraphIndex":%s,"cacheFile":%s,%s}\n' \
  "$SCHEMA_VERSION" "$preflight_json" "$(json_str "$repo_root")" "$(json_str "$state_root")" \
  "${workspace_members%\}}" "$codegraph" "$(json_str "$CACHE_FILE")" "${cache_members%\}}"
