import json

import pytest

from conftest import BIN, PLUGIN, added_context
from mem4claude import lifecycle
from mem4claude.events import pre_tool
from mem4claude.events import user_prompt
from mem4claude.store import Store
from mem4claude.shell import OWN_BIN, is_own_cli
from mem4claude.store import render

NPM = dict(enforce="block", block_pattern=r"^npm\s")


@pytest.fixture
def bash(run_hook):
    def call(command, **payload):
        return run_hook("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": command}, **payload})
    return call


@pytest.fixture
def file(project, run_hook):
    def call(tool, path, **payload):
        key = "notebook_path" if tool == "NotebookEdit" else "file_path"
        return run_hook("PreToolUse", {"tool_name": tool, "tool_input": {key: str(project.root / path)}, **payload})
    return call


def legacy(project, **fields):
    fields = {**dict(topic="legacy", title="Legacy is fragile", rule="Keep it on Python 2.", path="src/legacy/**"), **fields}
    done = project.add(**fields)
    assert done.returncode == 0, done.stderr
    project.store.take_receipts()


def npm(project, **fields):
    done = project.add(**{**NPM, **fields})
    assert done.returncode == 0, done.stderr
    project.store.take_receipts()


def decision(out):
    return out.get("hookSpecificOutput", {}).get("permissionDecision")


def reason(out):
    return out["hookSpecificOutput"]["permissionDecisionReason"]


# ---------------------------------------------------------------- delivery

@pytest.mark.parametrize("tool", ["Read", "Edit", "Write", "MultiEdit", "NotebookEdit"])
def test_scoped_rule_comes_with_the_file(project, file, tool):
    legacy(project)
    out = file(tool, "src/legacy/a.py")
    assert "Keep it on Python 2." in added_context(out)
    assert decision(out) is None  # an "allow" would skip the person's permission prompt


@pytest.mark.parametrize("command", [
    "cat src/legacy/a.py", "cat ./src/legacy/a.py", "cat 'src/legacy/a b.py'", 'cat "src/legacy/a.py"',
    "cd src/legacy && ls", "cd src && cat legacy/a.py", "(cd src/legacy; make)", "tool --out=src/legacy/x",
    "echo hi > src/legacy/a", "echo hi >>src/legacy/a", "ls src/legacy", "cat src/new/../legacy/a",
    "git show HEAD:src/legacy/a.py", "rm src/{new,legacy}/a.py", "bash -c 'cat src/legacy/a'",
    "cat $PWD/src/legacy/a", "cat src/legacy/a 'unclosed", "./src/legacy/run", "cat > src/legacy/a <<'EOF'\nit's\nEOF",
])
def test_scoped_rule_comes_with_a_bash_command(project, bash, command):
    legacy(project)
    assert "Keep it on Python 2." in added_context(bash(command))


@pytest.mark.parametrize("command", [
    "ls", "cat src/legacy2/a", "cat src/new/a.py", "git commit -m 'move src/legacy/a'", "cat /src/legacy/a",
    "echo src/legacy/a", "curl https://example.com/src/legacy/a", "cd ..; cat src/legacy/a",
    "'", '"', "$(", ")", "<<", "\\", "", "a && && b ((", "cat <<EOF\nsrc/legacy/a\nEOF",
])
def test_other_commands_stay_silent(project, bash, command):
    legacy(project)
    assert bash(command) == {}
    assert not project.store.state_file.exists() or "delivered" not in project.store.state()


def test_paths_resolve_against_the_folder_claude_is_in(project, bash):
    legacy(project)
    (project.root / "src" / "legacy").mkdir(parents=True)
    assert "Python 2" in added_context(bash("cat legacy/a", cwd=str(project.root / "src")))
    assert "Python 2" in added_context(bash("make", cwd=str(project.root / "src" / "legacy"), session_id="two"))


def test_absolute_path_and_link_into_the_scope(project, bash, file):
    legacy(project)
    project.write("src/legacy/a.py", "")
    (project.root / "link.py").symlink_to(project.root / "src/legacy/a.py")
    assert added_context(bash(f"cat {project.root}/src/legacy/a.py"))
    assert added_context(file("Read", "link.py", session_id="two"))


