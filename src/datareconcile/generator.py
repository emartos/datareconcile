"""Reproducible synthetic datasets with known, injected discrepancies.

The generator models a fictional invoice migration: a *legacy* table
(``legacy_invoices``) is migrated into a *billing* table (``invoices``) whose
columns have different names. All data is synthetic and produced by a single
:class:`random.Random` seeded with the caller's seed, so the same parameters always
produce the same files.

A fraction of the rows is altered to inject discrepancies whose ground truth
is written to ``expected_discrepancies.json``:

* **Expected discrepancies** (the engine must report them): rows missing in
  the target, extra rows in the target, altered values, decimal drift beyond
  the tolerance, and duplicate keys on either side.
* **Tolerated differences** (the engine must *not* report them): decimal
  drift within the tolerance, padding whitespace, and alternative null
  spellings (``""`` vs ``NULL`` vs ``N/A``). The target CSV is also written with
  a UTF-8 byte order mark and the names include non-ASCII characters.

Each injection touches a distinct source row, so the ground truth stays
unambiguous.
"""

from __future__ import annotations

import csv
import json
import random
import sqlite3
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from enum import StrEnum
from pathlib import Path

from datareconcile.mapping import dump_mapping
from datareconcile.models import (
    ColumnMapping,
    ColumnType,
    Discrepancy,
    DiscrepancyKind,
    FieldDiff,
    NormalizationConfig,
    SchemaMapping,
    ToleranceRule,
)

__all__ = [
    "AMOUNT_TOLERANCE",
    "MANIFEST_FILE",
    "MANIFEST_VERSION",
    "MAPPING_FILE",
    "SOURCE_COLUMNS",
    "SOURCE_TABLE",
    "TARGET_COLUMNS",
    "TARGET_TABLE",
    "GenerationResult",
    "GeneratorError",
    "OutputFormat",
    "TolerancedKind",
    "build_mapping",
    "generate",
]

MANIFEST_VERSION = 1
MANIFEST_FILE = "expected_discrepancies.json"
MAPPING_FILE = "mapping.yaml"
SOURCE_TABLE = "legacy_invoices"
TARGET_TABLE = "invoices"
AMOUNT_TOLERANCE = Decimal("0.01")

_COLUMN_PAIRS: tuple[tuple[str, str, ColumnType, bool], ...] = (
    ("inv_id", "invoice_id", ColumnType.STRING, False),
    ("cust_name", "customer_name", ColumnType.STRING, False),
    ("amount", "total_amount", ColumnType.DECIMAL, False),
    ("currency", "currency_code", ColumnType.STRING, False),
    ("issued_on", "issue_date", ColumnType.DATE, False),
    ("paid", "is_paid", ColumnType.BOOLEAN, False),
    ("notes", "remarks", ColumnType.STRING, True),
)
SOURCE_COLUMNS = tuple(pair[0] for pair in _COLUMN_PAIRS)
TARGET_COLUMNS = tuple(pair[1] for pair in _COLUMN_PAIRS)
_RENAME = {pair[0]: pair[1] for pair in _COLUMN_PAIRS}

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
_NULL_VARIANTS = ("NULL", "N/A", "null")
_FIRST_ISSUE_DATE = date(2025, 1, 1)
_LARGE_DRIFT = Decimal("0.50")
_SMALL_DRIFT = Decimal("0.004")

type _Row = dict[str, str | None]


class GeneratorError(ValueError):
    """Raised for invalid generator parameters or an unusable output directory."""


class OutputFormat(StrEnum):
    """Storage format of the generated source and target datasets."""

    CSV = "csv"
    SQLITE = "sqlite"


class TolerancedKind(StrEnum):
    """Injected differences that a correct engine must not report."""

    DECIMAL_DRIFT_WITHIN_TOLERANCE = "DECIMAL_DRIFT_WITHIN_TOLERANCE"
    WHITESPACE_PADDING = "WHITESPACE_PADDING"
    NULL_TOKEN_VARIANT = "NULL_TOKEN_VARIANT"


