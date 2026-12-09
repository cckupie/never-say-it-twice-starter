#!/usr/bin/env bash
# How well agreements are noticed, per layer and model: one real session per message of corpus.py. Uses your Claude usage.
#   e2e/measure.sh                         layer 1 alone and layers 1+2, on haiku and sonnet
#   MODELS=haiku SETUPS=1,2 e2e/measure.sh
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
for name in $(env | sed -n 's/^\(CLAUDE[A-Z_]*\)=.*/\1/p'); do
  case "$name" in CLAUDE_CODE_OAUTH_TOKEN | CLAUDE_CONFIG_DIR) ;; *) unset "$name" ;; esac
done
exec python3 "$here/corpus.py" "$@"
