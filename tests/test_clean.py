import pytest

from mem4claude import clean
from mem4claude.store import Rule, RuleError, parse, render


def make(topic="package manager", title="pnpm only", rule="Use pnpm, never npm.", **kw):
    return Rule(**{**dict(id=topic, title=title, rule=rule, why="CI", who="Ada", when="2026-12-09",
                          source="pnpm only"), **kw})


# ---------------------------------------------------------------- superseding

def archived_text(project):
    return [p.read_text() for p in sorted(project.store.archive_dir.glob("*.md"))]


def test_the_replaced_version_says_what_superseded_it(project):
    project.store.save(make())
    project.store.save(make(title="yarn only", rule="Use yarn."))
    text, = archived_text(project)
    assert "superseded by package-manager" in text
    old = project.store.archived("package-manager")
    assert (old.title, old.rule, old.why, old.who, old.source) == \
        ("pnpm only", "Use pnpm, never npm.", "CI", "Ada", "pnpm only")
    assert "superseded" not in project.store.path("package-manager").read_text()


def test_a_hand_written_file_without_frontmatter_can_be_superseded(project):
    project.write(".claude/rules/mem4claude/package-manager.md", "# Old\n\n## Rule\n\nUse npm.\n")
    project.store.save(make())
    assert "superseded by package-manager" in archived_text(project)[0]
    assert project.store.archived("package-manager").title == "Old"
    assert project.store.archived("package-manager").rule == "Use npm."


@pytest.mark.parametrize("reason", ["archived", "expired"])
def test_a_rule_that_only_ends_is_not_superseded(project, reason):
    project.store.save(make())
    project.store.archive("package-manager", reason)
    text, = archived_text(project)
    assert "superseded" not in text and 'status: "archived"' in text and "active" not in text
    assert "no longer in force: " + {"archived": "it was ended by hand", "expired": "its end condition was met"}[reason] in text


def test_an_inferred_rule_cannot_replace_one_a_person_stated(project):
    project.store.save(make())
    with pytest.raises(RuleError, match="pnpm only"):
        project.store.save(make(title="yarn only", rule="Use yarn.", origin="inferred"))
    assert project.store.get("package-manager").title == "pnpm only"
    assert not project.store.archive_dir.exists()


def test_a_person_can_replace_an_inferred_rule(project):
    project.store.save(make(origin="inferred"))
    assert project.store.save(make(title="yarn only")) == "replaced"


# ---------------------------------------------------------------- the file an outsider reads

HEADINGS = ["Rule", "Why", "Who", "When", "Source", "Applies to", "Ends when"]


def headings(text):
    return [line[3:] for line in text.splitlines() if line.startswith("## ")]


@pytest.mark.parametrize("kw, applies_to, ends_when", [
    ({}, "The whole project", "No end condition was given"),
    (dict(applies_to="the whole repository", ends_when="no end condition"), "The whole project", "No end condition was given"),
    (dict(paths=["a/**", "b/**"], until="tag-exists:v2"), "Files in a/**, b/**", "When the tag v2 exists"),
    (dict(until="date:2099-01-01", ends_when="On New Year"), "The whole project", "After 2099-01-01"),
    (dict(until="branch-merged:redesign"), "The whole project", "When the branch redesign is merged"),
    (dict(applies_to="Every install", ends_when="Maria is back"), "Every install", "Maria is back"),
])
def test_every_rule_says_where_it_applies_and_when_it_ends(project, kw, applies_to, ends_when):
    project.store.save(make(**kw))
    text = project.store.path("package-manager").read_text()
    assert headings(text) == HEADINGS
    assert f"## Applies to\n\n{applies_to}\n" in text and f"## Ends when\n\n{ends_when}\n" in text


@pytest.mark.parametrize("field, value, says", [
    ("why", "", "why"), ("why", "  ", "why"), ("why", "n/a", "why"), ("why", "-", "why"), ("why", "Unknown.", "why"),
    ("why", "No reason given", "why"), ("why", "use pnpm, never npm", "repeats"), ("why", "pnpm only", "repeats"),
    ("source", "", "source"), ("source", "n/a", "source"), ("source", "Not stated.", "source"),
    ("why", "<the reason they gave>", "placeholder"), ("source", "<their exact words>", "placeholder"),
    ("rule", "word " * 100, "at most 350"), ("title", "word " * 30, "at most 70"), ("why", "word " * 100, "at most 300"),
])
def test_a_vague_empty_or_long_field_is_refused(project, field, value, says):
    done = project.add(**{field: value})
    assert done.returncode == 2 and says in done.stderr
    assert not project.store.all()


@pytest.mark.parametrize("field", ["why", "source"])
def test_the_cli_refuses_a_rule_without_why_or_source(project, field):
    args = {"topic": "t", "title": "t", "rule": "r", "why": "w", "source": "s"}
    del args[field]
    done = project.cli("add", *(x for k, v in args.items() for x in (f"--{k}", v)))
    assert done.returncode == 2 and field in done.stderr and not project.store.all()


