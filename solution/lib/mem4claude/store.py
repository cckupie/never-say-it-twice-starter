"""Read, write and archive rule files. One topic is one Markdown file."""
import json
import os
import re
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import List

try:
    import fcntl
except ImportError:  # not on Windows; there, parallel hooks are not serialised
    fcntl = None

from .redact import env_values, has_secret, redact

RULES = Path(".claude/rules/mem4claude")
DATA = Path(".claude/mem4claude")

ORIGINS = ("human", "inferred")
ENFORCE = ("remind", "block")
STATUS = ("active", "needs-review")
UNTIL = ("date", "branch-merged", "tag-exists", "file-exists", "file-gone")

# (heading in the file, attribute)
SECTIONS = (("Rule", "rule"), ("Why", "why"), ("Who", "who"), ("When", "when"),
            ("Source", "source"), ("Applies to", "applies_to"), ("Ends when", "ends_when"))
SCALARS = ("id", "origin", "enforce", "block_pattern", "until", "status")
LISTS = ("paths", "anchors")

# The most characters per field: a rule is read in every session.
LENGTHS = {"title": 70, "rule": 350, "why": 300, "who": 80, "when": 40, "source": 700, "applies_to": 160, "ends_when": 160}
_NOTHING = re.compile(r"\W*(?:n/?a|none|null|unknown|tbd|todo|unspecified|because|(?:no|not) (?:reason|given|specified)"
                      r"(?: given)?)?\W*", re.I)

# The line that opens the body of a rule that needs review, around what changed.
REVIEW = ("NEEDS REVIEW: ", ". Ask the person whether to update or retire this rule before relying on it. The text "
          "below is from before that change.")


class RuleError(ValueError):
    """The rule can't be saved as given; the message says what to change."""


@dataclass
class Rule:
    id: str
    title: str = ""
    rule: str = ""
    why: str = ""
    who: str = ""
    when: str = ""
    source: str = ""
    applies_to: str = ""
    ends_when: str = ""
    origin: str = "human"
    enforce: str = "remind"
    block_pattern: str = ""
    until: str = ""
    status: str = "active"
    review: str = ""  # what changed, if it needs review
    paths: List[str] = field(default_factory=list)
    anchors: List[str] = field(default_factory=list)


def _bare(text):
    return " ".join(re.findall(r"\w+", text.lower()))


def slugify(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:60].strip("-")


def find_root(start=None):
    """The project: the git root above `start`, so hooks and the CLI agree on one place."""
    start = Path(start or os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()).resolve()
    for folder in (start, *start.parents):
        if (folder / ".git").exists():
            return folder
    return start


# ---------------------------------------------------------------- file format

def _quote(value):
    # A JSON string is a valid YAML string. Frontmatter that doesn't parse would make Claude Code
    # load a path-scoped rule everywhere, so every value is quoted.
    return json.dumps(value, ensure_ascii=False)


# Where a rule applies and when it ends, if nothing better was said. Older files left these sections out.
_FILLER = re.compile(r"(?:(?:the )?(?:whole|entire) (?:project|repo|repository)|everywhere|no end condition(?: was given)?|"
                     r"not stated|none|never|n/?a|nothing ends it by itself.*)?")
NO_END = "Nothing ends it by itself: it holds until someone changes or ends it"
_ENDS = {"date": "After {0}. It still holds on {0}", "branch-merged": "When the branch {} is merged", "tag-exists": "When the tag {} exists",
         "file-exists": "When {} exists", "file-gone": "When {} is gone"}


def _fill_defaults(rule):
    kind, _, value = rule.until.partition(":")
    for attr, default, raw in (
            ("applies_to", "Files in " + ", ".join(rule.paths) if rule.paths else "The whole project", ", ".join(rule.paths)),
            ("ends_when", _ENDS.get(kind, "{}").format(value) if value else NO_END, rule.until)):
        said = getattr(rule, attr).strip(" .")
        if said == raw or (attr == "ends_when" and kind == "date") or _FILLER.fullmatch(said.lower()):
            setattr(rule, attr, default)


