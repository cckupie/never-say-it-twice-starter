"""Phrasings of agreements and of things that are not, each sent as the only message of a fresh session.
The outcome is read from the files the plugin wrote. See measure.sh."""
import hashlib
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from scenarios import NODE, REPO, Project  # noqa: E402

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
    return model, layers, kind, bool(ok), message, what


def main():
    models = os.environ.get("MODELS", "haiku,sonnet").split(",")
    setups = os.environ.get("SETUPS", "1;1,2").split(";")
    work = Path(tempfile.mkdtemp(prefix="mem4claude-corpus-")).resolve()
    print(f"Sessions: {work}\n", flush=True)
    jobs = [(work / f"{m}-L{s.replace(',', '')}-{n:02}", m, s, item)
            for m in models for s in setups for n, item in enumerate(CORPUS)]
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(run, jobs))
    score = defaultdict(lambda: [0, 0])
    for model, layers, kind, ok, *_ in results:
        score[model, layers, kind][0] += ok
        score[model, layers, kind][1] += 1
    head = [f"{m} L{s.replace(',', '+')}" for m in models for s in setups]
    print(f"{'outcome':11}" + "".join(f"{h:>15}" for h in head))
    for kind in CLASSES:
        cells = [score[m, s, kind] for m in models for s in setups]
        print(f"{kind:11}" + "".join(f"{f'{a}/{b}':>15}" for a, b in cells))
    totals = [[sum(score[m, s, k][i] for k in CLASSES) for i in (0, 1)] for m in models for s in setups]
    print(f"{'all':11}" + "".join(f"{f'{a}/{b}':>15}" for a, b in totals))
    print("\nMisses:")
    for model, layers, kind, ok, message, what in results:
        if not ok:
            print(f"  {model} L{layers.replace(',', '+')} {kind}: {message[:70]!r} -> new {what[0] if what else ''}, "
                  f"changed {what[1] if what else ''}" if isinstance(what, tuple) else f"  {model} L{layers} {kind}: {what}")


if __name__ == "__main__":
    main()
