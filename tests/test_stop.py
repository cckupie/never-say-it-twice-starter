import json

import pytest

from conftest import added_context
from test_lessons import Bash

CUE = "From now on we use zanzibar, never npm"
PLAIN = "Fix the header please"


@pytest.fixture
def say(project):
    def say(prompt, session="one", **more):
        return project.run_hook("UserPromptSubmit", {"session_id": session, "prompt": prompt, **more})
    return say


@pytest.fixture
def stop(project):
    def stop(session="one", active=False, **more):
        return project.run_hook("Stop", {"session_id": session, "stop_hook_active": active,
                                         "last_assistant_message": "Done.", **more})
    return stop


def asked(out):
    return out.get("decision") == "block"


def test_silent_without_an_agreement(project, say, stop):
    say(PLAIN)
    assert stop() == {}
    assert not (project.root / ".claude").exists()


def test_asks_once_when_an_agreement_was_not_saved(say, stop):
    assert added_context(say(CUE))
    out = stop()
    assert asked(out) and "mem4claude add" in out["reason"]
    assert stop(active=True) == {}
    assert stop() == {}


def test_never_while_a_stop_hook_is_already_active_nor_afterwards(say, stop):
    say(CUE)
    assert stop(active=True) == {}
    say(PLAIN)
    assert stop() == {}


def test_not_for_subagents_or_another_session(say, stop):
    say(CUE)
    assert stop(agent_id="a1") == {}
    assert stop(session="two") == {}
    assert asked(stop())


def test_a_save_counts(project, say, stop):
    say(CUE)
    project.add()
    assert not asked(stop())


def test_replacing_and_archiving_count(project, say, stop):
    project.add()
    say(CUE)
    project.add(title="yarn only")
    assert not asked(stop())
    say(CUE)
    project.cli("archive", "package manager")
    assert not asked(stop())


def test_a_save_before_the_message_does_not_count(project, say, stop):
    project.add()
    say(CUE)
    assert asked(stop())


def test_a_rule_that_expired_meanwhile_does_not_count(project, say, stop):
    project.add()
    say(CUE)
    project.store.archive("package manager", "expired")
    assert asked(stop())


def test_saving_what_was_already_there_counts(project, say, stop):
    project.add()
    say(CUE)
    Bash(project).works("cd . && mem4claude add --topic 'a; b' --title x", "already knew")
    assert not asked(stop())


@pytest.mark.parametrize("command, output", [
    ("echo mem4claude add", ""),
    ("mem4claude list", ""),
    ("mem4claude add --topic x 2>&1 | tail", "mem4claude: not saved: why is empty"),
])
def test_what_is_not_a_save(project, say, stop, command, output):
    say(CUE)
    Bash(project).works(command, output)
    assert asked(stop())


def test_the_next_turn_starts_clean(say, stop):
    say(CUE)
    stop()
    say(PLAIN)
    assert stop() == {}


def test_a_message_sent_mid_turn_keeps_the_cue(say, stop):
    say(CUE)
    say(PLAIN)
    assert asked(stop())


def test_a_message_after_an_interrupted_tool_call_is_a_new_turn(project, say, stop):
    say(CUE)
    Bash(project).fails("npm test", is_interrupt=True)
    say(PLAIN)
    assert stop() == {}


def test_a_message_after_an_interrupted_answer_is_a_new_turn(project, say, stop):
    log = project.root / "transcript.jsonl"
    old = json.dumps({"message": {"content": [{"type": "text", "text": "[Request interrupted by user]"}]}}) + "\n"
    log.write_text(old)
    say(CUE, transcript_path=str(log))
    say(PLAIN, transcript_path=str(log))
    assert asked(stop())
    say(CUE, transcript_path=str(log))
    log.write_text(old + old)
    say(PLAIN, transcript_path=str(log))
    assert stop() == {}


def test_task_notifications_neither_set_nor_clear(say, stop):
    say("<task-notification>From now on always use pnpm</task-notification>")
    assert stop() == {}
    say(CUE)
    say("<task-notification>done</task-notification>")
    assert asked(stop())


def test_a_lesson_is_not_asked_about(project, stop):
    bash = Bash(project)
    bash.fails("npm install", "only-allow pnpm")
    assert bash.works("pnpm install")
    assert stop() == {}


def test_nothing_that_was_said_is_kept(project, say):
    say(CUE)
    kept = "".join(p.read_text() for p in (project.root / ".claude").rglob("*") if p.is_file())
    assert kept
    assert "zanzibar" not in kept and "from now on" not in kept.lower()


def test_old_sessions_are_dropped(project, say):
    with project.store.edit_state() as state:
        state["turns"] = {str(i): {"at": i, "events": 0} for i in range(50)}
    say(CUE)
    assert len(project.store.state()["turns"]) == 1
