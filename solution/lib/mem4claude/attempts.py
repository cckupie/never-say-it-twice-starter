"""Reduce a shell command, and the way it failed, to something safe to keep.

What comes out never holds a value: only words listed in this file, hashes of files in the project and of
programs on the PATH, and a 4-digit hash of option and variable names. The rest of the command is dropped.
"""
import hashlib
import os
import re
import shlex
import shutil

# Which world a program belongs to. "any" can stand in for all of them: `make test` for `pytest`.
_ECOSYSTEMS = {
    "js": "npm pnpm yarn bun npx bunx node deno jest vitest mocha eslint prettier biome tsc tsx ts-node next vite "
          "webpack turbo nx lerna playwright cypress prisma",
    "py": "pip pip3 uv uvx poetry pipenv pdm hatch rye conda python python3 pytest tox nox ruff black flake8 mypy "
          "pyright alembic flask uvicorn gunicorn",
    "ruby": "bundle rake rails rspec rubocop gem ruby",
    "go": "go golangci-lint",
    "rust": "cargo",
    "jvm": "mvn mvnw gradle gradlew java",
    "php": "composer php phpunit",
    "dotnet": "dotnet",
    "elixir": "mix",
    "swift": "swift xcodebuild",
    "git": "git",
    "any": "make just task docker docker-compose podman terraform kubectl helm psql mysql redis-cli mongosh "
           "systemctl brew pg_ctl redis-server colima supabase nvm mise",
}
_ECO = {p: eco for eco, programs in _ECOSYSTEMS.items() for p in programs.split()}

_ROLES = {
    "install": "install ci i add sync restore",
    "test": "test tests pytest jest vitest mocha rspec phpunit tox nox e2e cypress playwright spec",
    "build": "build compile bundle assemble package webpack",
    "lint": "lint eslint ruff flake8 rubocop biome clippy vet golangci-lint",
    "format": "format fmt prettier black",
    "typecheck": "typecheck tsc mypy pyright",
    "check": "check",
    "run": "start dev serve server runserver run next vite uvicorn gunicorn flask",
    "up": "up services pg_ctl redis-server",
    "migrate": "migrate migrations migration alembic seed",
    "generate": "generate codegen gen",
    "setup": "setup bootstrap init login use",
    "deploy": "deploy release publish apply plan",
    "db": "psql mysql redis-cli mongosh",
}
_ROLE = {w: role for role, words in _ROLES.items() for w in words.split()}
_WORDS = set(_ROLE) | set("unit integration all local prod watch db api web app client compose".split())

# Roles that get something ready for another command.
PREP = {"up", "migrate", "generate", "setup", "run"}

# Say nothing about how the project works, whether they fail or not.
_TRIVIAL = set("""cd ls cat head tail grep egrep fgrep rg ag find fd test [ [[ diff cmp echo printf true false which type
command stat file wc sort uniq cut tr sed awk xargs jq yq tee mkdir rmdir rm mv cp ln touch chmod chown pwd date sleep
kill pkill pgrep ps lsof read wait set unset export source . : if then else elif fi for while until do done case esac
{ } ! curl wget ssh scp rsync ping nc gh open less more man tree du df env whoami id uname hostname base64 openssl
md5 shasum tar zip unzip pbcopy history alias function return exit eval exec mem4claude code vim nano""".split())

_PLAIN_WRAPPERS = {"sudo", "time", "nohup", "nice", "xvfb-run", "corepack", "npx", "bunx", "uvx", "timeout"}
_RUN_WRAPPERS = {("uv", "run"), ("poetry", "run"), ("pipenv", "run"), ("pdm", "run"), ("hatch", "run"), ("rye", "run"),
                 ("bundle", "exec"), ("pnpm", "exec"), ("pnpm", "dlx"), ("yarn", "exec"), ("npm", "exec")}
_INTERPRETERS = {"python", "python3", "node", "ruby", "php", "tsx", "ts-node", "bash", "sh", "zsh"}
_SHELLS = {"bash", "sh", "zsh"}
_SCRIPT_RUNNERS = {"npm", "pnpm", "yarn", "bun"}
_NOISE = {"-q", "-v", "-s", "-x", "-y", "--verbose", "--quiet", "--silent", "--yes", "--color"}
_ASSIGN = re.compile(r"([A-Za-z_]\w*)=")
# Letters only: an option with a digit in it may be a value stuck to its name, as in -psecret1.
_OPTION = re.compile(r"(--[a-z]+(?:-[a-z]+)*|-[A-Za-z])(?:=.*)?", re.S)


