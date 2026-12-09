import pytest

from mem4claude.redact import env_values, redact

# Built from pieces, so this file itself holds nothing that looks like a key.
SECRETS = [
    "sk-" + "ant-api03-" + "a1B2" * 8, "gh" + "p_" + "a1B2c3" * 6, "AK" + "IA" + "ABCDEFGH12345678",
    "xox" + "b-1234567890-abcdef", "ey" + "JhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abc123", "0123456789abcdef" * 2,
    "Zx9Qw8Er7Ty6Ui5Op4As3Df2",
]


@pytest.mark.parametrize("secret", SECRETS)
def test_key_shapes(secret):
    out = redact(f"deploy with {secret}, always")
    assert secret not in out and "[redacted]" in out


@pytest.mark.parametrize("text", ["DB_PASSWORD=hunter22", "password: hunter22", "the password is hunter22",
                                  "the admin password is 'hunter22'", "STRIPE_THING=hunter22",
                                  '"token": "hunter22"', "postgres" + "://app:hunter22" + "@db/x"])
def test_named_secrets(text):
    assert "hunter22" not in redact(text)


@pytest.mark.parametrize("text", [
    "from now on pnpm only, never npm, because CI checks pnpm-lock.yaml", "Design tokens live in src/tokens.ts",
    "the password is stored in the vault", "src/components/legacy/CheckoutPage.tsx", r"(^|[;&|]\s*)npm\s",
])
def test_ordinary_text_is_untouched(text):
    assert redact(text) == text


def test_env_values(tmp_path):
    (tmp_path / "apps" / "api").mkdir(parents=True)
    (tmp_path / ".env").write_text("# A=commented\nNAME='blue horse'\nexport K=plainword # note\nMODE=production\nD=1\n")
    (tmp_path / "apps" / "api" / ".env.local").write_text("X=nestedvalue\n")
    (tmp_path / ".env.example").write_text("X=changeme-please\n")
    values = env_values(tmp_path)
    assert {"blue horse", "plainword", "nestedvalue"} <= values
    assert not {"production", "commented", "changeme-please"} & values


def _everything_kept(project):
    files = [p for p in (project.root / ".claude").rglob("*") if p.is_file()]
    return "\n".join(str(p) + p.read_text(encoding="utf-8") for p in files)


def test_no_env_value_reaches_disk(project):
    project.write(".env", "GREETING=purplemonkey\n")
    done = project.add(title="use purplemonkey", rule="Log in with purplemonkey", why="purplemonkey",
                       source="always log in with purplemonkey", who="purplemonkey", when="purplemonkey",
                       applies_to="purplemonkey", ends_when="purplemonkey")
    project.run_hook("Stop")
    assert done.returncode == 2 and "purplemonkey" not in done.stdout + done.stderr
    assert "purplemonkey" not in _everything_kept(project)


@pytest.mark.parametrize("field", ["topic", "path", "anchor", "block_pattern", "until"])
def test_secret_in_a_working_field_is_refused(project, field):
    project.write(".env", "GREETING=purplemonkey\n")
    prefix = "file-exists:" if field == "until" else ""
    done = project.add(**{field: prefix + "purplemonkey"})
    assert done.returncode == 2 and "purplemonkey" not in done.stdout + done.stderr
    assert project.store.all() == []
