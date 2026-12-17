"""Tests for the command-line interface."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datareconcile import __version__
from datareconcile.cli import EXIT_NOT_IMPLEMENTED, EXIT_USAGE, app

ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
runner = CliRunner(env={"NO_COLOR": "1", "TERM": "dumb"})


def _plain(text: str) -> str:
    return ANSI_ESCAPE_RE.sub("", text)


@pytest.fixture
def inputs(tmp_path: Path) -> dict[str, Path]:
    source = tmp_path / "source.csv"
    target = tmp_path / "target.csv"
    mapping = tmp_path / "mapping.yaml"
    for path in (source, target, mapping):
        path.write_text("", encoding="utf-8")
    return {"source": source, "target": target, "mapping": mapping}


def test_version_option() -> None:
    result = runner.invoke(app, ["--version"])
    assert result.exit_code == 0
    assert result.output.strip() == f"datareconcile {__version__}"


def test_short_version_option() -> None:
    result = runner.invoke(app, ["-V"])
    assert result.exit_code == 0
    assert __version__ in result.output


def test_no_args_shows_help() -> None:
    result = runner.invoke(app, [])
    assert result.exit_code in (0, EXIT_USAGE)
    assert "run" in result.output
    assert "generate" in result.output


def test_help_lists_commands() -> None:
    result = runner.invoke(app, ["--help"])
    assert result.exit_code == 0
    assert "run" in result.output
    assert "generate" in result.output


def test_run_help_lists_options() -> None:
    result = runner.invoke(app, ["run", "--help"])
    assert result.exit_code == 0
    output = _plain(result.output)
    for option in ("--mapping", "--output", "--format", "--source-format", "--target-table"):
        assert option in output


def test_run_not_implemented_exits_cleanly(inputs: dict[str, Path]) -> None:
    result = runner.invoke(
        app,
        [
            "run",
            str(inputs["source"]),
            str(inputs["target"]),
            "--mapping",
            str(inputs["mapping"]),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == EXIT_NOT_IMPLEMENTED
    assert "run is not implemented yet" in result.stderr
    assert "Traceback" not in result.output


def test_run_requires_mapping(inputs: dict[str, Path]) -> None:
    result = runner.invoke(app, ["run", str(inputs["source"]), str(inputs["target"])])
    assert result.exit_code == EXIT_USAGE


def test_run_rejects_missing_source(inputs: dict[str, Path], tmp_path: Path) -> None:
    result = runner.invoke(
        app,
        [
            "run",
            str(tmp_path / "missing.csv"),
            str(inputs["target"]),
            "-m",
            str(inputs["mapping"]),
        ],
    )
    assert result.exit_code == EXIT_USAGE


def test_run_rejects_unknown_format(inputs: dict[str, Path]) -> None:
    result = runner.invoke(
        app,
        [
            "run",
            str(inputs["source"]),
            str(inputs["target"]),
            "-m",
            str(inputs["mapping"]),
            "--format",
            "xml",
        ],
    )
    assert result.exit_code == EXIT_USAGE


def test_generate_help_lists_options() -> None:
    result = runner.invoke(app, ["generate", "--help"])
    assert result.exit_code == 0
    output = _plain(result.output)
    for option in ("--rows", "--seed", "--output-dir", "--discrepancy-rate"):
        assert option in output


def test_generate_not_implemented_exits_cleanly(tmp_path: Path) -> None:
    result = runner.invoke(
        app, ["generate", "--rows", "50", "--seed", "7", "--output-dir", str(tmp_path / "out")]
    )
    assert result.exit_code == EXIT_NOT_IMPLEMENTED
    assert "generate is not implemented yet" in result.stderr
    assert not (tmp_path / "out").exists()


@pytest.mark.parametrize(
    "args",
    [
        ["--rows", "0"],
        ["--discrepancy-rate", "1.5"],
        ["--discrepancy-rate", "-0.1"],
        ["--seed", "abc"],
    ],
)
def test_generate_validates_options(args: list[str]) -> None:
    result = runner.invoke(app, ["generate", *args])
    assert result.exit_code == EXIT_USAGE
