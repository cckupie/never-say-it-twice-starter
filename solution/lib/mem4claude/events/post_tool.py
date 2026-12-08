"""After a Bash command that worked. The dispatcher shows waiting receipts, so a save shows up at once."""
from .. import lessons


def handle(payload):
    return lessons.on_success(payload)