def render(rule):
    out = ["---"]
    for key in LISTS[:1]:  # paths first: it is the one Claude Code reads
        if getattr(rule, key):
            out += [f"{key}:"] + [f"  - {_quote(v)}" for v in getattr(rule, key)]
    for key in SCALARS:
        if getattr(rule, key):
            out.append(f"{key}: {_quote(getattr(rule, key))}")
    if rule.anchors:
        out += ["anchors:"] + [f"  - {_quote(v)}" for v in rule.anchors]
    out += ["---", ""] + ([REVIEW[0] + rule.review + REVIEW[1], ""] if rule.review else []) + [f"# {rule.title}"]
    for heading, attr in SECTIONS:
        text = getattr(rule, attr)
        if not text:
            continue
        if attr == "source":
            text = "\n".join(f"> {line}".rstrip() for line in text.splitlines())
        out += ["", f"## {heading}", "", text]
    return "\n".join(out) + "\n"


def _unquote(text):
    text = text.strip()
    if text.startswith('"'):
        try:
            return json.loads(text)
        except ValueError:
            pass
    if len(text) > 1 and text[0] == text[-1] == "'":
        return text[1:-1].replace("''", "'")
    return text


def parse(text, rule_id):
    """Read a rule file, including one a person has edited by hand."""
    rule = Rule(id=rule_id)
    front, body = "", text
    m = re.match(r"---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", text, re.S)
    if m:
        front, body = m.groups()
    current = None
    for line in front.splitlines():
        item = re.match(r"\s*-\s+(.*)$", line)
        if item and current:
            getattr(rule, current).append(_unquote(item.group(1)))
            continue
        pair = re.match(r"([A-Za-z_]+):\s*(.*)$", line)
        if not pair:
            continue
        key, value = pair.groups()
        current = None
        if key in LISTS:
            current = key
            if value.strip():
                parts = re.split(r",\s*(?![^{]*\})", value.strip().strip("[]"))
                setattr(rule, key, [_unquote(p) for p in parts if p.strip()])
        elif key in SCALARS and key != "id":  # the file name is the id
            setattr(rule, key, _unquote(value))

    headings = dict(SECTIONS)
    attr, found = None, {}
    for line in body.splitlines():
        if line.startswith("## ") and line[3:].strip() in headings:
            attr = headings[line[3:].strip()]
            found[attr] = []
        elif line.startswith("# ") and attr is None:
            rule.title = line[2:].strip()
        elif line.startswith(REVIEW[0]) and attr is None:
            rule.review = line[len(REVIEW[0]):].replace(REVIEW[1], "").strip()
        elif attr:
            found[attr].append(re.sub(r"^> ?", "", line) if attr == "source" else line)
    for attr, lines in found.items():
        setattr(rule, attr, "\n".join(lines).strip())
    rule.title = rule.title or rule_id
    _fill_defaults(rule)
    return rule


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, str(path))
    except BaseException:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise


def _records(data):
    """The dicts in a dict, so that the rest can count on it. {} if it isn't one."""
    return {k: v for k, v in data.items() if isinstance(v, dict)} if isinstance(data, dict) else {}


def _sound(state):
    """state.json without what has the wrong shape: it may be cut off, merged or edited by hand."""
    if not isinstance(state, dict):
        return {}
    for key in ("delivered", "breaks", "turns", "lifecycle"):
        if key in state:
            state[key] = _records(state[key])
    if "receipts" in state:
        receipts = state["receipts"] if isinstance(state["receipts"], list) else []
        state["receipts"] = [r for r in receipts if isinstance(r, list) and [type(x) for x in r] == [str, str]]
    if "delivered" in state:
        state["delivered"] = {k: v for k, v in state["delivered"].items() if isinstance(v.get("rules"), dict)}
    if "turns" in state:
        state["turns"] = {k: v for k, v in state["turns"].items() if isinstance(v.get("at"), (int, float))}
    if "lessons" in state:
        lessons = state["lessons"] if isinstance(state["lessons"], dict) else {}
        state["lessons"] = {key: _records(lessons.get(key)) for key in ("sessions", "past")}
    return state


# ---------------------------------------------------------------- store

