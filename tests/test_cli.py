import json


def test_add_fills_every_section(project):
    done = project.add()
    assert done.returncode == 0, done.stderr
    assert done.stdout.startswith('✦ mem4claude: saved "pnpm only" · scope: whole project · why: CI checks pnpm-lock')
    rule = project.store.get("package-manager")
    assert (rule.why, rule.source, rule.who) == ("CI checks pnpm-lock.yaml", "from now on pnpm only", "Ada Tester")
    assert rule.when and rule.applies_to and rule.ends_when
    assert "ada@example.com" not in project.store.path("package-manager").read_text()


def test_add_from_a_subfolder_lands_at_the_git_root(project):
    (project.root / "a" / "b").mkdir(parents=True)
    done = project.cli("add", "--topic", "t", "--title", "t", "--rule", "r", "--why", "w", "--source", "s",
                       cwd=project.root / "a" / "b")
    assert done.returncode == 0 and project.store.get("t")


def test_bad_rule_explains_itself(project):
    done = project.add(origin="inferred", enforce="block", block_pattern="x")
    assert done.returncode == 2 and "not saved: only a rule a person stated" in done.stderr


def test_list_and_archive(project):
    assert "No rules yet" in project.cli("list").stdout
    project.add(path="src/**", until="branch-merged:redesign")
    assert "package-manager: pnpm only · src/** · human · remind · active · until branch-merged:redesign" \
        in project.cli("list").stdout
    assert project.cli("archive", "package-manager").returncode == 0
    assert project.store.all() == [] and project.store.archived("package-manager")
    assert project.cli("archive", "package-manager").returncode == 1


def test_save_receipt_reaches_the_person_once(project, run_hook):
    project.add()
    assert run_hook("Stop")["systemMessage"].startswith('✦ mem4claude: saved "pnpm only"')
    assert run_hook("Stop") == {}
    project.add(title="npm only")
    project.cli("archive", "package-manager")
    assert "archived" in run_hook("PreToolUse", {"tool_name": "Bash", "tool_input": {}})["systemMessage"]


def test_hooks_never_fail_a_session(project):
    for event, stdin in [("Stop", "not json"), ("Stop", ""), ("Stop", "[]"), ("NoSuchEvent", "{}"), ("", "{}")]:
        done = project.run_raw(event, stdin)
        assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


def test_stubs_are_silent(run_hook):
    for event in ("Stop", "PreToolUse", "PostToolUseFailure"):
        assert run_hook(event) == {}


def test_hooks_json_covers_the_five_events():
    from conftest import PLUGIN
    from mem4claude.dispatch import HANDLERS
    hooks = json.loads((PLUGIN / "hooks" / "hooks.json").read_text())["hooks"]
    assert set(hooks) == set(HANDLERS)
    for event, groups in hooks.items():
        assert groups[0]["hooks"][0]["command"] == f'python3 "${{CLAUDE_PLUGIN_ROOT}}/bin/mem4claude" hook {event}'


def test_the_same_subject_under_another_name_stays_one_file(project):
    project.add()
    done = project.add(topic="package managers", title="npm again", rule="Use npm, never pnpm.")
    assert done.returncode == 0, done.stderr
    assert [r.id for r in project.store.all()] == ["package-manager"]
    assert "npm again" == project.store.get("package-manager").title


def test_a_contradicting_line_in_claude_md_is_named(project):
    project.write("CLAUDE.md", "# App\n\nUse npm for installs.\n")
    assert "Use npm for installs." in project.add().stdout


def test_an_inferred_rule_does_not_settle_a_persons_rule(project):
    project.add()
    project.store.set_review("package-manager", "pnpm-lock.yaml is gone")
    assert project.add(origin="inferred", title="other").returncode == 2
    assert project.store.get("package-manager").status == "needs-review"
