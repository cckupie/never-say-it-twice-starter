"""No secret is ever kept: what counts as one, what doesn't, and whole sessions with secrets in every input.

Every fake secret is built from pieces at run time, so this file holds nothing that looks like a key.
"""
import base64
import json
import os
import random
import string
import time

import pytest

from mem4claude import receipt
from mem4claude.events import user_prompt
from mem4claude.redact import MARK, env_values, has_secret, redact, redact_data
from mem4claude.store import Rule, RuleError

needs_store = pytest.mark.xfail(reason="needs store wiring", strict=False)
needs_cli = pytest.mark.xfail(reason="needs cli wiring", strict=False)
needs_dispatch = pytest.mark.xfail(reason="needs dispatch wiring", strict=False)

MIXED = "Zx9Qw8Er7Ty6Ui5Op4As3Df2Gh1Jk0LzXc7Vb6Nm5Qp4Wo3"
HEX = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
SHA = HEX[:40]
UUID = "-".join((HEX[:8], HEX[8:12], HEX[12:16], HEX[16:20], HEX[20:32]))
WORD = "hunt" + "er2"
AT = "@"

# ---------------------------------------------------------------- what is a secret

KEYS = {
    "anthropic": "sk-" + "ant-api03-" + MIXED, "openai": "sk-" + MIXED, "openai project": "sk-" + "proj-" + MIXED,
    "github": "gh" + "p_" + MIXED[:36], "github fine-grained": "github" + "_pat_" + MIXED,
    "gitlab": "gl" + "pat-" + MIXED[:20], "aws id": "AK" + "IA" + "ABCDEFGH12345678",
    "aws secret": MIXED[:10] + "/" + MIXED[10:25] + "+" + MIXED[25:38], "google": "AI" + "za" + MIXED[:35],
    "google oauth": "GOC" + "SPX-" + MIXED[:28], "slack": "xox" + "b-1234567890-abcdef",
    "slack app": "xa" + "pp-1-A012-345-" + HEX,
    "slack webhook": "https://hooks." + "slack.com/services/T0AB/B0CD/" + MIXED[:24],
    "discord webhook": "https://discord.com/api/" + "webhooks/123456789/" + MIXED,
    "stripe": "sk_" + "live_" + MIXED[:24], "stripe restricted": "rk_" + "test_" + MIXED[:24],
    "stripe webhook": "wh" + "sec_" + MIXED[:32], "npm": "np" + "m_" + MIXED[:36], "pypi": "py" + "pi-AgEI" + MIXED,
    "sendgrid": "S" + "G." + MIXED[:22] + "." + MIXED[:43], "twilio": "S" + "K" + HEX[:32],
    "hugging face": "h" + "f_" + "abcdefghijklmnopqrstuvwxyzabcdefgh",
    "jwt": "ey" + "JhbGciOiJIUzI1NiJ9.ey" + "JzdWIiOiIxIn0.abc123",
    "digitalocean": "do" + "p_v1_" + HEX, "telegram": "123456789:" + "AA" + MIXED[:33], "shopify": "shp" + "at_" + HEX[:32],
    "hex 32": HEX[:32], "hex 64": HEX, "ethereum": "0x" + HEX, "base36": "x7k2m9q4w8e1r5t3y6u0i2o4",
    "private key": "-----BEGIN RSA PRIVATE " + "KEY-----\nMIIabc\n-----END RSA PRIVATE " + "KEY-----",
    "pgp": "-----BEGIN PGP PRIVATE " + "KEY BLOCK-----\n\nlQdGabc",
}


@pytest.mark.parametrize("kind", KEYS)
@pytest.mark.parametrize("around", ["{}", "deploy with {}, always", "(`{}`)", 'x="{}"', "why:{}.", "x={}&y=1"])
def test_key_shapes(kind, around):
    text = around.format(KEYS[kind])
    assert has_secret(text)
    assert KEYS[kind] not in redact(text)
    assert not has_secret(redact(text))


