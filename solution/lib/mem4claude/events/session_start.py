"""Start of a session: say what ended, what needs review, and where scoped rules apply.

Claude Code loads the project-wide rules by itself, so they are not repeated here.
"""
from .. import layers, lifecycle, receipt
from ..dispatch import context
from ..store import DATA, RULES, Store

# Claude Code cuts additionalContext at 10,000 characters. These are for each part.
ENDED_LIMIT, REVIEW_LIMIT, INDEX_LIMIT = 2500, 4000, 1500


def _section(head, items, limit, folder):
    """A heading and as many of its items as fit."""
    lines, size = [head], len(head)
    for i, item in enumerate(items):
        if size + len(item) > limit:
            lines.append(f"- and {len(items) - i} more in {folder.as_posix()}/")
            break
        lines.append(item)
        size += len(item) + 1
    return "\n".join(lines)


def _index(rules):
    paths = list(dict.fromkeys(p for r in rules for p in r.paths))
    shown, size = [], 0
    for path in paths:
        size += len(path) + 2
        if size > INDEX_LIMIT:
            break
        shown.append(path)
    more = len(paths) - len(shown)
    # Without the rest of the line, Claude goes through the rules in every session, also those about other folders.
    return ("Scoped rules exist for: " + ", ".join(shown) + (f" and {more} more" if more else "")
            + f". Before changing files there, read the rule in {RULES.as_posix()}/. For work anywhere else, leave them be.")


def _forget_deliveries(store, session):
    """The scoped rules this session was given are gone from its context, so pre_tool has to bring them again."""
    if session in store.state().get("delivered", {}):
        with store.edit_state() as state:
            state.get("delivered", {}).pop(session, None)


def standing(rules):
    """Layer 1: the session's own model looks out for agreements in every message. Again after compaction,
    which drops it."""
    topics = ", ".join(r.id for r in rules) or "none yet"
    return f"""mem4claude keeps this project's lasting agreements. In every message, watch for a rule, decision, convention or ban meant to outlive this task, often said in passing. Save it that turn: mem4claude add --topic '<subject>' --title '<few words>' --rule '<what to do>' --why '<their reason, or: not stated>' --who '<who decided, if named>' --source '<their exact words>', all in English but the source, with no ; | & $ ` > < in any field (a comma instead). A temporary one also gets --until and --ends-when. If it changes or narrows a saved rule, reuse its topic to replace it: one rule per subject. Saved topics: {topics}. Never save questions, quoted or pasted text, requests for this task only, or secrets."""


def handle(payload):
    store = Store(payload["project_root"])
    if payload.get("source") in ("clear", "compact"):
        _forget_deliveries(store, payload.get("session_id") or "")
    ended, marked = lifecycle.sweep(store)
    rules = store.all()
    review = [r for r in rules if r.status == "needs-review"]
    parts = []
    if ended:
        # Claude Code may have loaded them before this hook moved them away.
        parts.append(_section(
            "mem4claude: these project rules have ended and NO LONGER APPLY. Their text may already be loaded in "
            "this session: disregard it.",
            [f"- {receipt._short(r.title)} ({r.id}): {receipt._short(r.until)}" for r in ended],
            ENDED_LIMIT, DATA / "archive"))
    if review:
        parts.append(_section(
            "mem4claude: these project rules may be out of date. Before relying on one, ask the person whether to "
            "update it (mem4claude add, same topic) or retire it (mem4claude archive <id>):",
            [f"- {receipt._short(r.title)} ({r.id}): {receipt._short(r.review, 300) or 'marked for review'}"
             for r in review], REVIEW_LIMIT, RULES))
    if any(r.paths for r in rules):
        parts.append(_index(rules))
    if layers.on(1):
        parts.insert(0, standing(rules))
    out = context("SessionStart", "\n\n".join(parts)) if parts else {}
    if marked:
        out["systemMessage"] = "\n".join(receipt.needs_review(r) for r in marked)
    return out
