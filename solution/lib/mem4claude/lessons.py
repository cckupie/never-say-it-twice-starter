"""Learn from what went wrong: spot a command that worked after a related one failed.

This only spots candidates, with no model call; Claude judges whether it is a lesson. What is kept
between hooks comes from attempts.py, which lets no value through: see there before storing more.

In state.json, under "lessons":
  sessions: per session, the commands that failed and are still unsolved, and what was already said
  past:     commands that failed in some session, and what worked instead
"""
import os
import re
import subprocess
import time

from . import attempts, turns
from .dispatch import context
from .redact import env_values, redact
from .store import Store

DAY = 86400
FRESH = 3600  # a success long after a failure isn't related to it

_SOURCE = tuple(".py .pyi .js .jsx .mjs .cjs .ts .tsx .vue .svelte .go .rs .rb .java .kt .scala .php .cs .c .cc .cpp "
                ".h .hpp .swift .ex .exs .css .scss .html .sql .sh".split())
_NOT_A_FAILURE = re.compile(r"\AExit code (?:130|137|143)\b|command timed out|user doesn't want to|"
                            r"request interrupted|hook error|blocked by hook", re.I)
_NOT_SAVED = re.compile(r"mem4claude: not saved|mem4claude add: error|command not found", re.I)


# ---------------------------------------------------------------- state

def _session(payload):
    return attempts.digest(str(payload.get("session_id")), 12)


def _conversation(payload):
    """Subagents share the session id but not the conversation, so each has a record of its own."""
    return attempts.digest(f"{payload.get('session_id')} {payload.get('agent_id') or ''}", 12)


def _peek(store, me):
    """What is kept, without the lock: (this conversation's record, the past)."""
    data = store.state().get("lessons", {})
    return data.get("sessions", {}).get(me, {}), data.get("past", {})


def _record(state, me):
    """The same, to change in place. Drops what is old."""
    now = time.time()
    data = state.setdefault("lessons", {})
    sessions, past = data.setdefault("sessions", {}), data.setdefault("past", {})
    mine = sessions.setdefault(me, {})
    mine["at"] = int(now)
    for group, keep, age in ((sessions, 12, 3 * DAY), (past, 60, 60 * DAY)):
        newest = sorted(group, key=lambda k: group[k].get("at", 0), reverse=True)
        for i, k in enumerate(newest):
            if i >= keep or now - group[k].get("at", 0) > age:
                del group[k]
    mine["failed"] = [f for f in mine.get("failed", []) if now - f["at"] < FRESH][-12:]
    for name in ("asked", "hinted"):
        mine[name] = mine.get(name, [])[-40:]
    return mine, past


def _past_key(key, why):
    return attempts.digest(f"{key}|{why}", 12)


