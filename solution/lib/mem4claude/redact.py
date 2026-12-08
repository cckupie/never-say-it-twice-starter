"""Secret detection. store.py runs every field through this before it writes.

When in doubt it redacts: losing a word from a rule is cheap, keeping a key is not.
"""
import os
import re

MARK = "[redacted]"

# Values with a shape of their own.
_SHAPES = [
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
    r"\b(?:sk|pk|rk)[-_](?:ant|live|test|proj)?[-_]?[A-Za-z0-9_-]{16,}",
    r"\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{20,}",
    r"\bgithub_pat_[A-Za-z0-9_]{20,}",
    r"\bglpat-[A-Za-z0-9_-]{16,}",
    r"\bnpm_[A-Za-z0-9]{20,}",
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b",
    r"\bAIza[A-Za-z0-9_-]{30,}",
    r"\bxox[abeprs]-[A-Za-z0-9-]{10,}",
    r"\bwhsec_[A-Za-z0-9+/=]{16,}",
    r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}(?:\.[A-Za-z0-9_-]*)?",
    r"\b[0-9a-fA-F]{32,}\b",
]
_SHAPE_RE = re.compile("|".join(f"(?:{p})" for p in _SHAPES), re.S)

# scheme://user:password@host
_URL_RE = re.compile(r"\b([a-z][a-z0-9+.-]*://)[^/\s:@]*:[^\s@]+@", re.I)
_AUTH_RE = re.compile(r"\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{16,}", re.I)

_NAME = (r"[\w.-]*(?:passw(?:or)?d|passwd|passphrase|pwd|secret|token|api[-_ ]?key|"
         r"access[-_ ]?key|private[-_ ]?key|credential)s?[\w.-]*")
_VALUE = r"(?:\"[^\"\n]+\"|'[^'\n]+'|`[^`\n]+`|[^\s,;]+)"
# PASSWORD=x, "token": "x"
_ASSIGN_RE = re.compile(rf"({_NAME}[\"']?\s*(?:=|:)\s*)({_VALUE})", re.I)
# "the password is x"
_SAID_RE = re.compile(rf"({_NAME}\s+(?:is|was|to)\s+(?:now\s+)?)({_VALUE})", re.I)
# SOME_VARIABLE=x: env style, whatever the name
_ENV_RE = re.compile(r"\b([A-Z][A-Z0-9]*_[A-Z0-9_]+\s*=\s*)([^\s,;]+)")
_LONG_RE = re.compile(r"(?<![\w-])[A-Za-z0-9_-]{24,}(?![\w-])")

_SKIP_DIRS = {"node_modules", ".git", "vendor", "dist", "build", "target", ".venv", "venv"}
_PLAIN_VALUES = {"development", "production", "staging", "localhost", "default", "enabled", "disabled"}


def _looks_random(text):
    return (len(re.findall(r"\d", text)) >= 2
            and re.search(r"[a-z]", text) and re.search(r"[A-Z]", text))


def _said(match):
    value = match.group(2).strip("\"'`").rstrip(".!?")
    if (match.group(2)[0] in "\"'`" or len(value) >= 16
            or (len(value) >= 4 and re.search(r"[\d!@#$%^&*]", value))):
        return match.group(1) + MARK
    return match.group(0)


def redact(text, known=()):
    """Return text with anything that looks like a secret replaced by [redacted]."""
    if not text:
        return text
    for value in sorted(known, key=len, reverse=True):
        text = text.replace(value, MARK)
    text = _SHAPE_RE.sub(MARK, text)
    text = _URL_RE.sub(rf"\1{MARK}@", text)
    text = _AUTH_RE.sub(rf"\1 {MARK}", text)
    text = _ASSIGN_RE.sub(rf"\1{MARK}", text)
    text = _ENV_RE.sub(rf"\1{MARK}", text)
    text = _SAID_RE.sub(_said, text)
    return _LONG_RE.sub(lambda m: MARK if _looks_random(m.group()) else m.group(), text)


def env_values(root, max_depth=3):
    """The values in the project's .env files, so they are caught whatever they look like.

    They are only compared against, never stored or shown.
    """
    values = set()
    root = str(root)
    for folder, dirs, files in os.walk(root):
        depth = os.path.relpath(folder, root).count(os.sep) + (folder != root)
        dirs[:] = [] if depth >= max_depth else [d for d in dirs if d not in _SKIP_DIRS]
        for name in files:
            if not (name == ".env" or name.startswith(".env.")):
                continue
            if name.endswith((".example", ".sample", ".template")):
                continue
            try:
                with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as f:
                    lines = f.read().splitlines()
            except OSError:
                continue
            for line in lines:
                key, sep, value = line.partition("=")
                if not sep or key.lstrip().startswith("#"):
                    continue
                value = value.strip()
                for v in (value.strip("\"'"), re.sub(r"\s+#.*$", "", value).strip("\"'")):
                    if len(v) >= 6 and v.lower() not in _PLAIN_VALUES:
                        values.add(v)
    return values