def digest(text, length=8):
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:length]


def split(command):
    """The simple commands in a command line, as word lists, and the operators between them."""
    text = re.sub(r"<<-?[ \t]*(['\"]?)(\w+)\1([^\n]*)\n.*?(?:^[ \t]*\2[ \t]*$|\Z)", r"\3", command, flags=re.S | re.M)
    text = re.sub(r"\\\r?\n", " ", text)
    text = re.sub(r"^\s*#.*$", "", text, flags=re.M).strip()
    lexer = shlex.shlex(text, posix=True, punctuation_chars=";&|()<>\n")
    lexer.whitespace, lexer.whitespace_split, lexer.commenters = " \t\r", True, ""
    parts, ops, skip = [[]], [], False
    try:
        for token in lexer:
            if token and not token.strip(";&|()<>\n"):
                skip = "<" in token or ">" in token  # what follows is a file, not an argument
                if not skip:
                    ops.append(token)
                    parts.append([])
            elif skip:
                skip = False
            else:
                parts[-1].append(token)
    except ValueError:
        return [], []
    return [p for p in parts if p], ops


def hides_failure(ops):
    """`x | tail` and `x; echo done` report success whatever x did."""
    return any(op.strip("()") not in ("", "&&") for op in ops)


def saves_rule(parts):
    return any(os.path.basename(p[0]) == "mem4claude" and p[1:2] == ["add"] for p in parts)


# ---------------------------------------------------------------- what it was

def _inside(path, root):
    """The path relative to the project if it exists in there, else None."""
    try:
        rel = os.path.relpath(os.path.realpath(path), os.path.realpath(root))
        return rel if not rel.startswith("..") and os.path.exists(path) else None
    except (OSError, ValueError):
        return None


def _known_word(word):
    """`test:payments` -> `test:*`. None if no part of the word is on the list."""
    if word in _WORDS:
        return word
    pieces = re.split(r"[:_-]", word)
    if any(p in _WORDS for p in pieces):
        return ":".join(p if p in _WORDS else "*" for p in pieces)
    return None


def _known(words):
    return [w for w in map(_known_word, words) if w]


def _role(words):
    roles = [_ROLE[p] for word in words for p in word.split(":") if p in _ROLE]
    # run_tests.sh is about tests
    return next((r for r in roles if r != "run"), "run" if roles else "")


def _drop_assignments(words):
    while words and (_ASSIGN.match(words[0]) or words[0] == "env"):
        words = words[1:]
    return words


def _unwrap(words):
    """Take `sudo`, `uv run`, `docker compose exec web`, `python -m`... off. Returns (wrapper words, the rest)."""
    wrappers = []
    while words:
        program, rest = os.path.basename(words[0]), words[1:]
        if program in _PLAIN_WRAPPERS and rest:
            wrappers.append(program)
        elif (program, "".join(rest[:1])) in _RUN_WRAPPERS and len(rest) > 1:
            wrappers += [program, rest[0]]
            rest = rest[1:]
        elif program in ("python", "python3") and rest[:1] == ["-m"] and len(rest) > 1:
            wrappers += ["python", "-m"]
            rest = rest[1:]
        elif program in ("docker", "docker-compose", "podman"):
            at = next((i for i, w in enumerate(rest[:4]) if w in ("exec", "run")), None)
            inner = [w for w in rest[at + 1:] if not w.startswith("-")] if at is not None else []
            if len(inner) < 2 or os.path.basename(inner[1]) not in _ECO:
                break
            wrappers.append("docker")
            rest = inner[1:]
        else:
            break
        while rest and (rest[0].startswith("-") or re.fullmatch(r"\d+[smh]?", rest[0])):
            rest = rest[1:]
        words = _drop_assignments(rest)
    return wrappers, words


def _script(path, root, folder):
    """A file in the project as a word to keep, or ""."""
    rel = _inside(os.path.join(folder, path), root)
    return "file#" + digest(rel) if rel and os.path.isfile(os.path.join(folder, path)) else ""


