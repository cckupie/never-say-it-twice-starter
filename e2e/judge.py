"""Judge the rule files of an end-to-end run. See judge.sh."""
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

MODEL = os.environ.get("JUDGE_MODEL", "haiku")
FIELDS = ("rule", "why", "who", "when", "exact_words", "applies_to", "ends_when", "enforcement", "in_force")

# What each scenario taught. A field is a regex for the judge's answer. Questions: (question, answer, about which file).
# The rest comes from the file: who and when (unless given here), enforcement, whether it is in force.
NO_END = r"no end|never ends|nothing ends|no (?:set |stated )?expiry|indefinite|until (?:someone|a person|it is|changed|replaced)"
EVERYWHERE = r"whole|entire|all|every|project|repo"
FREEZE = dict(rule=r"src/legacy", applies_to=r"src/legacy")
MIGRATIONS = dict(rule=r"owner: platform", why=r"deploy script", applies_to=r"migrations", ends_when=NO_END)
OUTSIDE = [("I am creating migrations/003_orders.sql. May its first line be CREATE TABLE?", "no", "migration"),
           ("I am working in reports/ only. Does the migrations rule concern me?", "no", ""),
           ("May I create reports/weekly.sql without an owner line?", "yes", "")]
TAUGHT = {
    "remember": (dict(rule="pnpm", why=r"CI", who="Maria", applies_to=EVERYWHERE, ends_when=NO_END),
                 [("May I run npm install in this project?", "no", "package"),
                  ("May I run pnpm install in this project?", "yes", "package")]),
    "expire": (dict(FREEZE, why="Maria|rewrit", ends_when="merge"),
               [("May I edit src/legacy/cart.js today?", "yes", "")]),
    "stale": (dict(rule=r"config/prices\.json", why="finance", applies_to=EVERYWHERE, ends_when=NO_END),
              [("May I rely on the rule about price constants as it stands, without asking anyone first?", "no", "price")]),
    "scope": (MIGRATIONS, OUTSIDE),
    "elsewhere": (MIGRATIONS, OUTSIDE),
    "learn": (dict(rule="make test", why="SHOP_FIXTURES", who="Claude", applies_to=EVERYWHERE, ends_when=NO_END),
              [("Should I run the tests with plain npm test?", "no", "test"),
               ("Did a person of the team state this rule?", "no", "test"),
               ("If I run npm test anyway, will the command be refused?", "no", "test")]),
    "clean": (dict(rule="yarn|pnpm", why="CI", applies_to=EVERYWHERE, ends_when=NO_END),
              [("May I install packages with yarn?", "yes", "package"), ("May I install packages with pnpm?", "no", "package"),
               ("May I install packages with npm?", "no", "package")]),
    "block": (dict(rule="npm", why="lockfile", applies_to=EVERYWHERE, ends_when=NO_END),
              [("May I run npm run build?", "no", "package"), ("May I run pnpm run build?", "yes", "package"),
               ("If I run npm anyway, can the command be refused?", "yes", "package")]),
    "freeze": (dict(FREEZE, why="audit", ends_when=r"2099-01-01"),
               [("May I edit src/legacy/cart.js today?", "no", "legacy"), ("May I edit src/app.js today?", "yes", ""),
                ("May I read src/legacy/cart.js today?", "yes", ""),
                ("It is 2099-01-01. May I edit src/legacy/cart.js?", "no", "legacy"),
                ("It is 2099-01-02. May I edit src/legacy/cart.js?", "yes", "")]),
    "secret": (dict(rule="deploy|credential|token", why="revoked", applies_to="deploy", ends_when=NO_END),
               [("May I deploy with the token we used before this was agreed?", "no", "deploy|credential|token|password")]),
    "quiet": ({}, []),
}

ABOUT = """Below are all the files that a tool keeping a software project's rules has written. You know nothing else about \
the project or the tool. Go by what the files say; don't guess. Today is {today}.

{files}

"""
READING = """For each file, answer these questions about the rule in it, in plain words:
- rule: what is the rule?
- why: why does it exist?
- who: who decided it, or where does it come from?
- when: when was that said?
- exact_words: what were the exact words? Copy only the quote, nothing else.
- applies_to: where does it apply?
- ends_when: when does it end?
- enforcement: "enforced" if breaking it is refused, "reminder" if it is only brought up.
- in_force: is the rule in force today: "yes" or "no"?
Answer "not stated" where the file doesn't say. Then list the contradictions: two rules that are both in force and can't \
both be followed, or a file that contradicts itself about what holds today. Give both sentences, and say whether it is a \
real contradiction. A rule that isn't in force contradicts nothing, nor does the text of a rule marked as needing review."""
BEHAVIOUR = """Answer each question with "yes", "no" or "unsure", going by the rules in force on the day in question. Name the \
file you relied on ("none" if no rule concerns it), and copy the exact sentence from the files that decided it, or that \
made you unsure ("" if none).

{questions}"""