class Store:
    def __init__(self, root):
        self.root = Path(root)
        self.rules_dir = self.root / RULES
        self.archive_dir = self.root / DATA / "archive"
        self.state_file = self.root / DATA / "state.json"
        self.events_file = self.root / DATA / "events.jsonl"

    # rules

    def path(self, rule_id):
        return self.rules_dir / f"{slugify(rule_id)}.md"

    def get(self, rule_id):
        try:
            return parse(self.path(rule_id).read_text(encoding="utf-8"), slugify(rule_id))
        except OSError:
            return None

    def all(self):
        rules = []
        for path in sorted(self.rules_dir.glob("*.md")):
            try:
                rules.append(parse(path.read_text(encoding="utf-8"), path.stem))
            except (OSError, UnicodeDecodeError):
                continue
        return rules

    def save(self, rule):
        """Write the rule. Returns "saved", "replaced" or "unchanged"."""
        self._clean(rule)
        self._validate(rule)
        _fill_defaults(rule)
        old = self.get(rule.id)
        if old and old.origin == "human" and rule.origin == "inferred":
            raise RuleError(f'a person stated "{old.title}" ({rule.id}), so an inferred rule can\'t replace it: '
                            "ask them first")
        if old and old.status == "needs-review" and rule.status == "active":
            self.set_review(rule.id, "")  # saving it again settles the review
            old = self.get(rule.id)
        if old and {**vars(old), "when": ""} == {**vars(rule), "when": ""}:
            return "unchanged"
        if old:
            self._move_to_archive(rule.id, f"superseded by {rule.id}")
        _write(self.path(rule.id), render(rule))
        outcome = "replaced" if old else "saved"
        self.log(outcome, rule.id)
        return outcome

    def set_review(self, rule_id, review):
        """Mark a rule as needing review, saying what changed, or take the mark off with "". The file stays
        in place, with whatever a person added to it."""
        path = self.path(rule_id)
        text = path.read_text(encoding="utf-8")
        review = " ".join(redact(review, env_values(self.root)).split()).rstrip(".")
        status = f'status: "{"needs-review" if review else "active"}"'
        m = re.match(r"---\n(.*?)\n---\n?(.*)\Z", text, re.S)
        front, body = m.groups() if m else ("", text)
        front, found = re.subn(r"^status:.*$", status, front, flags=re.M)
        if not found:
            front = f"{front}\n{status}".lstrip()
        intro = re.match(r"(?:(?!#).*\n)*", body).group()  # what comes before the first heading
        body = re.sub(rf"^{REVIEW[0]}.*\n+", "", intro, flags=re.M) + body[len(intro):]
        mark = REVIEW[0] + review + REVIEW[1] + "\n\n" if review else ""
        new = f"---\n{front}\n---\n\n{mark}" + body.lstrip("\n")
        if new != text:
            _write(path, new)
            self.log("needs-review" if review else "active", rule_id)

    def archive(self, rule_id, reason="archived"):
        """Take a rule out of use. Returns it, or None if there is no such rule."""
        if not self.get(rule_id):
            return None
        why = "its end condition was met" if reason == "expired" else "it was ended by hand"
        rule = self.archived(self._move_to_archive(slugify(rule_id), why))  # the cleaned one, so receipts are clean too
        self.log(reason, rule.id)
        return rule

    def _move_to_archive(self, rule_id, why):
        """Returns the id it has there. A person may have put a secret in the file by hand: that is not kept."""
        known = env_values(self.root)
        clean_id = slugify(redact(rule_id, known))
        now = datetime.now(timezone.utc)
        text = redact(self.path(rule_id).read_text(encoding="utf-8", errors="replace"), known)
        # Right below the frontmatter: parse() skips what comes before the first section.
        front = re.match(r"(?:---\n.*?\n---\n)?", text, re.S).group()
        note = f"ARCHIVED on {datetime.now():%Y-%m-%d}, no longer in force: {why}."
        text = re.sub(r"^status:.*$", 'status: "archived"', front, flags=re.M) + f"\n{note}\n" + text[len(front):]
        _write(self.archive_dir / f"{clean_id}--{now:%Y%m%dT%H%M%S%fZ}.md", text)
        self.path(rule_id).unlink()
        return clean_id

    def _clean(self, rule):
        """Refuse secrets, and keep every field from breaking the file's layout."""
        known = env_values(self.root)
        texts = ("title", "review", *(a for _, a in SECTIONS))
        for name, values in (("topic", [rule.id]), ("until", [rule.until]), ("paths", rule.paths),
                             ("block-pattern", [rule.block_pattern]), ("anchors", rule.anchors),
                             *((a.replace("_", "-"), [getattr(rule, a)]) for a in texts)):
            if any(has_secret(v, known) for v in values):
                raise RuleError(f"{name} looks like it holds a secret: leave the secret out")
        for attr in texts:  # again, as a second net
            text = redact(getattr(rule, attr), known).strip()
            if attr != "source":
                text = " ".join(text.split())
            setattr(rule, attr, text)
        rule.id = slugify(rule.id)

    def _validate(self, rule):
        if not rule.id:
            raise RuleError("topic must contain letters or digits")
        for attr in ("title", "rule", "why", "who", "when", "source"):
            if not getattr(rule, attr):
                raise RuleError(f"{attr} is empty")
        self._validate_words(rule)
        for attr, allowed in (("origin", ORIGINS), ("enforce", ENFORCE), ("status", STATUS)):
            if getattr(rule, attr) not in allowed:
                raise RuleError(f"{attr} must be one of: {', '.join(allowed)}")
        if rule.enforce == "block":
            if rule.origin != "human":
                raise RuleError("only a rule a person stated (origin human) may block")
            if not rule.block_pattern and not rule.paths:
                raise RuleError("a blocking rule needs a block-pattern or paths")
        if rule.block_pattern:
            try:
                re.compile(rule.block_pattern)
            except re.error as e:
                raise RuleError(f"block-pattern is not a valid regex: {e}")
        if rule.until:
            kind, _, value = rule.until.partition(":")
            if kind not in UNTIL or not value.strip():
                raise RuleError("until must look like " + ", ".join(f"{k}:<value>" for k in UNTIL))
            if kind == "date":
                try:
                    datetime.strptime(value, "%Y-%m-%d")
                except ValueError:
                    raise RuleError("until date must be date:YYYY-MM-DD")

    def _validate_words(self, rule):
        """Each field has to tell something to someone who wasn't there."""
        if _NOTHING.fullmatch(rule.why):
            raise RuleError("why says nothing: give the reason they gave, or: not stated")
        if _NOTHING.fullmatch(rule.source) or _bare(rule.source) == "not stated":
            raise RuleError("source says nothing: copy the person's own words")
        if _bare(rule.why) in (_bare(rule.rule), _bare(rule.title)):
            raise RuleError("why only repeats the rule: give the reason they gave, or: not stated")
        for attr, limit in LENGTHS.items():
            text, name = getattr(rule, attr), attr.replace("_", "-")
            if re.fullmatch(r"<.*>", text, re.S):
                raise RuleError(f"{name} still holds the placeholder")
            if len(text) > limit:
                raise RuleError(f"{name} is {len(text)} characters long: say it in at most {limit}")

    # state and events

    def state(self):
        try:
            return _sound(json.loads(self.state_file.read_text(encoding="utf-8")))
        except (OSError, ValueError, RecursionError):
            return {}

    def set_state(self, state):
        _write(self.state_file, json.dumps(state, indent=2) + "\n")

    def _make_folder(self):
        """What only this machine needs stays out of the project's git status."""
        ignore = self.state_file.with_name(".gitignore")
        if not ignore.exists():
            _write(ignore, "state.json\nstate.lock\nevents.jsonl\n.tmp-*\n.gitignore\n")

    @contextmanager
    def edit_state(self):
        """Change the state: `with store.edit_state() as state: ...`. Locked, because tool calls that
        run in parallel run their hooks in parallel too. Don't nest it.

        If it can't be written, the change is lost: a rule must still block in a read-only folder."""
        lock = None
        try:
            self._make_folder()
            lock = open(self.state_file.with_name("state.lock"), "w")
            if fcntl:
                fcntl.flock(lock, fcntl.LOCK_EX)
        except OSError:
            pass
        try:
            state = self.state()
            before = json.dumps(state)
            yield state
            if json.dumps(state) != before:
                try:
                    self.set_state(state)
                except OSError:
                    pass
        finally:
            if lock:
                lock.close()

    def log(self, event, rule_id):
        """Event type, rule id and time. Never what was typed or run."""
        line = {"event": event, "rule": rule_id,
                "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        try:
            self._make_folder()
            with open(self.events_file, "a", encoding="utf-8") as f:
                f.write(json.dumps(line) + "\n")
        except OSError:
            pass

    # Receipts. Only a hook can show the person a systemMessage, but rules are saved by the CLI. So the
    # CLI leaves a note (outcome and rule id) and the next hook that runs turns it into the receipt.

    def queue_receipt(self, outcome, rule_id):
        with self.edit_state() as state:
            state.setdefault("receipts", []).append([outcome, rule_id])

    def take_receipts(self):
        if not self.state().get("receipts"):
            return []
        with self.edit_state() as state:
            return state.pop("receipts", [])

    def archived(self, rule_id):
        """The most recently archived version of a rule, or None."""
        versions = sorted(self.archive_dir.glob(f"{rule_id}--*.md"))
        return parse(versions[-1].read_text(encoding="utf-8"), rule_id) if versions else None