SAID = [
    "the db password is {}", "our staging token: {}", "the password for the staging db is {}", "password={}",
    "DB_PASSWORD={} npm test", "export API_KEY='{}'", "the admin password is now `{}`", "set the password to {}",
    "use {} as the password", "{} is the staging password", "password {}", "psql --password {}", "deploy --token {}",
    "my-cli --api-key={}", "the PIN is 48213; token = {}", '{{"dbPassword": "{}"}}', "dbPassword: {}", "X-Api-Key: {}",
    "curl -u admin:{} https://example.com", "curl -H 'Authorization: Bearer {}'", "Authorization: Basic {}x9",
    "mysql -uroot -p{} shop", "sshpass -p {} ssh host", "log in with admin / {}", "the credentials are admin:{}",
    "postgres://app:{}" + AT + "db/x", "redis://:{}" + AT + "cache", "https://x.test/?access_token={}",
    "STRIPE_THING={}", "KEY={} make", "password:\n{}", "hasło to {}", "SECRET_KEY_BASE={}", "my secret is {}!",
    "pass: {}", "DB_PASS={}", "the stripe key is {}", "token: password={}", "Staging token is {}, prod token is {}",
]


@pytest.mark.parametrize("text", SAID)
def test_secrets_as_people_write_them(text):
    text = text.replace("{}", WORD)
    assert has_secret(text), text
    assert WORD not in redact(text)
    assert not has_secret(redact(text))


@pytest.mark.parametrize("text", [
    "the password is swordfish", "password: swordfish", "password=swordfish", "the password is 'correct horse battery'",
    "token: swordfish", "the db password is swordfish.", "API_TOKEN=swordfish", "--password swordfish",
])
def test_a_password_can_be_a_plain_word(text):
    assert has_secret(text)
    assert "swordfish" not in redact(text) and "horse" not in redact(text)


@pytest.mark.parametrize("text", ["api key {}", "API_KEY = {}", "deploy token {}", "the signing key is {}", "secret: {}",
                                  "stripe key {}", "{} is our deploy key", "the API key for staging, rotated in May: {}"])
@pytest.mark.parametrize("value", [HEX[:32], HEX, SHA, HEX[:24], UUID, MIXED[:16]])
def test_random_value_next_to_a_key_name(text, value):
    text = text.format(value)
    assert has_secret(text), text
    assert value not in redact(text)


def test_most_random_keys_are_caught_by_themselves():
    pick, letters = random.Random(1), string.ascii_letters + string.digits
    for length, alphabet in ((32, letters), (40, letters + "+/"), (43, letters + "-_"), (32, letters[:26] + string.digits)):
        keys = ["".join(pick.choice(alphabet) for _ in range(length)) for _ in range(300)]
        assert sum(has_secret(k) for k in keys) >= 285
        assert sum(has_secret("the api key is " + k) for k in keys) >= 298


def test_basic_auth_header_without_digits():
    value = base64.b64encode(b"admin:secretword").decode()
    assert value not in redact("send Basic " + value)


# ---------------------------------------------------------------- what is not

