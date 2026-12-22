# DataReconcile

Semantic data migration verification and reconciliation engine for heterogeneous schemas.

DataReconcile compares a source dataset with the target dataset produced by a
migration, even when the two sides use different column names or store the same
value in different formats. It reports records that are missing in the target,
records that only exist in the target, records whose values differ (with a
field-by-field diff), and duplicated keys on either side.

> **Status: pre-alpha, under active development.** The domain models, streaming
> CSV/SQLite adapters, YAML mapping loader, synthetic generator, type
> normalizer, core reconciliation engine, JSON/HTML/text reports, and
> `datareconcile run` CLI are implemented and tested.

## Quick start

Run the included synthetic example:

```bash
datareconcile run \
  examples/legacy-orders-migration/legacy_orders.csv \
  examples/legacy-orders-migration/orders.csv \
  --mapping examples/legacy-orders-migration/mapping.yaml
```

Generate a JSON or self-contained HTML report:

```bash
datareconcile run \
  examples/legacy-orders-migration/legacy_orders.csv \
  examples/legacy-orders-migration/orders.csv \
  --mapping examples/legacy-orders-migration/mapping.yaml \
  --format html --output report.html
```

Exit codes for `datareconcile run`:

* `0` — datasets match (no discrepancies)
* `1` — discrepancies were found
* `2` — usage, input, mapping, or normalization error

## Worked example

`examples/legacy-orders-migration/` reconciles a synthetic legacy orders export
against a migrated table with renamed columns, different timezone
representations, null tokens and rounding drift. Command and verbatim output
(exit code `1` because discrepancies exist):

```console
$ datareconcile run \
    examples/legacy-orders-migration/legacy_orders.csv \
    examples/legacy-orders-migration/orders.csv \
    --mapping examples/legacy-orders-migration/mapping.yaml
Reconciliation Report: legacy-orders-migration
Status: DISCREPANCIES FOUND
Rows: source=8  target=7  matched=3
Discrepancies (5): missing=1  extra=1  mismatches=2  dup_source=1  dup_target=0

  - [VALUE_MISMATCH] ord-1004: amount_eur: 310.00 -> 315.00; is_shipped: false -> true
  - [MISSING_IN_TARGET] ord-1005
  - [VALUE_MISMATCH] ord-1006: customer_email: dmitri.k@example.com -> dmitri.wrong@example.com
  - [DUPLICATE_SOURCE_KEY] ord-1007
  - [EXTRA_IN_TARGET] ord-1008
```

## Benchmarks

Measured with `benchmarks/bench_reconcile.py` on synthetic invoice data
(seed 42, 1% discrepancy rate per injection kind, CSV inputs):

```bash
python benchmarks/bench_reconcile.py --rows 10000 --rows 100000 --rows 1000000 --seed 42 --format csv
```

| Rows / side | CSV / side | Generation (s) | Reconcile (s) | Rows/s per side | Peak RSS (MiB) | Matched | Discrepancies |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 10,000 | 0.57 MiB | 0.050 | 0.174 | 57,481.7 | 28.96 | 9,950 | 60 |
| 100,000 | 5.72 MiB | 0.495 | 1.494 | 66,928.8 | 84.80 | 99,500 | 600 |
| 1,000,000 | 57.18 MiB | 4.835 | 17.088 | 58,520.6 | 624.22 | 995,000 | 6,000 |

Environment: Python 3.13.5, Linux 6.12.115+ (x86_64), Intel Xeon Processor,
8 vCPUs (single-threaded run), 15 GiB RAM.

Methodology:

* Datasets are generated in streaming mode (O(1) memory), never materialized
  as a list of rows.
* Each scale runs `reconcile()` in a separate child process, and peak memory is
  read from `resource.getrusage(RUSAGE_SELF).ru_maxrss` in that child, so
  generation and previous scales do not affect the measurement.
* `--tracemalloc` is optional because it adds time overhead.

Memory currently grows linearly: about 628 bytes of RSS per additional row
between 100k and 1M rows (roughly 10.5x the CSV size). The cause is three O(N)
structures in `engine.py` (`source_records`, `seen_target_keys`,
`matched_keys`). [ADR 002](docs/adr/002-memory-bounds-and-determinism.md)
documents this bottleneck and two options for bounded memory: external merge
sort with a merge-join, and on-disk hash partitioning.

