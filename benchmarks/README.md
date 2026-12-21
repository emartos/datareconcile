# Benchmarks

`benchmarks/bench_reconcile.py` measures end-to-end reconciliation time and
memory usage on reproducible, synthetic datasets matching the 7-column invoice
schema (`inv_id`/`invoice_id`, `cust_name`/`customer_name`,
`amount`/`total_amount`, `currency`/`currency_code`,
`issued_on`/`issue_date`, `paid`/`is_paid`, `notes`/`remarks`).

## How to reproduce

```bash
# Run the full scaling curve (10k, 100k, and 1,000,000 base rows per side)
python benchmarks/bench_reconcile.py --rows 10000 --rows 100000 --rows 1000000 --seed 42 --format csv

# Run 1,000,000 rows only and save structured JSON metrics
python benchmarks/bench_reconcile.py --rows 1000000 --seed 42 --output-json /tmp/bench-1m.json

# Run against SQLite and include Python heap tracking via tracemalloc
python benchmarks/bench_reconcile.py --rows 100000 --format sqlite --tracemalloc
```

## Methodology

- **Streaming data generation:** Synthetic source and target datasets are
  streamed directly to disk in O(1) memory, injecting ~0.5% discrepancies
  (missing rows, extra rows, decimal drift beyond tolerance, altered names,
  source and target duplicate keys) plus tolerated differences (within-tolerance
  decimal drift, whitespace padding, alternate null tokens, UTF-8 BOM).
- **Isolated worker process per scale:** Each reconciliation run executes in a
  fresh child Python process so that `resource.getrusage(RUSAGE_SELF).ru_maxrss`
  reports the true peak OS resident set size (RSS) of reconciliation alone,
  uncontaminated by dataset generation or earlier scales.
- **`ru_maxrss` vs `tracemalloc`:**
  - `Peak RSS (MiB)` comes from `ru_maxrss` and includes the Python
    interpreter, C extensions, allocator arenas, and all materialized data
    structures. It adds zero runtime overhead.
  - `--tracemalloc` additionally reports Python heap allocations via
    `tracemalloc.get_traced_memory()`, which is useful for inspecting Python
    object memory but adds noticeable runtime overhead and is therefore off by
    default.

## Measured results (2026-12-21)

- **Environment:** Python 3.13.5, Linux 6.12.115+ (x86_64), Intel(R) Xeon(R) Processor (8 vCPUs, single-threaded execution), 15 GiB RAM.
- **Command:** `python benchmarks/bench_reconcile.py --rows 10000 --rows 100000 --rows 1000000 --seed 42 --format csv`

| Rows / side | CSV size / side | Gen (s) | Reconcile (s) | Throughput (rows/s per side) | Total rows/s (2 sides) | Peak RSS (MiB) | Matched | Discrepancies |
|------------:|----------------:|--------:|--------------:|-----------------------------:|-----------------------:|---------------:|--------:|--------------:|
| 10,000 | 0.57 MiB | 0.050 | 0.174 | 57,481.7 | 115,078.3 | 28.96 | 9,950 | 60 |
| 100,000 | 5.72 MiB | 0.495 | 1.494 | 66,928.8 | 133,991.4 | 84.80 | 99,500 | 600 |
| 1,000,000 | 57.18 MiB | 4.835 | 17.088 | 58,520.6 | 117,158.2 | 624.22 | 995,000 | 6,000 |

## Current bottleneck

Both runtime and peak RSS scale linearly — O(N) — with row count:

- From 100k to 1M rows, peak RSS grows by **539.42 MiB** for 900,000 additional
  rows, or roughly **628 bytes per row** (~10.5x the raw CSV size of ~60
  bytes/row).
- The memory ceiling comes from three O(N) structures in
  `src/datareconcile/engine.py`:
  1. `source_records: dict[str, tuple[ScalarValue, ...]]` materializes every
     unique source key and its normalized column tuple during Pass 1.
  2. `seen_target_keys: set[str]` retains every unique target key during
     Pass 2 to detect `DUPLICATE_TARGET_KEY`.
  3. `matched_keys: set[str]` retains matched keys during Pass 2 so a later
     duplicate target key can cancel an earlier match.

This design is intentional for Phase 1 (simple, zero external dependencies,
exact determinism). See `docs/adr/002-memory-bounds-and-determinism.md` for
the Phase 2 bounded-memory design options (external merge sort vs.
hash-partitioned spill-to-disk).