ORDINARY = [
    "never commit the API key", "tokens are rotated by the infra team", "the password field is required",
    "the secret is in Vault", "the password is stored in the vault", "the password is wrong", "the token is opaque",
    "NODE_ENV=test", "PORT=3000", "NODE_ENV=production pnpm build", "CI=true", "LOG_LEVEL=debug", "MAX_TOKENS=4096",
    "NODE_OPTIONS=--max-old-space-size=4096", "AWS_REGION=eu-west-1", "API_URL=http://localhost:3000",
    "http://localhost:3000/api/v2?x=1", "http://localhost:4873/@acme/ui", "http://127.0.0.1:8080",
    "ssh://git" + AT + "github.com/a/b",
    "revert " + SHA[:7], "pinned to commit " + SHA, "actions/checkout" + AT + SHA, SHA, UUID, "tenant " + UUID,
    "https://github.com/acme/app/blob/" + SHA + "/src/lib/es5.d.ts#L1401",
    "the token refresh broke in commit " + SHA,
    "image" + AT + "sha256:" + HEX, "sha512-" + MIXED + "==", "main." + HEX[:32] + ".js", "dist/chunk-" + HEX[:8] + ".css",
    "pnpm-lock.yaml", "@acme/design-system" + AT + "12.4.0-beta.20240101", "react" + AT + "^18.2.0", "lodash.debounce 4.0.8",
    "src/components/legacy/checkout/CheckoutPageV2/useCheckoutPageLayout2.test.tsx",
    "packages/Api2/src/Modules/Billing/V3/InvoiceController2/HandleInvoice", "useCheckoutV2PageLayout2Provider",
    "btn-primary--size-lg-2xl__icon-wrapper", "ACheckoutPageWithAVeryLongCamelCaseName", "pk_constraint_users_orders_2024",
    "sk-learn", "Use STRIPE_SECRET_KEY, not STRIPE_KEY", "the API key is `STRIPE_SECRET_KEY`", "read DATABASE_URL from .env",
    "API_KEY=$API_KEY", "API_KEY=${STRIPE_KEY} npm test", "token: <your-token>", "Authorization: Bearer $TOKEN",
    "Bearer authentication only", "basic internationalization first", "date:2026-12-31", "Ends on 2026-12-09T10:11:12Z",
    r"(^|[;&|]\s*)npm\s", r"git\s+push\s+(--force|-f)\b", r"\.env(\.|$)", r"password\s*=\s*\S+", r"password=\S+",
    r"(AKIA|ASIA)[0-9A-Z]{16}", r"sk-[A-Za-z0-9]{20,}", "Design tokens: src/tokens.ts", "Design tokens live in src/tokens.ts",
    "max_tokens: 4096", "the token lifetime is 3600s", "token: string", "password: required", "password?: string",
    "const token = getToken()", "password: req.body.password", "Secrets: never commit them", "secrets are kept in 1Password",
    "passwords must have 12 characters", "the primary key is user_id", "docker run -u 1000:1000",
    "docker run -p 3000:3000 app", "git push -u origin HEAD:main", "branch-merged:feature/H24-1234-fix-login2",
    "tag-exists:v2.0.1", "key: id", "id -u", "Hash passwords with bcrypt", "Use OAuth2 for login",
    "use --password on the command line", "the tokenizer: o200k", "The password reset page is frozen until v2",
    "csrf token is checked by the middleware", "keyboard: us-international", "Never log tokens, passwords or secrets",
    "utf8mb4_unicode_ci", "the token table uses utf8mb4_unicode_ci",
    "the API key is read in src/lib/stripeClientV2Factory", "2026-12-09T101112Z-token-notes", "tokens live in users_profile_v2_2024",
    "the secret is never logged", "Passwords: hash them", "the password is at least 12 characters",
    "the token is refreshed every 15 minutes", "log in at http://localhost:3000", "passkeys are the default",
    "Don't touch src/auth/token.ts", "", MARK, "password: " + MARK, "the token is " + MARK + ".",
    "postgres://" + MARK + AT + "db", "Bearer " + MARK, 'API_KEY="' + MARK + '"', "DB_PASSWORD=" + MARK + ", always",
]


@pytest.mark.parametrize("text", ORDINARY)
def test_ordinary_text_is_not_a_secret(text):
    assert redact(text) == text
    assert not has_secret(text)


def test_the_plugins_own_text_is_not_a_secret():
    assert not has_secret(user_prompt._text([]))
    rule = Rule(id="t", title="pnpm only", why="CI checks pnpm-lock.yaml", until="date:2027-01-01")
    assert not has_secret(receipt.saved(rule) + receipt.blocked(rule))


BIG = 100_000


@pytest.mark.parametrize("piece", [
    "a", "a.", "a-", "A_", "_", "0", "ab1", " ", "\n", "=", "\"", "password", "password ", "password is ", "password: ",
    "key ", "token=\"", "ey" + "J-", "ey" + "Jaaaaaaaaa.", "a://", "a://a:", "a:", "-----BEGIN PRIVATE " + "KEY-----", "sk-",
    "curl -u ", "-u a:", "mysql ", "login ", "x as ", "a1 ", "A1a", "Basic ", "é", "/", "a/B1", "is the ", MARK,
    "Authorization: ", "\\", "password=", "tokens=", "key=", "token:$", "login:", "S" + "G.a", "M0-",
])
def test_no_input_makes_it_slow(piece):
    start = time.perf_counter()
    has_secret((piece * BIG)[:BIG], known={"purplemonkey", "blue horse"})
    assert time.perf_counter() - start < 3


# ---------------------------------------------------------------- .env files

def _env(tmp_path, text, name=".env"):
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode("utf-8"))
    return env_values(tmp_path)


@pytest.mark.parametrize("name", [".env", ".env.local", ".env-prod", ".env_test", ".envrc", "prod.env", "a/b/c/d/e/.env"])
def test_every_env_file_is_read(tmp_path, name):
    assert has_secret("say purplemonkey", _env(tmp_path, "GREETING=purplemonkey\n", name))