# Injections that consume one distinct base row each, in a fixed order so the
# random draws (and therefore the output) are stable for a given seed.
_ROW_INJECTIONS: tuple[DiscrepancyKind | TolerancedKind, ...] = (
    DiscrepancyKind.MISSING_IN_TARGET,
    DiscrepancyKind.VALUE_MISMATCH,
    DiscrepancyKind.DUPLICATE_SOURCE_KEY,
    DiscrepancyKind.DUPLICATE_TARGET_KEY,
    TolerancedKind.DECIMAL_DRIFT_WITHIN_TOLERANCE,
    TolerancedKind.WHITESPACE_PADDING,
    TolerancedKind.NULL_TOKEN_VARIANT,
)


@dataclass(frozen=True, slots=True, kw_only=True)
class GenerationResult:
    """Paths and row counts of one generated dataset pair."""

    source_path: Path
    target_path: Path
    mapping_path: Path
    manifest_path: Path
    output_format: OutputFormat
    source_rows: int
    target_rows: int
    expected_discrepancies: int
    tolerated_differences: int


def build_mapping() -> SchemaMapping:
    """Return the schema mapping that matches the generated datasets."""
    return SchemaMapping(
        name="synthetic-legacy-invoices",
        source_key="inv_id",
        target_key="invoice_id",
        columns=tuple(
            ColumnMapping(source=src, target=dst, type=kind, nullable=nullable)
            for src, dst, kind, nullable in _COLUMN_PAIRS
        ),
        normalization=NormalizationConfig(null_tokens=("", "NULL", "null", "N/A")),
        tolerances=(ToleranceRule(column="total_amount", absolute=AMOUNT_TOLERANCE),),
    )


def _per_kind(rows: int, rate: float) -> int:
    if rate <= 0:
        return 0
    # Two decimal-drift injections share VALUE_MISMATCH, hence the +1 below.
    capacity = rows // (len(_ROW_INJECTIONS) + 1)
    return min(max(1, round(rows * rate)), capacity)


def _key(index: int) -> str:
    return f"INV-{index:06d}"


def _base_row(rng: random.Random, index: int) -> _Row:
    amount = Decimal(rng.randint(100, 2_500_000)) / 100
    return {
        "inv_id": _key(index),
        "cust_name": f"{rng.choice(_FIRST_NAMES)} {rng.choice(_LAST_NAMES)}",
        "amount": f"{amount:.2f}",
        "currency": rng.choice(_CURRENCIES),
        "issued_on": (_FIRST_ISSUE_DATE + timedelta(days=rng.randrange(365))).isoformat(),
        "paid": rng.choice(("true", "false")),
        "notes": rng.choice(_NOTES) if rng.random() < 0.2 else None,
    }


def _renamed(row: _Row) -> _Row:
    return {_RENAME[column]: value for column, value in row.items()}


def _drifted(amount: str, magnitude: Decimal, rng: random.Random) -> str:
    value = Decimal(amount)
    sign = -1 if rng.random() < 0.5 and value - magnitude > 0 else 1
    return format(value + sign * magnitude, "f")


@dataclass(slots=True)
class _Plan:
    source: list[_Row]
    target: list[_Row]
    expected: list[Discrepancy]
    tolerated: list[dict[str, object]]


