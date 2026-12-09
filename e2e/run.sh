#!/usr/bin/env bash
# End-to-end: real Claude sessions with only the plugin loaded, through ../try-plugin. Uses your Claude usage.
#   e2e/run.sh                 every scenario, once
#   e2e/run.sh remember block  only these
#   RUNS=3 e2e/run.sh          each of them three times
# Each scenario is a fresh git project in a temp folder and two separate sessions: teach, then check.
# The transcripts stay in the temp folder it names.
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
# A session that starts this one must not leak in.
for name in $(env | sed -n 's/^\(CLAUDE[A-Z_]*\)=.*/\1/p'); do
  case "$name" in CLAUDE_CODE_OAUTH_TOKEN | CLAUDE_CONFIG_DIR) ;; *) unset "$name" ;; esac
done
exec python3 "$here/scenarios.py" "$@"