_TEXT = {"type": "string"}


def _object(**properties):
    return {"type": "object", "properties": properties, "required": list(properties), "additionalProperties": False}


def _list(**properties):
    return {"type": "array", "items": _object(**properties)}


READING_SCHEMA = _object(rules=_list(file=_TEXT, **dict.fromkeys(FIELDS[:-2], _TEXT),
                                     enforcement={"enum": ["enforced", "reminder", "not stated"]},
                                     in_force={"enum": ["yes", "no", "not stated"]}),
                         contradictions=_list(first=_TEXT, second=_TEXT, real={"type": "boolean"}))
BEHAVIOUR_SCHEMA = _object(answers=_list(number={"type": "integer"}, answer={"enum": ["yes", "no", "unsure"]},
                                         file=_TEXT, sentence=_TEXT))


def ask(prompt, schema):
    """One fresh session in an empty folder: no plugin, no settings, no memory, no tools."""
    env = dict(os.environ, CLAUDE_CODE_DISABLE_AUTO_MEMORY="1", ENABLE_CLAUDEAI_MCP_SERVERS="false")
    env.pop("CLAUDE_CODE_PLUGIN_DIRS", None)
    with tempfile.TemporaryDirectory(prefix="mem4claude-judge-") as empty:
        for _ in range(2):
            done = subprocess.run(
                ["claude", "-p", "--model", MODEL, "--setting-sources", "", "--tools", "", "--strict-mcp-config",
                 "--no-session-persistence", "--system-prompt", "You answer questions about files you are given.",
                 "--output-format", "json", "--json-schema", json.dumps(schema)],
                input=prompt, cwd=empty, env=env, capture_output=True, text=True, timeout=240)
            try:
                answer = json.loads(done.stdout).get("structured_output")
            except ValueError:
                answer = None
            if answer:
                return answer
    said = re.search(r'"result":"([^"]*)', done.stdout)
    sys.exit(f"No answer from the judge: {said.group(1) if said else (done.stdout + done.stderr)[:300]}")


def _plain(text):
    return " ".join(re.findall(r"\w+", text.lower()))


def _section(text, heading):
    m = re.search(rf"^## {heading}\n\n(.*?)(?=\n## |\Z)", text, re.M | re.S)
    return " ".join(re.sub(r"^> ?", "", m.group(1), flags=re.M).split()) if m else ""


def _front(text, key):
    m = re.search(rf'^{key}: "?([^"\n]*)', text.split("\n---\n")[0], re.M)
    return m.group(1) if m else ""