@pytest.mark.parametrize("glob, yes, no", [
    ("src/**/*.ts", ["src/a.ts", "src/x/y/a.ts"], ["a.ts", "src/a.tsx"]),
    ("src/**", ["src", "src/a"], ["srcx", "a/src"]),
    ("src/legacy/", ["src/legacy/a"], ["src/a"]),
    ("./src/legacy", ["src/legacy/a/b"], ["src/legacyx"]),
    ("src/*.{ts,js}", ["src/a.ts", "src/a.js"], ["src/x/a.ts", "src/a.py"]),
    ("**/*.sql", ["a.sql", "x/y/a.sql"], ["a.sqlx"]),
    ("a?.txt", ["ab.txt"], ["abc.txt"]),
    ("app/[slug]/page.tsx", ["app/[slug]/page.tsx"], ["app/s/page.tsx"]),
])
def test_globs(project, glob, yes, no):
    from mem4claude.match import touches
    from mem4claude.store import Rule
    rule = Rule(id="x", paths=[glob])
    assert [p for p in yes + no if touches(rule, [p], project.root)] == yes


def test_rule_comes_once_per_session_and_again_when_it_changed(project, file):
    legacy(project)
    assert added_context(file("Read", "src/legacy/a"))
    assert file("Read", "src/legacy/b") == {}
    assert added_context(file("Read", "src/legacy/a", session_id="two"))
    assert added_context(file("Read", "src/legacy/a", agent_id="helper"))  # a subagent has its own context
    legacy(project, rule="Now on Python 3.")
    assert "Python 3" in added_context(file("Read", "src/legacy/b"))


def test_old_sessions_are_forgotten(project, file):
    legacy(project)
    for i in range(pre_tool.SESSIONS + 3):
        file("Read", "src/legacy/a", session_id=f"s{i}")
    assert len(project.store.state()["delivered"]) == pre_tool.SESSIONS


def test_rules_that_do_not_fit_come_with_the_next_call(project, file):
    for i in range(3):
        legacy(project, topic=f"rule {i}", rule=f"R{i} long")
        path = project.store.path(f"rule {i}")  # by hand: the command refuses a rule this long
        path.write_text(path.read_text().replace("long", "x" * 4000))
    assert len(added_context(file("Read", "src/legacy/a"))) < 10000
    assert "R2" in added_context(file("Read", "src/legacy/a"))


def test_project_wide_rule_and_other_tools_stay_silent(project, file, run_hook):
    npm(project)
    assert file("Read", "src/a") == {}
    assert run_hook("PreToolUse", {"tool_name": "WebFetch", "tool_input": {"url": "x"}}) == {}


# ---------------------------------------------------------------- forbidden commands

def test_first_break_warns_then_it_is_blocked_in_every_session(project, bash):
    npm(project)
    first = bash("npm install")
    assert decision(first) is None and "never npm" in added_context(first)
    second = bash("npm install", session_id="another")
    assert decision(second) == "deny"
    for part in ("Use pnpm, never npm.", "CI checks pnpm-lock.yaml", "Ada Tester"):
        assert part in reason(second)
    assert 'blocked by "pnpm only"' in second["systemMessage"]
    events = [json.loads(line) for line in project.store.events_file.read_text().splitlines()]
    assert [e["rule"] for e in events if e["event"] == "blocked"] == ["package-manager"]
    assert bash("pnpm install") == {}


def test_a_different_rule_starts_from_zero_but_a_new_reason_does_not(project, bash):
    npm(project)
    bash("npm i")
    npm(project, why="Another reason")
    assert decision(bash("npm i")) == "deny"
    npm(project, rule="No npm, use yarn.")
    assert decision(bash("npm i")) is None


@pytest.mark.parametrize("command", [
    "npm i", "npm", "cd web && npm i", "cd web\nnpm i", "CI=1 npm i", "sudo npm i", "(npm i)", "x=$(npm i)",
    'echo "$(npm i)"', "echo `npm i`", "bash -c 'npm i'", 'eval "npm i"', "/usr/bin/npm i", "'npm' i", "npm \\\n i",
    "if true; then npm i; fi", "echo hi | xargs npm i", "git commit -m 'no npm i' && npm i", "npm i 'unclosed",
    "mem4claude list && npm i", 'mem4claude add --rule "$(npm i)"', "bash <<'EOF'\nnpm i\nEOF",
    "cat <<EOF\n$(npm i)\nEOF\nnpm i", "./mem4claude; npm i",
])
def test_ways_to_run_the_forbidden_command(project, bash, command):
    npm(project)
    assert "never npm" in added_context(bash(command))


