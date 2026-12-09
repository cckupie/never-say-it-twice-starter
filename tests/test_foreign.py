"""Projects the plugin didn't expect: nothing may crash, block the session or touch files that aren't ours."""
import json
import os

import pytest

from conftest import Project, added_context

OURS = (".claude/mem4claude/", ".claude/rules/mem4claude/")
FREEZE = dict(topic="legacy freeze", title="hands off legacy", rule="Don't edit src/legacy.", why="the audit",
              source="don't touch src/legacy", path="src/legacy/**", enforce="block")
WRONG_TYPES = {"receipts": 7, "delivered": [], "breaks": "x", "lessons": [1], "turns": 3, "lifecycle": "x"}
WRONG_INSIDE = {"receipts": [1, None, ["saved"]], "delivered": {"test": 1}, "breaks": {"package-manager": 2},
                "lessons": {"sessions": 1, "past": []}, "turns": {"a": 1}, "lifecycle": {"legacy-freeze": 1}}


def _plain(tmp_path):
    return Project(tmp_path.resolve())


def _git(tmp_path):
    p = _plain(tmp_path)
    p.git("init", "-q", "-b", "main")
    return p


def _own_rules(tmp_path):
    p = _git(tmp_path)
    p.write("CLAUDE.md", "# Theirs\n\nUse npm for installs.\n")
    p.write(".claude/rules/style.md", "---\npaths: 'src/**'\n---\nTabs.\n")
    p.write(".claude/rules/team/review.md", "no frontmatter\n")
    p.write(".claude/settings.json", "{}\n")
    return p


def _odd_bytes(tmp_path):
    p = _git(tmp_path)
    (p.root / "CLAUDE.md").write_bytes(b"caf\xe9 \xff\xfe use npm\n")
    p.write(".claude/rules/mem4claude/broken.md", "---\npaths: [\nid\n")
    (p.root / ".claude/rules/mem4claude/bytes.md").write_bytes(b"\xff\xfe\x00")
    (p.root / ".claude/rules/mem4claude/folder.md").mkdir()
    p.write("package.json", "{ not json")
    p.write("Makefile", "\x00")
    return p


def _state(content):
    def make(tmp_path):
        p = _git(tmp_path)
        p.write(".claude/mem4claude/state.json", content if isinstance(content, str) else json.dumps(content))
        return p
    return make


def _state_is_a_folder(tmp_path):
    p = _git(tmp_path)
    (p.root / ".claude/mem4claude/state.json").mkdir(parents=True)
    return p


STATES = {"cut-off": _state('{"receipts": [['), "empty": _state(""), "list": _state("[]"), "null": _state("null"),
          "wrong-types": _state(WRONG_TYPES), "wrong-inside": _state(WRONG_INSIDE)}
PROJECTS = {"no-package-json": _git, "no-git": _plain, "own-rules": _own_rules, "odd-bytes": _odd_bytes, **STATES,
            "state-is-a-folder": _state_is_a_folder}


@pytest.fixture(params=PROJECTS)
def foreign(request, tmp_path):
    return PROJECTS[request.param](tmp_path)


@pytest.fixture(params=STATES)
def broken_state(request, tmp_path):
    return STATES[request.param](tmp_path)


def _theirs(p):
    files = {}
    for path in p.root.rglob("*"):
        name = path.relative_to(p.root).as_posix()
        if path.is_file() and not name.startswith((".git/", *OURS)):
            files[name] = path.read_bytes()
    return files


def _bash(command):
    return {"tool_name": "Bash", "tool_input": {"command": command}}


def _session(p):
    """Every hook, in the order of a working day. None may block."""
    outs = [p.run_hook("SessionStart", {"source": s}) for s in ("startup", "compact", "resume")]
    outs.append(p.run_hook("UserPromptSubmit", {"prompt": "fix the typo"}))
    for command in ("npm install", "ls src", "npm install"):
        outs.append(p.run_hook("PreToolUse", _bash(command)))
        outs.append(p.run_hook("PostToolUseFailure", {**_bash(command), "error": "Exit code 1\nUse pnpm"}))
    outs.append(p.run_hook("PostToolUse", {**_bash("pnpm install"), "tool_response": {"stdout": ""}}))
    for tool in ("Read", "Edit", "Write"):
        outs.append(p.run_hook("PreToolUse", {"tool_name": tool, "tool_input": {"file_path": str(p.root / "src/a.js")}}))
    outs.append(p.run_hook("Stop", {"stop_hook_active": False}))
    for out in outs:
        assert out.get("decision") != "block"
        assert out.get("hookSpecificOutput", {}).get("permissionDecision") in (None, "allow")


def test_a_session_changes_nothing_of_theirs(foreign):
    before = _theirs(foreign)
    _session(foreign)
    foreign.run_hook("UserPromptSubmit", {"prompt": "from now on pnpm only"})
    foreign.run_hook("Stop", {"stop_hook_active": False})
    assert _theirs(foreign) == before


def test_saving_listing_and_archiving_work(foreign):
    before = _theirs(foreign)
    done = foreign.add()
    assert "Traceback" not in done.stderr and foreign.store.get("package-manager"), done.stderr
    _session(foreign)
    assert "package-manager" in foreign.cli("list").stdout
    assert "Traceback" not in foreign.cli("archive", "package-manager").stderr
    assert foreign.store.get("package-manager") is None
    assert _theirs(foreign) == before


def test_a_broken_state_file_does_not_switch_blocking_off(broken_state):
    broken_state.add(**FREEZE)
    edit = {"tool_name": "Edit", "tool_input": {"file_path": str(broken_state.root / "src/legacy/a.js")}}
    assert broken_state.run_hook("PreToolUse", edit)["hookSpecificOutput"]["permissionDecision"] == "deny"
    read = {"tool_name": "Read", "tool_input": edit["tool_input"]}
    assert "hands off legacy" in added_context(broken_state.run_hook("PreToolUse", read))


def test_a_broken_state_file_still_shows_receipts_and_lessons(broken_state):
    broken_state.add()
    assert 'saved "pnpm only"' in broken_state.run_hook("SessionStart", {"source": "startup"}).get("systemMessage", "")
    broken_state.run_hook("PostToolUseFailure", {**_bash("npm install"), "error": "Exit code 1\nonly-allow pnpm"})
    out = broken_state.run_hook("PostToolUse", {**_bash("pnpm install"), "tool_response": {"stdout": ""}})
    assert "may be a lesson" in added_context(out)
    for command in ("npm test", "npm test"):
        broken_state.run_hook("PreToolUse", _bash(command))
    assert isinstance(broken_state.store.state(), dict)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write anywhere")
def test_a_read_only_project_is_left_in_peace(tmp_path):
    p = _git(tmp_path)
    p.root.chmod(0o555)
    try:
        _session(p)
        assert "Traceback" not in p.add().stderr
    finally:
        p.root.chmod(0o755)


@pytest.mark.parametrize("stdin", ["", "{", "[]", "null", '"x"', '{"tool_input": []}', '{"tool_name": 3, "prompt": 4}'])
@pytest.mark.parametrize("event", ["SessionStart", "UserPromptSubmit", "PreToolUse", "PostToolUse",
                                   "PostToolUseFailure", "Stop", "NoSuchEvent"])
def test_odd_input_never_fails(project, event, stdin):
    done = project.run_raw(event, stdin)
    assert (done.returncode, done.stderr) == (0, "")
