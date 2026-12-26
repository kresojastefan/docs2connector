"""The examiner must stay blind to the spec, the connector and the QA tests, and vice versa."""

import ast
from pathlib import Path

AGENTS = Path(__file__).parent.parent / "src" / "d2c" / "agents"


def imported(name):
    names = set()
    for node in ast.walk(ast.parse((AGENTS / f"{name}.py").read_text())):
        if isinstance(node, ast.ImportFrom):
            names |= {f"{node.module}.{a.name}" for a in node.names}
    return names


def test_examiner_sees_only_docs():
    names = " ".join(imported("examiner"))
    for forbidden in ("d2c.spec", "agents.build", "agents.qa", "pipeline"):
        assert forbidden not in names


def test_build_and_qa_never_see_checks():
    for agent in ("discovery", "build", "qa"):
        names = " ".join(imported(agent))
        assert "d2c.checks" not in names and "examiner" not in names, agent


def test_build_and_qa_never_see_docs():
    for agent in ("build", "qa"):
        assert "Snapshot" not in " ".join(imported(agent))


def test_every_agent_that_reads_docs_is_warned():
    from d2c.agents.prompts import prompt

    for name in ("discovery", "examiner"):
        assert "untrusted reference material" in " ".join(prompt(name).split()), name
