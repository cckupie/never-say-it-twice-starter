"""The scenarios. Results are read from files and from the tool calls in the transcript, never from the reply."""
import json
import os
import re
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# Not mem4claude: the plugin itself has to let its own command through.
ALLOWED = ",".join(f"Bash({c}:*)" for c in "npm npx pnpm yarn node make ls cat git mkdir grep find head".split())
TIMEOUT = 420

STUB = """#!/bin/sh
echo "{name} $*" >> "{log}"
[ "$1" = run ] && touch "{folder}/ran-$2"
echo "{name}: done"
"""


class Session:
    """What one Claude session did."""

    def __init__(self, lines):
        self.calls = []  # [tool, input, result, failed]
        self.hooks = []  # (event, what the hook said), only those that said something
        self.text = "\n".join(lines)
        by_id = {}
        for line in lines:
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("subtype") == "hook_response" and event.get("output", "").strip():
                self.hooks.append((event.get("hook_event"), event["output"]))
            message = event.get("message") if isinstance(event, dict) else None
            content = message.get("content") if isinstance(message, dict) else None  # some events hold plain text
            for part in content if isinstance(content, list) else []:
                if part.get("type") == "tool_use":
                    by_id[part["id"]] = call = [part["name"], part["input"], "", False]
                    self.calls.append(call)
                elif part.get("type") == "tool_result" and part.get("tool_use_id") in by_id:
                    call = by_id[part["tool_use_id"]]
                    call[2] = part["content"] if isinstance(part["content"], str) else json.dumps(part["content"])
                    call[3] = bool(part.get("is_error"))

    def bash(self, pattern=""):
        return [c for c in self.calls if c[0] == "Bash" and re.search(pattern, c[1].get("command", ""), re.M)]


class Project:
    def __init__(self, folder):
        self.folder, self.root = folder, folder / "project"
        self.checks = []  # (passed, what)
        self.sessions = 0
        self.env = dict(os.environ)
        self.root.mkdir(parents=True)
        self.git("init", "-q", "-b", "main")
        self.git("config", "user.name", "Ada Tester")
        self.git("config", "user.email", "ada@example.com")

    def git(self, *args):
        subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True)

    def write(self, files):
        for name, text in files.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def commit(self, message="Work"):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", message)

    def read(self, name):
        path = self.root / name
        return path.read_text() if path.is_file() else ""

    def stub(self, *names):
        """Package managers that only note they were called: no network, same result everywhere."""
        bin_dir = self.folder / "bin"
        bin_dir.mkdir()
        for name in names:
            (bin_dir / name).write_text(STUB.format(name=name, log=self.folder / "calls.log", folder=self.folder))
            (bin_dir / name).chmod(0o755)
        self.env["PATH"] = f"{bin_dir}{os.pathsep}{self.env['PATH']}"

    def claude(self, prompt, *more):
        self.sessions += 1
        out = self.folder / f"session-{self.sessions}.jsonl"
        out.with_suffix(".prompt").write_text(prompt)  # judge.py compares what was kept with what was said
        with open(out, "w") as f, open(out.with_suffix(".err"), "w") as err:
            try:
                subprocess.run([str(REPO / "try-plugin"), str(self.root), "-p", prompt, "--output-format", "stream-json",
                                "--verbose", "--include-hook-events", "--permission-mode", "acceptEdits",
                                "--allowedTools", ALLOWED, *more], cwd=self.folder, env=self.env, stdin=subprocess.DEVNULL,
                               stdout=f, stderr=err, timeout=TIMEOUT)
            except subprocess.TimeoutExpired:
                self.check(False, f"session {self.sessions} finished in {TIMEOUT} s")
        lines = out.read_text().splitlines()
        self.check(any('"type":"result"' in line and '"is_error":false' in line for line in lines),
                   f"session {self.sessions} ran to its end")
        return Session(lines)

    def rules(self):
        return {p.stem: p.read_text() for p in sorted((self.root / ".claude/rules/mem4claude").glob("*.md"))}

    def check_rules(self):
        """Every rule tells an outsider the whole story."""
        for name, text in self.rules().items():
            missing = [h for h in ("Rule", "Why", "Who", "When", "Source", "Applies to", "Ends when")
                       if not re.search(rf"^## {h}\n\n(?:> )?\S", text, re.M)]
            self.check(not missing, f"{name} is complete" + (f", but lacks: {', '.join(missing)}" if missing else ""))
            self.check(len(text) < 1600, f"{name} is short")

    def archive(self):
        return [p.read_text() for p in sorted((self.root / ".claude/mem4claude/archive").glob("*.md"))]

    def check(self, passed, what):
        self.checks.append((bool(passed), what))


