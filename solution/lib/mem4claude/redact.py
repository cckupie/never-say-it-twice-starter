"""Secret detection. store.py runs every field through this before it writes.

When in doubt it is a secret: a rule that has to be reworded is cheap, a key that is kept is not.

A repeat that more pattern follows is bounded, so that no input makes this slow.
"""
import base64
import json
import os
import re
from urllib.parse import unquote

MARK = "[redacted]"

# ---------------------------------------------------------------- values with a shape of their own

_SHAPES = [
    r"-----BEGIN [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----.*?(?:-----END [A-Z0-9 ]{0,40}PRIVATE KEY(?: BLOCK)?-----|\Z)",
    r"AGE-SECRET-KEY-1[A-Z0-9]{20,}",
    r"sk-(?:ant|proj|svcacct|admin|or|lf)-[\w-]{8,}",
    r"sk-(?=[A-Za-z_-]{0,60}\d)[\w-]{16,}",
    r"(?:sk|pk|rk)_(?:live|test)_\w{8,}",
    r"gh[pousr]_\w{16,}",
    r"github_pat_\w{16,}",
    r"gl(?:pat|ptt|dt|rt|cbt|ft|soat|agent|oas|imt)-[\w-]{16,}",
    r"npm_[A-Za-z0-9]{20,}",
    r"pypi-(?=[A-Za-z_-]{0,60}\d)[\w-]{16,}",
    r"(?:AKIA|ASIA|ABIA|ACCA)[0-9A-Z]{16}",
    r"AIza[\w-]{30,}",
    r"ya29\.[\w-]{16,}",
    r"GOCSPX-[\w-]{16,}",
    r"xox[a-z](?:\.xox[a-z])?-[\w-]{10,}",
    r"xapp-[\w-]{10,}",
    r"whsec_[\w+/=]{16,}",
    r"hf_[A-Za-z0-9]{20,}",
    r"do[opr]_v1_\w{16,}",
    r"shp(?:at|ca|pa|ss)_\w{16,}",
    r"hvs\.[\w-]{16,}",
    r"(?:dckr_pat_|PMAK-|lin_api_|ATATT|sq0[a-z]{3}-|r8_|gsk_|xai-|pplx-|nvapi-|figd_)(?=[A-Za-z_=-]{0,60}\d)[\w=-]{20,}",
    r"SG\.[\w-]{10,100}\.[\w-]{10,}",
    r"(?:AC|SK)[0-9a-f]{32}",
    r"hooks\.slack\.com/(?:services|workflows|triggers)/[\w/-]{8,}",
    r"discord(?:app)?\.com/api/webhooks/\d{1,30}/[\w-]{8,}",
    r"webhook\.office\.com/\S{16,}",
    r"(?<![\w-])eyJ[\w-]{8,}\.[\w-]{8,}(?:\.[\w-]*)?",
    r"\d{6,12}:AA[\w-]{30,}",
    r"[MNO][\w-]{23,30}\.[\w-]{6}\.[\w-]{27,}",
]
_SHAPE_RE = re.compile("(?<![A-Za-z0-9])(?:" + "|".join(_SHAPES) + ")", re.S)

# A URL with a login in it. Not http://localhost:3000/@scope, where the colon starts a port.
_URL_RE = re.compile(r"(?<![a-z0-9+.-])([a-z][a-z0-9+.-]{0,30}://)[^/\s:@]{0,200}:(?!\d{1,5}/)([^\s@]{1,300})@", re.I)
_URL_USER_RE = re.compile(r"(://)([^/\s:@]{12,300})(?=@)")

# ---------------------------------------------------------------- names, and the values next to them

# Passwords also in some other languages: `source` keeps the person's own words.
_PASSWORD = (r"(?i:passw(?:or)?d|passphrase|passcode|pwd|has[łl]o|contrase[ñn]a|passwort|kennwort|senha|mot de passe)"
             r"|(?<![A-Za-z])(?i:pass)(?=[\"']?\s?[=:])|(?<=[a-z])Pass(?=[\"']?\s?[=:])")
_OTHER = (r"(?i:secret|token|api[-_ ]?key|(?:access|private|signing|encryption|auth|master|service|account|client|shared|"
          r"deploy|license|stripe)[-_ ]?key|credential|(?<![a-z])creds?(?![a-z]))")