def _build(rows: int, seed: int, rate: float) -> _Plan:
    rng = random.Random(seed)
    source = [_base_row(rng, index) for index in range(1, rows + 1)]
    target_by_key = {row["inv_id"]: _renamed(row) for row in source}
    per_kind = _per_kind(rows, rate)
    kinds = (*_ROW_INJECTIONS, "LARGE_DRIFT")
    chosen = rng.sample(range(rows), per_kind * len(kinds))
    expected: list[Discrepancy] = []
    tolerated: list[dict[str, object]] = []
    extra_source: list[_Row] = []
    extra_target: list[_Row] = []

    for slot, kind in enumerate(kinds):
        for index in chosen[slot * per_kind : (slot + 1) * per_kind]:
            row = source[index]
            key = str(row["inv_id"])
            target = target_by_key[key]
            if kind is DiscrepancyKind.MISSING_IN_TARGET:
                del target_by_key[key]
                expected.append(Discrepancy(kind=kind, key=key))
            elif kind is DiscrepancyKind.VALUE_MISMATCH:
                original = str(row["cust_name"])
                altered = original
                while altered == original:
                    altered = f"{rng.choice(_FIRST_NAMES)} {rng.choice(_LAST_NAMES)}"
                target["customer_name"] = altered
                diff = FieldDiff(
                    column="customer_name", source_value=original, target_value=altered
                )
                expected.append(Discrepancy(kind=kind, key=key, fields=(diff,)))
            elif kind == "LARGE_DRIFT":
                amount = str(row["amount"])
                target["total_amount"] = _drifted(amount, _LARGE_DRIFT, rng)
                diff = FieldDiff(
                    column="total_amount",
                    source_value=Decimal(amount),
                    target_value=Decimal(str(target["total_amount"])),
                )
                expected.append(
                    Discrepancy(kind=DiscrepancyKind.VALUE_MISMATCH, key=key, fields=(diff,))
                )
            elif kind is DiscrepancyKind.DUPLICATE_SOURCE_KEY:
                extra_source.append(dict(row))
                expected.append(Discrepancy(kind=kind, key=key))
            elif kind is DiscrepancyKind.DUPLICATE_TARGET_KEY:
                extra_target.append(dict(target))
                expected.append(Discrepancy(kind=kind, key=key))
            else:
                assert isinstance(kind, TolerancedKind)
                tolerated.append(_inject_tolerated(kind, row, target, rng))

    for offset in range(1, per_kind + 1):
        extra = _renamed(_base_row(rng, rows + offset))
        extra_target.append(extra)
        expected.append(
            Discrepancy(kind=DiscrepancyKind.EXTRA_IN_TARGET, key=str(extra["invoice_id"]))
        )

    for duplicate in extra_source:
        source.insert(rng.randrange(len(source) + 1), duplicate)
    target_rows = [*target_by_key.values(), *extra_target]
    rng.shuffle(target_rows)
    expected.sort(key=lambda d: (d.kind.value, d.key))
    tolerated.sort(key=lambda t: (str(t["kind"]), str(t["key"])))
    return _Plan(source=source, target=target_rows, expected=expected, tolerated=tolerated)


def _inject_tolerated(
    kind: TolerancedKind, row: _Row, target: _Row, rng: random.Random
) -> dict[str, object]:
    key = row["inv_id"]
    if kind is TolerancedKind.DECIMAL_DRIFT_WITHIN_TOLERANCE:
        column, source_value = "total_amount", row["amount"]
        target["total_amount"] = _drifted(str(source_value), _SMALL_DRIFT, rng)
    elif kind is TolerancedKind.WHITESPACE_PADDING:
        column, source_value = "customer_name", row["cust_name"]
        target["customer_name"] = f"  {source_value} "
    else:
        column, source_value = "remarks", None
        row["notes"] = None
        target["remarks"] = rng.choice(_NULL_VARIANTS)
    return {
        "kind": kind.value,
        "key": key,
        "column": column,
        "source_value": source_value,
        "target_value": target[column],
    }


def _write_csv(path: Path, columns: Sequence[str], rows: list[_Row], encoding: str) -> None:
    with path.open("w", encoding=encoding, newline="") as handle:
        writer = csv.writer(handle, lineterminator="\n")
        writer.writerow(columns)
        for row in rows:
            writer.writerow(["" if row[c] is None else row[c] for c in columns])


def _write_sqlite(path: Path, table: str, columns: Sequence[str], rows: list[_Row]) -> None:
    # Identifiers are module constants, never user input.
    column_sql = ", ".join(f'"{c}" TEXT' for c in columns)
    placeholders = ", ".join("?" for _ in columns)
    conn = sqlite3.connect(path)
    try:
        with conn:
            conn.execute(f'CREATE TABLE "{table}" ({column_sql})')
            conn.executemany(
                f'INSERT INTO "{table}" VALUES ({placeholders})',
                ([row[c] for c in columns] for row in rows),
            )
    finally:
        conn.close()