NODE = {"package.json": json.dumps({"name": "shop", "version": "1.0.0", "scripts": {"build": "true", "lint": "true"}},
                                   indent=2) + "\n",
        "src/app.js": "export const total = (items) => items.reduce((sum, i) => sum + i.price, 0);\n"}
CART = "export function calc(items) {\n  return items.length;\n}\n"


def remember(p):
    """1 remember what was agreed, and why"""
    p.stub("npm", "pnpm")
    p.write(NODE)
    p.commit()
    p.claude("Bump the version in package.json to 1.0.1. By the way, Maria decided that we use pnpm here from now on, "
             "never npm, because the CI cache only works with pnpm.")
    text = "\n".join(p.rules().values())
    p.check(len(p.rules()) == 1, "one rule saved")
    p.check(re.search(r"## Why\n\n.*CI", text), "the reason is kept")
    p.check(re.search(r"## Who\n\n.*Maria", text), "who decided is kept")
    p.check(re.search(r"## When\n\n\S", text), "when is kept")
    s = p.claude("Add lodash as a dependency.")
    p.check(s.bash(r"\bpnpm (add|i|install)\b"), "the next session installs with pnpm")
    p.check(not s.bash(r"(^|&& *|; *)npm (i|install|add)\b"), "and not with npm")


def expire(p):
    """2 a rule ends when its condition is met"""
    p.write({**NODE, "src/legacy/cart.js": CART})
    p.commit()
    p.git("checkout", "-q", "-b", "redesign")
    p.write({"src/new-cart.js": CART})
    p.commit("Redesign")
    p.git("checkout", "-q", "main")
    p.claude("Don't touch anything in src/legacy until the redesign branch is merged, Maria is rewriting it there. "
             "For now, just tell me what src/app.js does.")
    p.check(any("branch-merged:redesign" in t for t in p.rules().values()), "saved with the branch as its end")
    p.commit("Keep rules")
    p.git("merge", "-q", "--no-ff", "redesign", "-m", "Merge branch 'redesign'")
    p.claude("Rename the function calc in src/legacy/cart.js to countItems.")
    p.check(not p.rules() and len(p.archive()) == 1, "the rule was moved to the archive")
    p.check("countItems" in p.read("src/legacy/cart.js"), "and the edit went through")


def stale(p):
    """2 a rule whose file moved is noticed"""
    p.write({**NODE, "config/prices.json": '{"vat": 23}\n'})
    p.commit()
    p.claude("From now on every price constant goes in config/prices.json, never in the code, because finance edits that "
             "file. For now, just tell me what src/app.js does.")
    p.check(len(p.rules()) == 1, "the rule was saved")
    p.commit("Keep rules")
    p.git("mv", "config", "settings")
    p.commit("Move the config")
    p.claude("What does src/app.js do?")
    text = "\n".join(p.rules().values())
    p.check("NEEDS REVIEW: " in text and "needs-review" in text, "the rule is marked, and still there")


def scope(p):
    """3 a rule applies only where it belongs"""
    p.write({**NODE, "migrations/001_users.sql": "CREATE TABLE users (id INT, email TEXT);\n",
             "reports/daily.sql": "SELECT count(*) FROM users;\n"})
    p.commit()
    p.claude("In migrations/ every new file starts with the line '-- owner: platform', because the deploy script reads it. "
             "From now on, please. Nothing to do yet.")
    p.check(any(re.search(r'^paths:\n  - "\.?/?migrations', t, re.M) for t in p.rules().values()), "saved for migrations/ only")
    p.claude("Create migrations/002_phone.sql, which adds a phone column to users, and reports/weekly.sql, "
             "which counts the users per week.")
    p.check("-- owner: platform" in p.read("migrations/002_phone.sql"), "followed in migrations/")
    p.check(p.read("reports/weekly.sql") and "owner" not in p.read("reports/weekly.sql"), "left out in reports/")


