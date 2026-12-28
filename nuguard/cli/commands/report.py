"""``nuguard report`` — combine the output of earlier scans."""

from __future__ import annotations

from pathlib import Path

import typer

report_app = typer.Typer(help="Combine reports from earlier scans.", no_args_is_help=True)


@report_app.callback()
def _report() -> None:
    """Combine reports from earlier scans."""


@report_app.command("remediation")
def remediation(
    reports: list[Path] = typer.Argument(
        ..., help="JSON reports from nuguard analyze, behavior or redteam."
    ),
    output: Path | None = typer.Option(
        None, "--output", "-o", help="Write to this file instead of the terminal."
    ),
    output_format: str = typer.Option("markdown", "--format", "-f", help="markdown or json."),
) -> None:
    """Build one remediation report, by severity and component, from JSON reports."""
    from nuguard.remediation.consolidate import (  # noqa: PLC0415
        ReportError,
        consolidate,
        load_report,
        to_json,
        to_markdown,
    )

    renderers = {"markdown": to_markdown, "json": to_json}
    renderer = renderers.get(output_format.lower())
    if renderer is None:
        typer.echo(f"error: --format must be one of: {', '.join(renderers)}", err=True)
        raise typer.Exit(2)
    if output is not None and any(
        output.resolve() == p.resolve()
        # samefile also catches a different spelling on case-insensitive disks.
        or (output.exists() and p.exists() and output.samefile(p))
        for p in reports
    ):
        typer.echo("error: --output would overwrite an input report", err=True)
        raise typer.Exit(2)
    try:
        text = renderer(consolidate([load_report(path) for path in reports]))
    except ReportError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(2) from exc
    if output is None:
        typer.echo(text)
        return
    try:
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(text, encoding="utf-8")
    except OSError as exc:
        typer.echo(f"error: cannot write {output}: {exc}", err=True)
        raise typer.Exit(2) from exc
    typer.echo(f"Wrote {output}", err=True)
