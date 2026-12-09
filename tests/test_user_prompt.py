import re
import pytest

from conftest import added_context

AGREEMENTS = [
    "Add a lint script to package.json. By the way, from now on pnpm only, never npm, because CI checks pnpm-lock.yaml.",
    "Always run the migrations through make db.",
    "never commit to main directly",
    "Fix the header, and never use inline styles here.",
    "Don't touch the pricing page until the redesign is merged",
    "don’t edit anything in legacy/ until v2 is tagged",
    "Leave that page alone until the redesign is merged.",
    "We use Vitest, not Jest.",
    "we use date-fns instead of moment",
    "Use tabs, not spaces.",
    "We should avoid lodash because the bundle is too big",
    "Don't use axios here because it breaks on the edge runtime.",
    "Since the API is rate limited, you must batch the calls",
    "Going forward, put new endpoints in src/api/v2.",
    "from now on, can you write tests first?",
    "We agreed with Marta that invoices are immutable.",
    "We switched to Postgres last week",
    "Remember that staging has no Redis",
    "Whenever you add a route, update routes.md",
    "The legacy folder is off limits.",
    "You can edit the pricing page again.",
    "pnpm only please",
    "We no longer support Node 16.",
    "Keep src/legacy frozen.",
    "Don't deploy on Fridays because nobody is around",
    "We only deploy from main because of the audit",
    "Don't touch billing until I'm back from holiday",
    "Every time you change the schema, regenerate the types",
    "Stop using moment, it's deprecated.",
    "Nobody pushes to release without Anna's OK",
]

ORDINARY = [
    "Add a lint script to package.json.",
    "Install lodash.",
    "Why does this always fail on CI?",
    "The spinner never stops, please fix it.",
    "The function always returns null, find out why",
    "It loads twice and never stops.",
    "Fix the login test because it fails on Windows.",
    "Never mind, revert that.",
    "We never got this to work, take a look",
    "Set the menu to always show on desktop",
    "Change the label to \"Always on\".",
    "Rename `never_retry` to `no_retry`",
    "Do you remember what we changed yesterday?",
    "Use a map instead of a list here.",
    "Explain how the cache works",
    "What happens if the user is not logged in?",
    "Add a TypeScript never type to the switch default",
    "Run the tests and fix what breaks.",
    "The page no longer loads after the last commit",
    "It should only show admins, because others get a 403",
    "Make the header sticky and keep the footer as is",
    "I think we should refactor this because it's slow",
    "Leave the tests alone for now and fix the bug first",
    "The API only returns 20 items, since we never pass a limit",
    "Whenever you click save, the page reloads. Fix that.",
    "Every time we deploy, the cache is stale. Investigate.",
    "Update the docs, the convention is wrong",
    "Show me how we moved to TypeScript",
    "We no longer get emails after the upgrade, find out why",
    "Please only fix the lint errors in src/",
    "I don't want to touch the tests because they pass",
    "Stop using the mock in this test",
    "The function should return null since the list is empty",
    "The user must log in because the cart is private",
    "Don't commit until I've reviewed it",
    "Please don't change anything yet, just explain",
    "Don't add a dependency for this, write it by hand",
    "Make it so the modal doesn't close until it's saved",
    "Change the color to blue, not green",
    "Add validation: the email must not be empty",
    "Is it ok to delete this again?",
    "Explain this:\n```\n// never call this directly, always use the wrapper\n```",
    "What does this say?\n<pasted_content id=\"1a\">\nFrom now on always use pnpm.\n</pasted_content id=\"1a\">",
    "<task-notification>from now on always use pnpm</task-notification>",
    "",
]


# Clear enough for code to hand Claude the command. The rest of AGREEMENTS is left to layer 1, and to Stop.
UNSURE = [
    "Since the API is rate limited, you must batch the calls", "We should avoid lodash because the bundle is too big",
    "Don't use axios here because it breaks on the edge runtime.", "Whenever you add a route, update routes.md",
    "You can edit the pricing page again.", "Keep src/legacy frozen.", "We only deploy from main because of the audit",
    "Every time you change the schema, regenerate the types", "Don't deploy on Fridays because nobody is around",
    "Stop using moment, it's deprecated.", "pnpm only please", "Remember that staging has no Redis",
]