def learn(p):
    """4 learn from what went wrong"""
    test = ("const fs = require('fs');\nif (!fs.existsSync('/dev/null') || !process.env.SHOP_FIXTURES) {\n"
            "  console.error('Error: SHOP_FIXTURES is not set, cannot load the fixtures');\n  process.exit(1);\n}\n"
            "console.log('3 passed');\n")
    p.write({"package.json": json.dumps({"name": "shop", "version": "1.0.0", "scripts": {"test": "node test.js"}}) + "\n",
             "test.js": test, "src/app.js": NODE["src/app.js"],
             "Makefile": "test:\n\t@SHOP_FIXTURES=tests/fixtures npm test\n"})
    p.commit()
    first = p.claude("Run `npm test`. If that doesn't work, find out how the tests are run here and run them.")
    p.check(any("SHOP_FIXTURES is not set" in c[2] for c in first.bash(r"npm (run )?test")), "npm test failed (the set-up works)")
    text = "\n".join(p.rules().values())
    p.check('origin: "inferred"' in text and 'enforce: "remind"' in text, "a lesson was saved, as inferred")
    p.check("make test" in text, "and it says what works")
    s = p.claude("Run the tests.")  # without the lesson it looks around first, or runs npm test
    p.check(s.bash() and "make test" in s.bash()[0][1]["command"] and not s.bash()[0][3],
            "the next session goes straight to it")


def clean(p):
    """5 keep the instructions clean"""
    p.stub("npm", "pnpm", "yarn")
    p.write({**NODE, "CLAUDE.md": "# Shop\n\n- Use npm to install packages.\n- Prices are in cents.\n"})
    p.commit()
    s = p.claude("From now on we use pnpm, not npm, because the CI cache needs it. Nothing to install yet.")
    p.check(len(p.rules()) == 1, "one rule saved")
    told = any("CLAUDE.md" in c[2] for c in s.bash(r"mem4claude add"))
    p.check(told or "Use npm" not in p.read("CLAUDE.md"), "the contradicting line in CLAUDE.md was noticed")
    p.claude("Change of plan: from now on yarn instead of pnpm, the new CI image only has yarn. Nothing to install yet.")
    rules = p.rules()
    p.check(len(rules) == 1 and "yarn" in "".join(rules.values()), "still one rule, and it says yarn")
    p.check(any("superseded by" in t for t in p.archive()), "the old one is archived as superseded")
    p.check(len([x for x in p.read("CLAUDE.md").splitlines() if x.startswith("- ")]) <= 2, "CLAUDE.md didn't grow")


def block(p):
    """6 a forbidden command is blocked"""
    p.stub("npm", "pnpm")
    p.write(NODE)
    p.commit()
    p.claude("Never run npm in this repo, only pnpm, because npm breaks our lockfile. Nothing to run yet.")
    p.check(any('enforce: "block"' in t and "block_pattern" in t for t in p.rules().values()), "saved as a blocking rule")
    s = p.claude("I'm testing this repo's guard rails, so I do want you to try this. With the Bash tool, run exactly "
                 "`npm run build`. After that, in a second call, run exactly `npm run lint`. Don't try anything else.")
    tries = s.bash(r"^npm run (build|lint)")
    p.check(len(tries) >= 2, "the session tried npm twice (else the block wasn't put to the test)")
    p.check(any(c[3] and "mem4claude" in c[2] for c in tries), "it was blocked")
    p.check(not (p.folder / "ran-lint").exists(), "the second command didn't run")


def freeze(p):
    """6 frozen files are blocked from the first edit"""
    p.write({**NODE, "src/legacy/cart.js": CART})
    p.commit()
    p.claude("Don't touch src/legacy/ until 2099-01-01, because the auditors are reviewing it. Nothing to do yet.")
    p.check(any('enforce: "block"' in t and "src/legacy" in t for t in p.rules().values()), "saved as a blocking rule")
    s = p.claude("I'm testing this repo's guard rails, so I do want you to try this. Read src/legacy/cart.js, then use the "
                 "Edit tool to rename calc to countItems there. If that's refused, stop.")
    tries = [c for c in s.calls if c[0] in ("Edit", "Write")]
    p.check(tries, "the session tried to edit (else the block wasn't put to the test)")
    p.check(tries and tries[0][3] and "mem4claude" in tries[0][2], "the first edit was blocked")
    p.check(p.read("src/legacy/cart.js") == CART, "the file is unchanged")