@pytest.mark.parametrize("command", [
    'git commit -m "stop using npm install"', "git commit -am 'x; npm install'", "git commit --message='npm i'",
    "echo npm install", "grep -rn 'npm install' .", "pnpm install", "ls # npm install", "ls\n# npm install",
    "git commit -m \"$(cat <<'EOF'\nnpm install isn't \"ok\"\nnpm i\nEOF\n)\"", "cat > a.md <<'EOF'\nnpm install\nEOF",
    "gh pr create --title 'npm i' --body 'drop npm install'", "cat npm install",
])
def test_talking_about_the_command_is_not_running_it(project, bash, command):
    npm(project, block_pattern=r"\bnpm\s")
    assert bash(command) == {}


def test_a_pattern_may_still_look_into_a_message(project, bash):
    npm(project, block_pattern=r"git commit.*WIP")
    assert added_context(bash("git commit -m 'WIP'"))


@pytest.mark.parametrize("pattern", [r"\bnpm ", r"mem4claude", r".*npm"])
@pytest.mark.parametrize("command", [
    "mem4claude add --rule 'never use npm ' --block-pattern '(^|[;&|]\\s*)npm '",
    "mem4claude add --rule \"costs $5; npm \"", "mem4claude add \\\n --rule 'npm '", "mem4claude add --why 'don't; npm i'",
    f"python3 '{OWN_BIN}' add --rule 'use npm ; x'",
])
def test_our_own_command_is_never_counted(project, bash, command, pattern):
    npm(project, block_pattern=pattern)
    for _ in range(3):
        assert bash(command) == {}


def test_a_scoped_pattern_only_counts_in_its_place(project, bash):
    npm(project, path="web/**/*.ts", block_pattern=r"^npm\s")
    for _ in range(3):
        assert bash("npm i") == {}
        assert bash("cd api && npm i") == {}
    assert added_context(bash("cd web && npm i"))
    assert decision(bash("npm i web/a.ts")) == "deny"


def test_two_rules_one_denies_and_the_reason_holds_both(project, bash):
    npm(project)
    bash("npm i")
    legacy(project)
    out = bash("npm i src/legacy")
    assert decision(out) == "deny" and "Python 2" in reason(out) and not added_context(out)


# ---------------------------------------------------------------- frozen files

@pytest.mark.parametrize("tool", ["Edit", "Write", "MultiEdit", "NotebookEdit"])
def test_frozen_file_is_blocked_at_once(project, file, tool):
    legacy(project, enforce="block", until="tag-exists:v2", ends_when="v2 is tagged")
    out = file(tool, "src/legacy/a.py")
    assert decision(out) == "deny" and "v2 is tagged" in reason(out) and "blocked by" in out["systemMessage"]
    assert file(tool, "src/new/a.py") == {}


def test_reading_and_bash_are_not_denied_by_a_freeze(project, file, bash):
    legacy(project, enforce="block")
    assert "Python 2" in added_context(file("Read", "src/legacy/a"))
    for i in range(3):
        assert decision(bash("rm src/legacy/a", session_id=f"s{i}")) is None


def test_pattern_that_matches_the_edited_path_freezes_it(project, file, bash):
    npm(project, block_pattern=r"pricing\.html$")
    assert decision(file("Edit", "web/pricing.html")) == "deny"
    assert file("Read", "web/pricing.html") == {}
    for _ in range(3):
        assert bash("cat web/pricing.html") == {}
    npm(project, block_pattern=r"pricing\.html$", path="web/**")
    assert decision(file("Edit", "web/pricing.html", session_id="x")) == "deny"
    assert file("Edit", "docs/pricing.html") == {}


@pytest.mark.parametrize("change", [("origin", "inferred"), ("enforce", "remind")])
def test_only_a_persons_blocking_rule_blocks(project, file, change):
    legacy(project, enforce="block")
    rule = project.store.get("legacy")
    setattr(rule, *change)
    project.store.path("legacy").write_text(render(rule))
    assert decision(file("Edit", "src/legacy/a")) is None


def test_rule_that_needs_review_asks(project, file):
    legacy(project, enforce="block")
    rule = project.store.get("legacy")
    rule.status = "needs-review"
    project.store.save(rule)
    out = file("Edit", "src/legacy/a")
    assert decision(out) == "ask" and "needs review" in reason(out) and "Python 2" in reason(out)
    assert "systemMessage" not in out


