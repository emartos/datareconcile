"""Tests for the command-line interface."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from typer.testing import CliRunner

from datareconcile import __version__
from datareconcile.cli import EXIT_DISCREPANCIES, EXIT_OK, EXIT_USAGE, app
from datareconcile.generator import SOURCE_TABLE, TARGET_TABLE, OutputFormat, generate
from datareconcile.mapping import load_mapping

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


def test_run_clean_dataset_exits_zero(tmp_path: Path) -> None:
    gen = generate(tmp_path / "clean", rows=20, seed=1, discrepancy_rate=0.0)
    result = runner.invoke(
        app,
        ["run", str(gen.source_path), str(gen.target_path), "-m", str(gen.mapping_path)],
    )
    assert result.exit_code == EXIT_OK
    assert "Status: CLEAN" in result.stdout
    assert "Discrepancies (0)" in result.stdout


def test_run_csv_with_discrepancies_json_and_html(tmp_path: Path) -> None:
    gen = generate(tmp_path / "dirty", rows=100, seed=42)
    json_out = tmp_path / "reports" / "report.json"
    html_out = tmp_path / "reports" / "report.html"

    res_json = runner.invoke(
        app,
        [
            "run",
            str(gen.source_path),
            str(gen.target_path),
            "-m",
            str(gen.mapping_path),
            "--format",
            "json",
            "--output",
            str(json_out),
        ],
    )
    assert res_json.exit_code == EXIT_DISCREPANCIES
    assert "Status: DISCREPANCIES FOUND" in res_json.stdout
    assert f"report: {json_out}" in res_json.stdout
    payload = json.loads(json_out.read_text(encoding="utf-8"))
    manifest = json.loads(gen.manifest_path.read_text(encoding="utf-8"))
    assert payload["schema_version"] == 1
    assert payload["discrepancies"] == sorted(
        manifest["expected_discrepancies"], key=lambda d: (d["key"], d["kind"])
    )

    res_html = runner.invoke(
        app,
        [
            "run",
            str(gen.source_path),
            str(gen.target_path),
            "-m",
            str(gen.mapping_path),
            "--format",
            "html",
            "--output",
            str(html_out),
        ],
    )
    assert res_html.exit_code == EXIT_DISCREPANCIES
    html_text = html_out.read_text(encoding="utf-8")
    assert html_text.startswith("<!DOCTYPE html>")
    assert "DISCREPANCIES FOUND" in html_text


def test_run_json_to_stdout(tmp_path: Path) -> None:
    gen = generate(tmp_path / "stdout_json", rows=15, seed=3, discrepancy_rate=0.0)
    result = runner.invoke(
        app,
        [
            "run",
            str(gen.source_path),
            str(gen.target_path),
            "-m",
            str(gen.mapping_path),
            "--format",
            "json",
        ],
    )
    assert result.exit_code == EXIT_OK
    payload = json.loads(result.stdout)
    assert payload["summary"]["is_clean"] is True


def test_run_sqlite_datasets(tmp_path: Path) -> None:
    gen = generate(tmp_path / "sqlite", rows=100, seed=9, output_format=OutputFormat.SQLITE)
    result = runner.invoke(
        app,
        [
            "run",
            str(gen.source_path),
            str(gen.target_path),
            "-m",
            str(gen.mapping_path),
            "--source-table",
            SOURCE_TABLE,
            "--target-table",
            TARGET_TABLE,
            "--format",
            "json",
        ],
    )
    assert result.exit_code == EXIT_DISCREPANCIES
    payload = json.loads(result.stdout)
    assert payload["summary"]["discrepancy_count"] == gen.expected_discrepancies


def test_run_sqlite_without_table_exits_usage(tmp_path: Path) -> None:
    gen = generate(tmp_path / "sqlite_err", rows=20, seed=1, output_format=OutputFormat.SQLITE)
    result = runner.invoke(
        app,
        ["run", str(gen.source_path), str(gen.target_path), "-m", str(gen.mapping_path)],
    )
    assert result.exit_code == EXIT_USAGE
    assert "table name is required" in result.stderr
    assert "Traceback" not in result.output


def test_run_invalid_mapping_exits_usage(inputs: dict[str, Path]) -> None:
    result = runner.invoke(
        app,
        [
            "run",
            str(inputs["source"]),
            str(inputs["target"]),
            "--mapping",
            str(inputs["mapping"]),
        ],
    )
    assert result.exit_code == EXIT_USAGE
    assert "error:" in result.stderr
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
    for option in (
        "--rows",
        "--seed",
        "--output-dir",
        "--discrepancy-rate",
        "--format",
        "--overwrite",
    ):
        assert option in output


def test_generate_writes_datasets(tmp_path: Path) -> None:
    out = tmp_path / "out"
    result = runner.invoke(
        app, ["generate", "--rows", "50", "--seed", "7", "--output-dir", str(out)]
    )
    assert result.exit_code == 0, result.output
    assert sorted(p.name for p in out.iterdir()) == [
        "expected_discrepancies.json",
        "mapping.yaml",
        "source.csv",
        "target.csv",
    ]
    assert "source:" in result.stdout
    assert "expected discrepancies" in result.stdout
    manifest = json.loads((out / "expected_discrepancies.json").read_text(encoding="utf-8"))
    assert (manifest["rows"], manifest["seed"], manifest["format"]) == (50, 7, "csv")
    assert load_mapping(out / "mapping.yaml").name == manifest["mapping"]["name"]


def test_generate_sqlite_format(tmp_path: Path) -> None:
    out = tmp_path / "out"
    args = ["generate", "-n", "40", "-s", "1", "-o", str(out), "--format", "SQLITE"]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    assert (out / "source.db").is_file()
    assert (out / "target.db").is_file()


def test_generate_is_reproducible_via_cli(tmp_path: Path) -> None:
    for name in ("a", "b"):
        args = ["generate", "--rows", "120", "--seed", "42", "-o", str(tmp_path / name)]
        assert runner.invoke(app, args).exit_code == 0
    for file in ("source.csv", "target.csv", "mapping.yaml", "expected_discrepancies.json"):
        assert (tmp_path / "a" / file).read_bytes() == (tmp_path / "b" / file).read_bytes()


def test_generate_refuses_to_overwrite(tmp_path: Path) -> None:
    args = ["generate", "--rows", "20", "-o", str(tmp_path)]
    assert runner.invoke(app, args).exit_code == 0
    result = runner.invoke(app, args)
    assert result.exit_code == EXIT_USAGE
    assert "refusing to overwrite" in result.stderr
    assert runner.invoke(app, [*args, "--overwrite"]).exit_code == 0


def test_generate_rejects_file_as_output_dir(tmp_path: Path) -> None:
    path = tmp_path / "file"
    path.write_text("x", encoding="utf-8")
    result = runner.invoke(app, ["generate", "-o", str(path)])
    assert result.exit_code == EXIT_USAGE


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