def test_not_stated_is_an_honest_why(project):
    assert project.add(why="not stated").returncode == 0


def test_words_that_add_something_stay():
    text = render(make(applies_to="Every install", ends_when="The redesign is merged"))
    assert "## Applies to\n\nEvery install" in text and "## Ends when\n\nThe redesign is merged" in text


@pytest.mark.parametrize("applies_to", ["", "The whole project", "whole project.", "Every install"])
@pytest.mark.parametrize("ends_when", ["", "No end condition was given.", "not stated", "Version 2"])
def test_saving_twice_is_unchanged(project, applies_to, ends_when):
    for outcome in ("saved", "unchanged"):
        assert project.store.save(make(applies_to=applies_to, ends_when=ends_when)) == outcome


def test_cli_rules_are_unchanged_the_second_time(project):
    project.add()
    assert "already knew" in project.add().stdout


# ---------------------------------------------------------------- duplicates

@pytest.mark.parametrize("new", [
    make("package-managers"), make("the package manager"), make("js package manager", "yarn only", "Use yarn."),
    make("pnpm only"), make("use pnpm"), make("never npm", "No npm", "Never use npm."),
    make("yarn", "yarn only", "Use yarn, not pnpm."),
])
def test_finds_the_rule_on_the_same_subject(project, new):
    project.store.save(make())
    assert clean.find_duplicate(project.store, new).id == "package-manager"


def test_finds_it_the_other_way_round(project):
    project.store.save(make("pnpm only"))
    assert clean.find_duplicate(project.store, make("package manager", "yarn", "Use yarn.")).id == "pnpm-only"


@pytest.mark.parametrize("old, new", [
    (make("tests in api", paths=["api/**"]), make("tests in web", paths=["web/**"])),
    (make("tests in api"), make("tests in web")),
    (make("tests", paths=["api/**"]), make("test", paths=["web/**"])),
    (make(), make("package managers", paths=["legacy/**"])),
    (make(), make("package managers", applies_to="Only in legacy/")),
    (make(), make("package managers", until="date:2027-01-01")),
    (make("commit messages"), make("commit signing")),
    (make("commit messages"), make("commits")),
    (make("cookies"), make("cookie policy")),
    (make("api to web migration"), make("web to api migration")),
    (make(), make("python package manager", "uv only", "Use uv, not pip.")),
    (make(), make("pnpm", "Frozen lockfile", "Run pnpm with --frozen-lockfile in CI.")),
    (make(), make("pnpm version", "pnpm 9 only", "Use pnpm 9.")),
    (make(), make("npm", "No audit fix", "Never use npm audit fix.")),
    (make(), make("use pnpm", "Workspaces", "Use pnpm workspaces for shared packages.")),
])
def test_keeps_both_when_they_may_differ(project, old, new):
    project.store.save(old)
    assert clean.find_duplicate(project.store, new) is None


def test_the_same_topic_is_found(project):
    project.store.save(make())
    assert clean.find_duplicate(project.store, make("Package Manager")).id == "package-manager"


def test_merging_keeps_one_file_and_the_old_version(project):
    project.store.save(make())
    new = make("package managers", "yarn only", "Use yarn.")
    new.id = clean.find_duplicate(project.store, new).id
    assert project.store.save(new) == "replaced"
    assert [(r.id, r.title) for r in project.store.all()] == [("package-manager", "yarn only")]
    assert "superseded by package-manager" in archived_text(project)[0]


# ---------------------------------------------------------------- contradictions in CLAUDE.md

PNPM = ("pnpm only", "Use pnpm, never npm.")

CONTRADICT = [
    (PNPM, "Use npm."),
    (PNPM, "- We use npm for everything"),
    (PNPM, "- Package manager: npm"),
    (PNPM, "Run `npm install` first"),
    (PNPM, "**Always** use yarn"),
    (PNPM, "Use npm, not pnpm"),
    (("pnpm only", "Use pnpm."), "Never use pnpm."),
    (("pnpm only", "Use pnpm for every install."), "npm only"),
    (("npm", "Use npm."), "Use pnpm, never npm"),
    (("pnpm only", "Never use npm, yarn or bun."), "Use yarn"),
    (("Spaces", "Indent with spaces."), "Use tabs for indentation"),
    (("Tabs", "Indent with tabs."), "- 2 space indentation"),
    (("Tabs", "Indent with tabs."), "Indentation: 2 spaces"),
    (("Two spaces", "Indent with 2 spaces."), "- Use 4 spaces"),
    (("Tabs", "Use tabs, not spaces."), "Indent with spaces"),
    (("No main commits", "Never commit directly to main."), "Always commit directly to main."),
    (("No main commits", "Never commit to main."), "- Commit straight to main"),
    (("Semicolons", "Always use semicolons."), "No semicolons"),
    (("No semicolons", "Never use semicolons."), "Use semicolons."),
    (("No axios", "Don't use axios."), "Use axios for HTTP requests"),
    (("Vitest", "Use vitest for unit tests."), "Use Jest for unit tests"),
    (("Node 22", "Use Node 22."), "Use Node 18"),
]

