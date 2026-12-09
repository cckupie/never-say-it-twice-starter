"""Keep the instructions clean: one rule per subject, and no line in CLAUDE.md that says the opposite.

Word matching only, no model call. A wrong merge would destroy an agreement, so find_duplicate says
None when in doubt. A wrong contradiction only costs a look: Claude and the person decide.
"""
import os
import re
from pathlib import Path

from .redact import env_values, redact
from .store import slugify

# Things a project picks one of: name -> (words for the subject, the options as regexes).
# Two choices may share a subject ("package manager"); the option named tells which one it is.
CHOICES = {
    "js package manager": (("package manager", "js package manager", "javascript package manager",
                            "node package manager"),
                           {o: o for o in ("npm", "pnpm", "yarn", "bun")}),
    "python package manager": (("package manager", "python package manager"),
                               {o: o for o in ("pip", "poetry", "uv", "pipenv", "conda")}),
    "indentation": (("indentation", "indent", "indent style", "indentation style", "tabs or spaces"),
                    {"tabs": r"tabs?(?! component)", "spaces": r"(?<!trailing )spaces|space indent(?:ation)?"}),
    "indent width": (("indent width", "indentation width", "indent size"),
                     {n: rf"(?:{n}|{word})[- ]spaces?" for n, word in
                      (("2", "two"), ("3", "three"), ("4", "four"), ("8", "eight"))}),
    "quotes": (("quotes", "quote style"), {"single": "single[- ]quotes?", "double": "double[- ]quotes?"}),
    "js test runner": (("test runner", "test framework", "js test runner"),
                       {o: o for o in ("jest", "vitest", "mocha", "jasmine")}),
    "python test runner": (("test runner", "test framework", "python test runner"),
                           {"pytest": "pytest", "unittest": "unittest"}),
    "date library": (("date library",),
                     {"moment": r"(?<!the )(?<!this )(?<!a )moment(?:\.?js)?", "dayjs": r"day\.?js",
                      "date-fns": "date-fns", "luxon": "luxon"}),
    "language": (("language", "programming language"), {"typescript": "typescript", "javascript": "javascript"}),
    "exports": (("exports", "export style"), {"named": "named exports?", "default": "default exports?"}),
    "node version": (("node version",),
                     {n: rf"node(?:\.?js)?(?: version)? v?{n}" for n in map(str, range(12, 41))}),
}

_NEGATOR = (r"(?:never|not|no|without|avoid|stop|don't|doesn't|isn't|aren't|mustn't|shouldn't|can't|"
            r"instead of|rather than|over|forbid|ban)")
_NEGATED_BEFORE = re.compile(rf"\b{_NEGATOR}\b", re.I)
_NEGATED_AFTER = re.compile(r"^[`'\"* ]*(?:is|are)\s+(?:not|never|no longer|banned|forbidden|deprecated)\b", re.I)
# What stands before an option that we are told to use: "use the ", "Package manager: ", "`"
_TOLD_BEFORE = re.compile(r"(?:\b(?:uses?|using|prefer|runs?|with|via|choose)\s+(?:[\w*]+\s+){0,2}[`*'\"]*|"
                          r":[\s*`]*(?:\d[- ])?|^\d[- ]|`|\bonly\s+[`*]*|^[\s*>`+-]*)$", re.I)
_FOLDER = re.compile(r"\b(?:in|under|inside|within|for)\s+(?:the\s+)?[`*]*((?:[\w.@*-]+/)+)", re.I)
_REASON = re.compile(r"\b(?:because|since|so that)\b.*", re.I)
_BEFORE_USE = re.compile(rf"\b(?:{_NEGATOR}|we|to|always|must|should|ever|please|only)\W*$", re.I)
# Not the comma in a list of words: "never npm, yarn or bun"
_COMMA = r",(?!\s*(?:(?:or|and|nor)\s+)?[`*\w.-]+?[`*]*\s*(?:,|\.?\s*$|\.\s|or\b|nor\b))"


# ---------------------------------------------------------------- reading instructions

def _clauses(text):
    """The instructions in a text, one by one: "Don't use npm, use pnpm" is two."""
    text = text.replace("’", "'")
    text = re.sub(r"\b(?:don't|do not|never) forget to\b", "", text, flags=re.I)
    text = re.sub(r"\b(?:never|don't|do not)\b[^.,;]*?\b(?:anything|nothing)\s+(?:but|other than|except)\b", "only",
                  text, flags=re.I)
    text = re.sub(r"\bfrom (\S+) to\b", r"; not \1; use", text, flags=re.I)  # "we moved from npm to pnpm"
    # "use" starts a new instruction, unless the word before it belongs to it ("never use").
    start = text
    text = re.sub(r"(?<=\w) (?=(?:use|prefer)\b)",
                  lambda m: " " if _BEFORE_USE.search(start[:m.start()]) else "; ", text, flags=re.I)
    for part in re.split(rf"[.!?](?=\s|$)|[;()]|{_COMMA}|\s[-–—]+\s|\bbut\b", text):
        part = _REASON.sub("", part)
        if part.strip():
            yield part


