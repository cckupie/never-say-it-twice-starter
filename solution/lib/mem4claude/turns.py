"""Whether the agreement someone stated this turn has been saved.

state.json keeps, per session and only while it is open: when, how many events were logged by then, and how
long the transcript was. Never what was said.
"""
import json
import os
import time

from . import attempts
from .store import Store

_CHANGES = ("saved", "replaced", "archived")
_INTERRUPTED = b"[Request interrupted by user"


def _key(payload):
    return attempts.digest(str(payload.get("session_id")), 12)


def _open(store, key):
    return store.state().get("turns", {}).get(key)


def _drop(store, key):
    with store.edit_state() as state:
        turns = state.get("turns", {})
        turn = turns.pop(key, None)
        if not turns:
            state.pop("turns", None)
    return turn


def _size(payload):
    try:
        return os.path.getsize(payload.get("transcript_path") or "")
    except OSError:
        return 0


def _events(store):
    try:
        return store.events_file.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []


def heard(payload, has_cue):
    """A message came in."""
    store, key = Store(payload["project_root"]), _key(payload)
    if has_cue:
        now = int(time.time())
        with store.edit_state() as state:
            turns = {k: t for k, t in state.get("turns", {}).items() if now - t["at"] < 86400}
            turns[key] = {"at": now, "events": len(_events(store)), "transcript": _size(payload)}
            state["turns"] = turns
        return
    turn = _open(store, key)
    # The Stop hook closes a turn. Still open means this message came mid-turn, or the turn was interrupted.
    if turn and _interrupted(payload, turn):
        _drop(store, key)


def _interrupted(payload, turn):
    try:
        with open(payload.get("transcript_path") or "", "rb") as f:
            f.seek(turn.get("transcript", 0))
            return _INTERRUPTED in f.read()
    except OSError:
        return False


def close(payload):
    """Nothing left to ask: a rule was saved, or the turn was interrupted."""
    store, key = Store(payload["project_root"]), _key(payload)
    if _open(store, key):
        _drop(store, key)


def end(payload):
    """The turn ends. True if an agreement was heard in it and nothing was saved since."""
    store, key = Store(payload["project_root"]), _key(payload)
    turn = _open(store, key) and _drop(store, key)
    if not turn:
        return False
    for line in _events(store)[turn.get("events", 0):]:
        try:
            if json.loads(line).get("event") in _CHANGES:
                return False
        except (ValueError, AttributeError):
            continue
    return True