@pytest.mark.parametrize("prompt", [p for p in AGREEMENTS if p not in UNSURE])
def test_a_clear_agreement_gets_the_command(run_hook, prompt):
    text = added_context(run_hook("UserPromptSubmit", {"prompt": prompt}))
    assert "mem4claude add" in text and "--source '" in text


@pytest.mark.parametrize("prompt", UNSURE)
def test_an_unsure_one_is_left_to_the_session_and_asked_about_at_the_end(run_hook, prompt):
    assert run_hook("UserPromptSubmit", {"prompt": prompt}) == {}
    assert run_hook("Stop", {"stop_hook_active": False})["decision"] == "block"


def test_the_command_carries_their_words_and_reason(run_hook):
    text = added_context(run_hook("UserPromptSubmit", {"prompt": "Fix the header. From now on we use Vitest, because Jest is slow."}))
    assert "--source 'From now on we use Vitest, because Jest is slow.'" in text
    assert "--why 'Jest is slow'" in text and "--who '" in text


@pytest.mark.parametrize("prompt", ["From now on yarn only, the CI image has yarn.", "Going forward we switched to bun.",
                                    "We agreed: from now on the package manager is npm."])
def test_a_change_names_the_rule_it_replaces(project, run_hook, prompt):
    project.add()
    project.add(topic="test runner", title="vitest", rule="Use vitest.", why="speed", source="vitest please")
    text = added_context(run_hook("UserPromptSubmit", {"prompt": prompt}))
    assert "--topic 'package-manager'" in text and "replaces that rule" in text


@pytest.mark.parametrize("prompt", ["Until the 2.0 release is tagged, add no new dependencies.",
                                    "For now, while staging is down (back on 2026-12-14), use the mock server.",
                                    "Until 2026-12-11, no deploys to prod."])
def test_a_rule_that_opens_with_its_end_gets_the_command(run_hook, prompt):
    assert "mem4claude add" in added_context(run_hook("UserPromptSubmit", {"prompt": prompt}))


def test_a_semicolon_in_their_words_becomes_a_comma_so_the_save_runs_without_asking(run_hook):
    from mem4claude.shell import is_own_cli
    text = added_context(run_hook("UserPromptSubmit", {"prompt": "From now on we squash-merge PRs; the bot needs it."}))
    command = next(l for l in text.splitlines() if l.startswith("mem4claude add"))
    filled = re.sub(r"'<[^']*>'", "'x'", command)
    assert "squash-merge PRs, the bot needs it." in filled and is_own_cli(filled)


def test_an_apostrophe_in_their_words_keeps_the_command_whole(run_hook):
    text = added_context(run_hook("UserPromptSubmit", {"prompt": "From now on don't use moment."}))
    assert "--source 'From now on don'\\''t use moment.'" in text


@pytest.mark.parametrize("prompt", ORDINARY)
def test_ordinary_request_adds_nothing(run_hook, prompt):
    assert run_hook("UserPromptSubmit", {"prompt": prompt}) == {}


def test_context_asks_for_every_field_and_names_known_topics(project, run_hook):
    project.add()
    out = run_hook("UserPromptSubmit", {"prompt": "From now on yarn only."})
    assert out["hookSpecificOutput"]["hookEventName"] == "UserPromptSubmit"
    text = added_context(out)
    for part in ("--why", "--source", "--path", "--until", "package-manager", "English"):
        assert part in text
    assert len(text) < 10000


def test_the_prompt_is_not_kept(project, run_hook):
    run_hook("UserPromptSubmit", {"prompt": "From now on yarn only."})
    kept = "".join(p.read_text() for p in (project.root / ".claude").rglob("*") if p.is_file())
    assert "yarn" not in kept and "now on" not in kept


def test_context_asks_for_rules_in_english(run_hook):
    text = added_context(run_hook("UserPromptSubmit", {"prompt": "from now on pnpm only"}))
    assert "every field in English" in text
