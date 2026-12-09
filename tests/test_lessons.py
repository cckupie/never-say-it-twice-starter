import json

import pytest

from conftest import added_context


class Bash:
    """Drive the hooks the way a session would."""

    def __init__(self, project):
        self.project, self.session, self.extra = project, "one", {}

    def _run(self, event, command, **more):
        tool_input = {"command": command, **more.pop("tool_input", {})}
        return added_context(self.project.run_hook(event, {
            "session_id": self.session, "tool_name": "Bash", "tool_input": tool_input, **self.extra, **more}))

    def fails(self, command, error="Something went wrong", code=1, **more):
        return self._run("PostToolUseFailure", command, error=f"Exit code {code}\n{error}", **more)

    def works(self, command, stdout="", **more):
        return self._run("PostToolUse", command,
                         tool_response={"stdout": stdout, "stderr": "", "interrupted": False}, **more)


@pytest.fixture
def bash(project):
    return Bash(project)


LESSONS = [
    ("npm install", "npm error code EUNSUPPORTEDPROTOCOL", "pnpm install"),
    ("npm install", "", "pnpm install"),
    ("npm ci && npm test", "Use pnpm instead", "pnpm install --frozen-lockfile && pnpm test"),
    ("npm install express", "ERR! only-allow pnpm", "pnpm add express"),
    ("pip install -r requirements.txt", "error: externally-managed-environment", "uv sync"),
    ("pytest", "", "make test"),
    ("pytest tests/", "3 failed, 2 passed", "make test"),
    ("python -m pytest -q", "ModuleNotFoundError: No module named 'app'", "uv run pytest -q"),
    ("pytest", "command not found: pytest", ".venv/bin/pytest"),
    ("npm test", "ECONNREFUSED 127.0.0.1:5432", "docker compose exec web npm test"),
    ("npm install", "npm error ERESOLVE unable to resolve", "npm install --legacy-peer-deps"),
    ("pytest", "KeyError: 'DATABASE_URL'", "DATABASE_URL=sqlite:// pytest"),
    ("npm test", "npm error enoent Could not read package.json", "cd web && npm test"),
    ("npm start", 'npm error Missing script: "start"', "npm run dev"),
    ("npm run test", 'npm error Missing script: "test"', "npm run test:unit"),
    ("make test", "make: *** No rule to make target `test'", "make check"),
    ("npx prisma migrate dev", "Environment variable not found: DATABASE_URL", "npm run db:migrate"),
    ("npm test", "requires Node 20", "source ~/.nvm/nvm.sh && nvm use && npm test"),
    ("psql app", "connection refused", "docker compose exec db psql app"),
    ("pytest", "", "./scripts/run_tests.sh"),
    ("python app.py", "ModuleNotFoundError: No module named 'flask'", "uv run python app.py"),
    ("git commit -m 'fix it'", "commitlint: subject may not be empty", "git commit -m 'fix: it'"),
]


@pytest.mark.parametrize("failing, error, working", LESSONS)
def test_flags_what_worked_after_a_related_failure_once(project, bash, failing, error, working):
    project.write("web/package.json", "{}")
    project.write("scripts/run_tests.sh", "pytest")
    project.write("app.py", "import flask")
    assert bash.fails(failing, error) == ""
    text = bash.works(working)
    assert "mem4claude add --origin inferred --enforce remind" in text
    assert bash.works(working) == ""
    bash.fails(failing, error)
    assert bash.works(working) == ""


