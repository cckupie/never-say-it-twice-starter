"""After a tool call that failed."""
from .. import lessons


def handle(payload):
    return lessons.on_failure(payload)