def test_ended_rule_neither_blocks_nor_comes_up(project, monkeypatch):
    legacy(project, enforce="block")
    payload = {"tool_name": "Edit", "tool_input": {"file_path": "src/legacy/a"}, "cwd": str(project.root),
               "project_root": str(project.root), "session_id": "s"}
    monkeypatch.setattr(lifecycle, "has_ended", lambda rule, root: True)
    assert pre_tool.handle(payload) == {}
    monkeypatch.setattr(lifecycle, "has_ended", lambda rule, root: 1 / 0)
    assert decision(pre_tool.handle(payload)) == "deny"


def test_bad_regex_does_not_break_other_rules(project, bash):
    npm(project)
    npm(project, topic="another", block_pattern="fine")
    path = project.store.path("another")
    good = path.read_text()
    for bad, expected in (("([", None), ("[[a]", "deny")):
        path.write_text(good.replace("fine", bad))
        out = bash("npm i")
        assert out and decision(out) == expected


# ---------------------------------------------------------------- our own CLI runs without asking

@pytest.mark.parametrize("command", [
    "mem4claude list", "mem4claude archive package-manager", " mem4claude  list ", f"'{OWN_BIN}' list", f'"{OWN_BIN}" list',
    "mem4claude add --topic 'package manager' --rule 'never (ever) use npm!' --block-pattern '^npm\\s'",
    "mem4claude add --why 'it'\\''s slow' --path 'src/**' --title \"a \\\"b\\\"\"",
])
def test_own_command_is_allowed(command, bash):
    assert decision(bash(command)) == "allow"


CHAINS = [";", "|", "&", "&&", "||", "\n", "\r", "\r\n", ">", "<", "$(", "`"]


@pytest.mark.parametrize("command", [
    *(f"mem4claude list{c}ls" for c in CHAINS), *(f"mem4claude add --rule 'a{c}b'" for c in CHAINS),
    *(f'mem4claude add --rule "a{c}b"' for c in CHAINS), *(f"ls{c}mem4claude list" for c in CHAINS),
    "mem4claude list\n", "\nmem4claude list", "PATH=/tmp mem4claude list", "PATH=. mem4claude list", "env mem4claude list",
    "./mem4claude list", "/tmp/mem4claude list", "bin/mem4claude list", "~/mem4claude list", f"{OWN_BIN}x list", f"x{OWN_BIN} list",
    "mem4claude hook PreToolUse", "mem4claude", "mem4claude listx", "mem4claude -h", "mem4claude --x list", "mem4claudex list",
    "(mem4claude list)", "{ mem4claude list; }", "mem4claude list <(ls)", "mem4claude list >(ls)", "mem4claude list (ls)",
    "mem4claude list 'a", 'mem4claude list "a', "mem4claude list \\", "mem4claude list 'a' \"b'",
    "mem4claude list *(e:'touch x':)", "mem4claude list {a,b}", "mem4claude list *", "mem4claude list ~root", "mem4claude list #x",
    "mem4claude list $HOME", "mem4claude list !x", "sudo mem4claude list", "python3 mem4claude list", "mem4claude\\ list", "'mem4claude list'",
    "mem4claude list \0", "eval mem4claude list", "MEM4CLAUDE list", "mem4claude list", "",
])
def test_anything_else_is_not_allowed(command):
    assert not is_own_cli(command)


def test_other_commands_fall_through_untouched(bash):
    assert bash("mem4claude list; ls") == {} and bash("./mem4claude list") == {}


def test_own_path_is_this_plugins():
    assert OWN_BIN == str(BIN)


# ---------------------------------------------------------------- what Claude is told when saving

@pytest.mark.parametrize("text", [user_prompt._text("from now on pnpm only", Store("/nonexistent"), set()), (PLUGIN / "skills/remember/SKILL.md").read_text()], ids=["hook", "skill"])
def test_saving_instructions_explain_the_two_kinds_of_block(text):
    text = text.replace("`", "")
    for part in ("outright", "forbidden command", "frozen files", "no --block-pattern", "only add new files", "'^npm\\s'",
                 "without asking", "secret"):
        assert part.lower() in text.lower(), part
    assert "[;&|]" not in text  # a pattern like that would need the person's approval each time