_BARE_KEY = r"(?<![A-Za-z])(?i:key)(?![a-z])"
# Case matters after the name: tokenValue, TOKEN_2 and tokens, but not tokenizer.
_TAIL = r"(?P<plural>[sS](?![A-Za-z]))?(?P<tail>[-_][\w-]{1,40}|[A-Z0-9]\w{0,40})?(?![a-z])"
_NAME = rf"(?:(?P<password>{_PASSWORD})|(?P<other>{_OTHER})|(?P<key>{_BARE_KEY})){_TAIL}"
_VALUE = r"(?P<value>\"[^\"\n]{1,2000}\"|'[^'\n]{1,2000}'|`[^`\n]{1,2000}`|\S{1,4000})"

# PASSWORD=x, "token": "x", token => x
_ASSIGN_RE = re.compile(rf"{_NAME}[\"'`\]?]{{0,3}}\s{{0,4}}(?P<sep>=>|:=|={{1,3}}|:(?![:/]))\s{{0,4}}{_VALUE}")
# the password is x, the password for staging is x, changed the token to x
_SAID_RE = re.compile(rf"{_NAME}(?P<gap>(?:\s{{1,4}}[\w.'/-]{{1,30}}){{0,5}}?)\s{{1,4}}"
                      r"(?i:is|was|are|equals|to|be|jest|ist|es|est)(?:\s{1,4}(?i:now|still|just|also|set to))?:?\s{1,4}"
                      + _VALUE)
# password x
_BESIDE_RE = re.compile(rf"(?i:password|passwd|passphrase|passcode)\s{{1,4}}{_VALUE}")
# --password x
_FLAG_RE = re.compile(rf"(?<![\w-])--?(?:[a-z]{{1,20}}-){{0,3}}(?:{_PASSWORD}|{_OTHER}|pass)(?:-[a-z]{{1,20}})?"
                      rf"[ \t]{{1,4}}(?!-){_VALUE}")
# x is the staging password, use x as the password
_BEFORE_RE = re.compile(r"(?<!\S)(?P<value>\S{4,200})\s{1,4}(?i:as|is|for)\s{1,4}(?i:the|our|a|my|its|your)\s{1,4}"
                        rf"(?:[\w-]{{1,30}}\s{{1,4}}){{0,3}}?(?:{_PASSWORD}|{_OTHER}|{_BARE_KEY})(?![\w-]|\s[a-z])")
# SOME_VARIABLE=x: env style, whatever the name
_ENV_RE = re.compile(r"(?<![A-Z0-9_])[A-Z][A-Z0-9]{0,40}_[A-Z0-9_]{1,80}[ \t]{0,4}=[ \t]{0,4}" + _VALUE)
# the PIN is 4821
_PIN_RE = re.compile(r"\b(?:PIN|pin|pin code)\s{1,4}(?:is|to|=)\s{1,4}(?P<value>\d{4,8})\b")
# admin / x, after "log in" or "credentials"
_LOGIN_RE = re.compile(r"(?i:credentials?|creds|log ?in|logged in|sign in)\b[^\n]{0,40}?[\s\"'`][\w.@+-]{1,60}\s?[:/]\s?"
                       r"(?P<value>(?!/)\S{4,200})")

_AUTH_RE = re.compile(r"\b(?P<scheme>(?i:bearer|basic|digest))\s{1,4}(?P<value>[\w.~+/=:-]{6,})")
_HEADER_RE = re.compile(r"(?i:authorization)[\"']?\s{0,4}[:=]\s{0,4}[\"']?(?:(?i:bearer|basic|digest|token|apikey)\s{1,4})?"
                        r"(?P<value>[\w.~+/=:-]{4,})")
_CURL_RE = re.compile(r"(?<!\S)(?:-u|--user|--proxy-user)[ =]{0,2}[\"']?(?P<user>[^\s:\"']{1,80}):(?P<value>[^\s\"']{1,4000})")
_CLIENT_RE = re.compile(r"\b(?:(?:mysql|mysqldump|mysqladmin|mariadb)\b[^\n]{0,200}?\s-p|"
                        r"(?:sshpass|docker login|redis-cli)\b[^\n]{0,200}?\s-[pa]\s?)(?P<value>[^\s-]\S{2,200})")

