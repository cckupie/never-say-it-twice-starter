import json
from datetime import date, timedelta

import pytest
from conftest import added_context

from mem4claude.lifecycle import has_ended
from mem4claude.store import Rule, parse, render

TODAY = date.today().isoformat()


def ended(project, until, **kw):
    return has_ended(Rule(id="r", until=until, when=TODAY, **kw), project.root)


def commit(project, path, text="x\n"):
    project.write(path, text)
    project.git("add", path)
    project.git("commit", "-qm", f"change {path}")


def branch_with_work(project, name="redesign"):
    commit(project, "base.txt")
    project.git("checkout", "-qb", name)
    commit(project, "new.txt")
    project.git("checkout", "-q", "main")


# ---------------------------------------------------------------- ending

@pytest.mark.parametrize("days, expected", [(-1, True), (0, False), (1, False)])
def test_the_date_itself_still_counts(project, days, expected):
    assert ended(project, f"date:{date.today() + timedelta(days=days)}") is expected


@pytest.mark.parametrize("until", ["", "date:soon", "nonsense", "branch-merged:nope", "branch-merged:main",
                                   "branch-merged:-x", "tag-exists:v1", "file-exists:nope", "file-exists:.",
                                   "file-exists:a\0b", "file-gone:nope", "file-gone:../nope"])
def test_not_ended_when_it_cannot_be_told(project, until):
    commit(project, "base.txt")
    assert ended(project, until) is False


def test_works_without_git(tmp_path):
    for until in ("branch-merged:x", "tag-exists:x", "file-gone:x"):
        assert has_ended(Rule(id="r", until=until), tmp_path) is False


def test_tag(project):
    commit(project, "base.txt")
    project.git("branch", "v2")
    assert not ended(project, "tag-exists:v2")
    project.git("tag", "v2")
    assert ended(project, "tag-exists:v2")


def test_file_exists_stays_inside_the_project(project):
    (project.root.parent / "outside.txt").write_text("x")
    (project.root / "link").symlink_to(project.root.parent)
    assert not ended(project, "file-exists:../outside.txt")
    assert not ended(project, f"file-exists:{project.root.parent / 'outside.txt'}")
    assert not ended(project, "file-exists:link/outside.txt")
    project.write("src/new.ts", "x")
    assert ended(project, "file-exists:src/new.ts")
    assert ended(project, "file-exists:./src/new.ts")


def test_file_gone_after_being_tracked(project):
    commit(project, "old.ts")
    assert not ended(project, "file-gone:old.ts")
    (project.root / "old.ts").unlink()
    assert ended(project, "file-gone:old.ts")


def test_file_gone_after_being_seen(project):
    project.write("old.ts", "x")
    project.add(until="file-gone:old.ts")
    (project.root / "old.ts").unlink()
    assert has_ended(project.store.get("package-manager"), project.root)


def test_file_on_another_branch_is_not_gone(project):
    branch_with_work(project)
    project.git("checkout", "-q", "redesign")
    project.add(until="file-gone:new.txt")
    project.git("checkout", "-q", "main")
    assert not has_ended(project.store.get("package-manager"), project.root)


def test_new_branch_is_not_merged(project):
    commit(project, "base.txt")
    project.git("branch", "redesign")
    assert not ended(project, "branch-merged:redesign")
    commit(project, "more.txt")  # main moves on
    assert not ended(project, "branch-merged:redesign")


def test_new_branch_caught_up_with_main_is_not_merged(project):
    commit(project, "base.txt")
    project.git("branch", "redesign")
    commit(project, "more.txt")
    project.git("checkout", "-q", "redesign")
    project.git("merge", "-q", "main")
    assert not ended(project, "branch-merged:redesign")


def test_new_branch_on_a_commit_that_was_merged_elsewhere_is_not_merged(project):
    branch_with_work(project, "other")
    commit(project, "more.txt")
    project.git("branch", "redesign")
    project.git("checkout", "-q", "other")
    project.git("merge", "-q", "main", "-m", "catch up")
    project.git("checkout", "-q", "main")
    project.git("merge", "-q", "--no-ff", "other")
    assert not ended(project, "branch-merged:redesign")