def _options(text, every_mention=False):
    """{choice: (options it says to use, options it says not to use)}. A mere mention ("published on
    npm") counts only with every_mention, which is for rules: what a rule names, it is about."""
    found = {}
    for clause in _clauses(text):
        for name, (_, options) in CHOICES.items():
            for option, pattern in options.items():
                for m in re.finditer(rf"(?<![\w-])(?:{pattern})(?![\w-])(?!\s+(?:registry|package|token|org)s?\b)",
                                     clause, re.I):
                    before, after = clause[:m.start()], clause[m.end():]
                    negator = _NEGATED_BEFORE.search(before)
                    if negator and re.search(r"\b(?:in|for|on|when)\b", before[negator.end():], re.I):
                        continue  # "never use any in TypeScript" isn't about TypeScript
                    yes, no = found.setdefault(name, (set(), set()))
                    if negator or _NEGATED_AFTER.search(after):
                        no.add(option)
                    elif every_mention or _TOLD_BEFORE.search(before) or re.match(r"[`*]*\s+only\b", after, re.I):
                        yes.add(option)
    return found


_DROP = set("""a an the our your this that these all every please we you i it is are be to of always never not no
    don't do doesn't isn't aren't mustn't shouldn't can't must should ever only use uses using used prefer add write
    include have need require required directly straight avoid stop new code""".split())
_QUALIFIER = set("for in on at to with when before after during from under inside into as by if unless until up".split())
_NEGATIVE = re.compile(r"\b(?:never|not|no|don't|avoid|stop|mustn't|shouldn't|can't|without)\b", re.I)
_ORDER = re.compile(r"\b(?:always|must|should|use|prefer|need|require[ds]?|have to|add|write|include)\b", re.I)


def _stem(word):
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if re.search(r"(?:ss|x|ch|sh)es$", word):
        return word[:-2]
    if len(word) > 3 and word.endswith("s") and word[-2] not in "sui":
        return word[:-1]
    return word


def _instructions(text):
    """(negative, object words, qualifier words, is it an order) per instruction:
    "never use mocks for the database" is (True, {mock}, {database}, True)."""
    for clause in _clauses(text):
        what, where = set(), set()
        target = what
        for word in re.findall(r"[a-z0-9][\w'.-]*", clause.lower()):
            word = word.rstrip(".'")
            if word in _QUALIFIER and what:
                target = where
            elif word not in _DROP and word not in _QUALIFIER:
                target.add(_stem(word))
        if what:
            negative = bool(_NEGATIVE.search(clause))
            yield negative, what, where, negative or bool(_ORDER.search(clause))


def _opposite(one, other):
    (negative, what, where, order), (negative2, what2, where2, order2) = one, other
    if negative == negative2:
        return False
    if what == what2 and order and order2:
        return not where or not where2 or bool(where & where2)
    both, either = (what | where) & (what2 | where2), what | where | what2 | where2
    return len(both) >= 2 and len(both) / len(either) >= 0.6


def _contradicts(rule_options, rule_instructions, line):
    agrees = False
    for name, (yes, no) in _options(line).items():
        rule_yes, rule_no = rule_options.get(name, (set(), set()))
        # "Use pnpm (npm is blocked)" picks pnpm too, whatever else it names.
        if rule_yes & no or (not rule_yes & yes and (rule_no & yes or (rule_yes and yes))):
            return True
        agrees = agrees or bool(rule_yes & yes or rule_no & no)
    return not agrees and any(_opposite(a, b) for a in rule_instructions for b in _instructions(line))


# ---------------------------------------------------------------- duplicates

_NOISE = {"the", "a", "an", "our", "of", "convention", "conventions", "guideline", "guidelines"}
_DECISION_WORDS = {"use", "only", "always", "never", "no", "not", "dont", "over", "vs", "or", "and"}


def _key(topic):
    return "".join(_stem(w) for w in slugify(topic).split("-") if w not in _NOISE)