_NEAR_RE = re.compile(_NAME)
_RUN_RE = re.compile(r"(?<![\w+/=.-])[\w+/=-]{12,}")
_WINDOW = 70

_LONG_RE = re.compile(r"(?<![\w+/=-])[\w+/=-]{24,}")
_ONE_CASE_RE = re.compile(r"(?<![A-Za-z0-9])(?:[a-z0-9]{24,}|[A-Z0-9]{24,})(?![A-Za-z0-9])")
_HEX_RE = re.compile(r"(?<![0-9A-Za-z])(?:0x)?([0-9a-fA-F]{32,})(?![0-9A-Za-z])(?!\.[a-z]{1,5}\b)")
_DIGEST_RE = re.compile(r"sha(?:1|224|256|384|512)[-:=]", re.I)
_COMMIT_RE = re.compile(r"(?:\b(?:commit|sha|sha1|revision|rev|ref|revert|pin(?:ned)? to)[\s:=`'\"]{1,3}|@)\Z", re.I)

# ---------------------------------------------------------------- values that are no secret

# A name that ends like this is about a secret, not one: TOKEN_TTL, passwordField.
_ABOUT_RE = re.compile(r"(?:ttl|expir\w{0,10}|length|len|limit|count|size|path|file|dir|url|uri|name|field|type|header|"
                       r"lifetime|timeout|age|format|policy|rotation|version|enabled|required|provider)$", re.I)
_EXTENSION = (r"(?:[cm]?[jt]sx?|json5?|py|md|ya?ml|toml|go|rs|rb|php|java|kt|cs|env|txt|s?css|html?|sh|pem|lock|cfg|ini|"
              r"conf|xml|sql|vue|svelte|swift)")
_PLAIN_RE = re.compile("|".join([
    r"\$[\w({].*|%\w+%|<.*|\{.*|[*.•xX_-]+|your[-_].*",  # placeholders
    r"\\.*|\[.*|\(.*|\.[*+].*",  # a piece of a regex
    r"(?:process|import|req|request|os|config|env|this|self|ctx|props|settings|secrets|vault)\..*|[\w.$]+\(.*",  # code
    rf"@?[\w.*-]+(?:/[\w.*@-]+)*\.{_EXTENSION}|(?:\.{{0,2}}|~)/[\w.*@/-]*|@[\w-]+/[\w./-]+",  # paths and packages
    r"https?://[^\s@]*",
    r"v?\d+(?:\.\d+)+(?:-[\w.]+)?|\d{4}-\d\d-\d\d\S*",  # versions and dates
    r"--?[a-z].*",  # flags
]), re.S)
_NUMBER_RE = re.compile(r"\d[\d_.,]*[a-z%]{0,8}")  # with its unit: 3600s
_ENV_NAME_RE = re.compile(r"[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)+")

_TYPES = set("true false null none nil undefined yes no on off string str number int integer bool boolean bytes any object "
             "unknown required optional hidden disabled enabled string[] void never text".split())
# What people say about passwords and tokens, as opposed to what they are.
_PROSE = _TYPES | set("""
a about above absent accepted after all alone already also always an and are as ask at available back bad based before being
below better blank both but by can can't cannot case changing compromised correct critical dead default different do does
doesn't don't done each either empty ever every everyone everything exactly fine flag for free from given global gone good
hard has have here his how if important in incorrect inside instead invalid isn't it its kept known last less like live local
long longer lost made mandatory may mine missing more must new next not nothing now of ok okay old one only opaque or other
our ours out outside over per plain plaintext please present private public rather read ready reset right rotate safe same
secret secure see sent set short should shown simply so some somewhere static still strong such taken temporary that the
their theirs them then there these they this those to too under unique unsafe until up us use user valid via vital weak what
when where which while who why will with within without won't would wrong yet you your
argument auth authentication authorization bitwarden command cookie cookies doppler env field file files form hash hashes
header infisical input keychain lastpass length line login onepassword option options page param parameter password passwords
policies policy prompt rules storage strength token tokens value values variable vault
""".split())
_WORDY_RE = re.compile(r".*(?:ed|ing|able|ible|less|ly)", re.I)


