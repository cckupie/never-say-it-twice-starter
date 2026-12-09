"""End of a turn: if someone stated an agreement and nothing was saved, ask about it, once."""
from .. import layers, turns


def handle(payload):
    if payload.get("agent_id") or not layers.on(2):
        return {}
    unsaved = turns.end(payload)
    if not unsaved or payload.get("stop_hook_active"):
        return {}
    return {"decision": "block", "reason":
            "mem4claude: this turn's message may hold a lasting agreement, and no rule was saved. If later sessions need "
            "it, save it now with `mem4claude add`. If it only concerns the task at hand, just finish; no need to explain."}