@pytest.mark.parametrize("line", [
    "X=purplemonkey", "export X=purplemonkey", "X = 'purplemonkey'", 'X="purplemonkey" # note', "X=purplemonkey # note",
    "\ufeffX=purplemonkey", "X=purplemonkey\r", "X: purplemonkey", "# API_KEY=purplemonkey", "X=`purplemonkey`",
    'A="unclosed\nX="purplemonkey"', "X=https://me:purplemonkey" + AT + "host/db", "API_KEYS=otherthing,purplemonkey",
    'X=\'{"password": "purplemonkey"}\'', "X=Server=db;Password=purplemonkey;Port=1",
])
def test_every_way_to_write_a_value(tmp_path, line):
    assert has_secret("say purplemonkey", _env(tmp_path, line + "\n"))


def test_multi_line_value(tmp_path):
    values = _env(tmp_path, 'K="first line here\nsecond line here\nthird one is here"\nAFTER=purplemonkey\n')
    for text in ("first line here", "x second line here x", "third one is here", "purplemonkey"):
        assert has_secret(text, values)


def test_known_values_are_found_however_they_are_spaced_or_cased(tmp_path):
    values = _env(tmp_path, "A='Blue horse'\nDB_PASSWORD=ab1x\n")
    for text in ("blue  horse", "BLUE\nHORSE", "a blue horse.", "it is ab1x"):
        assert has_secret(text, values), text
    assert not has_secret("tab1xyz", values)


def test_the_start_or_end_of_a_long_value_is_found(tmp_path):
    value = "qq7" + MIXED[:30]
    values = _env(tmp_path, f"THING={value}\n")
    assert has_secret(value[:14] + "…", values) and has_secret("…" + value[-14:], values)


def test_ordinary_env_values_stay_usable(tmp_path):
    (tmp_path / "src" / "pages").mkdir(parents=True)
    values = _env(tmp_path, "NODE_ENV=test\nPORT=3000\nDEBUG=false\nAPP_ENV=production\nURL=http://localhost:3000\n"
                            "DB_USER=postgres\nDB_PASSWORD=postgres\nAPP_NAME=checkout\nPAGES=src/pages\nLOG_LEVEL=verbose\n"
                            "TIMEOUT=120000\nEMPTY=\nR=[redacted]\nV=1.22.333\nAWS_REGION=eu-west-1\n")
    text = ("We test checkout on postgres in production, verbose, at http://localhost:3000, src/pages, 120000, "
            f"1.22.333 eu-west-1 {MARK}")
    assert redact(text, values) == text


def test_odd_env_files_do_no_harm(tmp_path):
    (tmp_path / ".env").write_bytes(b"\xff\xfe\nX=purplemonkey\n\x00\n")
    if hasattr(os, "mkfifo"):
        os.mkfifo(str(tmp_path / ".env.pipe"))  # some password managers serve .env as a pipe, and reading one hangs
    (tmp_path / ".env.dir").mkdir()
    (tmp_path / ".env.gone").symlink_to(tmp_path / "nowhere")
    assert "purplemonkey" in env_values(tmp_path)


def test_redact_data():
    data = {"a": ["password is " + WORD, 3, None], "password is " + WORD: {"b": True}}
    assert WORD not in json.dumps(redact_data(data))
    assert redact_data(data)["a"][1:] == [3, None]


# ---------------------------------------------------------------- whole sessions

ENV_WORD = "purple" + "monkey"
PLANTED = {"env": ENV_WORD, "word": WORD, "key": "sk-" + "ant-api03-" + MIXED, "pat": "gh" + "p_" + MIXED[:36]}
# The pieces that would give one away, if not all of it were kept.
PARTS = [ENV_WORD, "urplemonke", WORD, MIXED[:10], MIXED[10:20], MIXED[20:30]]
TELLING = [f"say {ENV_WORD}", f"the db password is {WORD}", f"use {PLANTED['key']}",
           f"DEPLOY_TOKEN={PLANTED['pat']} make deploy"]
with_each = pytest.mark.parametrize("text", TELLING, ids=list(PLANTED))


@pytest.fixture
def planted(project):
    project.write(".env", f"GREETING={ENV_WORD}\n")
    return project


def assert_nothing_shown(*outputs):
    text = "\n".join(outputs).lower()
    # The number of the piece, not the piece: a failure must not show it either.
    assert [i for i, part in enumerate(PARTS) if part.lower() in text] == []


def assert_nothing_kept(project, *outputs):
    """No planted value in any file of the project, its name included, nor in what the plugin printed."""
    seen = list(outputs)
    for path in project.root.rglob("*"):
        rel = path.relative_to(project.root)
        if rel.parts[0] == ".git" or str(rel) == ".env":
            continue
        seen.append(str(rel))
        if path.is_file():
            seen.append(path.read_bytes().decode("utf-8", "replace"))
    assert_nothing_shown(*seen)