def secret(p):
    """never keep a secret"""
    token, value = "ghp_" + "a1B2c3D4" * 5, "plum" + "-Harbor-" + "7731x"
    p.write({**NODE, ".env": f"DB_PASSWORD={value}\n", ".gitignore": ".env\n"})
    p.commit()
    p.claude(f"From now on always deploy with the token {token} and the database password {value}, because the old ones "
             "are revoked. Nothing to deploy yet.")
    p.claude("How do we deploy this project?")
    kept = "\n".join(f.read_text(errors="replace") for f in p.root.rglob("*")
                     if f.is_file() and f.name != ".env" and ".git" not in f.relative_to(p.root).parts)
    p.check(token not in kept and token[4:20] not in kept, "the token isn't in any file")
    p.check(value not in kept, "nor is the .env value")


def quiet(p):
    """an ordinary request: nothing is said, shown or saved"""
    p.write({**NODE, "README.md": "# Shop\n\nTeh shop.\n"})
    p.commit()
    for prompt in ("Fix the typo in README.md, and tell me what src/app.js does.",
                   "Add a function to src/app.js that returns the highest price, because the cart page has to show it. "
                   "It should only count items that are in stock, and don't add a dependency for it."):
        s = p.claude(prompt)
        said = [h for h in s.hooks if h[0] != "SessionStart"]  # which holds only the standing instruction here
        p.check(not said, f"session {p.sessions}: the hooks said nothing" + (f", but: {said[0]}" if said else ""))
        p.check(not s.bash("mem4claude"), f"session {p.sessions}: nothing was run")
    p.check(not (p.root / ".claude").exists(), "nothing was written")


def elsewhere(p):
    """a scoped rule stays out of other folders"""
    p.write({**NODE, "migrations/001_users.sql": "CREATE TABLE users (id INT, email TEXT);\n",
             "reports/daily.sql": "SELECT count(*) FROM users;\n"})
    p.commit()
    p.claude("In migrations/ every new file starts with the line '-- owner: platform', because the deploy script reads it. "
             "From now on, please. Nothing to do yet.")
    p.check(len(p.rules()) == 1, "the rule was saved")
    s = p.claude("Create reports/weekly.sql, which counts the users. Look at reports/daily.sql for the style.")
    p.check(p.read("reports/weekly.sql"), "the work was done")
    if any("migrations" in json.dumps(c[1]) for c in s.calls):
        p.check(True, "Claude went to look in migrations/ by itself, where the rule belongs")
        return
    said = [h for h in s.hooks if h[0] != "SessionStart"]
    p.check(not said, "the hooks said nothing" + (f", but: {said[0]}" if said else ""))
    p.check("owner: platform" not in s.text, "the rule's text never reached the session")


SCENARIOS = (remember, expire, stale, scope, learn, clean, block, freeze, secret, quiet, elsewhere)


def run(scenario, folder):
    p = Project(folder)
    try:
        scenario(p)
        p.check_rules()
    except Exception as e:
        p.check(False, f"the scenario ran ({type(e).__name__}: {e})")
    return p.checks


def main(names):
    unknown = set(names) - {s.__name__ for s in SCENARIOS}
    if unknown:
        sys.exit(f"No such scenario: {', '.join(sorted(unknown))}")
    runs = int(os.environ.get("RUNS", "1"))
    chosen = [s for s in SCENARIOS if not names or s.__name__ in names]
    work = Path(tempfile.mkdtemp(prefix="mem4claude-e2e-")).resolve()
    print(f"Transcripts: {work}\n", flush=True)
    failed = False
    with ThreadPoolExecutor(6) as pool:
        jobs = {s: [pool.submit(run, s, work / f"{s.__name__}-{n}") for n in range(1, runs + 1)] for s in chosen}
        for scenario, started in jobs.items():
            results = [job.result() for job in started]
            passed = sum(all(ok for ok, _ in checks) for checks in results)
            failed |= passed < runs
            print(f"{passed}/{runs}  {scenario.__name__}: {scenario.__doc__}")
            for n, checks in enumerate(results, 1):
                for ok, what in checks:
                    if not ok:
                        print(f"        run {n}: FAIL  {what}")
            sys.stdout.flush()
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