NOTHING = [
    ("pytest", "1 failed, 2 passed", "pytest"),
    ("pytest tests/a.py", "1 failed", "pytest tests/b.py -q"),
    ("pytest", "1 failed", "pytest -k one --maxfail=1"),
    ("npm run build", "error TS2304: Cannot find name", "npm run build"),
    ("npm run lint", "3 problems", "npx eslint --fix ."),
    ("make test", "2 failed", "pytest tests/a.py"),
    ("npm test", "Tests: 1 failed", "npx jest one.test.js"),
    ("npm test", "connection refused", "pytest"),
    ("pip install foo", "", "npm install"),
    ("npm run build", "", "npm test"),
    ("grep -r foo src", "", "grep -r foo lib"),
    ("test -f x", "", "make test"),
    ("ls nope", "ls: nope: No such file or directory", "ls"),
    ("cat nope && echo test", "No such file or directory", "make test"),
    ("npm run biuld", 'Missing script: "biuld"', "npm run build"),
    ("nmp install", "command not found: nmp", "npm install"),
    ("git push", "rejected (non-fast-forward)", "git push --force-with-lease"),
    ("python -c 'import x'", "No module named x", "python3 -c 'import y'"),
    ("mkdir build", "File exists", "make build"),
    ("mem4claude add --topic test", "not saved", "make test"),
    ("npm run 'unclosed", "", "pnpm run build"),
]


@pytest.mark.parametrize("failing, error, working", NOTHING)
def test_ordinary_work_is_silent(bash, failing, error, working):
    assert bash.fails(failing, error) == ""
    assert bash.works(working) == ""


def test_edited_code_explains_a_pass(project, bash):
    bash.fails("pytest", "1 failed")
    project.write("app.py", "fixed = True")
    assert bash.works("make test") == ""


@pytest.mark.parametrize("error, first, named", [
    ("connect ECONNREFUSED 127.0.0.1:5432", "docker compose up -d db", "`docker compose up`"),
    ("Error: no such file or directory, open '.env'", "cp .env.example .env", "`cp .env`"),
    ('relation "users" does not exist', "npm run db:migrate", "`npm run db:migrate`"),
])
def test_something_that_had_to_be_done_first(bash, error, first, named):
    bash.fails("npm test", error)
    assert bash.works(first) == ""
    assert f"it worked after {named}" in bash.works("npm test", "5 passed")


def test_failure_hidden_by_a_pipe_is_still_a_failure(bash):
    assert bash.works("npm install 2>&1 | tail -5", "npm error EUNSUPPORTEDPROTOCOL") == ""
    assert "`pnpm install`" in bash.works("pnpm install 2>&1 | tail -5", "Done in 2s")


def test_hidden_failure_does_not_count_as_working(bash):
    bash.fails("npm install", "only-allow pnpm")
    assert bash.works("pnpm install | tail", "command not found: pnpm") == ""


def test_a_background_start_is_not_proof(bash):
    bash.fails("npm start", "Missing script: start")
    assert bash.works("npm run dev", tool_input={"run_in_background": True}) == ""


def test_interrupts_are_not_failures(bash):
    bash.fails("npm install", is_interrupt=True)
    bash.fails("npm install", code=130)
    assert bash.works("pnpm install") == ""


def test_other_sessions_and_agents_do_not_mix(bash):
    bash.fails("npm install", "x")
    bash.session = "two"
    assert bash.works("pnpm install") == ""
    bash.session, bash.extra = "one", {"agent_id": "a1"}
    assert bash.works("pnpm install") == ""


def test_names_the_topics_already_saved(project, bash):
    project.add()
    bash.fails("npm install", "x")
    assert "package-manager (pnpm only)" in bash.works("pnpm install")


def test_asks_for_a_description_of_the_failure_not_its_output(bash):
    bash.fails("npm install", "EUNSUPPORTEDPROTOCOL")
    text = bash.works("pnpm install")
    assert "in your own words" in text
    assert "never pasted" in text


# ---------------------------------------------------------------- keeps failing

def test_third_failure_gives_one_hint(bash):
    said = [bash.fails("npm test", "ECONNREFUSED") for _ in range(5)]
    assert [bool(s) for s in said] == [False, False, True, False, False]
    assert "3 times" in said[2] and "ask the person" in said[2]


def test_fixing_code_is_not_retrying(project, bash):
    assert not any(bash.fails("pytest", "2 failed") for _ in range(5))
    for i in range(5):
        assert bash.fails("npm run build", "weird") == ""
        project.write(f"src/a{i}.ts", "x")


