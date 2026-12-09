import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
PLUGIN = REPO / "solution"
BIN = PLUGIN / "bin" / "mem4claude"
sys.path.insert(0, str(PLUGIN / "lib"))

from mem4claude.store import Store  # noqa: E402


class Project:
    """A throwaway git project, and the plugin as Claude Code runs it: a separate process."""

    def __init__(self, root):
        self.root = root
        self.store = Store(root)
        # Tests may run inside Claude Code, whose own project must not leak in.
        self.env = {k: v for k, v in os.environ.items() if not k.startswith("CLAUDE")}
        self.env["CLAUDE_PROJECT_DIR"] = str(root)
        # Without layer 1's standing instruction, what session start reports reads the same as before it.
        # test_layers.py turns it on.
        self.env["MEM4CLAUDE_LAYERS"] = "2"

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.root, check=True, capture_output=True, text=True).stdout

    def write(self, path, text):
        path = self.root / path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def cli(self, *args, cwd=None):
        env = {k: v for k, v in self.env.items() if k != "CLAUDE_PROJECT_DIR"}
        return subprocess.run([sys.executable, str(BIN), *args], cwd=cwd or self.root, env=env,
                              capture_output=True, text=True, encoding="utf-8")

    def add(self, **fields):
        fields = {**dict(topic="package manager", title="pnpm only", rule="Use pnpm, never npm.",
                         why="CI checks pnpm-lock.yaml", source="from now on pnpm only"), **fields}
        args = []
        for key, value in fields.items():
            for v in value if isinstance(value, list) else [value]:
                args += ["--" + key.replace("_", "-"), v]
        return self.cli("add", *args)

    def run_raw(self, event, stdin):
        return subprocess.run([sys.executable, str(BIN), "hook", event], input=stdin, cwd=self.root,
                              env=self.env, capture_output=True, text=True, encoding="utf-8")

    def run_hook(self, event, payload=None):
        full = {"session_id": "test", "cwd": str(self.root), "hook_event_name": event, **(payload or {})}
        done = self.run_raw(event, json.dumps(full))
        assert done.returncode == 0, done.stderr
        assert done.stderr == ""
        return json.loads(done.stdout) if done.stdout.strip() else {}


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path.resolve())
    p.git("init", "-q", "-b", "main")
    p.git("config", "user.name", "Ada Tester")
    p.git("config", "user.email", "ada@example.com")
    return p


@pytest.fixture
def run_hook(project):
    return project.run_hook


def added_context(out):
    return out.get("hookSpecificOutput", {}).get("additionalContext", "")
