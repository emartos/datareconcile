"""Reproducible benchmark for DataReconcile up to 1,000,000+ synthetic records.

Generates synthetic source and target datasets matching the canonical
datareconcile.generator invoice schema in streaming O(1) memory, then runs
datareconcile.engine.reconcile in an isolated worker subprocess so that
OS peak resident set size (ru_maxrss) reflects reconciliation alone without
contamination from data generation or earlier scales.

Usage examples::

    python benchmarks/bench_reconcile.py --rows 1000000
    python benchmarks/bench_reconcile.py --rows 10000 --rows 100000 --rows 1000000
    python benchmarks/bench_reconcile.py --rows 100000 --format sqlite --tracemalloc
"""

from __future__ import annotations

import argparse
import csv
import json
import os
import platform
import random
import resource
import sqlite3
import subprocess
import sys
import tempfile
import time
import tracemalloc
from dataclasses import asdict, dataclass
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Literal

from datareconcile.adapters import CsvAdapter, DatasetAdapter, SqliteAdapter
from datareconcile.engine import reconcile
from datareconcile.generator import (
    SOURCE_COLUMNS,
    SOURCE_TABLE,
    TARGET_COLUMNS,
    TARGET_TABLE,
    build_mapping,
)

OutputFormat = Literal["csv", "sqlite"]

_FIRST_NAMES = (
    "Ana", "Bruno", "Chloé", "Dmitri", "Elif", "François", "Greta", "Håkon", "Inés", "José",
    "Kalinda", "Łukasz", "Maëlle", "Nuño", "Oğuz", "Paula", "Quentin", "Renée", "Søren", "Tomás",
)  # fmt: skip
_LAST_NAMES = (
    "Álvarez", "Becker", "Çelik", "Dubois", "Eriksson", "Fernández", "García", "Høst",
    "Ibáñez", "Jansen", "Kowalski", "López", "Müller", "Novák", "Øster", "Peña", "Rossi",
    "Schäfer", "Weiß", "Zúñiga",
)  # fmt: skip
_CURRENCIES = ("EUR", "USD", "GBP", "CHF")
_NOTES = ("Paid by transfer", "Partial refund issued", "Customer requested copy", "Reissued")
_NULL_VARIANTS = ("", "NULL", "N/A")
_START_DATE = date(2025, 1, 1)


@dataclass(frozen=True, slots=True)
class ScaleResult:
    rows: int
    dataset_format: OutputFormat
    seed: int
    generate_seconds: float
    reconcile_seconds: float
    rows_per_second_per_side: float
    total_rows_per_second: float
    peak_rss_mib: float
    tracemalloc_peak_mib: float | None
    source_rows: int
    target_rows: int
    matched_rows: int
    discrepancy_count: int
    source_bytes: int
    target_bytes: int


def _ru_maxrss_mib() -> float:
    """Return process peak RSS in MiB (Linux reports KiB, macOS reports bytes)."""
    raw = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform == "darwin":
        return raw / (1024.0 * 1024.0)
    return raw / 1024.0


