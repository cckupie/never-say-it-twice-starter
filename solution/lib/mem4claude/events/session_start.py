"""Start of a session: say which project-wide rules are in force."""
from ..dispatch import context
from ..store import Store

LIMIT = 9000  # Claude Code cuts additionalContext at 10,000 characters


def handle(payload):
    rules = [r for r in Store(payload["project_root"]).all() if not r.paths and r.status == "active"]
    if not rules:
        return {}
    lines = ["Agreements in force across this project, kept by mem4claude (full text in .claude/rules/mem4claude/):"]
    size = len(lines[0])
    for i, r in enumerate(rules):
        line = f"- {r.title}: {r.rule} Why: {r.why}" + (f" Ends when: {r.ends_when}" if r.until else "")
        if size + len(line) > LIMIT:
            lines.append(f"- and {len(rules) - i} more in that folder")
            break
        lines.append(line)
        size += len(line) + 1
    return context("SessionStart", "\n".join(lines))