def _identify(words, root, folder):
    """(key words, program, role, ecosystem) of one unwrapped command, or None."""
    program, args = os.path.basename(words[0]), words[1:]
    positional = [a for a in args if not a.startswith("-")]
    here = ["local"] if "/" in words[0] else []  # .venv/bin/pytest isn't the pytest on the PATH

    if program in _INTERPRETERS:
        if not positional or {"-c", "-e", "-"} & set(args):
            return None
        file = _script(positional[0], root, folder)
        subs = _known(positional[1:2])
        if not file and not subs:
            return None
        name = _known(re.split(r"[._-]", os.path.basename(positional[0]).lower())) if file else []
        shell = program in _SHELLS
        lead = [] if shell else here + [program]
        return (lead + [file] + subs, "file" if shell else program, _role(subs) or _role(name) or "script",
                "any" if shell else _ECO[program])

    if program in _ECO:
        if program == "git":
            return (["git", positional[0]], "git", "", "git") if positional[:1] in (["commit"], ["push"]) else None
        if program == "brew" and positional[:1] != ["services"]:
            return None
        lead = []
        if program in _SCRIPT_RUNNERS and positional[:1] == ["run"]:
            lead, positional = ["run"], positional[1:]
        known = _known(positional[:2])
        if known[:1] != ["compose"]:
            known = known[:1]  # after the subcommand come values
        bare_install = program in ("yarn", "bundle") and not positional and not lead
        return here + [program] + lead + known, program, "install" if bare_install else _role(known + [program]), _ECO[program]

    if "/" in words[0]:
        file = _script(words[0], root, folder)
        if not file:
            return None
        name = _known(re.split(r"[._-]", program.lower()))
        subs = _known(positional[:1])
        return [file] + subs, "file", _role(name) or _role(subs) or "script", "any"

    if program in _TRIVIAL or not shutil.which(program):
        return None
    word = "cmd#" + digest(program)
    return [word], word, "", "other"


def _one(words, root, folder):
    """One simple command, or None if it says nothing about the project."""
    words = _drop_assignments(words)
    if words[:1] in (["cp"], ["ln"]) and any(os.path.basename(w).startswith(".env") for w in words[1:]):
        return {"key": "cp .env", "program": "cp", "role": "setup", "eco": "any", "flags": ""}
    wrappers, words = _unwrap(words)
    found = _identify(words, root, folder) if words else None
    if not found:
        return None
    key, program, role, eco = found
    options = {m.group(1) for m in map(_OPTION.fullmatch, words[1:]) if m}
    return {"key": " ".join(w for w in wrappers + key if w), "program": program, "role": role,
            "eco": "any" if "docker" in wrappers else eco, "flags": digest(" ".join(sorted(options - _NOISE)), 4)}


def _folder(parts, cwd, root):
    folder = cwd
    for p in parts:
        if p[0] == "cd" and len(p) == 2:
            target = os.path.join(folder, p[1])
            if os.path.isdir(target):
                folder = target
            # The shell may already be where it was told to go.
            elif not os.path.normpath(folder).endswith(os.sep + os.path.normpath(p[1])):
                return ""
    return folder


def read(parts, payload):
    """The commands in it that say something about the project, reduced to what is safe to keep."""
    root = payload["project_root"]
    folder = _folder(parts, payload.get("cwd") or root, root)
    where = (_inside(folder, root) if folder else None) or "elsewhere"
    found, before = [], []
    for p in parts:
        names = []
        for w in p[1:] if p[0] in ("env", "export") else p:
            m = _ASSIGN.match(w)
            if not m:
                break
            names.append(m.group(1))
        one = _one(p, root, folder or root)
        if p[0] == "export":
            before += names
        elif p[0] in ("source", "."):
            before.append("source")
        elif one:
            # Where and with what it ran: names only, never values.
            found.append({**one, "place": digest(" ".join([where, *sorted(names), *before]), 4)})
            before.append(one["key"])
    return found[:4]


def typo(parts):
    """A near miss of a well-known script name, such as `npm run biuld`."""
    for p in parts:
        if os.path.basename(p[0]) in _SCRIPT_RUNNERS | {"make", "just"} and len(p) > 1:
            word = p[2] if p[1] == "run" and len(p) > 2 else p[1]
            for w in _WORDS if word not in _WORDS else ():
                if len(w) > 3 and w != word and (sorted(w) == sorted(word) or w[:-1] == word or word[:-1] == w):
                    return True
    return False


def describe(key):
    """The key in words, for a message."""
    return "a script or tool of this project" if "#" in key else f"`{key}`"


# ---------------------------------------------------------------- how it failed

