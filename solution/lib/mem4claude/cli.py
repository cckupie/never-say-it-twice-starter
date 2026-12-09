"""The command line: add | list | archive | hook."""
import argparse
import subprocess
import sys
from datetime import date

from . import dispatch, receipt
from .redact import env_values, read_env_once, redact
from .store import ENFORCE, ORIGINS, Rule, RuleError, Store, find_root


def _git_user(root):
    try:
        out = subprocess.run(["git", "config", "user.name"], cwd=str(root), timeout=3,
                             stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        return out.stdout.decode("utf-8", "replace").strip()
    except (OSError, subprocess.SubprocessError):
        return ""


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # it repeats what was typed
        super().error(redact(message, env_values(find_root())))


def _parser():
    parser = _Parser(prog="mem4claude", description="Project memory for Claude Code.")
    sub = parser.add_subparsers(dest="command", required=True)

    add = sub.add_parser("add", help="save a rule; the same topic again replaces it")
    add.add_argument("--topic", required=True, help='what it is about, e.g. "package manager". One topic is one file')
    add.add_argument("--title", required=True, help='a few words, e.g. "pnpm only"')
    add.add_argument("--rule", required=True, help="what to do or not do, in one or two sentences")
    add.add_argument("--why", required=True, help='the reason given, or "not stated"')
    add.add_argument("--source", required=True, help="the person's exact words")
    add.add_argument("--who", help="who said it (default: the git user)")
    add.add_argument("--when", help="when it was said (default: today)")
    add.add_argument("--path", dest="paths", action="append", default=[], metavar="GLOB",
                     help="where it applies, e.g. src/legacy/**; repeat for more; leave out for the whole project")
    add.add_argument("--applies-to", help="where it applies, in words")
    add.add_argument("--ends-when", help="what ends it, in words")
    add.add_argument("--until", default="", help="the same as a check: date:YYYY-MM-DD, branch-merged:<branch>, "
                                                 "tag-exists:<tag>, file-exists:<path> or file-gone:<path>")
    add.add_argument("--anchor", dest="anchors", action="append", default=[],
                     help="a file or command the rule talks about; repeat for more")
    add.add_argument("--origin", choices=ORIGINS, default="human")
    add.add_argument("--enforce", choices=ENFORCE, default="remind")
    add.add_argument("--block-pattern", default="", help="regex for the commands or file paths that break the rule")

    sub.add_parser("list", help="list the rules in this project")
    archive = sub.add_parser("archive", help="end a rule")
    archive.add_argument("id")
    hook = sub.add_parser("hook", help="run a hook (Claude Code calls this)")
    hook.add_argument("event")
    return parser


def _add(args, store):
    from . import clean, lifecycle  # not at the top: hooks come through this file too, and have to be quick

    rule = Rule(
        id=args.topic, title=args.title, rule=args.rule, why=args.why, source=args.source,
        who=args.who or _git_user(store.root) or "the person in the chat",
        when=args.when or date.today().isoformat(),
        paths=args.paths, anchors=args.anchors, until=args.until, origin=args.origin,
        enforce=args.enforce, block_pattern=args.block_pattern,
        applies_to=args.applies_to or "", ends_when=args.ends_when or "")
    try:
        same = clean.find_duplicate(store, rule)
        if same:
            rule.id = same.id  # one file per subject; saving archives the old version
        outcome = store.save(rule)
    except RuleError as e:
        print(f"mem4claude: not saved: {e}", file=sys.stderr)
        return 2
    lifecycle.note_saved(store, rule)
    if outcome == "unchanged":
        print(receipt.unchanged(rule))
    else:
        store.queue_receipt(outcome, rule.id)
        print(receipt.saved(rule, outcome == "replaced"))
        print(store.path(rule.id).relative_to(store.root))
    contradictions = clean.find_contradictions(store.root, rule)
    if contradictions:
        print(contradictions)
    return 0


def _list(store):
    rules, known = store.all(), env_values(store.root)
    if not rules:
        print("No rules yet.")
    for r in rules:
        until = f" · until {r.until}" if r.until else ""
        print(redact(f"{r.id}: {r.title} · {receipt.scope(r)} · {r.origin} · {r.enforce} · {r.status}{until}", known))
    return 0


def _archive(rule_id, store):
    rule = store.archive(rule_id)
    if not rule:
        print(f"mem4claude: no rule called {redact(rule_id, env_values(store.root))}", file=sys.stderr)
        return 1
    store.queue_receipt("archived", rule.id)
    print(receipt.archived(rule, "archived"))
    return 0


def main(argv):
    read_env_once()
    if argv[:1] == ["hook"]:
        # Before argparse: a hook must never exit 2, which Claude Code reads as "block".
        return dispatch.run(argv[1] if len(argv) > 1 else "")
    args = _parser().parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        return _run(args, Store(find_root()))
    except OSError as e:
        print(f"mem4claude: can't write in this project: {e.strerror}", file=sys.stderr)
        return 1


def _run(args, store):
    if args.command == "add":
        return _add(args, store)
    if args.command == "list":
        return _list(store)
    return _archive(args.id, store)
