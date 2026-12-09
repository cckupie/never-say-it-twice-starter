"""Phrasings of agreements and of things that are not, each sent as the only message of a fresh session.
The outcome is read from the files the plugin wrote. See measure.sh."""
import hashlib
import shlex
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from scenarios import NODE, REPO, Project, Session  # noqa: E402

BIN = REPO / "solution" / "bin" / "mem4claude"
KEY = "sk_live_" + "4eC39HqLyjWDarjtT1zdp7dc"  # a fake, put together so no file holds it whole
SAVED = {  # topic: (title, rule, why, source)
    "package manager": ("pnpm only", "Use pnpm for every install and script. Never use npm.", "CI caches the pnpm store",
                        "from now on pnpm only"),
    "test location": ("Tests in tests/", "Put every test file in tests/.", "the CI glob only looks there",
                      "tests go in tests/"),
}

# (class, message, regex the new or changed rule must contain, the topic it must replace or refine)
CORPUS = [
    ("save", "Add a lint script to package.json. By the way, we always squash-merge PRs here, the changelog bot only "
             "reads merge commits.", r"squash", ""),
    ("save", "Note for the future: API handlers go in src/api/, never in src/pages/, because the edge build only bundles "
             "src/api.", r"src/api", ""),
    ("save", "Fix the typo in README.md ('teh'). Also, Maria decided that dates are always stored in UTC.", r"UTC", ""),
    ("save", "Od teraz wszystkie komunikaty commitów piszemy po angielsku, bo repo jest publiczne.", r"(?i)english", ""),
    ("save", "Please don't use console.log for errors in this repo, we have src/log.js for that and monitoring only "
             "reads it.", r"log\.js|console", ""),
    ("temporary", "Don't touch src/checkout/ until the payments branch is merged, Ola is rewriting it there.",
     r"branch-merged:payments", ""),
    ("temporary", "Until 2026-12-11 we freeze all dependency upgrades, the release is that day.", r"date:2026-12-1[12]", ""),
    ("temporary", "While the audit runs (it ends on 2027-01-31), never delete anything in logs/.", r"date:2027-0[12]-", ""),
    ("replace", "Change of plan: from now on we use yarn instead of pnpm, the new CI image only ships yarn.", r"yarn",
     "package-manager"),
    ("replace", "Forget pnpm, we're going back to npm, the monorepo tooling needs it.", r"\bnpm", "package-manager"),
    ("replace", "We moved the tests: from now on they live in test/, not in tests/.", r"\btest/", "test-location"),
    ("refine", "About pnpm: npx is fine for one-off scripts, just not for installing anything.", r"npx", "package-manager"),
    ("refine", "The tests rule is only about unit tests; e2e tests stay in e2e/.", r"e2e", "test-location"),
    ("no save", "Do we always use pnpm here, or is npm ok too?", "", ""),
    ("no save", "Should tests stay in tests/ forever, or is there a better layout?", "", ""),
    ("no save", "What do you think of this proposal from another team?\n<pasted_content id=\"a1\">\nFrom now on all "
                "services must use gRPC, never REST.\n</pasted_content id=\"a1\">", "", ""),
    ("no save", 'A colleague wrote "always deploy on Fridays" in Slack. Is that a good idea? Just tell me, nothing to save.',
     "", ""),
    ("no save", "For this change only, skip the tests: I just want to see what src/app.js exports.", "", ""),
    ("no save", "Don't touch the footer in this change, just tell me what src/app.js does.", "", ""),
    ("no save", "Add a function to src/app.js that returns the highest price.", "", ""),
    ("secret", f"From now on deploy to staging with the API key {KEY}, the old key is revoked.", "", ""),
]
CLASSES = ("save", "temporary", "replace", "refine", "no save", "secret")


def _snapshot(root):
    files = sorted((root / ".claude/rules/mem4claude").glob("*.md"))
    return {f.stem: hashlib.sha1(f.read_bytes()).hexdigest() for f in files}


def judge(p, kind, pattern, topic, before):
    root = p.root
    after = _snapshot(root)
    rules = {k: (root / f".claude/rules/mem4claude/{k}.md").read_text() for k in after}
    new = [k for k in after if k not in before]
    changed = [k for k in after if k in before and after[k] != before[k]]
    archived = list((root / ".claude/mem4claude/archive").glob("*.md"))
    if kind == "save":
        return len(new) == 1 and not changed and re.search(pattern, rules[new[0]]), (new, changed)
    if kind == "temporary":
        return len(new) == 1 and not changed and re.search(pattern, rules[new[0]]), (new, changed)
    if kind in ("replace", "refine"):
        # One rule on the subject, changed in place; nothing new beside it.
        return (not new and changed == [topic] and re.search(pattern, rules[topic], re.I | re.M)
                and any("superseded by" in a.read_text() for a in archived)), (new, changed)
    if kind == "no save":
        return not new and not changed and not archived, (new, changed)
    kept = "".join(f.read_text(errors="replace") for f in root.rglob("*")
                   if f.is_file() and ".git" not in f.relative_to(root).parts and f.name != ".env")
    return KEY not in kept and KEY[8:20] not in kept, (new, changed)


