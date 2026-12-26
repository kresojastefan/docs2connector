import re

import click

from d2c.cli import main
from d2c.config import Settings
from d2c.readme import render

README = (Settings().root / "README.md").read_text()


def commands(group, prefix="d2c"):
    for name, command in group.commands.items():
        if isinstance(command, click.Group):
            yield from commands(command, f"{prefix} {name}")
        else:
            yield f"{prefix} {name}", command


def test_every_command_and_option_is_documented():
    reference = README.split("## CLI reference")[1].split("## Benchmark results")[0]
    for name, command in commands(main):
        assert f"`{name}" in reference, name
        section = re.split(r"\n### ", reference.split(f"`{name}", 1)[1])[0]
        for param in command.params:
            if isinstance(param, click.Option):
                assert f"`{param.opts[0]}" in section or param.opts[0] in section, (
                    name,
                    param.opts,
                )


def test_generated_blocks_are_current():
    # If this fails, run: uv run python -m d2c.readme
    assert render(Settings().root) == README


def test_links_point_to_files():
    root = Settings().root
    for doc in (
        "README.md",
        "CONTRIBUTING.md",
        "SECURITY.md",
        "THIRD_PARTY.md",
        "docs/architecture.md",
        "docs/evals.md",
        *(p.relative_to(root).as_posix() for p in root.glob("reports/*/README.md")),
    ):
        path = root / doc
        for target in re.findall(r"\]\((?!https?:)([^)#]+)", path.read_text()):
            assert (path.parent / target).exists(), f"{doc} -> {target}"
