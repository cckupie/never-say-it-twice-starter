import json
from concurrent.futures import ThreadPoolExecutor

from conftest import PLUGIN

BASH = {"tool_name": "Bash", "tool_input": {"command": "mem4claude add"}, "tool_response": {"stdout": ""}}


def test_a_save_shows_up_right_after_the_command_and_only_once(project, run_hook):
    project.add()
    assert 'saved "pnpm only"' in run_hook("PostToolUse", BASH)["systemMessage"]
    assert run_hook("PostToolUse", BASH) == {}


def test_hook_is_registered_for_bash():
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
    assert [h["matcher"] for h in hooks["PostToolUse"]] == ["Bash"]


def test_parallel_state_changes_are_all_kept(project):
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: project.store.queue_receipt("saved", f"rule-{i}"), range(40)))
    assert len(project.store.state()["receipts"]) == 40
