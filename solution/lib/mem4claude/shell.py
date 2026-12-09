"""Read a Bash command well enough to tell what it runs and which paths it names.

Not a full shell parser: what it can't read it takes as it stands.
"""
import os
import re

from .match import expand_braces

OWN_BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                       "bin", "mem4claude")
OWN = ("mem4claude", OWN_BIN)

_PIECE = re.compile(r"""'[^']*'|"(?:[^"\\]|\\.)*"|\\.|[^\s;&|()<>`'"\\]+""", re.S)


def _unquote(source):
    out = ""
    for piece in _PIECE.findall(source):
        if piece[0] == "'":
            out += piece[1:-1]
        elif piece[0] == '"':
            out += re.sub(r'\\(["\\$`])', r"\1", piece[1:-1])
        else:
            out += piece[1:] if piece[0] == "\\" else piece
    return out


# ---------------------------------------------------------------- our own command

# Every word must be plainly quoted or made of harmless characters. A list of what is allowed, because
# shells run code in unlikely places: in zsh even a bare *(e:'cmd':) does.
_PLAIN = r"""(?:'[^']*'|"(?:[^"\\]|\\.)*"|\\['"]|[A-Za-z0-9_./:@,+=-])+"""
_PLAIN_COMMAND = re.compile(rf"{_PLAIN}(?:[ \t]+{_PLAIN})+")


def is_own_cli(command):
    """Whether this is our add, list or archive and nothing else, so that it may run without asking."""
    command = command.strip(" \t")
    if re.search(r"[;|&$`><\n\r\0]", command) or not _PLAIN_COMMAND.fullmatch(command):
        return False
    program, subcommand = [_unquote(w) for w in re.findall(_PLAIN, command)[:2]]
    return program in OWN and subcommand in ("add", "list", "archive")


def own_cli_but_semicolons(command):
    """Whether this would be our own command, allowed without asking, if each ; inside quotes were a comma.
    Nothing is allowed by this: the hook only asks Claude to write it that way."""
    if is_own_cli(command):
        return False
    fixed = re.sub(r"'[^']*'|\"[^\"$`\\]*\"", lambda m: m.group().replace(";", ","), command)
    return fixed != command and is_own_cli(fixed)


# ---------------------------------------------------------------- any command

_OP = re.compile(r"&&|\|\||\|&|;;|&>>|&>|>>|>&|>\||<<<|<<-?|<&|<>|[;&|()<>\n`]")
_WORD = re.compile(rf"(?:{_PIECE.pattern})+", re.S)
_HEREDOC = re.compile(r"(?<!<)<<-?[ \t]*(?P<quote>['\"]?)(?P<tag>\w+)(?P=quote)(?P<rest>[^\n]*)\n"
                      r"(?P<body>.*?)^[ \t]*(?P=tag)\b", re.S | re.M)
_ASSIGNMENT = re.compile(r"\w+=")

WRAPPERS = {"sudo", "env", "time", "nohup", "exec", "command", "builtin", "nice", "xargs",
            "if", "then", "else", "elif", "while", "until", "do", "!", "{"}
SHELLS = {"bash", "sh", "zsh", "dash"}
READERS = {"cat", "head", "tail", "less", "ls", "wc", "stat", "file", "diff", "grep", "egrep", "fgrep", "rg"}
GIT_READS = {"diff", "show", "log", "blame", "status", "grep"}
# Flags whose value is a message
MESSAGE = {"git": re.compile(r"-[a-z]*m|--message"), "gh": re.compile(r"-[btn]|--(?:body|title|notes)")}


class _Word:
    def __init__(self, source, start):
        self.source, self.start, self.end = source, start, start + len(source)
        self.text = _unquote(source)
        # The shell fills something in here, perhaps by running it.
        self.live = any(p[0] not in "'\\" and re.search(r"[$`]", p) for p in _PIECE.findall(source))


class _Simple:
    """One simple command: its words, where it redirects to, and the operator after it."""

    def __init__(self):
        self.all, self.targets, self.after = [], [], ""

    def close(self, after):
        """Split the words into what comes before the program (FOO=1, sudo -E, then) and the rest."""
        i = 0
        while i < len(self.all) and (self.all[i].text in WRAPPERS or _ASSIGNMENT.match(self.all[i].text)
                                     or (i and self.all[i].text.startswith("-"))):
            i += 1
        self.before, self.words, self.after = self.all[:i], self.all[i:], after
        self.name = os.path.basename(self.words[0].text) if self.words else ""
        program = self.words[1:] if self.name.startswith("python") else self.words
        self.own = bool(program) and program[0].text in OWN

    def said(self):
        """Words that are only text: a commit message, what echo prints, a rule being saved."""
        args = self.words[1:]
        if self.own:
            return self.words
        if self.name in ("echo", "printf"):
            found = [] if self.after in ("|", "|&") else args
        elif self.name in MESSAGE:
            flag = MESSAGE[self.name]
            found = [w for prev, w in zip(self.words, args)
                     if flag.fullmatch(prev.text) or ("=" in w.text and flag.fullmatch(w.text.partition("=")[0]))]
        else:
            found = []
        return [w for w in found if not w.live]

    def read(self):
        """Words that are only read. A rule on files never stops reading them."""
        args = self.words[1:]
        if self.name in READERS or (self.name == "git" and args and args[0].text in GIT_READS):
            return [w for w in args if not w.live]
        return []

    def inner(self):
        """Commands inside this one: bash -c '...', eval '...', "$(...)"."""
        texts = []
        if self.name in SHELLS:
            texts += [w.text for prev, w in zip(self.words, self.words[1:]) if re.fullmatch(r"-[a-z]*c", prev.text)]
        elif self.name == "eval":
            texts.append(" ".join(w.text for w in self.words[1:]))
        for w in self.all + self.targets:
            if w.live:
                texts += [a or b for a, b in re.findall(r"\$\((.*)\)|`([^`]*)`", w.source, re.S)]
        return texts


