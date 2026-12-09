"""Layer 1, the standing instruction, and the switch that measures each layer on its own."""
import pytest

from conftest import added_context


@pytest.fixture
def all_layers(project):
    project.env.pop("MEM4CLAUDE_LAYERS")
    return project


@pytest.mark.parametrize("source", ["startup", "resume", "clear", "compact"])
def test_every_session_and_every_compaction_gets_the_standing_instruction(all_layers, source):
    text = added_context(all_layers.run_hook("SessionStart", {"source": source}))
    assert text.startswith("mem4claude keeps this project's lasting agreements.")
    assert len(text.split()) < 135 and "a comma instead" in text and "mem4claude add" in text and "--who" in text and "Saved topics: none yet." in text


def test_it_names_the_saved_topics_and_comes_before_the_report(all_layers):
    all_layers.add()
    all_layers.add(topic="db", path="migrations/**")
    text = added_context(all_layers.run_hook("SessionStart", {"source": "startup"}))
    assert "Saved topics: db, package-manager." in text and text.index("Saved topics") < text.index("Scoped rules")


@pytest.mark.parametrize("layers, standing, command, asks", [
    ("1", True, False, False), ("2", False, True, True), ("1,2", True, True, True), ("", True, True, True)])
def test_each_layer_can_be_measured_alone(project, layers, standing, command, asks):
    project.env["MEM4CLAUDE_LAYERS"] = layers
    assert ("lasting agreements" in added_context(project.run_hook("SessionStart", {"source": "startup"}))) == standing
    said = added_context(project.run_hook("UserPromptSubmit", {"prompt": "From now on pnpm only."}))
    assert ("mem4claude add" in said) == command
    assert (project.run_hook("Stop", {"stop_hook_active": False}).get("decision") == "block") == asks
