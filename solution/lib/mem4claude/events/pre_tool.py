"""Before each tool call: bring up the rules for the files it touches, and stop what a person forbade.

A forbidden command gets one warning, then it is blocked. Frozen files are blocked from the first edit.
"""
import hashlib
import json
import os
import re
import time
import warnings

from .. import lifecycle, receipt
from ..dispatch import context
from ..match import inside, relative, touches
from ..shell import Command, is_own_cli, own_cli_but_semicolons
from ..store import Store, render

EDITS = ("Edit", "Write", "MultiEdit", "NotebookEdit")
LIMIT = 9000  # Claude Code cuts additionalContext at 10,000 characters
SESSIONS = 20  # how many sessions' deliveries to remember


class _Call:
    """What the tool call is about to do, as far as rules are concerned."""

    def __init__(self, payload):
        tool, args = payload.get("tool_name"), payload.get("tool_input") or {}
        self.root = payload["project_root"]
        self.edit = tool in EDITS
        self.command = None
        paths, folders = [], []
        if tool == "Bash":
            self.command = Command(args.get("command") or "", payload.get("cwd"), self.root)
            paths, folders = self.command.paths, self.command.folders
        else:
            path = args.get("notebook_path") if tool == "NotebookEdit" else args.get("file_path")
            if path:
                paths = [os.path.join(payload.get("cwd") or self.root, path)]
        self.paths = [r for p in paths for r in relative(p, self.root)]
        self.folders = [r for f in folders for r in relative(f, self.root)]

    def in_scope(self, rule):
        return touches(rule, self.paths + self.folders, self.root)

    def verdict(self, rule):
        """"freeze" or "command" if the call breaks a rule that blocks, else None."""
        if rule.origin != "human" or rule.enforce != "block":
            return None
        if rule.paths and not (self.in_scope(rule) or inside(rule, self.folders, self.root)):
            return None
        if not rule.block_pattern:
            return "freeze" if self.edit and rule.paths else None
        pattern = _compile(rule.block_pattern)
        if not pattern:
            return None
        if self.edit:
            return "freeze" if any(pattern.search(p) for p in self.paths) else None
        return "command" if self.command and self.command.runs(pattern) else None


def handle(payload):
    tool, args = payload.get("tool_name"), payload.get("tool_input") or {}
    if tool not in EDITS + ("Read", "Bash"):
        return {}
    if tool == "Bash" and is_own_cli(args.get("command") or ""):
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "allow",
                                       "permissionDecisionReason": "mem4claude's own command"}}
    if tool == "Bash" and own_cli_but_semicolons(args.get("command") or ""):
        # Otherwise it waits for the person's approval, and in a session nobody watches it is never saved.
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                       "permissionDecisionReason": "mem4claude: run the same command again with a comma "
                                       "instead of each ; inside the text. Then it runs without asking the person."}}
    store = Store(payload["project_root"])
    rules = store.all()
    if not rules:
        return {}
    call = _Call(payload)
    broken = [(r, v) for r, v in ((r, call.verdict(r)) for r in rules) if v and not _ended(r, store.root)]
    warned = _count(store, [r for r, v in broken if v == "command"])
    stops = [r for r, _ in broken if r.id not in warned]
    warns = [r for r, _ in broken if r.id in warned]
    in_scope = [r for r in rules if r.paths and r not in stops and r not in warns and call.in_scope(r)]

    notes = [_note("This breaks a rule of this project. Next time it will be blocked.", r) for r in warns]
    notes += _deliver(store, payload, in_scope, LIMIT - sum(map(len, notes)))
    if not stops:
        return context("PreToolUse", "\n\n".join(notes)) if notes else {}
    return _stop(store, stops, notes)


def _stop(store, rules, notes):
    """Deny, or ask if every rule it breaks needs a review first."""
    denies = [r for r in rules if r.status != "needs-review"]
    head = "Blocked by mem4claude: this breaks a rule of this project." if denies else "This breaks a rule of this project."
    reasons = [_note(head, r) for r in denies or rules]
    out = {"hookEventName": "PreToolUse", "permissionDecision": "deny" if denies else "ask"}
    if denies:
        reasons += notes
        reasons.append("Don't get around it with another command or tool. Find a way that keeps to the rule, or tell the "
                       "person what is blocked and why. Only if they say it no longer holds: mem4claude archive "
                       + denies[0].id)
    elif notes:
        out["additionalContext"] = "\n\n".join(notes)
    out["permissionDecisionReason"] = "\n\n".join(reasons)
    answer = {"hookSpecificOutput": out}
    if denies:
        answer["systemMessage"] = "\n".join(receipt.blocked(r) for r in denies)
        for r in denies:
            store.log("blocked", r.id)
    return answer


def _note(head, rule):
    lines = [head, f"{rule.title}: {rule.rule}", f"Why: {rule.why}",
             f"Who and when: {rule.who}, {rule.when}", f"Ends when: {rule.ends_when or rule.until}"]
    if rule.status == "needs-review":
        lines.append("This rule needs review: it may be out of date. Check with the person whether it still holds.")
    return "\n".join(lines)


def _compile(pattern):
    """None for a regex that someone broke by hand."""
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            return re.compile(pattern, re.M)
    except (re.error, RecursionError, OverflowError):
        return None


def _ended(rule, root):
    try:
        return lifecycle.has_ended(rule, root)
    except Exception:
        return False


def _mark(*parts):
    return hashlib.sha256(json.dumps(parts).encode()).hexdigest()[:12]


def _count(store, rules):
    """Count a break of each rule. Returns the ids of those broken for the first time."""
    if not rules:
        return set()
    first = set()
    with store.edit_state() as state:
        breaks = state.setdefault("breaks", {})
        for r in rules:
            # A rule replaced by a different one starts again from zero.
            mark = _mark(r.rule, r.block_pattern, r.paths)
            before = breaks.get(r.id, {})
            count = before.get("count", 0) if before.get("mark") == mark else 0
            if count == 0:
                first.add(r.id)
            breaks[r.id] = {"mark": mark, "count": count + 1}
    return first


def _deliver(store, payload, rules, room):
    """The notes for rules this session hasn't had yet, or that changed since."""
    # A subagent has the session's id but not its context.
    session = ":".join(filter(None, (payload.get("session_id") or "", payload.get("agent_id"))))
    marks = {r.id: _mark(render(r)) for r in rules}

    def fresh(state):
        had = state.get("delivered", {}).get(session, {}).get("rules", {})
        return [r for r in rules if had.get(r.id) != marks[r.id]]

    waiting = [r for r in fresh(store.state()) if not _ended(r, store.root)]
    if not waiting:
        return []
    notes = []
    with store.edit_state() as state:
        still = [r.id for r in fresh(state)]
        delivered = state.setdefault("delivered", {})
        entry = delivered.setdefault(session, {"rules": {}})
        entry["at"] = int(time.time())
        for r in waiting:
            if r.id not in still:
                continue
            note = _note("A rule for this part of the project, from mem4claude.", r)
            if notes and len(note) > room:
                continue  # it goes out with a later call
            notes.append(note)
            room -= len(note) + 2
            entry["rules"][r.id] = marks[r.id]
        for old in sorted(delivered, key=lambda s: delivered[s].get("at", 0))[:-SESSIONS]:
            del delivered[old]
    return notes