def _split(text):
    """(simple commands, comments as spans, whether every quote was closed)"""
    commands, comments, closed = [], [], True
    current, pos, redirect = _Simple(), 0, False
    while pos < len(text):
        op = _OP.match(text, pos)
        if op:
            redirect = "<" in op.group() or ">" in op.group()
            if not redirect:
                current.close(op.group())
                commands.append(current)
                current = _Simple()
            pos = op.end()
        elif text[pos].isspace():
            pos += 1
        elif text[pos] == "#":
            end = text.find("\n", pos)
            end = len(text) if end < 0 else end
            comments.append((pos, end))
            pos = end
        else:
            m = _WORD.match(text, pos)
            closed = closed and bool(m)
            word = _Word(m.group() if m else text[pos:], pos)
            (current.targets if redirect else current.all).append(word)
            redirect = False
            pos = word.end
    current.close("")
    return commands + [current], comments, closed


def _is_text(heredoc, text):
    """Whether a heredoc's body is only written somewhere, rather than run."""
    before = re.split(r"[;&|(\n`]", text[:heredoc.start()])[-1].split()
    runs_code = not heredoc["quote"] and re.search(r"\$\(|`", heredoc["body"])
    return (before[:1] and before[0] in ("cat", "tee", "git", "gh", *OWN)
            and "|" not in heredoc["rest"] and not runs_code)


class Command:
    def __init__(self, text, cwd, root):
        self.root = str(root)
        self.paths = []    # absolute paths the command names
        self.folders = []  # absolute folders it runs in
        self._views = []   # (text to look for forbidden commands in, spans of it that don't count)
        self._read(text.replace("\\\n", "  "), os.path.realpath(cwd or self.root), 0)

    def runs(self, pattern):
        """Whether the pattern finds something this command does, not just something it says."""
        return any(_counts(pattern, text, spans) for text, spans in self._views)

    def _read(self, text, cwd, depth):
        spans, bare = [], text
        for m in _HEREDOC.finditer(text):
            # Blank the body, keeping every position, so that quotes in it don't confuse the reading.
            start, end = m.span("body")
            bare = bare[:start] + " " * (end - start) + bare[end:]
            if _is_text(m, text):
                spans.append((start, end))
        commands, comments, closed = _split(bare)
        if not closed and commands[0].own:
            return  # the shell will refuse it
        spans += comments
        outer = []
        for c in commands:
            inert = c.said() + c.read()
            for prev, word in zip([None] + c.all, c.all):
                if word in inert:
                    spans.append((prev.end if prev else word.start, word.end))
            if not c.own:
                self._view(c.words, inert)
                cwd = self._places(c, cwd)
            if depth < 3:
                for inner in c.inner():
                    self._read(inner, cwd, depth + 1)
            if c.after == "(":
                outer.append(cwd)
            elif c.after == ")" and outer:
                cwd = outer.pop()
        self._views.append((text, spans))

    def _view(self, words, inert):
        """The simple command on its own, so that ^npm finds `cd web && CI=1 sudo npm install`."""
        if not words:
            return
        for line in dict.fromkeys((words[0].text, os.path.basename(words[0].text))):
            spans = []
            for w in words[1:]:
                start = len(line)
                line += " " + (w.source if re.search(r"\s", w.text) else w.text)
                if w in inert:
                    spans.append((start, len(line)))
            # npm\s is meant to find a bare `npm` as well
            self._views += [(line, spans), (line + " ", spans)]

    def _places(self, c, cwd):
        """Note the paths and the folder. Returns the folder the next command runs in."""
        said = c.said()
        for w in c.before + c.words[1:] + c.targets:
            if w not in said:
                self._path(w.text, cwd)
        if c.words and "/" in c.words[0].text:
            self._path(c.words[0].text, cwd)
        if c.name in ("cd", "pushd"):
            to = next((w.text for w in c.words[1:] if not w.text.startswith("-")), "")
            return self._absolute(to, cwd) if to else cwd
        if c.words and cwd not in self.folders:
            self.folders.append(cwd)
        return cwd

    def _absolute(self, text, cwd):
        for name, value in (("PWD", cwd), ("CLAUDE_PROJECT_DIR", self.root)):
            text = text.replace(f"${{{name}}}", value).replace(f"${name}", value)
        if "$" in text:
            return cwd
        return os.path.normpath(os.path.join(cwd, os.path.expanduser(text)))

    def _path(self, text, cwd):
        if "://" in text or "\0" in text or len(text) > 1000:
            return
        # src/x, --out=src/x, HEAD:src/x, @src/x
        parts = [] if text.startswith("-") else [text] + (text.split(":") if ":" in text else [])
        for part in parts + text.split("=")[1:]:
            for p in expand_braces(part.lstrip("@")):
                path = self._absolute(p, cwd) if p else ""
                # "legacy" may be a branch or just a word: it is a path if it looks like one or is there.
                if path and path not in self.paths and ("/" in p or "." in p or os.path.lexists(path)):
                    self.paths.append(path)


def _counts(pattern, text, spans):
    """Whether the pattern matches from somewhere outside the spans. `git commit.*WIP` may reach into one."""
    pos = 0
    while True:
        m = pattern.search(text, pos)
        if not m:
            return False
        ends = [end for start, end in spans if start <= m.start() < end]
        if not ends:
            return True
        pos = max(ends)
