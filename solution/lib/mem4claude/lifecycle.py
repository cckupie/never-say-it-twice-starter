"""When rules end or go stale. Looks only at the files and the local git data: no network."""
import json
import os
import re
import subprocess
import time
from collections import Counter
from datetime import date, datetime, timedelta
from pathlib import Path
from threading import Thread

from .redact import env_values, redact
from .store import Store

GIT_TIMEOUT = 2  # seconds per call
BUDGET = 5       # seconds for all rules at session start; the hook is stopped after 10


class _Unknown(Exception):
    """Git didn't answer, so nothing can be concluded."""


_answers = None  # what git said during a sweep: rules often ask the same


def _git(root, *args, stdin=None):
    """What git printed, or None if it failed."""
    key = (str(root), args, stdin)
    if _answers is not None and key in _answers:
        return _answers[key]
    env = {k: v for k, v in os.environ.items() if k not in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE")}
    # No lazy fetch: in a partial clone, even reading history could go to the network.
    env.update(GIT_NO_LAZY_FETCH="1", GIT_OPTIONAL_LOCKS="0")
    if args[0] != "check-ignore":  # which refuses it
        env["GIT_LITERAL_PATHSPECS"] = "1"
    feed = {"stdin": subprocess.DEVNULL} if stdin is None else {"input": stdin}
    try:
        done = subprocess.run(["git", *args], cwd=str(root), env=env, timeout=GIT_TIMEOUT,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **feed)
    except (OSError, subprocess.SubprocessError) as e:
        raise _Unknown from e
    answer = done.stdout.decode("utf-8", "surrogateescape") if done.returncode == 0 else None
    if _answers is not None:
        _answers[key] = answer
    return answer


def _bytes(text):
    return (text or "").encode("utf-8", "surrogateescape")


def _last_commit(root, path, where="HEAD"):
    """The last commit that touched a file or folder, or ""."""
    return (_git(root, "log", "-1", "--format=%H", where, "--", path) or "").strip()


def _inside(root, value):
    """`value` as a path relative to the project, or None if it isn't a path inside it."""
    value = value.strip()
    try:
        root = Path(root).resolve()
        # Follows links, so that one leading outside is noticed.
        rel = (root / value).resolve().relative_to(root).as_posix()
    except (OSError, ValueError, RuntimeError):
        return None
    if rel == ".":
        return None
    return rel if os.path.isabs(value) else os.path.normpath(value).replace(os.sep, "/")


# ---------------------------------------------------------------- ending

def has_ended(rule, root):
    """Whether the rule's `until` condition is met. False when there is none or it can't be told:
    wrongly ending a rule is worse than keeping it."""
    kind, _, value = (rule.until or "").partition(":")
    value = value.strip()
    if not value:
        return False
    try:
        if kind == "date":
            # The date itself is included: "until Friday" still holds on Friday, and ends on Saturday.
            return date.today() > datetime.strptime(value, "%Y-%m-%d").date()
        if kind == "tag-exists":
            return _git(root, "rev-parse", "-q", "--verify", f"refs/tags/{value}") is not None
        if kind == "branch-merged":
            return _branch_merged(root, value, _entry(Store(root).state(), rule.id), rule.when)
        if kind in ("file-exists", "file-gone"):
            rel = _inside(root, value)
            if not rel:
                return False
            exists = (Path(root) / rel).exists()
            if kind == "file-exists":
                return exists
            return not exists and _was_there(root, rel, _entry(Store(root).state(), rule.id))
    except (_Unknown, OSError, ValueError):
        pass
    return False


def _was_there(root, rel, entry):
    """Whether a missing file really was removed. A file that never existed, or that lives only on a
    branch that isn't checked out, is not "gone"."""
    if _last_commit(root, rel):
        return True
    return f"file:{rel}" in entry.get("held", []) and not _last_commit(root, rel, "--all")


def _branch_name(value):
    return re.sub(r"^(?:refs/heads/|refs/remotes/origin/|origin/)", "", value.strip())


def _branch_refs(root, branch):
    """(name of the default branch, its commits, the commits of `branch`): local and on origin."""
    origin, names, refs = "refs/remotes/origin/", ["main", "master"], {}
    for _ in range(2):  # again if the default branch turns out to have another name
        wanted = [place + name for name in (*names, branch) for place in ("refs/heads/", origin)]
        out = _git(root, "for-each-ref", "--format=%(objectname) %(refname) %(symref)", origin + "HEAD", *wanted) or ""
        lines = [line.split(" ") for line in out.splitlines()]
        refs = {ref: sha for sha, ref, _ in lines}
        head = next((symref[len(origin):] for _, ref, symref in lines if ref == origin + "HEAD" and symref), None)
        known, names = names, [head] if head else names
        if not head or head in known:
            break

    def commits(name):
        found = (refs.get(f"refs/heads/{name}"), refs.get(f"refs/remotes/origin/{name}"))
        return list(dict.fromkeys(sha for sha in found if sha))

    default = next((name for name in names if commits(name)), None)
    return default, commits(default), commits(branch)


def _contained(root, sha, bases):
    return any(_git(root, "merge-base", "--is-ancestor", sha, base) is not None for base in bases)


def _copied(root, sha, base):
    """Whether the branch at `sha` got into `base` as other commits: rebased, or squashed into one."""
    fork = (_git(root, "merge-base", base, sha) or "").strip()
    if not fork:
        return False

    def patch_ids(patch):
        out = _git(root, "patch-id", "--stable", stdin=_bytes(patch)) or ""
        return {line.split()[0] for line in out.splitlines()}

    def whole():
        return patch_ids(_git(root, "diff-tree", "-p", fork, sha))

    def recent():
        return patch_ids(_git(root, "log", "-p", "--no-merges", "-n", "100", "--format=commit %H", f"{fork}..{base}"))

    # At the same time: most of it is waiting for git, and a session is waiting for us.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(3) as pool:
        cherry, one, all_recent = pool.submit(_git, root, "cherry", base, sha), pool.submit(whole), pool.submit(recent)
        lines = (cherry.result() or "").splitlines()
        rebased = bool(lines) and all(line.startswith("-") for line in lines)
        return rebased or bool(one.result() & all_recent.result())


def _branch_merged(root, value, entry, since):
    """Whether the branch got into the default branch.

    That its tip is in there is not enough: so is the tip of a branch just created. There has to be a
    sign that it had commits of its own."""
    branch = _branch_name(value)
    default, bases, tips = _branch_refs(root, branch)
    if not bases or branch == default:
        return False
    if entry.get("compared") == [*tips, *bases]:
        return False  # compared at an earlier session start, and nothing moved since
    copied = False
    for tip in tips:
        if not _contained(root, tip, bases):
            if not any(_copied(root, tip, base) for base in bases):
                return False
            copied = True
    if copied:
        return True
    # From here on, either all of the branch is in, or it was deleted.
    name, seen = entry.get("branch") or (None, None)
    if name == branch and (_contained(root, seen, bases) or any(_copied(root, seen, base) for base in bases)):
        return True
    # A merge from before the rule was made is about an older branch of that name.
    try:
        since = (datetime.strptime(since, "%Y-%m-%d") - timedelta(days=1)).timestamp()
    except (ValueError, OverflowError):
        since = 0
    return (_merge_commit(root, branch, default, bases, tips, since)
            or _fast_forwarded(root, branch, default, since)
            or _committed_on(root, branch, bases))


def _merge_commit(root, branch, default, bases, tips, since):
    """Whether a merge commit names the branch, or has it as the side that was merged in."""
    name = re.escape(branch)
    named = re.compile(rf"Merge (?:remote-tracking )?branch '(?:origin/)?{name}'(?: |$)"
                       rf"|Merge pull request #\d+ from [^/\s]+/{name}(?: |$)"
                       rf"|Merge pull request \d+ from {name} into "
                       rf"|Merged in {name} \(pull request ")
    update = re.compile(rf"Merge (?:remote-tracking )?branch '(?:origin/)?{re.escape(default)}'")
    tips = set(tips)
    if tips:
        # A branch without commits of its own sits on the default branch's main line, which may itself
        # have been merged into some other branch.
        for base in bases:
            tips -= set((_git(root, "rev-list", "--first-parent", base) or "").split())
    for base in bases:
        log = _git(root, "log", "--merges", "-n", "2000", "--format=%ct%x09%P%x09%s", base) or ""
        for line in log.splitlines():
            when, parents, subject = line.split("\t", 2)
            if int(when) >= since and named.match(subject):
                return True
            if tips & set(parents.split()[1:]) and not update.match(subject):
                return True
    return False


def _fast_forwarded(root, branch, default, since):
    """A fast-forward leaves no commit, but git notes it in the log of where the default branch has been."""
    log = _git(root, "log", "-g", "--date=unix", "--format=%gd%x09%gs", f"refs/heads/{default}", "--") or ""
    moved = re.compile(rf"(?:merge (?:origin/)?|pull(?: -\S+)* \S+ ){re.escape(branch)}: ")
    for line in log.splitlines():
        at, _, what = line.partition("\t")
        when = re.search(r"@\{(\d+)", at)
        if moved.match(what) and when and int(when.group(1)) >= since:
            return True
    return False


def _committed_on(root, branch, bases):
    """Whether the last commit made on the branch itself is in the default branch."""
    log = _git(root, "log", "-g", "--format=%H%x09%gs", f"refs/heads/{branch}", "--") or ""
    for line in log.splitlines():
        sha, _, what = line.partition("\t")
        rebased = re.match(r"rebase.*\(finish\).* onto (\w+)", what)
        if rebased:
            own = not sha.startswith(rebased.group(1))
        else:
            own = re.match(r"commit(?! \(initial\))|cherry-pick|revert|am\b", what)
        if own:
            return _contained(root, sha, bases)
    return False


# ---------------------------------------------------------------- going stale
#
# What a rule talks about is turned into checks, named "file:src/a.ts", "script:build" (package.json),
# "target:test" (Makefile) or "paths:[globs]". Only a check that once held can break, so the state keeps,
# for each rule:
#   held    checks seen to hold
#   broken  the ones the rule is marked for now
#   branch  [name, commit] of an `until` branch, from when it had unmerged commits
#   compared  where that branch and the default branch were when the sweep found it unmerged

def _entry(state, rule_id):
    entries = state.get("lifecycle")
    entry = entries.get(rule_id) if isinstance(entries, dict) else None
    return entry if isinstance(entry, dict) else {}


class _Project:
    """The project's files, each read at most once."""

    def __init__(self, root):
        self.root = Path(root)
        self._files = self._scripts = self._targets = None

    def holds(self, check):
        """True, False, or None when it can't be told."""
        kind, _, value = check.partition(":")
        try:
            if kind == "file":
                return (self.root / value).exists()
            if kind == "script":
                return self._in_package_json(value)
            if kind == "target":
                return self._in_makefile(value)
            return self._matches(json.loads(value))
        except (_Unknown, OSError, ValueError, TypeError, AttributeError, re.error):
            return None

    def _in_package_json(self, name):
        if self._scripts is None:
            path = self.root / "package.json"
            package = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
            self._scripts = package.get("scripts") or {}
        return name in self._scripts

    def _in_makefile(self, name):
        if self._targets is None:
            text = next((p.read_text(encoding="utf-8", errors="replace") for p in
                         (self.root / n for n in ("GNUmakefile", "makefile", "Makefile")) if p.exists()), "")
            self._targets = {t for names in re.findall(r"^([^\s#:=][^#:=\n]*):(?!=)", text, re.M) for t in names.split()}
            if re.search(r"^-?include\s", text, re.M):
                self._targets.add("%")  # could be defined elsewhere
        if name in self._targets:
            return True
        return None if any("%" in t for t in self._targets) else False

    def _quick_match(self, globs):
        """Whether a match turns up right where a glob points, which saves asking git."""
        for glob in globs:
            start = re.sub(r"^(?:\./|/)+", "", re.split(r"[^/]*[*?{\[]", glob, maxsplit=1)[0])
            folder, pattern, seen = self.root / start, re.compile(_glob(glob)), 0
            if not start or ".." in start or not folder.is_dir():
                continue
            for here, _, names in os.walk(str(folder)):
                for name in names:
                    seen += 1
                    if pattern.match(Path(here, name).relative_to(self.root).as_posix()):
                        return True
                if seen > 300:
                    break
        return False

    def _matches(self, globs):
        if self._quick_match(globs):
            return True
        if self._files is None:
            out = _git(self.root, "ls-files", "-z", "--cached", "--others", "--exclude-standard")
            if out is None:
                return None
            self._files = out.split("\0")[:-1]
        patterns = [re.compile(_glob(g)) for g in globs]
        # Git also lists files that are deleted but not committed.
        return any((self.root / f).exists() for f in self._files if any(p.match(f) for p in patterns))


def _glob(glob):
    """A glob as a regex. Generous, since a glob that seems to match nothing raises an alarm."""
    special = {"**/": "(?:.*/)?", "**": ".*", "*": "[^/]*", "?": "[^/]", "{": "(?:", "}": ")"}
    glob = re.sub(r"^(?:\./|/)+", "", glob).rstrip("/")
    out, depth = "" if "/" in glob else "(?:.*/)?", 0
    for part in re.findall(r"\*\*/|\*\*|\[[^\]/]+\]|.", glob):
        depth += (part == "{") - (part == "}")
        if part == "," and depth:
            out += "|"
        elif len(part) > 2 and part[0] == "[":
            out += f"(?:{re.escape(part)}|{part})"  # a set, or a folder really called [id]
        else:
            out += special.get(part) or re.escape(part)
    return out + r"(?:/.*)?\Z"


def _checks(rule, root):
    checks = []
    for anchor in rule.anchors:
        anchor = anchor.strip("` ")
        if not anchor or re.search(r"[;&|]|://", anchor):
            continue
        script = re.match(r"(?:npm|pnpm|yarn|bun)\s+(?:run(?:-script)?\s+)?(\w[\w:.@/-]*)(?:\s|\Z)", anchor)
        target = re.match(r"make\s+(\w[\w./-]*)(?:\s|\Z)", anchor)
        if script or target:
            checks.append(f"script:{script.group(1)}" if script else f"target:{target.group(1)}")
            continue
        words = anchor.split()
        if len(words) > 1:  # a command: only what looks like a file
            words = [w for w in words if re.search(r"[./]", w) and not w.startswith("-")]
        for word in words:
            if re.search(r"[*?{]", word):
                checks.append("paths:" + json.dumps([word]))
                continue
            rel = _inside(root, re.sub(r"(?::\d+(?:-\d+)?|#.*)\Z", "", word) or word)  # src/a.ts:12
            if rel:
                checks.append(f"file:{rel}")
    if rule.paths:
        checks.append("paths:" + json.dumps(rule.paths))
    # The checks end up in the state file, so one with a secret in it (a rule edited by hand) is dropped.
    known = env_values(root)
    return [c for c in dict.fromkeys(checks) if redact(c, known) == c]


def _look(rule, project):
    """Each of the rule's checks, and whether it holds now."""
    return {check: project.holds(check) for check in _checks(rule, project.root)}


def _remember(entry, rule, root, now, swept=False):
    """Note what can only be seen now: what holds, and where an unmerged branch is."""
    held = set(entry.get("held", [])) | {check for check, ok in now.items() if ok}
    kind, _, value = rule.until.partition(":")
    if kind in ("file-gone", "branch-merged") and redact(value, env_values(root)) == value:
        try:
            if kind == "file-gone":
                rel = _inside(root, value)
                if rel and (Path(root) / rel).exists():
                    held.add(f"file:{rel}")
            else:
                branch = _branch_name(value)
                _, bases, tips = _branch_refs(root, branch)
                ahead = [tip for tip in tips if bases and not _contained(root, tip, bases)]
                entry.pop("compared", None)
                if ahead:
                    entry["branch"] = [branch, ahead[0]]
                    if swept:
                        entry["compared"] = [*tips, *bases]
        except (_Unknown, OSError, ValueError):
            pass
    entry["held"] = sorted(held)


def note_saved(store, rule):
    """Call after a rule was saved. What doesn't hold at this point was known when it was saved, so it
    won't raise an alarm."""
    old = _entry(store.state(), rule.id)
    entry = {"branch": old["branch"]} if "branch" in old else {}
    _remember(entry, rule, store.root, _look(rule, _Project(store.root)))
    with store.edit_state() as state:
        if not isinstance(state.get("lifecycle"), dict):
            state["lifecycle"] = {}
        state["lifecycle"][rule.id] = entry


def _held_when_committed(store, rule, now):
    """For a rule first seen here (a fresh clone): the missing files that were there when it was committed."""
    missing = [check for check, ok in now.items() if ok is False and check.startswith("file:")]
    if not missing:
        return []
    commit = _last_commit(store.root, store.path(rule.id).relative_to(store.root).as_posix())
    return [c for c in missing if commit and _git(store.root, "cat-file", "-e", f"{commit}:{c[5:]}") is not None]


def _new_name(root, rel, commit, hops=3):
    """Where git says a file or folder went, or ""."""
    guesses = Counter()
    for diff in (["diff", "HEAD"], ["show", "--format=", "-m", "--first-parent", commit]):
        parts = (_git(root, *diff, "-M", "--diff-filter=R", "--name-status", "-z") or "").split("\0")
        for old, new in zip(parts[1::3], parts[2::3]):
            rest = old[len(rel):]
            if old == rel:
                guesses[new] += 1
            elif old.startswith(rel + "/") and new.endswith(rest):
                guesses[new[: -len(rest)]] += 1
    if not guesses:
        return ""
    new = guesses.most_common(1)[0][0]
    if (Path(root) / new).exists():
        return new
    last = _last_commit(root, new)
    return _new_name(root, new, last, hops - 1) if hops and last else ""


def _gone(root, rel):
    """For a missing file or folder: its new name, "" if it has none, or None if nothing is wrong: git
    ignores it (build output comes and goes), or it is on a branch that isn't checked out."""
    # A missing folder doesn't match a pattern like "dist/", but a file in it does.
    if any(_git(root, "check-ignore", "-q", "--", path) is not None for path in (rel, rel + "/x")):
        return None
    commit = _last_commit(root, rel)
    if commit:
        return _new_name(root, rel, commit)
    return None if _last_commit(root, rel, "--all") else ""


def _problem(root, check):
    """What changed, in words, for a check that stopped holding. None if it is no reason for alarm."""
    kind, _, value = check.partition(":")
    if kind == "script":
        return f'package.json no longer has the script "{value}"'
    if kind == "target":
        return f'the Makefile no longer has the target "{value}"'
    if kind == "file":
        new = _gone(root, value)
        return None if new is None else f"{value} is now {new}" if new else f"{value} is gone"
    globs, moved = json.loads(value), []
    for glob in globs:
        folder = _inside(root, re.split(r"[^/]*[*?{\[]", glob.lstrip("/"), maxsplit=1)[0] or ".")
        if folder and not (Path(root) / folder).exists():
            new = _gone(root, folder)
            if new is None:
                return None
            if new:
                moved.append(f"{folder} is now {new}")
    return f"no file matches {', '.join(globs)} any more" + (f" ({', '.join(moved)})" if moved else "")


def _review(store, rule, entry, project):
    """Mark the rule, or clear its mark. Returns (its new state entry, whether it is newly marked)."""
    now = _look(rule, project)
    broken_before = entry.get("broken", [])
    marked = rule.status == "needs-review" and bool(rule.review or not broken_before)
    held = set(entry.get("held", []))
    if not entry:
        held.update(_held_when_committed(store, rule, now))
        if marked:  # by someone else, who committed it
            held.update(c for c, ok in now.items() if ok is False and c.partition(":")[2] in rule.review)
    if broken_before and not marked:  # someone took the mark off, so they know
        store.set_review(rule.id, "")
        held -= set(broken_before)
        broken_before = []
    entry = {k: v for k, v in entry.items() if k != "broken"}
    entry["held"] = sorted(held)
    _remember(entry, rule, store.root, now, swept=True)

    if any(now.get(check, False) is None for check in broken_before):
        return {**entry, "broken": broken_before}, False  # can't tell: leave it as it is
    problems = {}
    for check, ok in now.items():
        if ok is False and check in entry["held"]:
            problem = _problem(store.root, check)
            if problem:
                problems[check] = problem
    if problems:
        store.set_review(rule.id, "; ".join(problems.values()))
        entry["broken"] = list(problems)
    elif broken_before:
        store.set_review(rule.id, "")
    return entry, bool(problems) and not marked


def sweep(store):
    """End the rules that have ended, and mark or unmark the stale ones.
    Returns (the rules that ended, the rules that were marked just now)."""
    global _answers
    _answers = {}
    try:
        return _sweep(store)
    finally:
        _answers = None


def _sweep(store):
    deadline = time.monotonic() + BUDGET
    project, before = _Project(store.root), store.state()
    ended, marked, entries = [], [], {}
    rules = store.all()
    # Looked up while git is busy with the first rules.
    env_search = Thread(target=env_values, args=(store.root,))
    if rules:
        env_search.start()
    for rule in rules:
        if time.monotonic() > deadline:
            break
        try:
            if has_ended(rule, store.root):
                if store.archive(rule.id, "expired"):
                    store.queue_receipt("expired", rule.id)
                    ended.append(rule)
                continue
            env_search.join()
            entries[rule.id], new = _review(store, rule, _entry(before, rule.id), project)
            if new:
                marked.append(store.get(rule.id) or rule)
        except (_Unknown, OSError, ValueError):
            continue
    known = {rule.id for rule in rules} - {rule.id for rule in ended}
    old = before.get("lifecycle")
    if entries or old:
        with store.edit_state() as state:
            kept = state.get("lifecycle") if isinstance(state.get("lifecycle"), dict) else {}
            # A rule saved in another session meanwhile has a newer entry than the one made here.
            newer = {k: v for k, v in kept.items() if not isinstance(old, dict) or old.get(k) != v}
            state["lifecycle"] = {**{k: v for k, v in kept.items() if k in known}, **entries, **newer}
    return ended, marked
