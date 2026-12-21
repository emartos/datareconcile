# ADR 002: Memory bounds and determinism

- Status: Accepted (Phase 1); Phase 2 options documented
- Date: 2026-12-21

## Context

DataReconcile compares a source dataset against a target dataset when rows on
either side may arrive in arbitrary order and may contain duplicate keys. Two
properties are non-negotiable:

1. **Exact determinism:** shuffling input rows on either side must produce the
   exact same `ReconciliationReport` (and identical JSON, HTML, and text
   renders).
2. **Symmetric, unambiguous duplicate handling:** duplicate keys on either or
   both sides must be detected and reported without emitting false
   `VALUE_MISMATCH` discrepancies.

Satisfying both properties on unsorted inputs requires either materializing an
index in memory or spilling intermediate state to disk.

## Decision (Phase 1)

For Phase 1, the engine (`src/datareconcile/engine.py`) uses an **in-memory
source index with a streaming target pass**:

1. **Pass 1 (source):** stream the source adapter once, normalizing only mapped
   columns into compact tuples stored in
   `source_records: dict[str, tuple[ScalarValue, ...]]`. If a key is seen more
   than once, remove it from `source_records` and record it in
   `duplicate_source_keys: set[str]`.
2. **Pass 2 (target):** stream the target adapter once without buffering target
   rows. Track unique target keys in `seen_target_keys: set[str]` (and repeats
   in `duplicate_target_keys`), pop matching entries from `source_records`,
   and compare normalized fields immediately with exact `Decimal` tolerances.
3. **Report assembly:** emit discrepancies from the remaining keys in
   `source_records` (`MISSING_IN_TARGET`), `extra_target_keys`,
   `duplicate_*_keys`, and `mismatches`, sorted by `(key, kind.value)`.

This design was chosen for Phase 1 because it has zero external dependencies,
runs in O(N) time, and makes determinism, source/target symmetry, and count
conservation straightforward to verify with property-based tests
(`tests/test_properties.py`).

## Measured memory and runtime baseline

Measured on 2026-12-21 using `benchmarks/bench_reconcile.py` on the 7-column
synthetic invoice schema (Python 3.13.5, Linux 6.12.115+ x86_64, Intel Xeon
8 vCPUs, single-threaded execution, isolated worker subprocess per scale):

| Rows / side | CSV size / side | Reconcile time | Throughput (rows/s per side) | Peak RSS (`ru_maxrss`) |
|------------:|----------------:|---------------:|-----------------------------:|------------------------:|
| 10,000 | 0.57 MiB | 0.174 s | 57,481.7 | 28.96 MiB |
| 100,000 | 5.72 MiB | 1.494 s | 66,928.8 | 84.80 MiB |
| 1,000,000 | 57.18 MiB | 17.088 s | 58,520.6 | 624.22 MiB |

Key observations:

- **Linear scaling:** runtime stays near ~58k–67k rows/s per side (~115k–134k
  total rows/s across both sides) from 10k to 1M rows.
- **Memory slope:** from 100k to 1M rows, peak RSS increases by 539.42 MiB for
  900,000 additional rows — roughly **628 bytes per row** (~10.5x the raw CSV
  size of ~60 bytes/row).
- **Three O(N) structures contribute to peak RSS:**
  1. `source_records` (key string + normalized value tuple + dict hash table)
     peaks at the end of Pass 1.
  2. `seen_target_keys` (every unique target key string) grows through Pass 2
     while `source_records` shrinks via `pop()`.
  3. `matched_keys` (every matched key string, retained so a later duplicate
     target key can cancel an earlier match) also grows to O(N) during Pass 2.
- **Practical ceiling:** on a 4–8 GiB machine, Phase 1 handles 1M–5M narrow
  rows comfortably, but crosses a 512 MiB memory budget around ~750k rows and
  cannot process 10M–100M+ rows without spilling to disk.

## Phase 2 alternatives considered

To support 10M+ unsorted rows under a strict memory budget (e.g. <512 MiB RAM),
two standard out-of-core designs apply.

### Option A: External merge sort + lockstep merge-join

1. Stream each side into fixed-size in-memory buffers (e.g. 64–128 MiB of
   normalized `(key, values)` records), sort each buffer by canonical key, and
   spill sorted runs to temporary disk files.
2. Open a k-way merge iterator over the source runs and another over the target
   runs, advancing both streams in lockstep by canonical key.
3. Because equal keys are adjacent in a sorted stream, duplicate detection
   requires only O(1) state per key (counting consecutive occurrences).

### Option B: Hash-partitioned spill-to-disk (grace hash join)

1. Choose `P` disk partitions sized so each partition fits comfortably in RAM
   (e.g. `P = 64` or `256`).
2. Stream source and target once, routing each normalized record to partition
   `deterministic_hash(key) % P` using a stable hash (such as a truncated
   `blake2b` digest, never Python's per-process salted `hash()`).
3. Reconcile each partition `0..P-1` independently using the existing in-memory
   engine, releasing memory between partitions.
4. Merge per-partition discrepancies in canonical `(key, kind.value)` order.

### Comparison

| Dimension | External merge sort | Hash-partitioned spill-to-disk |
|---|---|---|
| **Memory bound** | Strict worst-case bound independent of key distribution | Bounded if partitions are balanced; skewed partitions need recursive re-partitioning |
| **Time complexity** | O(N log N) due to sorting runs and k-way merge | O(N) hashing + in-memory dict lookup per partition |
| **Disk I/O** | 1 write + 1 read of both datasets (more if multi-level merge needed) | 1 write + 1 read of both datasets (more only for skewed partitions) |
| **Duplicate-key handling** | O(1) memory: identical keys are adjacent in the merged stream | Reuses existing engine per partition; all copies of a key land in the same partition |
| **Deterministic output** | Naturally emitted in sorted `(key, kind)` order without a global post-sort | Requires sorting or k-way merging discrepancies across partitions (small when discrepancy rate is low) |
| **Resumable checkpoints** | Moderate: must persist run files and resume at key watermarks | Natural: persist completed partition IDs and summaries in a checkpoint manifest |
| **Parallelism** | Parallel run sorting; merge-join needs range partitioning to parallelize | Embarrassingly parallel across partitions `0..P-1` |

## Consequences

- **Phase 1 stays simple and honest:** the current in-memory engine is retained
  as the default fast path for datasets that fit in RAM, with its real 1M-row
  footprint (624.22 MiB RSS, 17.09 s) documented up front.
- **Zero-cost Phase 1 micro-optimization available if needed:** replacing
  `matched_keys: set[str]` with a counter + tracking only whether a key was
  already matched via a smaller flag or reusing `seen_target_keys` as a
  status map can reduce Pass 2 memory without changing the algorithm, though it
  does not change the O(N) asymptotic bound.
- **Clean Phase 2 extension boundary:** both out-of-core strategies consume the
  same `DatasetAdapter` iterators and produce the same
  `ReconciliationReport` contract. Hash partitioning is the strongest fit when
  partition-level resumable checkpoints and multi-core parallelism are priorities
  (with a fallback to external merge sort or recursive partitioning for skewed
  buckets), whereas external merge sort is the strongest fit when a strict
  worst-case memory bound and streaming sorted output are required.