def test_unmerged_branch(project):
    branch_with_work(project)
    assert not ended(project, "branch-merged:redesign")


@pytest.mark.parametrize("delete", [False, True])
@pytest.mark.parametrize("how", [["--no-ff"], ["--no-ff", "-m", "Bring it in"], ["--ff-only"],
                                 ["--no-ff", "-m", "Merge pull request #7 from ada/redesign"]])
def test_merged_branch(project, how, delete):
    branch_with_work(project)
    project.add(until="branch-merged:redesign")
    project.git("merge", "-q", *how, "redesign")
    if delete:
        project.git("branch", "-qD", "redesign")
    assert has_ended(project.store.get("package-manager"), project.root)
    if not delete or how != ["--no-ff", "-m", "Bring it in"]:
        assert ended(project, "branch-merged:redesign")  # with nothing remembered


def test_squashed_and_rebased_branches(project):
    branch_with_work(project)
    project.git("checkout", "-q", "redesign")
    commit(project, "second.txt")
    project.git("checkout", "-q", "main")
    commit(project, "more.txt")
    project.git("branch", "safe")
    project.git("merge", "-q", "--squash", "redesign")
    project.git("commit", "-qm", "Redesign (#7)")
    assert ended(project, "branch-merged:redesign")
    project.git("reset", "-q", "--hard", "safe")
    assert not ended(project, "branch-merged:redesign")
    project.git("cherry-pick", "main..redesign")
    assert ended(project, "branch-merged:redesign")


def test_merged_into_another_branch_is_not_merged(project):
    branch_with_work(project)
    project.git("checkout", "-qb", "develop")
    project.git("merge", "-q", "--no-ff", "redesign")
    assert not ended(project, "branch-merged:redesign")


def test_work_after_a_merge_is_not_merged(project):
    branch_with_work(project)
    project.git("merge", "-q", "--no-ff", "redesign")
    project.git("checkout", "-q", "redesign")
    commit(project, "again.txt")
    assert not ended(project, "branch-merged:redesign")


def test_an_old_branch_of_the_same_name_does_not_count(project):
    branch_with_work(project)
    project.git("merge", "-q", "--no-ff", "redesign")
    project.git("branch", "-qD", "redesign")
    later = (date.today() + timedelta(days=30)).isoformat()
    assert not has_ended(Rule(id="r", until="branch-merged:redesign", when=later), project.root)


def test_other_branch_names_do_not_count(project):
    branch_with_work(project, "new-redesign")
    project.git("merge", "-q", "--no-ff", "new-redesign")
    commit(project, "x.txt")
    project.git("checkout", "-qb", "redesign-2")
    commit(project, "y.txt")
    project.git("checkout", "-q", "main")
    project.git("merge", "-q", "--no-ff", "-m", "Merge pull request #7 from ada/feature/redesign", "redesign-2")
    assert not ended(project, "branch-merged:redesign")


def test_remote_only_branch(project):
    branch_with_work(project)
    sha = project.git("rev-parse", "redesign").strip()
    project.git("update-ref", "refs/remotes/origin/redesign", sha)
    project.git("update-ref", "refs/remotes/origin/trunk", project.git("rev-parse", "main").strip())
    project.git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/trunk")
    project.git("branch", "-qD", "redesign")
    project.add(until="branch-merged:origin/redesign")
    rule = project.store.get("package-manager")
    assert not has_ended(rule, project.root)
    project.git("update-ref", "refs/remotes/origin/trunk", sha)  # a fetch after a fast-forward
    assert has_ended(rule, project.root)


def test_expired_rule_is_archived_and_reported(project, run_hook):
    project.add(until="date:2020-01-01")
    run_hook("Stop")  # shows the receipt of the save
    out = run_hook("SessionStart", {"source": "startup"})
    assert project.store.all() == []
    assert project.store.archived("package-manager")
    assert out["systemMessage"].startswith('✦ mem4claude: ended "pnpm only"')
    assert "NO LONGER APPLY" in added_context(out) and "pnpm only" in added_context(out)
    assert run_hook("SessionStart", {"source": "resume"}) == {}


