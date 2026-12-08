import json

import pytest

from mem4claude.store import Rule, RuleError, parse, render


def make(**kw):
    return Rule(**{**dict(id="package manager", title="pnpm only", rule="Use pnpm.", why="CI", who="Ada",
                          when="2026-12-09", source="pnpm only", applies_to="Everything", ends_when="Never"), **kw})


def test_round_trip(project):
    rule = make(paths=["src/**/*.{ts,tsx}", "lib/*.ts"], anchors=["pnpm-lock.yaml"], enforce="block",
                block_pattern=r'(^|[;&|]\s*)npm\s "x"', until="date:2027-01-01", source="line one\n## Why\nżółć: 'x'")
    assert project.store.save(rule) == "saved"
    assert vars(project.store.get("package-manager")) == vars(rule)


def test_paths_is_first_and_left_out_when_project_wide():
    assert render(make(paths=["a/**"])).startswith('---\npaths:\n  - "a/**"\n')
    assert "paths:" not in render(make())


def test_sections_come_in_the_agreed_order():
    heads = [line[3:] for line in render(make()).splitlines() if line.startswith("## ")]
    assert heads == ["Rule", "Why", "Who", "When", "Source", "Applies to", "Ends when"]


@pytest.mark.parametrize("line", ["paths: a/*.{ts,tsx}, b/**", 'paths: ["a/*.{ts,tsx}", \'b/**\']',
                                  "paths:\n  - a/*.{ts,tsx}\n  - 'b/**'"])
def test_reads_hand_edited_paths(line):
    assert parse(f"---\n{line}\n---\n# T\n", "t").paths == ["a/*.{ts,tsx}", "b/**"]


def test_same_topic_replaces_and_archives(project):
    project.store.save(make())
    assert project.store.save(make(title="npm again", rule="Use npm.")) == "replaced"
    assert [r.title for r in project.store.all()] == ["npm again"]
    assert project.store.archived("package-manager").title == "pnpm only"


def test_saving_the_same_again_changes_nothing(project):
    project.store.save(make())
    assert project.store.save(make(when="2027-01-01")) == "unchanged"
    assert not project.store.archive_dir.exists()


@pytest.mark.parametrize("bad", [
    dict(origin="inferred", enforce="block", block_pattern="x"), dict(enforce="block"), dict(block_pattern="("),
    dict(until="next week"), dict(until="date:soon"), dict(why=" "), dict(id="!!!"), dict(origin="robot"),
])
def test_refuses_bad_rules(project, bad):
    with pytest.raises(RuleError):
        project.store.save(make(**bad))
    assert project.store.all() == []


def test_event_log_holds_only_type_rule_and_time(project):
    project.store.save(make())
    project.store.archive("package-manager")
    lines = [json.loads(x) for x in project.store.events_file.read_text().splitlines()]
    assert [x["event"] for x in lines] == ["saved", "archived"]
    assert all(set(x) == {"event", "rule", "at"} for x in lines)