def _strip(value):
    if len(value) > 1 and value[0] in "\"'`" and value[-1] == value[0]:
        value = value[1:-1]
    return value.strip("\"'`").rstrip(".,;:!?)]}\"'`…")


def _plain(value):
    """Whether the value can't be a secret, whatever stands next to it."""
    return len(value) < 3 or value.startswith(MARK[:-1]) or bool(_PLAIN_RE.fullmatch(value))


def _mixed(value, least=4):
    """Letters with digits, or with the symbols people put in passwords."""
    return len(value) >= least and bool(re.search(r"[\d!@#$%^&*]", value)) and not _NUMBER_RE.fullmatch(value)


def _steps(text):
    """How often the kind of character changes (a, A, 1), from 0 to 1. In words rarely, in random text often."""
    kinds = ["1" if c.isdigit() else "A" if c.isupper() else "a" for c in text if c.isalnum()]
    return sum(x != y for x, y in zip(kinds, kinds[1:])) / max(1, len(kinds) - 1)


def _digits(text):
    return sum(c.isdigit() for c in text)


def _wordy(text):
    """How much of it is in runs that could be words, from 0 to 1."""
    return sum(map(len, re.findall(r"[A-Za-z][a-z]{3,}", text))) / max(1, len(text))


def _random(text):
    """For a long run of text, with no name next to it."""
    return (bool(re.search(r"\d", text)) and bool(re.search(r"[a-z]", text)) and bool(re.search(r"[A-Z]", text))
            and (_steps(text) >= 0.45 or (_steps(text) >= 0.25 and _wordy(text) < (0.3 if "/" in text else 0.4))))


def _random_near(text):
    """For a shorter run, next to a name."""
    steps = _steps(text)
    return (bool(re.search(r"[A-Za-z]", text)) and steps >= (0.28 if _digits(text) else 0.4)
            and (steps >= 0.45 or _wordy(text) < 0.4) and not _PLAIN_RE.fullmatch(text) and not _ENV_NAME_RE.fullmatch(text))


def _weak(value):
    """For a value next to a name that says little: KEY=x, SOME_VARIABLE=x."""
    return (_mixed(value, 6) and bool(re.search(r"[A-Za-z]", value)) and not _ENV_NAME_RE.fullmatch(value)
            and not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]{1,12}){2,}", value))  # eu-west-1


# ---------------------------------------------------------------- a check for each way to write it

def _about(m):
    return bool(m["key"] or (m["tail"] and _ABOUT_RE.search(m["tail"])))


def _ends(m):
    """Whether the value is the last thing said."""
    rest = m.string[m.end():m.end() + 20].lstrip(" \t")
    return m["value"][-1] in ".,;!" or not rest or rest.startswith(("\n", "and ", "for ", "on ", "(", "- "))


def _assigned(m):
    raw, value = m["value"], _strip(m["value"])
    low = value.lower()
    if _plain(value) or low in _TYPES:
        return False
    if _about(m):
        return _weak(value)
    if m["plural"] and _NUMBER_RE.fullmatch(value):  # max_tokens: 4096
        return False
    if "=" in m["sep"]:
        return True
    if low in _PROSE or _ENV_NAME_RE.fullmatch(value):
        return False
    if raw[0] in "\"'`" or _mixed(value) or value.isdigit():
        return True
    if len(value) < 4 or m["plural"] or _WORDY_RE.fullmatch(value):
        return len(value) >= 16 and _steps(value) >= 0.3
    # A lone word after "token:" is the token; one with a sentence after it is prose.
    return bool(m["password"]) or _ends(m)


def _said(m):
    raw, value = m["value"], _strip(m["value"])
    if _plain(value) or _ENV_NAME_RE.fullmatch(value) or value.lower() in _PROSE:
        return False
    if m["gap"] or _about(m):
        return _weak(value)
    if raw[0] in "\"'`" or _mixed(value) or (len(value) >= 16 and _steps(value) >= 0.2):
        return True
    if value.isdigit():
        return len(value) >= 4
    # "the password is swordfish"
    return bool(m["password"]) and not m["plural"] and len(value) >= 4 and _ends(m) and not _WORDY_RE.fullmatch(value)