# ---------------------------------------------------------------- going stale

def start(project):
    return project.run_hook("SessionStart", {"source": "startup"})


def add(project, **fields):
    assert project.add(**fields).returncode == 0
    start(project)
    return project.store.path("package-manager").read_text()


def rule(project):
    return project.store.get("package-manager")


def test_file_gone_marks_the_rule_in_place(project):
    commit(project, "src/pay.ts")
    before = add(project, anchor="src/pay.ts")
    (project.root / "src/pay.ts").unlink()
    out = start(project)
    assert rule(project).status == "needs-review" and rule(project).review == "src/pay.ts is gone"
    text = project.store.path("package-manager").read_text()
    body = text.split("---\n", 2)[2].strip()
    assert body.startswith("NEEDS REVIEW: src/pay.ts is gone. Ask the person whether to update or retire this rule "
                           "before relying on it. The text below is from before that change.\n\n# pnpm only")
    assert not project.store.archive_dir.exists()
    assert out["systemMessage"] == '✦ mem4claude: "pnpm only" may be out of date: src/pay.ts is gone'
    assert "src/pay.ts is gone" in added_context(out)

    again = start(project)
    assert "systemMessage" not in again and "src/pay.ts is gone" in added_context(again)
    assert project.store.path("package-manager").read_text() == text

    project.write("src/pay.ts", "x")
    assert start(project) == {}
    assert project.store.path("package-manager").read_text() == before


def test_renamed_file_and_folder(project):
    commit(project, "src/pay.ts", "some code\n" * 5)
    commit(project, "lib/a/one.ts", "other code\n" * 5)
    add(project, anchor=["src/pay.ts", "lib/a"])
    project.git("mv", "src/pay.ts", "src/checkout.ts")
    start(project)
    assert rule(project).review == "src/pay.ts is now src/checkout.ts"
    project.git("mv", "lib/a", "lib/b")
    project.git("commit", "-qm", "rename")
    commit(project, "later.txt")
    start(project)
    assert rule(project).review == "src/pay.ts is now src/checkout.ts; lib/a is now lib/b"


def test_npm_script_and_make_target(project):
    project.write("package.json", '{"scripts": {"build:web": "x", "test": "x"}}')
    project.write("Makefile", "VAR := 1\nlint fmt: dep\n\techo\n")
    add(project, anchor=["pnpm run build:web --prod", "npm test", "make fmt"])
    assert rule(project).status == "active"
    project.write("package.json", "{ broken")
    project.write("Makefile", "lint:\n")
    start(project)
    assert rule(project).review == 'the Makefile no longer has the target "fmt"'
    project.write("package.json", '{"scripts": {"test": "x"}}')
    start(project)
    assert rule(project).review == 'package.json no longer has the script "build:web"; ' \
                                   'the Makefile no longer has the target "fmt"'


def test_paths_that_match_nothing_any_more(project):
    commit(project, "src/checkout/[id]/a.ts", "code\n" * 5)
    add(project, path=["src/checkout/**/*.{ts,tsx}", "never/**"])
    assert rule(project).status == "active"
    project.git("mv", "src/checkout", "src/pay")
    start(project)
    assert rule(project).review == "no file matches src/checkout/**/*.{ts,tsx}, never/** any more " \
                                   "(src/checkout is now src/pay)"


def test_what_never_held_is_not_flagged(project):
    commit(project, "old.ts")
    project.git("rm", "-q", "old.ts")
    project.git("commit", "-qm", "gone before the rule")
    add(project, anchor=["pnpm", "src/to-be-made.ts", "old.ts", "npm run nope", "make nope", "go test ./...",
                         "https://example.com/a", "../outside"], path="nothing/**")
    start(project)
    assert rule(project).status == "active"


def test_ignored_files_and_other_branches_are_not_flagged(project):
    project.write(".gitignore", "dist/\n")
    project.write("dist/app.js", "x")
    branch_with_work(project)
    project.git("checkout", "-q", "redesign")
    add(project, anchor=["dist/app.js", "dist", "new.txt"])
    (project.root / "dist/app.js").unlink()
    (project.root / "dist").rmdir()
    project.git("checkout", "-q", "main")
    start(project)
    assert rule(project).status == "active"


