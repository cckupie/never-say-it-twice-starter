"""Whether a file is one of those a rule's `paths` globs name."""
import os
import re
from functools import lru_cache

BRACES = re.compile(r"\{([^{}]*,[^{}]*)\}")
WILD = re.compile(r"[*?]")


def expand_braces(text, limit=64):
    """`src/{a,b}/x` -> `src/a/x`, `src/b/x`. Past the limit the rest stays as written."""
    done, todo = [], [text]
    while todo:
        item = todo.pop(0)
        m = BRACES.search(item)
        if m and len(todo) + len(done) < limit:
            todo += [item[:m.start()] + part + item[m.end():] for part in m.group(1).split(",")]
        else:
            done.append(item)
    return done


@lru_cache(maxsize=None)
def _regex(glob):
    out, i = "", 0
    while i < len(glob):
        if glob[i:] == "/**":
            out += "(?:/.*)?"  # dir/** is the directory itself too
            i += 3
        elif glob.startswith("**/", i):
            out += "(?:.*/)?"
            i += 3
        elif glob.startswith("**", i):
            out += ".*"
            i += 2
        else:
            # [ ] stay literal: app/[slug]/page.tsx is a real folder name
            out += {"*": "[^/]*", "?": "[^/]"}.get(glob[i], re.escape(glob[i]))
            i += 1
    if not WILD.search(glob.rpartition("/")[2]):
        out += "(?:/.*)?"  # a plain folder name covers what is in it
    return re.compile(out, re.S)


def _globs(rule, root):
    for glob in rule.paths:
        for g in expand_braces(glob.strip()):
            if g.startswith(f"{root}/"):
                g = g[len(str(root)):]
            g = re.sub(r"^(?:\./|/)+", "", g)
            if g:
                yield g + "**" if g.endswith("/") else g


def relative(path, root):
    """The path from the project root, as written and with links followed. Empty list when it is outside."""
    found = []
    for p in (os.path.normpath(path), os.path.realpath(path)):
        rel = os.path.relpath(p, str(root)).replace(os.sep, "/")
        rel = "" if rel == "." else rel
        if rel != ".." and not rel.startswith("../") and rel not in found:
            found.append(rel)
    return found


def touches(rule, paths, root):
    """Whether any of these project-relative paths is in the rule's scope."""
    return any(_regex(g).fullmatch(p) for g in _globs(rule, root) for p in paths)


def inside(rule, folders, root):
    """Whether a command run in one of these folders runs where the rule applies: src/app for src/app/**/*.ts."""
    if touches(rule, folders, root):
        return True
    for g in _globs(rule, root):
        wild = WILD.search(g)
        base = g[:wild.start()].rpartition("/")[0] if wild else ""
        if base and any(f"{f}/".startswith(f"{base}/") for f in folders):
            return True
    return False
