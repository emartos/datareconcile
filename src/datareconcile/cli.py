"""Command-line interface for datareconcile.

The generate command writes synthetic datasets with known discrepancies. The
run command already declares its full option signature so that the interface
is stable, but the reconciliation engine is not implemented yet; until it is,
run validates its inputs and exits with code EXIT_NOT_IMPLEMENTED.
"""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Annotated

import typer

from datareconcile import __version__
from datareconcile.generator import GeneratorError, OutputFormat
from datareconcile.generator import generate as generate_datasets

EXIT_OK = 0
EXIT_DISCREPANCIES = 1
EXIT_USAGE = 2
EXIT_NOT_IMPLEMENTED = 3

app = typer.Typer(
    name="datareconcile",
    help="Verify and reconcile data migrations between heterogeneous schemas.",
    no_args_is_help=True,
    add_completion=False,
    context_settings={"help_option_names": ["-h", "--help"]},
)


class ReportFormat(StrEnum):
    """Output format for the reconciliation report."""

    JSON = "json"
    HTML = "html"
    TEXT = "text"


class DatasetFormat(StrEnum):
    """Format of a source or target dataset."""

    AUTO = "auto"
    CSV = "csv"
    SQLITE = "sqlite"


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"datareconcile {__version__}")
        raise typer.Exit(EXIT_OK)


def _not_implemented(feature: str, planned: str) -> None:
    typer.echo(f"error: {feature} is not implemented yet ({planned}).", err=True)
    raise typer.Exit(EXIT_NOT_IMPLEMENTED)


@app.callback()
def main(
    version: Annotated[
        bool,
        typer.Option(
            "--version",
            "-V",
            help="Show the version and exit.",
            callback=_version_callback,
            is_eager=True,
        ),
    ] = False,
) -> None:
    """Verify and reconcile data migrations between heterogeneous schemas."""


@app.command()
def run(
    source: Annotated[
        Path,
        typer.Argument(
            exists=True, dir_okay=False, readable=True, help="Source dataset (CSV or SQLite)."
        ),
    ],
    target: Annotated[
        Path,
        typer.Argument(
            exists=True, dir_okay=False, readable=True, help="Target dataset (CSV or SQLite)."
        ),
    ],
    mapping: Annotated[
        Path,
        typer.Option(
            "--mapping",
            "-m",
            exists=True,
            dir_okay=False,
            readable=True,
            help="Declarative schema mapping file (YAML).",
        ),
    ],
    output: Annotated[
        Path | None,
        typer.Option("--output", "-o", dir_okay=False, help="Write the report to this file."),
    ] = None,
    report_format: Annotated[
        ReportFormat,
        typer.Option("--format", "-f", case_sensitive=False, help="Report format."),
    ] = ReportFormat.TEXT,
    source_format: Annotated[
        DatasetFormat,
        typer.Option("--source-format", case_sensitive=False, help="Source dataset format."),
    ] = DatasetFormat.AUTO,
    target_format: Annotated[
        DatasetFormat,
        typer.Option("--target-format", case_sensitive=False, help="Target dataset format."),
    ] = DatasetFormat.AUTO,
    source_table: Annotated[
        str | None,
        typer.Option("--source-table", help="Table to read when the source is SQLite."),
    ] = None,
    target_table: Annotated[
        str | None,
        typer.Option("--target-table", help="Table to read when the target is SQLite."),
    ] = None,
) -> None:
    """Reconcile SOURCE against TARGET using a schema MAPPING.

    Exit codes: 0 if no discrepancies are found, 1 if discrepancies are found,
    2 for usage or input errors.
    """
    _not_implemented("run", "the reconciliation engine is planned for day 3")


@app.command()
def generate(
    output_dir: Annotated[
        Path,
        typer.Option(
            "--output-dir",
            "-o",
            file_okay=False,
            help="Directory where the synthetic datasets and mapping are written.",
        ),
    ] = Path("synthetic"),
    rows: Annotated[
        int, typer.Option("--rows", "-n", min=1, help="Number of source rows to generate.")
    ] = 1000,
    seed: Annotated[
        int, typer.Option("--seed", "-s", help="Random seed for reproducible output.")
    ] = 0,
    discrepancy_rate: Annotated[
        float,
        typer.Option(
            "--discrepancy-rate",
            min=0.0,
            max=1.0,
            help="Fraction of source rows affected by an injected discrepancy.",
        ),
    ] = 0.01,
    output_format: Annotated[
        OutputFormat,
        typer.Option("--format", "-f", case_sensitive=False, help="Dataset format to write."),
    ] = OutputFormat.CSV,
    overwrite: Annotated[
        bool,
        typer.Option("--overwrite", help="Replace files left by a previous run."),
    ] = False,
) -> None:
    """Generate reproducible synthetic source/target datasets with known discrepancies.

    Writes the source and target datasets, the matching mapping.yaml and an
    expected_discrepancies.json manifest with the ground truth.
    """
    try:
        result = generate_datasets(
            output_dir,
            rows=rows,
            seed=seed,
            discrepancy_rate=discrepancy_rate,
            output_format=output_format,
            overwrite=overwrite,
        )
    except (GeneratorError, OSError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(EXIT_USAGE) from exc
    typer.echo(f"source:   {result.source_path} ({result.source_rows} rows)")
    typer.echo(f"target:   {result.target_path} ({result.target_rows} rows)")
    typer.echo(f"mapping:  {result.mapping_path}")
    typer.echo(
        f"manifest: {result.manifest_path} ({result.expected_discrepancies} expected "
        f"discrepancies, {result.tolerated_differences} tolerated differences)"
    )


if __name__ == "__main__":  # pragma: no cover
    app()