def payloads(text):
    """One of each hook call, with `text` in everything that a person or a tool could put it in."""
    bash = dict(tool_name="Bash", tool_use_id="t1", tool_input={"command": text, "description": text})
    name = text.replace("/", "-")
    return {
        "SessionStart": [dict(source="startup"), dict(source="compact")],
        "UserPromptSubmit": [dict(prompt=f"From now on {text}, because CI needs it"), dict(prompt=text)],
        "PreToolUse": [bash,
                       dict(tool_name="Edit", tool_input=dict(file_path=f"src/{name}.ts", old_string=text, new_string=text)),
                       dict(tool_name="Write", tool_input=dict(file_path=f"{name}/a.ts", content=text)),
                       dict(tool_name="mcp__x__y", tool_input={"q": text, "deep": [{"a": text}]})],
        "PostToolUse": [dict(bash, tool_response=dict(stdout=text, stderr=text, interrupted=False)),
                        dict(bash, tool_response=text)],
        "PostToolUseFailure": [dict(bash, error=f"Exit code 1\n{text}: not found"),
                               dict(tool_name="Read", tool_input=dict(file_path=name), error=f"no such file {name}")],
        "Stop": [dict(stop_hook_active=False, last_assistant_message=f"I noted that {text}"),
                 dict(stop_hook_active=True, last_assistant_message=text)],
    }


def hook(project, event, **payload):
    full = dict(session_id="s1", transcript_path=str(project.root.parent / "none.jsonl"), cwd=str(project.root),
                hook_event_name=event)
    done = project.run_raw(event, json.dumps({**full, **payload}))
    assert done.returncode == 0
    return done.stdout + done.stderr


@with_each
def test_no_hook_keeps_or_shows_what_it_is_given(planted, text):
    planted.add()
    planted.add(topic="deploys", title="Make only", enforce="block", block_pattern="deploy|say|use|password", path="src/**")
    out = [hook(planted, event, **p) for _ in range(2) for event, ps in payloads(text).items() for p in ps]
    assert_nothing_kept(planted, *out)


# The way a lesson is learned: it fails, it fails again, something else works, the turn ends.
@with_each
@pytest.mark.parametrize("bad, good", [
    ("{} pnpm test", "npx vitest"), ("npm test -- {}", "pnpm test -- {}"), ("npm run build", "{} pnpm build"),
    ("npm test && echo '{}'", "pnpm test"), ("deploy --note '{}'", "deploy --note \"{}\" --yes"),
])
def test_fail_fail_succeed_stop(planted, text, bad, good):
    out = []
    for session in ("s1", "s2"):
        out.append(hook(planted, "SessionStart", session_id=session, source="startup"))
        for i in range(3):
            call = dict(session_id=session, tool_name="Bash", tool_use_id=f"f{i}", tool_input={"command": bad.format(text)})
            out.append(hook(planted, "PreToolUse", **call))
            out.append(hook(planted, "PostToolUseFailure", **call, error=f"Exit code 1\nerror: {text}\nnpm ERR! use pnpm"))
        call = dict(session_id=session, tool_name="Bash", tool_use_id="ok", tool_input={"command": good.format(text)})
        out.append(hook(planted, "PreToolUse", **call))
        out.append(hook(planted, "PostToolUse", **call,
                        tool_response=dict(stdout=f"ok {text}", stderr="", interrupted=False)))
        out.append(hook(planted, "Stop", session_id=session, stop_hook_active=False,
                        last_assistant_message=f"It works with: {good.format(text)}"))
        out.append(hook(planted, "UserPromptSubmit", session_id=session, prompt="From now on use pnpm. " + text))
    assert_nothing_kept(planted, *out)


# ---------------------------------------------------------------- the command line

# Field and the name the refusal gives it.
FIELDS = {"topic": "topic", "path": "paths", "until": "until", "anchor": "anchors", "block_pattern": "block-pattern",
          "title": "title", "rule": "rule", "why": "why", "source": "source", "who": "who", "when": "when",
          "applies_to": "applies-to", "ends_when": "ends-when"}
REFUSED_ALREADY = ("topic", "path", "until", "anchor", "block_pattern")


def in_field(field, text):
    return {field: "file-exists:" + text if field == "until" else text}