def test_again_in_a_later_session(bash):
    bash.fails("npm test", "ECONNREFUSED")
    bash.session = "two"
    assert "earlier session" in bash.fails("npm test", "ECONNREFUSED")
    assert bash.fails("npm test", "ECONNREFUSED") == ""


def test_later_session_hears_what_worked(bash):
    bash.fails("npm install", "EUNSUPPORTEDPROTOCOL")
    bash.works("pnpm install")
    bash.session = "two"
    assert "What worked then: `pnpm install`" in bash.fails("npm install", "EUNSUPPORTEDPROTOCOL")


def test_success_clears_the_past(bash):
    bash.fails("npm test", "ECONNREFUSED")
    bash.works("npm test")
    bash.session = "two"
    assert bash.fails("npm test", "ECONNREFUSED") == ""


# ---------------------------------------------------------------- what is kept

def test_silent_when_nothing_happened(project, bash):
    assert bash.works("npm test") == ""
    assert not (project.root / ".claude").exists()


def _everything_kept(project):
    return "\n".join(p.read_text() for p in (project.root / ".claude").rglob("*") if p.is_file())


@pytest.mark.parametrize("secret", ["hunt" + "er2", "gh" + "p_" + "a1B2c3D4e5" * 4, "correct" + "horse" + "battery"])
def test_no_secret_reaches_the_disk_or_claude(project, bash, secret):
    s, said = secret, []
    project.write(".env", f"APP_KEY={s}\n")
    url = "postgres://admin:" + s + "@db/app"
    for command in (f"API_KEY={s} npm install", f"npm install --password={s}", f"mysql -u root -p{s} {s}",
                    f"npm run {s}", f"npm run test:{s}", f"make {s}", f"pytest --db {url}", f"{s} test",
                    f"./{s}", f"python {s}.py", f"psql {url}", f"docker compose exec {s} npm test",
                    f"export T={s}; npm test", f"cd {s} && npm test", f"cp .env.{s} .env",
                    f"npm install <<EOF\n{s}\nEOF", f"uv run {s}", f"git commit -m {s}", f"npm --{s} test",
                    f"npm install -{s}", f"npm test 'it{s}"):
        said.append(bash.fails(command, f"ECONNREFUSED {url}"))
        said.append(bash.fails(command, f"commitlint {s}: command not found"))
        said.append(bash.works(command.replace("npm", "pnpm") + " | tail", f"KeyError: 'APP_KEY' {s}"))
        assert s not in _everything_kept(project)
        said.append(bash.works(f"TOKEN={s} make test && pnpm install"))
        assert s not in _everything_kept(project)
    said.append(json.dumps(project.run_hook("Stop", {"session_id": "one"})))
    assert '"past"' in _everything_kept(project)
    assert any(said) and not any(s in text for text in said)


def test_two_commands_that_differ_in_a_value_leave_the_same_trace(project, bash):
    def trace():
        data = project.store.state()["lessons"]["sessions"].values()
        return [{k: f[k] for k in f if k not in ("at", "first", "n")} for d in data for f in d["failed"]]
    bash.fails("API_KEY=aaa npm test --token=bbb ccc", "ECONNREFUSED")
    one = trace()
    bash.fails("API_KEY=xxx npm test --token=yyy zzz", "ECONNREFUSED")
    assert trace() == one


def test_state_stays_small(project, bash):
    with project.store.edit_state() as state:
        state["lessons"] = {"sessions": {str(i): {"at": i} for i in range(100)},
                            "past": {str(i): {"at": i, "key": "x", "worked": ""} for i in range(100)}}
    bash.fails("npm install", "only-allow")
    data = project.store.state()["lessons"]
    assert len(data["sessions"]) == 1 and len(data["past"]) == 1


def test_asks_for_plain_text_so_the_save_needs_no_approval(bash):
    bash.fails("npm install", "Error: use pnpm")
    assert "no backticks" in bash.works("pnpm install")
