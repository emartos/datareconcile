"""Core reconciliation engine for heterogeneous source and target datasets.

The engine compares a source :class:`~datareconcile.adapters.DatasetAdapter`
against a target adapter using a declarative
:class:`~datareconcile.models.SchemaMapping`:

1. Both adapters' headers are validated against the mapped columns up front.
2. The source is streamed once, normalizing only the mapped columns and storing
   each unique key's normalized field values as a compact tuple.
3. The target is streamed once without buffering target rows: each record is
   normalized and compared immediately against its source counterpart using
   exact :class:`decimal.Decimal` tolerances.
4. All discrepancies (missing, extra, value mismatches with per-field diffs,
   and duplicate keys on either side) are assembled into a deterministic
   :class:`~datareconcile.models.ReconciliationReport`.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from datareconcile.adapters.base import DatasetAdapter, Row
from datareconcile.models import (
    ColumnMapping,
    Discrepancy,
    DiscrepancyKind,
    FieldDiff,
    ReconciliationReport,
    ScalarValue,
    SchemaMapping,
    ToleranceRule,
)
from datareconcile.normalization import NormalizationError, ValueNormalizer

__all__ = [
    "ReconciliationError",
    "reconcile",
]


class ReconciliationError(Exception):
    """Raised when datasets cannot be reconciled against the given mapping."""


def _validate_columns(adapter: DatasetAdapter, required: Sequence[str], *, side: str) -> None:
    present = set(adapter.columns)
    missing = [col for col in required if col not in present]
    if missing:
        cols = ", ".join(missing)
        raise ReconciliationError(
            f"{side} dataset {adapter.source_name!r} is missing mapped column(s): {cols}"
        )


def _format_key(value: ScalarValue) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, Decimal):
        return format(value, "f")
    assert value is not None
    return str(value)


def _within_tolerance(
    source_value: ScalarValue,
    target_value: ScalarValue,
    rule: ToleranceRule | None,
) -> bool:
    if source_value is None and target_value is None:
        return True
    if source_value is None or target_value is None:
        return False
    if source_value == target_value and type(source_value) is type(target_value):
        return True
    if rule is None:
        return False
    if isinstance(source_value, bool) or isinstance(target_value, bool):
        return False
    if not isinstance(source_value, int | Decimal) or not isinstance(target_value, int | Decimal):
        return False

    source_dec = Decimal(source_value)
    target_dec = Decimal(target_value)
    abs_diff = abs(source_dec - target_dec)
    if rule.absolute is not None and abs_diff <= rule.absolute:
        return True
    if rule.relative is not None:
        scale = max(abs(source_dec), abs(target_dec))
        if abs_diff <= rule.relative * scale:
            return True
    return False


def _extract_key(
    row: Row,
    column_name: str,
    key_mapping: ColumnMapping,
    normalizer: ValueNormalizer,
    *,
    dataset_name: str,
    row_number: int,
) -> str:
    try:
        normalized = normalizer.normalize(
            row[column_name],
            key_mapping.type,
            nullable=False,
            column_name=column_name,
        )
    except NormalizationError as exc:
        raise ReconciliationError(f"{dataset_name} row {row_number}: invalid key: {exc}") from exc
    return _format_key(normalized)


def _extract_values(
    row: Row,
    columns: tuple[ColumnMapping, ...],
    *,
    use_source_names: bool,
    normalizer: ValueNormalizer,
    dataset_name: str,
    row_number: int,
) -> tuple[ScalarValue, ...]:
    values: list[ScalarValue] = []
    for col in columns:
        col_name = col.source if use_source_names else col.target
        try:
            values.append(
                normalizer.normalize(
                    row[col_name],
                    col.type,
                    nullable=col.nullable,
                    column_name=col_name,
                )
            )
        except NormalizationError as exc:
            raise ReconciliationError(f"{dataset_name} row {row_number}: {exc}") from exc
    return tuple(values)


def _diff_records(
    source_values: tuple[ScalarValue, ...],
    target_values: tuple[ScalarValue, ...],
    columns: tuple[ColumnMapping, ...],
    tolerances: tuple[ToleranceRule | None, ...],
) -> tuple[FieldDiff, ...]:
    diffs: list[FieldDiff] = []
    for col, src_val, tgt_val, rule in zip(
        columns, source_values, target_values, tolerances, strict=True
    ):
        if not _within_tolerance(src_val, tgt_val, rule):
            diffs.append(
                FieldDiff(
                    column=col.target,
                    source_value=src_val,
                    target_value=tgt_val,
                )
            )
    return tuple(diffs)


def reconcile(
    source: DatasetAdapter,
    target: DatasetAdapter,
    mapping: SchemaMapping,
) -> ReconciliationReport:
    """Reconcile ``source`` against ``target`` according to ``mapping``.

    Returns a deterministic :class:`ReconciliationReport` whose discrepancies
    are sorted by ``(key, kind)``.
    """
    _validate_columns(source, [c.source for c in mapping.columns], side="source")
    _validate_columns(target, [c.target for c in mapping.columns], side="target")

    normalizer = ValueNormalizer(mapping.normalization)
    key_mapping = mapping.key_mapping
    compare_columns = tuple(c for c in mapping.columns if c.source != mapping.source_key)
    tolerances = tuple(mapping.tolerance_for(c.target) for c in compare_columns)

    source_records: dict[str, tuple[ScalarValue, ...]] = {}
    duplicate_source_keys: set[str] = set()
    source_rows = 0

    for row_number, row in enumerate(source, start=1):
        source_rows += 1
        key = _extract_key(
            row,
            key_mapping.source,
            key_mapping,
            normalizer,
            dataset_name=source.source_name,
            row_number=row_number,
        )
        values = _extract_values(
            row,
            compare_columns,
            use_source_names=True,
            normalizer=normalizer,
            dataset_name=source.source_name,
            row_number=row_number,
        )
        if key in duplicate_source_keys:
            continue
        if key in source_records:
            del source_records[key]
            duplicate_source_keys.add(key)
            continue
        source_records[key] = values

    seen_target_keys: set[str] = set()
    duplicate_target_keys: set[str] = set()
    matched_keys: set[str] = set()
    mismatches: dict[str, tuple[FieldDiff, ...]] = {}
    extra_target_keys: set[str] = set()
    target_rows = 0

    for row_number, row in enumerate(target, start=1):
        target_rows += 1
        key = _extract_key(
            row,
            key_mapping.target,
            key_mapping,
            normalizer,
            dataset_name=target.source_name,
            row_number=row_number,
        )
        target_values = _extract_values(
            row,
            compare_columns,
            use_source_names=False,
            normalizer=normalizer,
            dataset_name=target.source_name,
            row_number=row_number,
        )
        if key in seen_target_keys:
            duplicate_target_keys.add(key)
            matched_keys.discard(key)
            mismatches.pop(key, None)
            continue
        seen_target_keys.add(key)

        if key in duplicate_source_keys:
            continue

        source_values = source_records.pop(key, None)
        if source_values is None:
            extra_target_keys.add(key)
            continue

        diffs = _diff_records(source_values, target_values, compare_columns, tolerances)
        if diffs:
            mismatches[key] = diffs
        else:
            matched_keys.add(key)

    discrepancies: list[Discrepancy] = []
    for key in source_records:
        discrepancies.append(Discrepancy(kind=DiscrepancyKind.MISSING_IN_TARGET, key=key))
    for key in duplicate_source_keys:
        discrepancies.append(Discrepancy(kind=DiscrepancyKind.DUPLICATE_SOURCE_KEY, key=key))
        if key not in seen_target_keys:
            discrepancies.append(Discrepancy(kind=DiscrepancyKind.MISSING_IN_TARGET, key=key))
    for key in duplicate_target_keys:
        discrepancies.append(Discrepancy(kind=DiscrepancyKind.DUPLICATE_TARGET_KEY, key=key))
    for key in extra_target_keys:
        discrepancies.append(Discrepancy(kind=DiscrepancyKind.EXTRA_IN_TARGET, key=key))
    for key, diffs in mismatches.items():
        discrepancies.append(
            Discrepancy(kind=DiscrepancyKind.VALUE_MISMATCH, key=key, fields=diffs)
        )

    return ReconciliationReport.build(
        mapping_name=mapping.name,
        discrepancies=discrepancies,
        source_rows=source_rows,
        target_rows=target_rows,
        matched_rows=len(matched_keys),
    )
