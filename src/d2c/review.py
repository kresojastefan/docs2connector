"""Optional human review of official checks."""

from __future__ import annotations

import difflib

import click
import yaml

from d2c.checks import Check, CheckFile, freeze, load_checks, now, to_yaml
from d2c.config import Settings


def review(settings: Settings, api: str) -> CheckFile:
    current = load_checks(settings.checks, api)
    if current is None:
        raise click.ClickException(f"no checks for {api}")
    click.echo(f"{api} v{current.version}, {current.provenance}, written by {current.written_by}\n")
    kept: list[Check] = []
    for i, check in enumerate(current.checks, 1):
        text = yaml.safe_dump(check.compact(), sort_keys=False, allow_unicode=True)
        click.echo(f"--- {i}/{len(current.checks)} " + "-" * 40 + f"\n{text}")
        answer = click.prompt("keep, edit or drop", type=click.Choice(["k", "e", "d"]), default="k")
        while answer == "e":
            edited = click.edit(text, extension=".yaml")
            try:
                check = Check.model_validate(yaml.safe_load(edited or text))
                break
            except (ValueError, yaml.YAMLError) as e:
                click.echo(f"not valid: {e}")
                text = edited or text
        if answer != "d":
            kept.append(check)
    if not kept:
        raise click.ClickException("at least one check is required; nothing was changed")
    changed = [c.model_dump() for c in kept] != [c.model_dump() for c in current.checks]
    new = current.model_copy(
        update={
            "checks": kept,
            "provenance": "human-reviewed",
            "version": current.version + changed,
            "created": now() if changed else current.created,
        }
    )
    diff = difflib.unified_diff(
        to_yaml(current).splitlines(), to_yaml(new).splitlines(), "before", "after", lineterm=""
    )
    click.echo("\n".join(diff))
    if not click.confirm("\nApprove and freeze these checks?"):
        raise click.ClickException("not approved; nothing was changed")
    freeze(settings.checks, new)
    click.echo("frozen as human-reviewed")
    return new