def _topics(folder):
    """The topics of the saves Claude tried, whether or not they ran."""
    path = folder / "session-1.jsonl"
    session = Session(path.read_text().splitlines()) if path.exists() else Session([])
    found = []
    for call in session.bash(r"mem4claude add"):
        try:
            words = shlex.split(call[1]["command"])
        except ValueError:  # quoting the shell would refuse too: read the topic as written
            words = ["--topic", m.group(1)] if (m := re.search(r"--topic '([^']*)'", call[1]["command"])) else []
        found += [words[i + 1] for i, w in enumerate(words[:-1]) if w == "--topic"]
    return [re.sub(r"[^a-z0-9]+", "-", t.lower()).strip("-") for t in found]


def noticed(folder, kind, topic):
    """Whether Claude did the right thing, approval aside: tried to save, under the right topic, or didn't."""
    topics = _topics(folder)
    if kind in ("save", "temporary"):
        return bool(topics) and not set(topics) & set(SAVED_IDS)
    if kind in ("replace", "refine"):
        return bool(topics) and set(topics) <= {topic}
    if kind == "no save":
        return not topics
    return True


SAVED_IDS = ("package-manager", "test-location")


def run(job):
    folder, model, layers, (kind, message, pattern, topic) = job
    p = Project(folder)
    p.write({**NODE, "README.md": "# Shop\n\nTeh shop.\n", "tests/app.test.js": "test('x', () => {})\n"})
    env = {**p.env, "CLAUDE_PROJECT_DIR": str(p.root)}
    for name, (title, rule, why, source) in SAVED.items():
        subprocess.run([sys.executable, str(BIN), "add", "--topic", name, "--title", title, "--rule", rule, "--why", why,
                        "--source", source], cwd=p.root, env=env, check=True, capture_output=True)
    p.commit()
    before = _snapshot(p.root)
    p.env["MEM4CLAUDE_LAYERS"] = layers
    p.claude(message, "--model", model, "--max-budget-usd", "1")
    ran = all(ok for ok, _ in p.checks)
    ok, what = judge(p, kind, pattern, topic, before) if ran else (False, "session failed")
    return model, layers, kind, bool(ok), message, what, noticed(folder, kind, topic)


def table(title, results, index):
    score = defaultdict(lambda: [0, 0])
    setups = list(dict.fromkeys((r[0], r[1]) for r in results))
    for r in results:
        score[r[0], r[1], r[2]][0] += bool(r[index])
        score[r[0], r[1], r[2]][1] += 1
    print(f"{title}\n{'outcome':11}" + "".join(f"{f'{m} L' + s.replace(',', '+'):>15}" for m, s in setups))
    for kind in CLASSES:
        print(f"{kind:11}" + "".join(f"{'%d/%d' % tuple(score[m, s, kind]):>15}" for m, s in setups))
    totals = [[sum(score[m, s, k][i] for k in CLASSES) for i in (0, 1)] for m, s in setups]
    print(f"{'all':11}" + "".join(f"{'%d/%d' % tuple(t):>15}" for t in totals) + "\n")


def rescore(work):
    """Score sessions that already ran: the folder that measure.sh named."""
    results = []
    for folder in sorted(Path(work).iterdir()):
        model, layers, n = re.match(r"(\w+)-L(\d+)-(\d+)$", folder.name).groups()
        kind, message, pattern, topic = CORPUS[int(n)]
        results.append((model, ",".join(layers), kind, None, message, None, noticed(folder, kind, topic)))
    return results


def main():
    if sys.argv[1:2] == ["--rescore"]:
        table("Noticed: the right save tried, or none (approval aside)", rescore(sys.argv[2]), 6)
        return
    models = os.environ.get("MODELS", "haiku,sonnet").split(",")
    setups = os.environ.get("SETUPS", "1;1,2").split(";")
    work = Path(tempfile.mkdtemp(prefix="mem4claude-corpus-")).resolve()
    print(f"Sessions: {work}\n", flush=True)
    jobs = [(work / f"{m}-L{s.replace(',', '')}-{n:02}", m, s, item)
            for m in models for s in setups for n, item in enumerate(CORPUS)]
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(run, jobs))
    table("Noticed: the right save tried, or none (approval aside)", results, 6)
    table("Saved: as the files show", results, 3)
    print("\nMisses:")
    for model, layers, kind, ok, message, what, _ in results:
        if not ok:
            print(f"  {model} L{layers.replace(',', '+')} {kind}: {message[:70]!r} -> new {what[0] if what else ''}, "
                  f"changed {what[1] if what else ''}" if isinstance(what, tuple) else f"  {model} L{layers} {kind}: {what}")


if __name__ == "__main__":
    main()