## Synthetic datasets

```bash
datareconcile generate --rows 1000 --seed 42 --output-dir synthetic/
datareconcile generate --rows 1000 --seed 42 --output-dir synthetic-db/ --format sqlite

datareconcile run synthetic/source.csv synthetic/target.csv \
  --mapping synthetic/mapping.yaml --format json --output report.json

datareconcile run synthetic-db/source.db synthetic-db/target.db \
  --mapping synthetic-db/mapping.yaml \
  --source-table legacy_invoices --target-table invoices
```

The generator models a fictional invoice migration (`legacy_invoices` with
columns such as `inv_id` and `cust_name`, migrated into `invoices` with
`invoice_id` and `customer_name`). The same seed always produces the same
files. It writes:

| File | Content |
| --- | --- |
| `source.csv` / `source.db` | Legacy dataset (table `legacy_invoices` in SQLite). |
| `target.csv` / `target.db` | Migrated dataset (table `invoices`); the CSV has a UTF-8 BOM. |
| `mapping.yaml` | Mapping between both schemas, with a `0.01` tolerance on `total_amount`. |
| `expected_discrepancies.json` | Ground truth: expected discrepancies and tolerated differences. |

`--discrepancy-rate` (default `0.01`) is the fraction of rows used per
injection kind. Expected discrepancies are missing, extra and altered rows,
decimal drift beyond the tolerance, and duplicate keys on both sides. Tolerated
differences, which the engine does not report, are decimal drift within the
tolerance, padding whitespace and alternative null tokens (`""` / `NULL` /
`N/A`).

## Discrepancy kinds

| Kind | Meaning |
| --- | --- |
| `MISSING_IN_TARGET` | A source key has no matching record in the target. |
| `EXTRA_IN_TARGET` | A target key has no matching record in the source. |
| `VALUE_MISMATCH` | The key exists on both sides, but one or more mapped fields differ after normalization. |
| `DUPLICATE_SOURCE_KEY` | A key appears more than once in the source. |
| `DUPLICATE_TARGET_KEY` | A key appears more than once in the target. |

## Architecture

```text
src/datareconcile/
  cli.py            Typer command-line interface (version, run, generate)
  models.py         Domain models: mappings, tolerances, discrepancies, reports
  mapping.py        Strict YAML loader and validator for schema mappings
  adapters/         Streaming, read-only CSV and SQLite readers (common base in base.py)
  normalization.py  Deterministic type normalizer (dates/TZ, Decimal, nulls, trim/case)
  engine.py         Core reconciliation engine with tolerances and duplicate detection
  reports.py        Deterministic JSON, HTML (XSS-safe), and terminal text renderers
  generator.py      Reproducible synthetic datasets with known discrepancies
```

The CLI only parses arguments and delegates to the domain, adapter, engine, and
report layers. Domain models do not depend on Typer or on any input format, so
they can be tested and reused independently. Mappings are declarative YAML
files; see [ADR 001](docs/adr/001-declarative-schema-mapping.md).

Data flow: an adapter streams raw rows, the mapping renames columns and assigns
types, the normalizer converts values to canonical forms (UTC datetimes,
`Decimal`, canonical nulls, trimmed/case-folded strings), the engine matches
records by key and applies tolerances, and a renderer produces the report.
Memory and determinism guarantees are described in
[ADR 002](docs/adr/002-memory-bounds-and-determinism.md).

Domain models are frozen dataclasses validated at construction. Numeric
tolerances and decimal values use `decimal.Decimal`, and reports serialize to
JSON deterministically: discrepancies are sorted by key and kind, and decimals
keep their type through a tagged encoding.

## Development

Requires Python 3.12 or newer.

```bash
python -m venv .venv
. .venv/bin/activate
pip install -e ".[dev]"

ruff check src tests
ruff format --check src tests
mypy src tests
pytest
```

## Roadmap

- Property-based tests, edge-case hardening, and a 1M-row synthetic benchmark.

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).