def _flag(m):
    value = _strip(m["value"])
    return (not _plain(value) and len(value) >= 4 and value.lower() not in _PROSE
            and not _ENV_NAME_RE.fullmatch(value))


def _mixed_value(m):
    value = _strip(m["value"])
    return not _plain(value) and _mixed(value, 5) and not _ENV_NAME_RE.fullmatch(value)


def _weak_value(m):
    value = _strip(m["value"])
    return not _plain(value) and _weak(value)


def _any_value(m):
    return not _plain(_strip(m["value"]))


def _auth(m):
    value = m["value"]
    if _plain(value):
        return False
    if m["scheme"].lower() == "basic":
        try:
            if b":" in base64.b64decode(value + "=" * (-len(value) % 4), validate=True):
                return True
        except ValueError:
            pass
    return (len(value) >= 7 and _digits(value) > 0 and bool(re.search(r"[A-Za-z]", value))
            or len(value) >= 16 and _steps(value[1:]) >= 0.2)


def _header(m):
    value = _strip(m["value"])
    return not _plain(value) and value.lower() not in _PROSE | {"bearer", "basic", "digest"}


def _curl(m):
    value = _strip(m["value"])
    if _plain(value) or value.isdigit():
        return False
    # docker run -u node:node is a user and a group
    return m["user"] != value or "curl" in m.string[max(0, m.start() - 500):m.start()]


_CHECKS = [(_HEADER_RE, _header), (_AUTH_RE, _auth), (_CURL_RE, _curl), (_CLIENT_RE, _any_value), (_ASSIGN_RE, _assigned),
           (_ENV_RE, _weak_value), (_SAID_RE, _said), (_FLAG_RE, _flag), (_BESIDE_RE, _mixed_value),
           (_BEFORE_RE, _weak_value), (_PIN_RE, _any_value), (_LOGIN_RE, _mixed_value)]


def _replacement(raw):
    """[redacted], with the quotes or the punctuation that were around the value."""
    if len(raw) > 1 and raw[0] in "\"'`" and raw[-1] == raw[0]:
        return raw[0] + MARK + raw[0]
    return MARK + raw[len(raw.rstrip(".,;:!?)]}\"'`")):]


def _apply(pattern, check, text):
    """Replace the value in each match that the check calls a secret."""
    out, pos, done = [], 0, 0
    while True:
        m = pattern.search(text, pos)
        if not m:
            return "".join(out) + text[done:]
        start, end = m.span("value")
        if check(m):
            out += [text[done:start], _replacement(m["value"])]
            pos = done = end
        else:
            pos = max(m.start() + 1, start)  # the value may hold one itself: "token: password=x"


def _redact_near(text):
    """Random-looking runs within a few words of a key-like name, on the same line."""
    spans = set()
    for name in _NEAR_RE.finditer(text):
        for m in _RUN_RE.finditer(text, max(0, name.start() - _WINDOW), min(len(text), name.end() + _WINDOW + 200)):
            run, before = m.group(), text[max(0, m.start() - 12):m.start()]
            if m.start() > name.end() + _WINDOW:
                break
            if m.start() < name.end() and m.end() > name.start():  # the name itself
                continue
            if "\n" in text[min(m.end(), name.end()):max(m.start(), name.start())] or _DIGEST_RE.search(before + run[:7]):
                continue
            if re.fullmatch(r"[0-9a-f]{40}", run) and _COMMIT_RE.search(before):
                continue
            if _random_near(run):
                spans.add(m.span())
    out, done = [], 0
    for start, end in sorted(spans):
        if start >= done:
            out += [text[done:start], MARK]
        done = max(done, end)
    return "".join(out) + text[done:]


def _hex(m):
    digits = m.group(1)
    # 40 of them are a git SHA. If it stands next to a key-like name, it has already been caught.
    if len(digits) == 40 or len(set(digits)) < 4 or _DIGEST_RE.search(m.string[max(0, m.start() - 8):m.start()]):
        return m.group()
    return MARK


def _long(m):
    run, before = m.group(), m.string[max(0, m.start() - 8):m.start()]
    if _DIGEST_RE.search(before + run[:8]) or re.fullmatch(r"[0-9a-fA-F-]+", run):
        return run
    # github.com/acme/app/blob/<SHA>/src is judged without the SHA
    return MARK if _random(re.sub(r"(?<![0-9A-Za-z])[0-9a-f]{40}(?![0-9A-Za-z])", "", run)) else run