def generate(
    output_dir: Path,
    *,
    rows: int,
    seed: int,
    discrepancy_rate: float = 0.01,
    output_format: OutputFormat | str = OutputFormat.CSV,
    overwrite: bool = False,
) -> GenerationResult:
    """Write a source/target pair, its mapping and the ground-truth manifest.

    ``discrepancy_rate`` is the fraction of source rows used *per injection
    kind*; at least one row per kind is used when the rate is positive, as long
    as the dataset is large enough to keep every injection on a distinct row.
    Existing files are only replaced when ``overwrite`` is true.
    """
    if isinstance(rows, bool) or not isinstance(rows, int) or rows < 1:
        raise GeneratorError("rows must be a positive integer")
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise GeneratorError("seed must be an integer")
    if not 0 <= discrepancy_rate <= 1:
        raise GeneratorError("discrepancy_rate must be between 0 and 1")
    fmt = OutputFormat(output_format)
    suffix = "csv" if fmt is OutputFormat.CSV else "db"
    output_dir.mkdir(parents=True, exist_ok=True)
    paths = {
        "source": output_dir / f"source.{suffix}",
        "target": output_dir / f"target.{suffix}",
        "mapping": output_dir / MAPPING_FILE,
        "manifest": output_dir / MANIFEST_FILE,
    }
    existing = [p.name for p in paths.values() if p.exists()]
    if existing and not overwrite:
        raise GeneratorError(
            f"refusing to overwrite existing files in {output_dir}: {', '.join(existing)}"
        )
    for path in paths.values():
        path.unlink(missing_ok=True)

    plan = _build(rows, seed, discrepancy_rate)
    if fmt is OutputFormat.CSV:
        _write_csv(paths["source"], SOURCE_COLUMNS, plan.source, "utf-8")
        _write_csv(paths["target"], TARGET_COLUMNS, plan.target, "utf-8-sig")
        source_meta = {"encoding": "utf-8", "table": None}
        target_meta = {"encoding": "utf-8-sig", "table": None}
    else:
        _write_sqlite(paths["source"], SOURCE_TABLE, SOURCE_COLUMNS, plan.source)
        _write_sqlite(paths["target"], TARGET_TABLE, TARGET_COLUMNS, plan.target)
        source_meta = {"encoding": None, "table": SOURCE_TABLE}
        target_meta = {"encoding": None, "table": TARGET_TABLE}

    mapping = build_mapping()
    paths["mapping"].write_text(dump_mapping(mapping), encoding="utf-8")
    counts = {kind.value: 0 for kind in DiscrepancyKind}
    for discrepancy in plan.expected:
        counts[discrepancy.kind.value] += 1
    manifest = {
        "manifest_version": MANIFEST_VERSION,
        "generator": "datareconcile.generator:invoices",
        "seed": seed,
        "rows": rows,
        "discrepancy_rate": repr(discrepancy_rate),
        "format": fmt.value,
        "mapping": {"path": MAPPING_FILE, "name": mapping.name},
        "source": {"path": paths["source"].name, "rows": len(plan.source), **source_meta},
        "target": {"path": paths["target"].name, "rows": len(plan.target), **target_meta},
        "tolerances": {"total_amount": {"absolute": format(AMOUNT_TOLERANCE, "f")}},
        "expected_counts": counts,
        "expected_discrepancies": [d.to_dict() for d in plan.expected],
        "tolerated_differences": plan.tolerated,
    }
    paths["manifest"].write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return GenerationResult(
        source_path=paths["source"],
        target_path=paths["target"],
        mapping_path=paths["mapping"],
        manifest_path=paths["manifest"],
        output_format=fmt,
        source_rows=len(plan.source),
        target_rows=len(plan.target),
        expected_discrepancies=len(plan.expected),
        tolerated_differences=len(plan.tolerated),
    )
