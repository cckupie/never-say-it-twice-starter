"""Ordinary work: the plugin says nothing, shows nothing and writes nothing."""


def _work(project, run_hook, path, command):
    outs = [run_hook("UserPromptSubmit", {"prompt": "Add a function that returns the highest price."})]
    for tool in ("Read", "Edit", "Write"):
        outs.append(run_hook("PreToolUse", {"tool_name": tool, "tool_input": {"file_path": str(project.root / path)}}))
    bash = {"tool_name": "Bash", "tool_input": {"command": command}}
    outs += [run_hook("PreToolUse", bash), run_hook("PostToolUse", {**bash, "tool_response": {"stdout": "ok"}}),
             run_hook("Stop", {"stop_hook_active": False})]
    return outs


def test_a_fresh_project(project, run_hook):
    assert run_hook("SessionStart", {"source": "startup"}) == {}
    assert not any(_work(project, run_hook, "src/a.js", "npm test"))
    assert not (project.root / ".claude").exists()


def test_a_scoped_rule_stays_out_of_other_folders(project, run_hook):
    project.add(topic="migrations", path="migrations/**")
    run_hook("SessionStart", {"source": "startup"})  # the receipt, and the one-line index
    assert not any(_work(project, run_hook, "reports/a.sql", "cat reports/a.sql && ls src"))


def test_what_only_this_machine_needs_stays_out_of_git(project, run_hook):
    project.add()
    run_hook("SessionStart", {"source": "startup"})
    assert project.git("status", "--porcelain", "-uall").split() == ["??", ".claude/rules/mem4claude/package-manager.md"]