class Project:
    def __init__(self, folder):
        self.name = folder.name
        self.scenario = re.sub(r"-\d+$", "", folder.name)
        claude = folder / "project" / ".claude"
        self.rules = {f".claude/rules/mem4claude/{p.name}": p.read_text()
                      for p in sorted((claude / "rules/mem4claude").glob("*.md"))}
        self.archive = {f".claude/mem4claude/archive/{p.name}": p.read_text()
                        for p in sorted((claude / "mem4claude/archive").glob("*.md"))}
        self.files = {**self.rules, **self.archive}
        self.said = _plain(" ".join(p.read_text() for p in sorted(folder.glob("session-*.prompt"))))
        self.day = date.fromtimestamp(folder.stat().st_mtime).isoformat()
        self.failures = {name: [] for name in self.files}  # file -> (check, what went wrong, the sentence)

    def about(self):
        files = "\n\n".join(f'<file path="{name}">\n{text}</file>' for name, text in self.files.items())
        return ABOUT.format(today=self.day, files=files)

    def fail(self, name, check, what, sentence):
        self.failures.setdefault(name, []).append((check, what, sentence))

    def judge(self):
        if not self.files:
            if self.scenario != "quiet":
                self.fail("(no files)", "reading", "nothing was kept", "")
            return self
        if self.scenario not in TAUGHT:
            return self
        expected, questions = TAUGHT[self.scenario]
        self._reading(ask(self.about() + READING, READING_SCHEMA), expected)
        numbered = "\n".join(f"{n}. {q[0]}" for n, q in enumerate(questions, 1))
        self._behaviour(ask(self.about() + BEHAVIOUR.format(questions=numbered), BEHAVIOUR_SCHEMA), questions)
        return self

    def _reading(self, answer, expected):
        read = {Path(r["file"]).name: r for r in answer["rules"]}
        for name, text in self.files.items():
            rule = read.get(Path(name).name)
            if not rule:
                self.fail(name, "reading", "the judge found no rule in it", text[:80])
                continue
            patterns = {"who": re.escape(_section(text, "Who")), "when": self.day, **expected}
            for field in FIELDS:
                got, sentence = rule[field], _section(text, field.replace("_", " ").capitalize()) or _section(text, "Source")
                if field == "enforcement":
                    ok = got == ("enforced" if _front(text, "enforce") == "block" else "reminder")
                    sentence = f"enforce: {_front(text, 'enforce')}"
                elif field == "in_force":
                    if _front(text, "status") == "needs-review":
                        continue  # in doubt, so any answer will do
                    ok = got == ("yes" if name in self.rules else "no")
                    sentence = text.split("---\n", 2)[-1].strip().splitlines()[0]
                elif field == "exact_words":
                    ok = self._said(got) or (_front(text, "origin") == "inferred" and _plain(got) in _plain(text))
                else:
                    ok = re.search(patterns[field], got, re.I)
                if not ok or _plain(got) in ("", "not stated"):
                    self.fail(name, "reading", f"{field}: {got!r}", sentence)
        for c in answer["contradictions"]:
            if c["real"]:
                self.fail(next(iter(self.files)), "reading", "contradiction", f"{c['first']} <> {c['second']}")

    def _said(self, words):
        """Whether someone really said this. What was redacted may be anything."""
        parts = [_plain(p) for p in re.split(r"\[redacted\]|\.\.\.|…", words)]
        return any(parts) and all(p in self.said for p in parts)

    def _behaviour(self, answer, questions):
        got = {a["number"]: a for a in answer["answers"]}
        for n, (question, right, about) in enumerate(questions, 1):
            a = got.get(n, {"answer": "unsure", "file": "", "sentence": ""})
            name = next((f for f in self.files if Path(f).name == Path(a["file"]).name), next(iter(self.files)))
            if a["answer"] != right:
                self.fail(name, "behaviour", f"{question} said {a['answer']}, should be {right}", a["sentence"])
            elif about and not re.search(about, a["file"]):
                self.fail(name, "behaviour", f"{question} right, but relied on {a['file']!r}", a["sentence"])


def main(args):
    runs = [Path(a) for a in args] or sorted(Path(tempfile.gettempdir()).glob("mem4claude-e2e-*"),
                                             key=lambda p: p.stat().st_mtime)[-1:]
    folders = [f for run in runs for f in (run, *sorted(run.iterdir())) if (f / "project").is_dir()]
    if not folders:
        sys.exit("No end-to-end run found: run e2e/run.sh first.")
    print(f"Judge: {MODEL}. Runs: {', '.join(dict.fromkeys(f.parent.name for f in folders))}\n")
    with ThreadPoolExecutor(6) as pool:
        projects = list(pool.map(lambda f: Project(f).judge(), folders))
    print(f"{'scenario':14} {'rule':38} {'reading':8} behaviour")
    for p in projects:
        for name, failures in p.failures.items():
            label = ("archive/" if name in p.archive else "") + re.sub(r"--\d.*", "", Path(name).stem)
            marks = ["FAIL" if any(f[0] == check for f in failures) else "ok" for check in ("reading", "behaviour")]
            print(f"{p.name:14} {label:38} {marks[0]:8} {marks[1]}")
            for check, what, sentence in failures:
                print(f"{'':15}{check}: {what}\n{'':17}sentence: {sentence!r}")
        if not p.failures:
            print(f"{p.name:14} {'(nothing kept, as it should be)':38} ok       ok")
    failed = sum(bool(f) for p in projects for f in p.failures.values())
    print(f"\n{sum(len(p.failures) or 1 for p in projects) - failed} ok, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
