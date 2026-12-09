#!/usr/bin/env bash
# A reader who wasn't there: a small model gets only the rule files the plugin wrote in an end-to-end run, and has
# to tell what was agreed and what follows from it. For development only: it calls `claude -p`, the plugin never does.
#   e2e/judge.sh                  the newest end-to-end run
#   e2e/judge.sh <folder>...      these runs (the "Transcripts" folder that run.sh names), or single projects in one
#   JUDGE_MODEL=sonnet e2e/judge.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
for name in $(env | sed -n 's/^\(CLAUDE[A-Z_]*\)=.*/\1/p'); do
  case "$name" in CLAUDE_CODE_OAUTH_TOKEN | CLAUDE_CONFIG_DIR) ;; *) unset "$name" ;; esac
done
exec python3 "$here/judge.py" "$@"