def _one_case(m):
    run = m.group()
    if re.fullmatch(r"[0-9a-fA-F]+", run) or _digits(run) < 4 or _steps(run) < 0.2:
        return run
    return MARK


def _url(m):
    password = m.group(2)
    return m.group() if password == MARK or password[0] in "$<{*" else m.group(1) + MARK + "@"


def _url_user(m):
    return m.group(1) + MARK if _random_near(m.group(2)) else m.group()


def _known_re(known):
    """A pattern for the values, however they are spaced or cased. Short ones only as a whole word."""
    parts = []
    for value in sorted(known, key=len, reverse=True):
        if not value.strip() or value.lower() in MARK:
            continue
        part = r"\s+".join(re.escape(word) for word in value.split())
        parts.append(part if len(value) >= 6 else rf"(?<!\w){part}(?!\w)")
    return re.compile("|".join(parts), re.I) if parts else None


def redact(text, known=()):
    """Return text with anything that looks like a secret replaced by [redacted]."""
    if not text:
        return text
    values = _known_re(known)
    if values:
        text = values.sub(MARK, text)
    text = _SHAPE_RE.sub(MARK, text)
    text = _URL_RE.sub(_url, text)
    text = _URL_USER_RE.sub(_url_user, text)
    for pattern, check in _CHECKS:
        text = _apply(pattern, check, text)
    text = _redact_near(text)
    text = _HEX_RE.sub(_hex, text)
    text = _LONG_RE.sub(_long, text)
    return _ONE_CASE_RE.sub(_one_case, text)


def has_secret(text, known=()):
    """Whether text holds anything that looks like a secret. [redacted] itself doesn't count."""
    return redact(text, known) != text


def redact_data(data, known=()):
    """redact() for every string in a JSON-like value, keys included."""
    if isinstance(data, str):
        return redact(data, known)
    if isinstance(data, dict):
        return {redact_data(k, known): redact_data(v, known) for k, v in data.items()}
    if isinstance(data, (list, tuple)):
        return [redact_data(v, known) for v in data]
    return data


# ---------------------------------------------------------------- .env files

_SKIP_DIRS = {"node_modules", ".git", "vendor", "dist", "build", "target", ".venv", "venv", "__pycache__", ".next", ".cache"}
_MAX_ENV_FILE = 1_000_000

# Too ordinary to refuse a rule over, even as the password of a database on somebody's own machine.
_PLAIN_VALUES = set("""
admin array changeme console cookie daily database debug default develop development disabled docker enabled error example
false file files guest http https info json local localhost main mariadb master memory mongodb mysql name node none null
password postgres postgresql private production public python rabbitmq redis root sandbox secret silent smtp sqlite staging
stdout sync test testing tests token trace true undefined user username users utf-8 utf8 verbose warn warning yaml
""".split())
_SECRET_KEY_RE = re.compile(r"(?:PASS|PASSWORD|PASSWD|PASSPHRASE|PWD|SECRET|TOKEN|KEY|PIN|SALT|CREDENTIALS?|AUTH|DSN)(?:_?\d+)?$",
                            re.I)
_LIST_KEY_RE = re.compile(r"(?:KEYS|TOKENS|SECRETS|PASSWORDS)$", re.I)
# Settings, when their value is a plain word.
_SETTING_RE = re.compile(r"(?:^|_)(?:ENV|ENVIRONMENT|LEVEL|REGION|TZ|TIMEZONE|LOCALE|LANG|LANGUAGE|DRIVER|CONNECTION|MODE|"
                         r"STAGE|VERSION)$|_NAME$", re.I)
_LINE_RE = re.compile(r"\s*(#\s*)?(?:export\s+)?([A-Za-z_][\w.-]*)\s*[=:]\s*(.*)")
_QUOTED_RE = re.compile(r"^[ \t]*(?:export[ \t]+)?([A-Za-z_][\w.-]*)[ \t]*=[ \t]*"
                        r"(?:\"((?:[^\"\\]|\\.)*)\"|'([^']*)'|`([^`]*)`)", re.M | re.S)


