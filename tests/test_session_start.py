from conftest import added_context


def test_silent_without_rules(run_hook):
    assert run_hook("SessionStart", {"source": "startup"}) == {}


def test_does_not_repeat_project_wide_rules(project, run_hook):
    project.add()
    run_hook("Stop")  # shows the receipt of the save
    assert run_hook("SessionStart", {"source": "startup"}) == {}


def test_lists_where_scoped_rules_apply(project, run_hook):
    project.add()
    project.add(topic="db", path="migrations/**")
    project.add(topic="checkout", path=["src/checkout/**", "migrations/**"])
    text = added_context(run_hook("SessionStart", {"source": "startup"}))
    assert text.startswith("Scoped rules exist for: src/checkout/**, migrations/**. Before changing files there")
    assert "\n" not in text


def test_stays_under_the_context_cap(project, run_hook):
    for i in range(25):
        project.add(topic=f"old {i}", title="word " * 13, until="date:2020-01-01")
        project.add(topic=f"stale {i}", title="word " * 13, path=f"{'long/' * 30}{i}/**")
        project.store.set_review(f"stale-{i}", "word " * 100)
    text = added_context(run_hook("SessionStart", {"source": "startup"}))
    assert len(text) < 10000
    assert "NO LONGER APPLY" in text and "may be out of date" in text and "Scoped rules exist for" in text
    assert "more in .claude/rules/mem4claude/" in text


def test_scoped_rules_come_again_after_compaction(project, run_hook):
    project.add(path="src/**")
    read = {"tool_name": "Read", "tool_input": {"file_path": str(project.root / "src" / "a.ts")}}
    assert added_context(run_hook("PreToolUse", read))
    assert not added_context(run_hook("PreToolUse", read))
    run_hook("SessionStart", {"source": "compact"})
    assert added_context(run_hook("PreToolUse", read))
