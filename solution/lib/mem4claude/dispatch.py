"""Run one hook: JSON on stdin, the event's handler, JSON on stdout. Never fails a session."""
import importlib
import json
import os
import sys

from . import receipt
from .redact import env_values, redact
from .store import Store, find_root

HANDLERS = {"SessionStart": "session_start", "UserPromptSubmit": "user_prompt",
            "PreToolUse": "pre_tool", "PostToolUse": "post_tool", "PostToolUseFailure": "post_failure", "Stop": "stop"}


def context(event, text):
    """The hook answer that adds text to Claude's context."""
    return {"hookSpecificOutput": {"hookEventName": event, "additionalContext": text}}


def _pending_receipts(store):
    lines = []
    for outcome, rule_id in store.take_receipts():
        if outcome in ("saved", "replaced"):
            rule = store.get(rule_id)
            line = rule and receipt.saved(rule, outcome == "replaced")
        else:
            rule = store.archived(rule_id)
            line = rule and receipt.archived(rule, outcome)
        if line:
            lines.append(line)
    return lines


def _redact(out, known):
    """A rule file edited by hand may hold a secret: don't repeat it."""
    for part in (out, out.get("hookSpecificOutput", {})):
        for key in ("systemMessage", "reason", "additionalContext", "permissionDecisionReason"):
            if part.get(key):
                part[key] = redact(part[key], known)


def run(event, stdin=None, stdout=None):
    try:
        payload = json.loads((stdin or sys.stdin.buffer).read())
        # Not payload["cwd"] first: it moves when Claude changes folder, the project doesn't.
        payload["project_root"] = str(find_root(os.environ.get("CLAUDE_PROJECT_DIR") or payload.get("cwd")))
        handler = importlib.import_module(f"{__package__}.events.{HANDLERS[event]}")
        try:
            out = dict(handler.handle(payload) or {})
        except Exception:
            out = {}
        lines = _pending_receipts(Store(payload["project_root"]))
        if out.get("systemMessage"):
            lines.append(out["systemMessage"])
        if lines:
            out["systemMessage"] = "\n".join(lines)
        if out:
            _redact(out, env_values(payload["project_root"]))
            # ASCII-only JSON: safe whatever the terminal's encoding is.
            (stdout or sys.stdout).write(json.dumps(out))
    except Exception:
        pass
    return 0