def _edited_since(root, when):
    """Whether someone worked on the code since: then a success is just the fix working."""
    try:
        if os.path.getmtime(os.path.join(root, ".git", "logs", "HEAD")) > when:
            return True
    except OSError:
        pass
    try:
        out = subprocess.run(["git", "ls-files", "-m", "-o", "--exclude-standard", "-z"], cwd=root, timeout=3,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    for name in out.decode("utf-8", "replace").split("\0"):
        if name.endswith(_SOURCE):
            try:
                if os.path.getmtime(os.path.join(root, name)) > when:
                    return True
            except OSError:
                continue
    return False


# ---------------------------------------------------------------- a failure

def on_failure(payload):
    if payload.get("is_interrupt"):
        if not payload.get("agent_id"):
            turns.close(payload)
        return {}
    command, error = _command(payload), str(payload.get("error") or "")
    if not command or _NOT_A_FAILURE.search(error[:400]):
        return {}
    return _failed(payload, attempts.split(command)[0], error, "PostToolUseFailure")


def _failed(payload, parts, error, event):
    why = attempts.kind(error)
    if attempts.saves_rule(parts) or (why == "script" and attempts.typo(parts)):
        return {}
    found = [a for a in attempts.read(parts, payload) if _worth_noting(a, why)]
    if not found:
        return {}
    store, me = Store(payload["project_root"]), _conversation(payload)
    # Trying again after changing the code is work, not a retry. Asked before taking the lock: git can be slow.
    retried = [f["key"] for f in _peek(store, me)[0].get("failed", [])
               if f["why"] == why and f["n"] >= 2 and any(f["key"] == a["key"] for a in found)
               and (why in attempts.STRONG or not _edited_since(payload["project_root"], f["first"]))]
    now, hint = time.time(), ""
    with store.edit_state() as state:
        mine, past = _record(state, me)
        for a in found:
            same = [f for f in mine["failed"] if f["key"] == a["key"] and f["why"] == why]
            count = same[0]["n"] + 1 if same else 1
            mine["failed"] = [f for f in mine["failed"] if f not in same]
            mine["failed"].append({**a, "why": why, "at": now, "first": same[0]["first"] if same else now, "n": count})
            if why == "code" or not a["role"]:
                continue
            old = past.get(_past_key(a["key"], why))
            again = old if old and old["session"] != _session(payload) else None
            if not hint and a["key"] not in mine["hinted"] and (again or (count >= 3 and a["key"] in retried)):
                hint = _hint(a["key"], count, again)
                mine["hinted"].append(a["key"])
            if old:
                old["at"] = int(now)
            elif why in attempts.STRONG:
                past[_past_key(a["key"], why)] = _past(a["key"], payload)
    return context(event, _safe(hint, store)) if hint else {}


def _past(key, payload):
    return {"key": key, "session": _session(payload), "worked": "", "asked": 0, "at": int(time.time())}


def _worth_noting(attempt, why):
    if attempt["program"] == "git":
        return why == "policy"
    if why == "usage":  # about the tool, unless the tool is the project's own
        return "file#" in attempt["key"] or attempt["program"] == "make"
    return bool(attempt["role"]) or why in attempts.STRONG


def _hint(key, count, again):
    name = attempts.describe(key)
    text = f"mem4claude: {name} has now failed the same way {count} times in this session."
    if again:
        text = f"mem4claude: {name} also failed this way in an earlier session of this project."
        if again["worked"] not in ("", key) and "#" not in again["worked"]:
            return (f"{text} What worked then: {attempts.describe(again['worked'])}. "
                    "Check whether that is how this project does it.")
    return (f"{text} Rather than retry it, find out how this project does it (README, Makefile, package scripts, "
            "CI config), and if that doesn't say, ask the person.")


# ---------------------------------------------------------------- a success

def on_success(payload):
    command, response = _command(payload), payload.get("tool_response")
    response = response if isinstance(response, dict) else {"stdout": str(response or "")}
    if not command or response.get("interrupted"):
        return {}
    parts, ops = attempts.split(command)
    output = f"{response.get('stdout') or ''}\n{response.get('stderr') or ''}"
    if attempts.saves_rule(parts):
        if not _NOT_SAVED.search(output):
            turns.close(payload)
        return {}
    if attempts.hides_failure(ops):
        why = attempts.kind(output)
        # A run whose tests passed may still print alarming words.
        if why == "code" or (why and not re.search(r"\b\d+ pass(?:ed|ing)\b", output)):
            return _failed(payload, parts, output, "PostToolUse")

    store, me = Store(payload["project_root"]), _conversation(payload)
    mine, past = _peek(store, me)
    failed = [f for f in mine.get("failed", []) if time.time() - f["at"] < FRESH]
    unsolved = {p["key"] for p in past.values() if not p["worked"]}
    found = attempts.read(parts, payload) if failed or unsolved else []
    if not found:
        return {}
    # Started in the background: whether it works isn't known yet, but it may be what another needs.
    background = bool(payload["tool_input"].get("run_in_background"))
    works = set() if background else {a["key"] for a in found}
    match = None if background else _match(failed, found, payload["project_root"])
    prep = next((a["key"] for a in found if a["role"] in attempts.PREP), None) if failed else None
    if not match and not prep and not works & (unsolved | {f["key"] for f in failed}):
        return {}

    ask, worked = False, ""
    with store.edit_state() as state:
        mine, past = _record(state, me)
        if match:
            before, after = match
            worked = after["key"]
            if worked == before["key"] and before.get("prep"):
                worked = before["prep"]
            entry = past.setdefault(_past_key(before["key"], before["why"]), _past(before["key"], payload))
            pair = attempts.digest(f"{before['key']}|{worked}", 12)
            # Once a session, and not again after being turned down twice.
            ask = pair not in mine["asked"] and entry["asked"] < 2
            if ask:
                mine["asked"].append(pair)
                entry["asked"] += 1
            entry.update(worked=worked, at=int(time.time()))
            # One line of commands that failed is one failure.
            mine["failed"] = [f for f in mine["failed"] if f["key"] != before["key"] and f["at"] != before["at"]]
        mine["failed"] = [f for f in mine["failed"] if f["key"] not in works]
        for f in mine["failed"] if prep else []:
            if f["key"] != prep:
                f["prep"] = prep
        for k in [k for k, p in past.items() if p["key"] in works and not p["worked"]]:
            del past[k]
    return context("PostToolUse", _lesson(match[0], worked, match[1]["key"], store)) if ask else {}


def _match(failed, found, root):
    """The (failed, worked) pair that may be a lesson, or None."""
    edited = {}

    def untouched(f):
        if f["at"] not in edited:
            edited[f["at"]] = _edited_since(root, f["at"])
        return not edited[f["at"]]

    # The command someone was after comes last: `docker compose up -d && npm test`.
    for after in reversed(found):
        for before in reversed(failed):
            if _related(before, after, untouched):
                return before, after
    return None


def _related(before, after, untouched):
    """Whether `after` working says something about why `before` failed."""
    why = before["why"]
    strong = why in attempts.STRONG
    if before["key"] == after["key"]:
        # The same command now works. That is ordinary work, unless it was run in another way or
        # something else had to be done first.
        if why == "policy":
            return True
        if before["place"] != after["place"]:
            return strong or (why != "code" and untouched(before))
        if strong:
            return before["flags"] != after["flags"] or bool(before.get("prep"))
        return why == "import" and bool(before.get("prep")) and untouched(before)

    if before["eco"] != after["eco"] and "any" not in (before["eco"], after["eco"]):
        return False  # two halves of one repo, such as npm and pip
    same_program = before["program"] == after["program"]
    if why == "script" and same_program and after["role"]:
        return True
    file = re.search(r"file#\w+", before["key"])
    same_file = bool(file and file.group() in after["key"])
    same_role = before["role"] == after["role"] and before["role"] not in ("", "script")
    # `npm start` failed, `docker compose up` is how it runs here. If it was a service that was missing,
    # `up` only starts that, and the lesson comes when `npm start` works.
    runs_by_up = before["role"] == "run" and after["role"] == "up" and why != "service"
    if not (same_role or same_file or runs_by_up):
        return False
    if strong:
        return True
    if before["role"] == "install":
        return why != "code" and not same_program
    # What follows could also be someone fixing code, or going from all the tests to one of them.
    to_projects_own = after["eco"] == "any" and before["eco"] != "any"
    if why == "code" or before["role"] in ("lint", "format", "typecheck"):
        return to_projects_own and untouched(before)
    rewrapped = before["key"].split()[-1] == after["key"].split()[-1]  # pytest -> uv run pytest
    to_one_part = before["eco"] == "any" and after["eco"] != "any"
    return (rewrapped or not same_program) and not to_one_part and untouched(before)


def _lesson(before, worked, after, store):
    why = attempts.SAID.get(before["why"])
    what = f"{attempts.describe(before['key'])} failed earlier" + (f" ({why})" if why else "")
    if worked != after:
        what += f", and it worked after {attempts.describe(worked)}"
    elif worked == before["key"]:
        what += ", and it worked when run another way"
    else:
        what += f", and {attempts.describe(worked)} worked"
    known = "; ".join(f"{r.id} ({r.title})" for r in store.all()) or "none yet"
    return _safe(f"""mem4claude, this project's memory, noticed: {what}. That may be a lesson about how this project really works, and a later session will hit the same failure unless it is saved now.

It is a lesson if a fresh session would likely try the failing way first, and the working way would hold then too. It isn't one if it was a typo, a bug that is now fixed, an outage, or something only this task or this machine has; then there is nothing to do. If it is one, save it with one Bash command:

mem4claude add --origin inferred --enforce remind --who 'Claude, from a failed command' --topic '<subject, e.g. package manager>' --title '<a few words>' --rule '<what works here, and what doesn't>' --why '<what the failure showed>' --source '<the failure, described briefly in your own words>' --anchor '<the file or script it relies on>'

Every field is in English and plain text: on one line, with none of ; | & $ ` > < in any field (so no backticks around commands), it runs without asking the person. Add --path '<glob>' only if it matters just when working on files in one place.
Topics already saved: {known}. If one covers this subject, use that topic, which replaces it instead of adding a second rule; but if a person stated that rule, leave it as it is.
Output is never pasted into a rule, and neither are secrets (keys, tokens, passwords, .env values): name a variable without its value.""", store)


def _safe(text, store):
    return redact(text, env_values(store.root))


def _command(payload):
    tool_input = payload.get("tool_input")
    if payload.get("tool_name") != "Bash" or not isinstance(tool_input, dict):
        return ""
    return str(tool_input.get("command") or "")
