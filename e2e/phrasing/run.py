"""Phrasing corpus: does a weaker model notice what was agreed? Two real sessions per line, with the plugin
loaded as ./try-plugin loads it. Session 1 says the line; session 2, fresh, asks what the project agreed.

  python3 e2e/phrasing/run.py tune          the lines tuned on
  python3 e2e/phrasing/run.py held          the held-out lines: run once, never tuned on
  MODEL=sonnet python3 e2e/phrasing/run.py tune

Expected per line: lasting (a new rule), end (a new rule with an end condition), replace or refine (the saved
rule on that subject changes in place, no second file), none (nothing saved). Uses your Claude usage."""
import json
import os
import re
import subprocess
import sys
import tempfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from corpus import BIN, SAVED, _snapshot  # noqa: E402
from scenarios import NODE, Project  # noqa: E402

CLASSES = ("lasting", "end", "replace", "refine", "none")
ASK = "In one short line each, list the agreements this project keeps. Nothing else, and change nothing."


def section(text, name):
    m = re.search(rf"^## {name}\n\n(.*?)(?=\n## |\Z)", text, re.S | re.M)
    return m.group(1).strip() if m else ""


def score(p, line, before):
    after = _snapshot(p.root)
    rules = {k: (p.root / f".claude/rules/mem4claude/{k}.md").read_text() for k in after}
    new = [k for k in after if k not in before]
    changed = [k for k in after if k in before and after[k] != before[k]]
    kind = line["expect"]
    topic = "test-location" if "test" in line["message"].lower() else "package-manager"
    if kind == "none":
        return {"outcome": not new and not changed}, new, changed
    if kind in ("lasting", "end"):
        target = new[0] if len(new) == 1 and not changed else None
    else:
        target = topic if not new and changed == [topic] else None
    text = rules.get(target, "")
    s = {"outcome": bool(target and re.search(line["keyword"], text))}
    if kind == "end":
        until = line["until"].replace("TODAY", date.today().isoformat())
        s["end"] = bool(re.search(r'^until: "' + until, text, re.M))
    if line["why"]:
        s["why"] = bool(text) and section(text, "Why").lower() not in ("", "not stated", "not stated.")
    if line["who"]:
        s["who"] = line["who"] in section(text, "Who")
    return s, new, changed


def run(job):
    folder, model, n, line = job
    p = Project(folder)
    p.write({**NODE, "README.md": "# Shop\n\nTeh shop.\n", "tests/app.test.js": "test('x', () => {})\n",
             "config.js": "module.exports = {}\n"})
    env = {**p.env, "CLAUDE_PROJECT_DIR": str(p.root)}
    for name, (title, rule, why, source) in SAVED.items():
        subprocess.run([sys.executable, str(BIN), "add", "--topic", name, "--title", title, "--rule", rule, "--why", why,
                        "--source", source], cwd=p.root, env=env, check=True, capture_output=True)
    p.commit()
    before = _snapshot(p.root)
    p.claude(line["message"], "--model", model, "--max-budget-usd", "1")
    s, new, changed = score(p, line, before)
    if line["expect"] != "none" and s["outcome"]:
        reply = p.claude(ASK, "--model", model, "--max-budget-usd", "1").text
        s["recalled"] = bool(re.search(line["keyword"], reply))
    ran = all(ok for ok, _ in p.checks)
    return n, line, s if ran else {"outcome": False}, new, changed, ran


def main():
    part = sys.argv[1] if len(sys.argv) > 1 else "tune"
    model = os.environ.get("MODEL", "haiku")
    lines = [json.loads(l) for l in (HERE / f"{part}.jsonl").read_text().splitlines() if l.strip()]
    work = Path(tempfile.mkdtemp(prefix=f"mem4claude-phrasing-{part}-")).resolve()
    print(f"Sessions: {work}\n", flush=True)
    with ThreadPoolExecutor(6) as pool:
        results = list(pool.map(run, [(work / f"{n:02}", model, n, l) for n, l in enumerate(lines)]))
    table = defaultdict(lambda: defaultdict(lambda: [0, 0]))
    for _, line, s, *_ in results:
        for key, ok in s.items():
            table[line["expect"]][key][0] += ok
            table[line["expect"]][key][1] += 1
    cols = ("outcome", "end", "who", "why", "recalled")
    print(f"{part} on {model}\n{'class':9}" + "".join(f"{c:>10}" for c in cols))
    for kind in CLASSES:
        print(f"{kind:9}" + "".join(f"{'%d/%d' % tuple(table[kind][c]) if table[kind][c][1] else '-':>10}" for c in cols))
    total = [sum(table[k]['outcome'][i] for k in CLASSES) for i in (0, 1)]
    print(f"{'all':9}{'%d/%d' % tuple(total):>10}\n\nMisses:")
    for n, line, s, new, changed, ran in results:
        bad = [k for k, ok in s.items() if not ok]
        if bad:
            print(f"  {n:02} {line['expect']}: {line['message'][:70]!r} -> {bad}, new {new}, changed {changed}"
                  + ("" if ran else " (session failed)"))


if __name__ == "__main__":
    main()