def _is_env_file(name):
    name = name.lower()
    return ((name.startswith(".env") or name.endswith(".env"))
            and not name.endswith((".example", ".sample", ".template", ".dist")))


def _env_pairs(text):
    for line in text.splitlines():
        m = _LINE_RE.match(line)
        if not m:
            continue
        comment, key, value = m.groups()
        if comment and not _SECRET_KEY_RE.search(key):
            continue
        value = value.strip()
        for v in (value, re.sub(r"\s+#.*$", "", value)):
            yield key, v.strip("\"'`")
    # Values over several lines. A second pass, so that a stray quote can't hide the lines after it.
    for m in _QUOTED_RE.finditer(text):
        yield m.group(1), m.group(2) or m.group(3) or m.group(4) or ""


def _json_secrets(data, name=""):
    if isinstance(data, dict):
        for key, value in data.items():
            yield from _json_secrets(value, key)
    elif isinstance(data, list):
        for value in data:
            yield from _json_secrets(value, name)
    elif isinstance(data, str) and _SECRET_KEY_RE.search(name):
        yield data


def _pieces(key, value):
    """The value, and the parts of it that are a secret by themselves."""
    yield value
    for line in re.split(r"\\n|\n", value):
        if len(line.strip()) >= 8:
            yield line.strip()
    if _LIST_KEY_RE.search(key):
        yield from (p.strip() for p in re.split(r"[,;]", value))
    login = re.match(r"[a-z][a-z0-9+.-]*://[^/\s:@]*:(\S+)@", value, re.I)
    if login:
        yield from (login.group(1), unquote(login.group(1)))
    for m in _ASSIGN_RE.finditer(value):  # Server=db;Password=x;
        if m["password"] or m["other"]:
            yield _strip(m["value"].split(";")[0])
    if value[:1] in ("{", "["):
        try:
            yield from _json_secrets(json.loads(value))
        except ValueError:
            pass


def _is_ordinary(key, value, root):
    low = value.lower()
    if len(value) < 4 or low in _PLAIN_VALUES or low in MARK:
        return True
    if re.fullmatch(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0)(?::\d+)?(?:/[\w./-]*)?", low):
        return True
    if _SECRET_KEY_RE.search(key):
        return False
    if len(value) < 6 or re.fullmatch(r"v?[\d._,:-]+", low):
        return True
    if _SETTING_RE.search(key) and re.fullmatch(r"[a-z]+(?:[-_/ ][a-z0-9]+)*", low):
        return not _random_near(value)
    return "/" in value and "://" not in value and os.path.exists(os.path.join(root, value.lstrip("/")))


def _env_files(root, max_depth):
    folders = [(root, 0)]
    while folders:
        folder, depth = folders.pop()
        try:
            with os.scandir(folder) as entries:
                for e in entries:
                    if e.is_dir(follow_symlinks=False):
                        if depth < max_depth and e.name not in _SKIP_DIRS:
                            folders.append((e.path, depth + 1))
                    # Only real files: reading a .env that is a pipe would hang.
                    elif ".env" in e.name.lower() and _is_env_file(e.name) and os.path.isfile(e.path):
                        yield e.path
        except OSError:
            continue


_read = None  # what was read, by folder


def read_env_once():
    """From here on, look for .env files once per folder: for a process that lives as long as one hook."""
    global _read
    _read = {}


def env_values(root, max_depth=8):
    """The values in the project's .env files, so they are caught whatever they look like.

    They are only compared against, never stored or shown.
    """
    root = str(root)
    if _read is not None and (root, max_depth) in _read:
        return _read[root, max_depth]
    values = set()
    for path in _env_files(root, max_depth):
        try:
            with open(path, encoding="utf-8-sig", errors="replace") as f:
                text = f.read(_MAX_ENV_FILE)
        except OSError:
            continue
        for key, value in _env_pairs(text):
            for piece in _pieces(key, value):
                if _is_ordinary(key, piece, root):
                    continue
                values.add(piece)
                # The start or the end of a long random one gives it away too.
                if len(piece) >= 20 and re.fullmatch(r"[\w+=.-]+", piece) and _digits(piece) and _steps(piece) >= 0.2:
                    values.update((piece[:12], piece[-12:]))
    if _read is not None:
        _read[root, max_depth] = values
    return values