def _decides(text, pattern):
    """Whether the text picks or rules out the option itself, and not something about it
    ("use pnpm", not "use pnpm workspaces")."""
    return re.search(rf"(?:\b(?:{pattern})\s+only|\b(?:only|use|using|prefer|never|no|not)\s+(?:{pattern}))"
                     r"\s*(?:$|[.,;:!]|(?:not|never|instead|over|rather|and never)\b|"
                     r"for (?:all|every|everything)\b)", text, re.I | re.M)


def _choice(rule):
    """Which of CHOICES the rule settles, or None."""
    text = f"{rule.title}\n{rule.rule}"
    words = [w for w in slugify(rule.id).split("-") if w not in _DECISION_WORDS]
    named = set(_options(text, every_mention=True))
    found = set()
    for name, (subjects, options) in CHOICES.items():
        if name not in named:
            continue
        if _key(rule.id) in {_key(s) for s in subjects}:
            found.add(name)
        elif words and all(any(re.fullmatch(p, w) for p in options.values()) for w in words):
            # The topic names an option ("pnpm only"), so make sure the rule is about choosing it.
            if any(_decides(text, p) for p in options.values()):
                found.add(name)
    return found.pop() if len(found) == 1 else None


def _scope(rule):
    paths = {re.sub(r"^\./|/(?:\*\*?)?$", "", p) for p in rule.paths}
    folders = {f.lower() for f in _FOLDER.findall(f"{rule.title}\n{rule.rule}\n{rule.applies_to}")}
    return paths, folders, bool(rule.until)  # a passing exception doesn't replace a lasting rule


def find_duplicate(store, rule):
    """The saved rule on the same subject as this unsaved one, or None. Give the new rule its id
    before saving, and it replaces that rule instead of becoming a second file."""
    if not slugify(rule.id):
        return None
    same = store.get(rule.id)
    if same:
        return same
    scope, key, choice = _scope(rule), _key(rule.id), _choice(rule)
    others = [r for r in store.all() if _scope(r) == scope]
    found = [r for r in others if key and _key(r.id) == key]
    if not found and choice:
        found = [r for r in others if _choice(r) == choice]
    return found[0] if len(found) == 1 else None


# ---------------------------------------------------------------- contradictions

FILES = ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md")
MAX_LINES = 5


def _lines(path):
    """(line number, line) for the prose in a Markdown file, without fenced code."""
    fence = ""
    for number, line in enumerate(path.read_text(encoding="utf-8", errors="replace").splitlines(), 1):
        m = re.match(r"\s*(?:[-*+]\s+)?(`{3,}|~{3,})([^`]*)$", line)
        if fence:
            if m and m.group(1).startswith(fence) and not m.group(2).strip():
                fence = ""
        elif m:
            fence = m.group(1)
        elif line.strip():
            yield number, line.strip()


def _same_place(rule, line):
    """A line about one folder and a rule about everything don't contradict: one is an exception."""
    folders = [re.sub(r"^\./", "", f) for f in _FOLDER.findall(line)]
    if rule.paths:
        return any(re.sub(r"^\./", "", p).startswith(f) for p in rule.paths for f in folders)
    return not folders or any(f in f"{rule.rule} {rule.applies_to}" for f in folders)


def find_contradictions(project, rule):
    """Text for Claude about the lines in CLAUDE.md that say the opposite of the rule; "" if none.
    Only reads: the change is for Claude to propose."""
    root = Path(project)
    said = f"{rule.title}. {rule.rule}"
    options, instructions = _options(said, every_mention=True), list(_instructions(said))
    hits, seen = [], set()
    for name in FILES:
        real = os.path.realpath(str(root / name))
        if real in seen:
            continue
        seen.add(real)
        try:
            for number, line in _lines(root / name):
                bare = re.sub(r"^(?:[-+>]|\*|#+|\d+\.)\s+", "", line)
                if _same_place(rule, line) and _contradicts(options, instructions, bare):
                    hits.append((name, number, line))
        except OSError:
            continue
    if not hits:
        return ""
    known = env_values(root)
    out = [f'These lines seem to contradict the rule "{redact(rule.title, known)}":']
    for name, number, line in hits[:MAX_LINES]:
        line = redact(line, known)
        out.append(f"- {name}:{number} says: {line if len(line) <= 200 else line[:199] + '…'}")
    if len(hits) > MAX_LINES:
        out.append(f"- and {len(hits) - MAX_LINES} more")
    if rule.until:
        out.append(f"The rule is temporary (until {redact(rule.until, known)}). Show the person each line that really "
                   "contradicts it and propose replacing it with one that names this exception. Don't append a "
                   "second line, and don't lose what holds afterwards.")
    else:
        out.append("Show the person each line that really contradicts it and propose replacing that line so that it "
                   "agrees with the rule. Don't append a new line next to it.")
    return "\n".join(out)