# The project or its surroundings, not the code being worked on. The first match names it.
_STRONG = [
    ("policy", r"commitlint|conventional commits?\b|protected branch|subject may not be empty|type must be one of|"
               r"(?:push|commit)\w* (?:directly )?to \S+ (?:is|are) (?:not allowed|forbidden)"),
    ("script", r"missing script|no rule to make target|ERR_PNPM_NO_SCRIPT|does not contain recipe|"
               r"couldn't find a script|script not found|^error: command \S+ not found"),
    ("folder", r"could not (?:find|read) (?:a )?[`'\"]?(?:package\.json|cargo\.toml|gemfile|pom\.xml)|"
               r"ENOENT[^\n]*package\.json|no package\.json|ERR_PNPM_NO_IMPORTER|there is no POM|"
               r"go\.mod file not found|no configuration file provided|no makefile found|can't open file|"
               r"does not contain a gradle build|could not find a pyproject|must be run from"),
    ("wrong tool", r"only-allow|packageManager|project is configured to use|EBADDEVENGINES|EUNSUPPORTEDPROTOCOL|"
                   r"\buse [`'\"]?(?:npm|pnpm|yarn|bun|uv|poetry|make|just)\b|"
                   r"\b(?:please|must) (?:run|use) [^\n]{1,60}\binstead|"
                   r"\brun [`'\"][^\n`'\"]{1,60}[`'\"] (?:instead|first)|"
                   r"(?:do not|don't) (?:run|use|call) [^\n]{1,40}\bdirectly"),
    ("version", r"EBADENGINE|unsupported engine|requires[- ](?:a )?(?:different )?(?:node|python|java|ruby|go)\b|"
                r"JAVA_HOME|invalid target release|UnsupportedClassVersion"),
    ("dependencies", r"ERESOLVE|legacy-peer-deps|frozen-lockfile|externally-managed-environment|"
                     r"lock ?file[^\n]{0,80}(?:out of date|not up to date|outdated|mismatch)"),
    ("environment", r"\b(?:environment variable|env var)[^\n]{0,60}(?:not set|missing|required|undefined|not found)|"
                    r"missing (?:required )?env|"
                    r"\b(?-i:[A-Z][A-Z0-9]*_[A-Z0-9_]+) (?:(?:is|was) )?(?:not set|unset|must be set|required|missing|undefined)|"
                    r"(?-i:KeyError: '[A-Z][A-Z0-9_]{3,}')|"
                    r"(?:no such file|not found|missing)[^\n]{0,60}\.env\b|"
                    r"\.env\b[^\n]{0,40}(?:not found|missing|no such|does not exist)"),
    ("service", r"ECONNREFUSED|connection refused|could not connect to|can't connect to|docker daemon|no such service|"
                r"is the server running|service \S+ is not running|container \S+ is not running"),
    ("database", r"relation \S+ does not exist|no such table|pending migration|unapplied migration|unknown database|"
                 r"database \S+ does not exist"),
    ("not found", r"command not found|spawn \S+ ENOENT|is not recognized as"),
]
_CODE = (r"AssertionError|^E\s+assert|^FAILED |\b[1-9]\d* (?:tests? )?fail(?:ed|ing|ures?)\b|error TS\d|SyntaxError|"
         r"error\[E\d|\b[1-9]\d* problems?\b|found \d+ errors?|compilation failed|failed to compile|cannot find symbol|"
         r"panicked at|--- FAIL|would reformat")
_WEAK = [
    ("import", r"ModuleNotFoundError|no module named|cannot find module|cannot find package|ImportError"),
    ("usage", r"unrecognized arguments|unknown option|unknown flag|invalid option|arguments are required|^usage:"),
    ("access", r"permission denied|EACCES|no such file or directory"),
]
STRONG = {k for k, _ in _STRONG}

# How a message puts it.
SAID = {"policy": "the project refused it", "script": "there is no such script", "folder": "it ran in the wrong folder",
        "wrong tool": "the project wants another tool", "version": "the wrong version of a tool was in use",
        "dependencies": "the dependencies didn't resolve", "environment": "an environment setting was missing",
        "service": "a service it needs wasn't reachable", "database": "the database wasn't ready",
        "not found": "a command wasn't found", "import": "a module was missing"}


def kind(error):
    """Why it failed, as a name from this file. "" if the text doesn't say."""
    text = error if len(error) < 8000 else error[:4000] + "\n" + error[-4000:]
    for name, pattern in [*_STRONG, ("code", _CODE), *_WEAK]:
        if re.search(pattern, text, re.I | re.M):
            return name
    return "not found" if re.match(r"Exit code 127\b", text) else ""
