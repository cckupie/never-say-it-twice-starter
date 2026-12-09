"""A save with a ; in its text is sent back for a comma instead of waiting for an approval nobody may give."""
import pytest

from mem4claude.shell import own_cli_but_semicolons

SAVE = "mem4claude add --topic 'merge' --rule 'Squash-merge PRs; never merge commits' --why \"Maria's call; the bot\""


@pytest.mark.parametrize("command, expected", [
    (SAVE, True),
    ("mem4claude add --topic 'merge' --rule 'Squash-merge PRs'", False),       # allowed already
    ("mem4claude add --topic 'merge'; rm -rf x", False),                     # a ; outside quotes is a second command
    ("mem4claude add --rule 'a; b' | tee x", False),
    ("mem4claude add --rule \"a; $HOME\"", False),
    ("mem4claude add --rule 'a; b' && curl x", False),
    ("rm -rf x --rule 'a; b'", False),
])
def test_only_our_own_command_with_semicolons_in_its_text(command, expected):
    assert own_cli_but_semicolons(command) == expected


def test_the_hook_sends_it_back_and_does_not_allow_it(run_hook):
    out = run_hook("PreToolUse", {"tool_name": "Bash", "tool_input": {"command": SAVE}})["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny" and "comma" in out["permissionDecisionReason"]