def test_saving_again_settles_it(project):
    commit(project, "a.ts")
    before = add(project, anchor="a.ts")
    (project.root / "a.ts").unlink()
    start(project)
    assert rule(project).status == "needs-review"
    project.add(anchor="a.ts")
    assert project.store.path("package-manager").read_text() == before
    assert not project.store.archive_dir.exists()
    start(project)
    assert rule(project).status == "active"


def test_replacing_a_marked_rule_clears_the_mark(project):
    commit(project, "a.ts")
    add(project, anchor="a.ts")
    (project.root / "a.ts").unlink()
    start(project)
    project.add(anchor="b.ts", rule="Something else.")
    assert "NEEDS REVIEW" not in project.store.path("package-manager").read_text()
    assert project.store.archived("package-manager").rule == "Use pnpm, never npm."


def test_a_refused_save_keeps_the_mark(project):
    commit(project, "a.ts")
    add(project, anchor="a.ts")
    (project.root / "a.ts").unlink()
    start(project)
    assert project.add(anchor="a.ts", until="whenever").returncode == 2
    assert rule(project).status == "needs-review"


def test_taking_the_mark_off_by_hand_settles_it(project):
    commit(project, "a.ts")
    before = add(project, anchor="a.ts")
    (project.root / "a.ts").unlink()
    start(project)
    project.store.path("package-manager").write_text(before)
    start(project)
    start(project)
    assert rule(project).status == "active"


def test_a_fresh_clone_knows_from_git(project):
    commit(project, "a.ts")
    project.add(anchor=["a.ts", "never.ts"])
    project.git("add", ".claude/rules")
    project.git("commit", "-qm", "rule")
    project.git("rm", "-q", "a.ts")
    project.git("commit", "-qm", "drop")
    project.store.state_file.unlink()
    start(project)
    assert rule(project).review == "a.ts is gone"


def test_marking_keeps_what_a_person_added(project):
    path = project.store.path("mine")
    path.parent.mkdir(parents=True)
    original = "---\nowner: me\nstatus: active\n---\n\nAn intro.\n\n# Mine\n\n## Notes\n\nkept\n"
    path.write_text(original)
    project.store.set_review("mine", "x is gone")
    assert "owner: me" in path.read_text() and "## Notes\n\nkept" in path.read_text()
    assert project.store.get("mine").review == "x is gone"
    project.store.set_review("mine", "")
    assert path.read_text().replace('"active"', "active") == original


def test_mark_round_trips_and_is_redacted(project):
    project.write(".env", "API_KEY=abcd1234efgh5678\n")
    project.add()
    project.store.set_review("package-manager", "a/abcd1234efgh5678 is gone")
    marked = rule(project)
    assert "abcd1234efgh5678" not in marked.review and marked.review
    assert vars(parse(render(marked), marked.id)) == vars(marked)
    assert render(marked) == project.store.path("package-manager").read_text()


def test_broken_state_does_no_harm(project):
    commit(project, "a.ts")
    project.add(anchor="a.ts")
    for bad in ([], {"package-manager": 3}, "x"):
        project.store.set_state({"lifecycle": bad})
        assert start(project) == {}
    project.store.archive("package-manager")
    start(project)
    assert json.loads(project.store.state_file.read_text())["lifecycle"] == {}


def test_an_unmerged_branch_is_compared_again_once_something_moved(project, run_hook):
    project.write("a", "a")
    project.git("add", "-A")
    project.git("commit", "-qm", "a")
    project.git("checkout", "-qb", "redesign")
    project.write("b", "b")
    project.git("add", "-A")
    project.git("commit", "-qm", "b")
    project.git("checkout", "-q", "main")
    project.add(until="branch-merged:redesign")
    for _ in range(2):
        run_hook("SessionStart", {"source": "startup"})
        assert project.store.get("package-manager")
    project.git("merge", "-q", "--squash", "redesign")
    project.git("commit", "-qm", "Redesign")
    run_hook("SessionStart", {"source": "startup"})
    assert project.store.get("package-manager") is None
