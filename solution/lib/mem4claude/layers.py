"""Which layers of noticing agreements are on. All of them, unless MEM4CLAUDE_LAYERS says otherwise: that is for
measuring what each adds (e2e/), not a setting for users.

  1  the standing instruction at session start: the session's own model looks at every message
  2  code: cue matching when a message comes in, and the Stop hook's one question at the end of a turn
"""
import os


def on(layer):
    wanted = os.environ.get("MEM4CLAUDE_LAYERS", "").replace(" ", "")
    return not wanted or str(layer) in wanted.split(",")