def _stream_generate_csv(
    source_path: Path,
    target_path: Path,
    *,
    rows: int,
    seed: int,
) -> None:
    """Stream-write synthetic source and target CSV files in O(1) memory.

    Injects deterministic discrepancies at fixed low rates (~0.5% total across
    missing, extra, value mismatches, and duplicates) plus tolerated differences
    (within-tolerance decimal drift, whitespace padding, null spelling variants).
    """
    rng = random.Random(seed)
    dates = [(_START_DATE + timedelta(days=d)).isoformat() for d in range(365)]
    n_first = len(_FIRST_NAMES)
    n_last = len(_LAST_NAMES)
    n_curr = len(_CURRENCIES)
    n_notes = len(_NOTES)

    with (
        source_path.open("w", encoding="utf-8", newline="") as src_fh,
        target_path.open("w", encoding="utf-8-sig", newline="") as tgt_fh,
    ):
        src_writer = csv.writer(src_fh, lineterminator="\n")
        tgt_writer = csv.writer(tgt_fh, lineterminator="\n")
        src_writer.writerow(SOURCE_COLUMNS)
        tgt_writer.writerow(TARGET_COLUMNS)

        for idx in range(1, rows + 1):
            key = f"INV-{idx:07d}"
            cust = f"{_FIRST_NAMES[rng.randrange(n_first)]} {_LAST_NAMES[rng.randrange(n_last)]}"
            cents = rng.randint(100, 2_500_000)
            amount_str = f"{cents // 100}.{cents % 100:02d}"
            curr = _CURRENCIES[rng.randrange(n_curr)]
            issued = dates[rng.randrange(365)]
            paid = "true" if rng.randrange(2) else "false"
            note = _NOTES[rng.randrange(n_notes)] if rng.randrange(5) == 0 else ""

            src_row = (key, cust, amount_str, curr, issued, paid, note)
            src_writer.writerow(src_row)

            # Deterministic low-rate injections via modular buckets (every 1000 rows).
            bucket = idx % 1000
            if bucket == 1:
                # MISSING_IN_TARGET
                continue
            if bucket == 2:
                # VALUE_MISMATCH (large decimal drift beyond 0.01 tolerance)
                drifted = f"{(Decimal(amount_str) + Decimal('0.50')):.2f}"
                tgt_writer.writerow((key, cust, drifted, curr, issued, paid, note))
            elif bucket == 3:
                # VALUE_MISMATCH (altered customer name)
                tgt_writer.writerow((key, f"{cust} Alt", amount_str, curr, issued, paid, note))
            elif bucket == 4:
                # DUPLICATE_SOURCE_KEY
                src_writer.writerow(src_row)
                tgt_writer.writerow(src_row)
            elif bucket == 5:
                # DUPLICATE_TARGET_KEY
                tgt_writer.writerow(src_row)
                tgt_writer.writerow(src_row)
            elif bucket == 6:
                # Tolerated: decimal drift within 0.01 tolerance
                drifted_ok = format(Decimal(amount_str) + Decimal("0.004"), "f")
                tgt_writer.writerow((key, f"  {cust} ", drifted_ok, curr, issued, paid, note))
            elif bucket == 7 and note == "":
                # Tolerated: alternate null token
                tgt_writer.writerow(
                    (key, cust, amount_str, curr, issued, paid, _NULL_VARIANTS[idx % 3])
                )
            else:
                tgt_writer.writerow(src_row)

        # EXTRA_IN_TARGET (~0.1% of rows)
        extra_count = max(1, rows // 1000)
        for offset in range(1, extra_count + 1):
            key = f"INV-{rows + offset:07d}"
            tgt_writer.writerow((key, "Ana Álvarez", "99.99", "EUR", dates[0], "true", ""))


def _stream_generate_sqlite(
    source_path: Path,
    target_path: Path,
    *,
    rows: int,
    seed: int,
) -> None:
    """Stream-write synthetic source and target SQLite databases in bounded batches."""
    rng = random.Random(seed)
    dates = [(_START_DATE + timedelta(days=d)).isoformat() for d in range(365)]
    n_first = len(_FIRST_NAMES)
    n_last = len(_LAST_NAMES)
    n_curr = len(_CURRENCIES)
    n_notes = len(_NOTES)

    src_cols_sql = ", ".join(f'"{c}" TEXT' for c in SOURCE_COLUMNS)
    tgt_cols_sql = ", ".join(f'"{c}" TEXT' for c in TARGET_COLUMNS)
    placeholders = ", ".join("?" for _ in SOURCE_COLUMNS)

    src_conn = sqlite3.connect(source_path)
    tgt_conn = sqlite3.connect(target_path)
    try:
        src_conn.execute("PRAGMA synchronous = OFF")
        src_conn.execute("PRAGMA journal_mode = MEMORY")
        tgt_conn.execute("PRAGMA synchronous = OFF")
        tgt_conn.execute("PRAGMA journal_mode = MEMORY")
        src_conn.execute(f'CREATE TABLE "{SOURCE_TABLE}" ({src_cols_sql})')
        tgt_conn.execute(f'CREATE TABLE "{TARGET_TABLE}" ({tgt_cols_sql})')

        batch_size = 10_000
        src_batch: list[tuple[str | None, ...]] = []
        tgt_batch: list[tuple[str | None, ...]] = []

        for idx in range(1, rows + 1):
            key = f"INV-{idx:07d}"
            cust = f"{_FIRST_NAMES[rng.randrange(n_first)]} {_LAST_NAMES[rng.randrange(n_last)]}"
            cents = rng.randint(100, 2_500_000)
            amount_str = f"{cents // 100}.{cents % 100:02d}"
            curr = _CURRENCIES[rng.randrange(n_curr)]
            issued = dates[rng.randrange(365)]
            paid = "true" if rng.randrange(2) else "false"
            note: str | None = _NOTES[rng.randrange(n_notes)] if rng.randrange(5) == 0 else None

            src_row = (key, cust, amount_str, curr, issued, paid, note)
            src_batch.append(src_row)

            bucket = idx % 1000
            if bucket == 1:
                pass
            elif bucket == 2:
                drifted = f"{(Decimal(amount_str) + Decimal('0.50')):.2f}"
                tgt_batch.append((key, cust, drifted, curr, issued, paid, note))
            elif bucket == 3:
                tgt_batch.append((key, f"{cust} Alt", amount_str, curr, issued, paid, note))
            elif bucket == 4:
                src_batch.append(src_row)
                tgt_batch.append(src_row)
            elif bucket == 5:
                tgt_batch.append(src_row)
                tgt_batch.append(src_row)
            elif bucket == 6:
                drifted_ok = format(Decimal(amount_str) + Decimal("0.004"), "f")
                tgt_batch.append((key, f"  {cust} ", drifted_ok, curr, issued, paid, note))
            else:
                tgt_batch.append(src_row)

            if len(src_batch) >= batch_size:
                src_conn.executemany(
                    f'INSERT INTO "{SOURCE_TABLE}" VALUES ({placeholders})', src_batch
                )
                tgt_conn.executemany(
                    f'INSERT INTO "{TARGET_TABLE}" VALUES ({placeholders})', tgt_batch
                )
                src_batch.clear()
                tgt_batch.clear()

        extra_count = max(1, rows // 1000)
        for offset in range(1, extra_count + 1):
            key = f"INV-{rows + offset:07d}"
            tgt_batch.append((key, "Ana Álvarez", "99.99", "EUR", dates[0], "true", None))

        if src_batch:
            src_conn.executemany(f'INSERT INTO "{SOURCE_TABLE}" VALUES ({placeholders})', src_batch)
        if tgt_batch:
            tgt_conn.executemany(f'INSERT INTO "{TARGET_TABLE}" VALUES ({placeholders})', tgt_batch)
        src_conn.commit()
        tgt_conn.commit()
    finally:
        src_conn.close()
        tgt_conn.close()


def _run_worker(
    source_path: Path,
    target_path: Path,
    dataset_format: OutputFormat,
    enable_tracemalloc: bool,
) -> dict[str, object]:
    """Execute reconciliation inside an isolated subprocess and report timing + RAM."""
    mapping = build_mapping()
    if enable_tracemalloc:
        tracemalloc.start()

    src_adapter: DatasetAdapter
    tgt_adapter: DatasetAdapter
    if dataset_format == "csv":
        src_adapter = CsvAdapter(source_path)
        tgt_adapter = CsvAdapter(target_path)
    else:
        src_adapter = SqliteAdapter(source_path, table=SOURCE_TABLE)
        tgt_adapter = SqliteAdapter(target_path, table=TARGET_TABLE)

    t0 = time.perf_counter()
    with src_adapter, tgt_adapter:
        report = reconcile(src_adapter, tgt_adapter, mapping)
    elapsed = time.perf_counter() - t0

    tm_peak_mib: float | None = None
    if enable_tracemalloc:
        _, peak_bytes = tracemalloc.get_traced_memory()
        tracemalloc.stop()
        tm_peak_mib = peak_bytes / (1024.0 * 1024.0)

    return {
        "reconcile_seconds": elapsed,
        "peak_rss_mib": _ru_maxrss_mib(),
        "tracemalloc_peak_mib": tm_peak_mib,
        "source_rows": report.summary.source_rows,
        "target_rows": report.summary.target_rows,
        "matched_rows": report.summary.matched_rows,
        "discrepancy_count": report.summary.discrepancy_count,
    }


def _benchmark_scale(
    *,
    rows: int,
    seed: int,
    dataset_format: OutputFormat,
    enable_tracemalloc: bool,
    work_dir: Path,
) -> ScaleResult:
    suffix = "csv" if dataset_format == "csv" else "db"
    source_path = work_dir / f"source_{rows}.{suffix}"
    target_path = work_dir / f"target_{rows}.{suffix}"

    t_gen0 = time.perf_counter()
    if dataset_format == "csv":
        _stream_generate_csv(source_path, target_path, rows=rows, seed=seed)
    else:
        _stream_generate_sqlite(source_path, target_path, rows=rows, seed=seed)
    gen_seconds = time.perf_counter() - t_gen0

    source_bytes = source_path.stat().st_size
    target_bytes = target_path.stat().st_size

    cmd = [
        sys.executable,
        str(Path(__file__).resolve()),
        "--worker",
        "--worker-source",
        str(source_path),
        "--worker-target",
        str(target_path),
        "--format",
        dataset_format,
    ]
    if enable_tracemalloc:
        cmd.append("--tracemalloc")

    proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
    worker_data = json.loads(proc.stdout)

    reconcile_seconds = float(worker_data["reconcile_seconds"])
    source_rows = int(worker_data["source_rows"])
    target_rows = int(worker_data["target_rows"])
    total_rows = source_rows + target_rows

    return ScaleResult(
        rows=rows,
        dataset_format=dataset_format,
        seed=seed,
        generate_seconds=round(gen_seconds, 3),
        reconcile_seconds=round(reconcile_seconds, 3),
        rows_per_second_per_side=round(rows / reconcile_seconds, 1),
        total_rows_per_second=round(total_rows / reconcile_seconds, 1),
        peak_rss_mib=round(float(worker_data["peak_rss_mib"]), 2),
        tracemalloc_peak_mib=(
            round(float(worker_data["tracemalloc_peak_mib"]), 2)
            if worker_data["tracemalloc_peak_mib"] is not None
            else None
        ),
        source_rows=source_rows,
        target_rows=target_rows,
        matched_rows=int(worker_data["matched_rows"]),
        discrepancy_count=int(worker_data["discrepancy_count"]),
        source_bytes=source_bytes,
        target_bytes=target_bytes,
    )


def _system_info() -> dict[str, object]:
    cpu_model = platform.processor() or "unknown"
    cpuinfo = Path("/proc/cpuinfo")
    if cpuinfo.exists():
        for line in cpuinfo.read_text(encoding="utf-8", errors="ignore").splitlines():
            if line.lower().startswith("model name"):
                _, _, value = line.partition(":")
                cpu_model = value.strip()
                break
    return {
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "cpu_model": cpu_model,
    }


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Reproducible synthetic benchmark for DataReconcile."
    )
    parser.add_argument(
        "--rows",
        type=int,
        action="append",
        help="Number of base rows per side (repeatable; default: 1000000).",
    )
    parser.add_argument("--seed", type=int, default=42, help="PRNG seed (default: 42).")
    parser.add_argument(
        "--format",
        choices=("csv", "sqlite"),
        default="csv",
        help="Dataset format (default: csv).",
    )
    parser.add_argument(
        "--tracemalloc",
        action="store_true",
        help="Also measure Python heap peak via tracemalloc (adds runtime overhead).",
    )
    parser.add_argument(
        "--output-json",
        type=Path,
        default=None,
        help="Optional path to write structured JSON results.",
    )
    parser.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument("--worker-source", type=Path, default=None, help=argparse.SUPPRESS)
    parser.add_argument("--worker-target", type=Path, default=None, help=argparse.SUPPRESS)
    return parser.parse_args(argv)


def _print_table(results: list[ScaleResult], sys_info: dict[str, object]) -> None:
    print(
        f"DataReconcile benchmark | Python {sys_info['python_version']} | "
        f"{sys_info['cpu_model']} ({sys_info['cpu_count']} vCPUs) | {sys_info['platform']}"
    )
    header = (
        f"{'Rows/side':>10}  {'Format':<6}  {'Gen (s)':>8}  {'Rec (s)':>8}  "
        f"{'Rows/s (1x)':>12}  {'Peak RSS (MiB)':>14}  {'Matched':>10}  {'Disc':>6}"
    )
    if any(r.tracemalloc_peak_mib is not None for r in results):
        header += f"  {'Tracemalloc (MiB)':>17}"
    print(header)
    print("-" * len(header))
    for r in results:
        line = (
            f"{r.rows:>10,}  {r.dataset_format:<6}  {r.generate_seconds:>8.3f}  "
            f"{r.reconcile_seconds:>8.3f}  {r.rows_per_second_per_side:>12,.1f}  "
            f"{r.peak_rss_mib:>14.2f}  {r.matched_rows:>10,}  {r.discrepancy_count:>6,}"
        )
        if r.tracemalloc_peak_mib is not None:
            line += f"  {r.tracemalloc_peak_mib:>17.2f}"
        print(line)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    fmt: OutputFormat = args.format

    if args.worker:
        assert args.worker_source is not None and args.worker_target is not None
        payload = _run_worker(args.worker_source, args.worker_target, fmt, args.tracemalloc)
        print(json.dumps(payload))
        return 0

    scales = args.rows if args.rows else [1_000_000]
    if any(n < 1 for n in scales):
        raise SystemExit("--rows must be a positive integer")

    sys_info = _system_info()
    results: list[ScaleResult] = []

    with tempfile.TemporaryDirectory(prefix="datareconcile-bench-") as tmp:
        work_dir = Path(tmp)
        for rows in scales:
            res = _benchmark_scale(
                rows=rows,
                seed=args.seed,
                dataset_format=fmt,
                enable_tracemalloc=args.tracemalloc,
                work_dir=work_dir,
            )
            results.append(res)

    _print_table(results, sys_info)

    if args.output_json is not None:
        args.output_json.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "system": sys_info,
            "results": [asdict(r) for r in results],
        }
        args.output_json.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