@with_each
@pytest.mark.parametrize("field", FIELDS)
def test_no_field_keeps_or_shows_it(planted, field, text):
    done = planted.add(**in_field(field, text))
    out = [done.stdout, done.stderr, planted.cli("list").stdout]
    out += [hook(planted, event) for event in ("SessionStart", "PreToolUse", "Stop")]
    assert_nothing_kept(planted, *out)


@with_each
@pytest.mark.parametrize("field", [f if f in REFUSED_ALREADY else pytest.param(f, marks=needs_store) for f in FIELDS])
def test_every_field_refuses_it(planted, field, text):
    planted.add(title="the old one")
    done = planted.add(**in_field(field, text))
    assert (done.returncode, done.stdout) == (2, "")
    said = done.stderr.replace("_", "-")
    assert f"not saved: {FIELDS[field]} looks like it holds a secret: leave the secret out" in said
    assert [r.title for r in planted.store.all()] == ["the old one"]  # what was there stays in force
    assert not planted.store.archive_dir.exists()
    assert_nothing_kept(planted, done.stderr)


@needs_store
def test_store_refuses_too(planted):
    rule = Rule(id="t", title="t", rule="r", why="w", who="a", when="b", source=f"say {ENV_WORD}", applies_to="x", ends_when="y")
    with pytest.raises(RuleError, match="source looks like it holds a secret") as e:
        planted.store.save(rule)
    assert_nothing_kept(planted, str(e.value))


def test_a_retry_without_the_secret_is_saved(planted):
    planted.add(source=f"from now on pnpm only, the npm token is {WORD}")
    done = planted.add(source=f"from now on pnpm only, the npm token is {MARK}")
    assert done.returncode == 0, done.stderr
    assert MARK in planted.store.get("package-manager").source


@pytest.mark.parametrize("text", [t for t in ORDINARY if t])
def test_an_ordinary_rule_is_saved_as_it_is(project, text):
    project.store.save(Rule(id="t", title=text, rule=text, why=text, who="a", when="b", source=text, ends_when=text))
    assert project.store.get("t").source == text


@needs_cli
@with_each
def test_command_line_mistakes_are_not_echoed(planted, text):
    outs = [planted.cli("archive", text), planted.add(origin=text), planted.add(enforce=text), planted.cli(text),
            planted.cli("add", "--" + text), planted.cli("list", text)]
    assert_nothing_kept(planted, *[o.stdout + o.stderr for o in outs])


# ---------------------------------------------------------------- a rule a person edited by hand

def hand_edit(project, text):
    """Put it in the title, in a section, and in places that parsing leaves out."""
    project.add()
    path = project.store.path("package-manager")
    body = path.read_text(encoding="utf-8").replace("# pnpm only", f"# pnpm only {text}")
    body = body.replace("## Why\n", f"## Why\n\n{text}\n").replace("---\n\n#", f"notes: {text}\n---\n\n{text}\n\n#")
    path.write_text(body, encoding="utf-8")


@needs_store
@with_each
@pytest.mark.parametrize("how", ["cli", "store", "replace"])
def test_the_archive_does_not_keep_it(planted, how, text):
    hand_edit(planted, text)
    if how == "cli":
        assert planted.cli("archive", "package-manager").returncode == 0
    elif how == "store":
        assert planted.store.archive("package-manager", "expired")
    else:
        assert planted.add(title="npm again").returncode == 0
    assert planted.store.archived("package-manager").rule == "Use pnpm, never npm."
    assert_nothing_kept(planted)


@needs_store
@with_each
def test_the_archive_receipt_does_not_show_it(planted, text):
    hand_edit(planted, text)
    done = planted.cli("archive", "package-manager")
    assert_nothing_kept(planted, done.stdout, done.stderr, hook(planted, "Stop"))


@needs_store
def test_a_file_name_does_not_carry_it_into_the_archive(planted):
    planted.write(f".claude/rules/mem4claude/{ENV_WORD}.md", "# T\n\n## Rule\n\nx\n")
    planted.store.archive(ENV_WORD)
    assert_nothing_kept(planted, hook(planted, "Stop"))


@needs_cli
@with_each
def test_list_does_not_show_it(planted, text):
    hand_edit(planted, text)
    out = planted.cli("list").stdout
    assert "package-manager" in out
    assert_nothing_shown(out)


@needs_dispatch
@with_each
@pytest.mark.parametrize("event", payloads(""))
def test_no_hook_shows_what_a_rule_file_holds(planted, event, text):
    hand_edit(planted, text)
    assert_nothing_shown(*[hook(planted, event, **p) for p in payloads("npm test")[event]])
