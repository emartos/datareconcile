# DataReconcile

Semantic data migration verification and reconciliation engine for heterogeneous schemas.

DataReconcile compares a source dataset with the target dataset produced by a
migration, even when the two sides use different column names or store the same
value in different formats. It reports records that are missing in the target,
records that only exist in the target, records whose values differ (with a
field-by-field diff), and duplicated keys on either side.

> **Status: pre-alpha, under active development.** The domain models, the
> streaming CSV/SQLite adapters, the YAML mapping loader and the synthetic
> generator are implemented. The run command parses and validates its
> arguments but exits with code 3 until the reconciliation engine lands.

## Synthetic datasets

    datareconcile generate --rows 1000 --seed 42 --output-dir synthetic/
    datareconcile generate --rows 1000 --seed 42 --output-dir synthetic-db/ --format sqlite

The generator models a fictional invoice migration (legacy_invoices with
columns such as inv_id and cust_name, migrated into invoices with invoice_id
and customer_name). The same seed always produces the same files. It writes:

| File | Content |
| --- | --- |
| source.csv / source.db | Legacy dataset (table legacy_invoices in SQLite). |
| target.csv / target.db | Migrated dataset (table invoices); the CSV has a UTF-8 BOM. |
| mapping.yaml | Mapping between both schemas, with a 0.01 tolerance on total_amount. |
| expected_discrepancies.json | Ground truth: expected discrepancies and tolerated differences. |

--discrepancy-rate (default 0.01) is the fraction of rows used per injection
kind. Expected discrepancies are missing, extra and altered rows, decimal
drift beyond the tolerance, and duplicate keys on both sides. Tolerated
differences, which a correct engine must not report, are decimal drift within
the tolerance, padding whitespace and alternative null tokens ("" / NULL / N/A).

## Planned workflow

    # Generate reproducible synthetic datasets with known discrepancies
    datareconcile generate --rows 100000 --seed 42 --output-dir synthetic/

    # Compare source and target using a declarative YAML mapping
    datareconcile run synthetic/source.csv synthetic/target.sqlite       --mapping synthetic/mapping.yaml --format json --output report.json

## Discrepancy kinds

| Kind | Meaning |
| --- | --- |
| MISSING_IN_TARGET | A source key has no matching record in the target. |
| EXTRA_IN_TARGET | A target key has no matching record in the source. |
| VALUE_MISMATCH | The key exists on both sides, but one or more mapped fields differ after normalization. |
| DUPLICATE_SOURCE_KEY | A key appears more than once in the source. |
| DUPLICATE_TARGET_KEY | A key appears more than once in the target. |

## Architecture

    src/datareconcile/
      cli.py       Typer command-line interface (version, run, generate)
      models.py    Domain models: mappings, tolerances, discrepancies, reports
      mapping.py   Strict YAML loader and validator for schema mappings
      adapters/    Streaming, read-only CSV and SQLite readers
      generator.py Reproducible synthetic datasets with known discrepancies

The CLI only parses arguments and will delegate to the domain and adapter
layers. Domain models do not depend on Typer or on any input format, so they can
be tested and reused independently. Mappings are declarative YAML files; see
[ADR 001](docs/adr/001-declarative-schema-mapping.md).

Domain models are frozen dataclasses validated at construction. Numeric
tolerances and decimal values use decimal.Decimal, and reports serialize to
JSON deterministically: discrepancies are sorted by key and kind, and decimals
keep their type through a tagged encoding.

## Development

Requires Python 3.12 or newer.

    python -m venv .venv
    . .venv/bin/activate
    pip install -e ".[dev]"

    ruff check src tests
    ruff format --check src tests
    mypy src tests
    pytest

## Roadmap

- Type normalization and the reconciliation engine; JSON and HTML reports.
- Property-based tests and a benchmark with one million synthetic records.

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).