AGREE = [
    (PNPM, "Use pnpm, never npm"),
    (PNPM, "Use pnpm instead of npm"),
    (PNPM, "Instead of npm, use pnpm."),
    (PNPM, "Don't use npm, use pnpm"),
    (PNPM, "Don't use npm use pnpm"),
    (PNPM, "Prefer pnpm over npm or yarn"),
    (PNPM, "npm is not allowed here"),
    (PNPM, "We moved from npm to pnpm"),
    (PNPM, "Never use npm, yarn, or bun"),
    (PNPM, "Always use pnpm. npm breaks the lockfile"),
    (PNPM, "Use pnpm (npm is blocked)"),
    (("No any", "Never use any in TypeScript."), "Use TypeScript for new files"),
    (PNPM, "Never use `npm`, `yarn` or `bun`."),
    (PNPM, "Never commit secrets and use pnpm"),
    (("npm", "Use npm."), "Install it from npm"),
    (PNPM, "Never use anything but pnpm"),
    (PNPM, "Don't forget to use pnpm"),
    (PNPM, "The package is published on npm"),
    (PNPM, "Use the npm registry mirror"),
    (PNPM, "In legacy/ use npm"),
    (PNPM, "```\nnpm install\nUse npm\n```"),
    (PNPM, "~~~sh\nUse npm\n~~~"),
    (PNPM, "Use TypeScript"),
    (("pnpm only", "Use pnpm, because npm is slow."), "Use pnpm"),
    (("Spaces", "Indent with spaces."), "Indent with 2 spaces"),
    (("Spaces", "Indent with spaces."), "Remove trailing spaces. Links open in new tabs."),
    (("Semicolons", "Always use semicolons."), "Use semicolons"),
    (("No db mocks", "Never use mocks for the database."), "Use mocks for network calls"),
    (("No generated edits", "Never edit generated files."), "Always edit the source files"),
    (("No dependencies", "Don't add dependencies."), "Keep dependencies up to date"),
]


@pytest.mark.parametrize("rule, text", CONTRADICT)
def test_finds_a_contradicting_line(project, rule, text):
    project.write("CLAUDE.md", f"# Project\n\n{text}\n")
    out = clean.find_contradictions(project.root, make("t", *rule))
    assert "CLAUDE.md:3" in out and text in out and "replac" in out
    assert (project.root / "CLAUDE.md").read_text() == f"# Project\n\n{text}\n"


@pytest.mark.parametrize("rule, text", AGREE)
def test_leaves_other_lines_alone(project, rule, text):
    project.write("CLAUDE.md", f"# Project\n\n{text}\n")
    assert clean.find_contradictions(project.root, make("t", *rule)) == ""


def test_no_claude_md_is_fine(project):
    assert clean.find_contradictions(project.root, make()) == ""


def test_looks_in_every_claude_md(project):
    for name in ("CLAUDE.md", ".claude/CLAUDE.md", "CLAUDE.local.md"):
        project.write(name, "Use npm\n")
    out = clean.find_contradictions(str(project.root), make())
    for name in ("CLAUDE.md:1", ".claude/CLAUDE.md:1", "CLAUDE.local.md:1"):
        assert f"- {name}" in out


def test_a_line_after_the_fence_still_counts(project):
    project.write("CLAUDE.md", "````\n```\nUse npm\n````\nUse npm\n")
    out = clean.find_contradictions(project.root, make())
    assert "CLAUDE.md:5" in out and "CLAUDE.md:3" not in out


def test_a_rule_for_one_folder_leaves_the_general_line(project):
    project.write("CLAUDE.md", "Use npm\nIn legacy/ use npm\nIn web/ use npm\n")
    out = clean.find_contradictions(project.root, make(paths=["legacy/**"]))
    assert "CLAUDE.md:2" in out and "CLAUDE.md:1 " not in out and "CLAUDE.md:3" not in out


def test_a_passing_rule_asks_for_an_exception(project):
    project.write("CLAUDE.md", "Use npm\n")
    out = clean.find_contradictions(project.root, make(until="date:2027-01-01"))
    assert "CLAUDE.md:1" in out and "date:2027-01-01" in out and "exception" in out


def test_quoted_lines_hold_no_secrets(project):
    project.write(".env", "REGISTRY=plainwordsonly\n")
    project.write("CLAUDE.md", "Use npm with the login plainwordsonly\n")
    out = clean.find_contradictions(project.root, make(title="pnpm plainwordsonly"))
    assert "CLAUDE.md:1" in out and "plainwordsonly" not in out
