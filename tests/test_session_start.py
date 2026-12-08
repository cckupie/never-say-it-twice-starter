from conftest import added_context


def test_silent_without_rules(run_hook):
    assert run_hook("SessionStart", {"source": "startup"}) == {}


def test_lists_project_wide_active_rules_only(project, run_hook):
    project.add()
    project.add(topic="legacy", title="hands off legacy", path="legacy/**")
    project.add(topic="stale", title="stale one")
    path = project.store.path("stale")
    path.write_text(path.read_text().replace('status: "active"', "status: needs-review"))
    text = added_context(run_hook("SessionStart", {"source": "startup"}))
    assert "pnpm only: Use pnpm, never npm. Why: CI checks pnpm-lock.yaml" in text
    assert "hands off legacy" not in text and "stale one" not in text


def test_stays_under_the_context_cap(project, run_hook):
    for i in range(30):
        project.add(topic=f"topic {i}", rule="word " * 150)
    text = added_context(run_hook("SessionStart", {"source": "startup"}))
    assert len(text) < 10000 and "more in that folder" in text
