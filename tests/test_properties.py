"""Property-based tests using Hypothesis to verify core reconciliation invariants.

Invariants checked:
- Determinism and row-order permutation invariance (same report regardless of input order).
- Source/target symmetry (swapping sides mirrors discrepancy kinds and field diffs).
- Count conservation (summary counts and key partitions always balance).
- Exact Decimal tolerance algebra (reflexivity, symmetry, boundaries, zero handling, monotonicity).
- Type normalization idempotence across all supported column types and configs.
"""

from __future__ import annotations

import random
from collections import Counter
from collections.abc import Iterator
from datetime import UTC, date, datetime
from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from datareconcile.adapters.base import DatasetAdapter, RawValue, Row
from datareconcile.engine import _within_tolerance, reconcile
from datareconcile.models import (
    ColumnMapping,
    ColumnType,
    Discrepancy,
    DiscrepancyKind,
    FieldDiff,
    NormalizationConfig,
    ScalarValue,
    SchemaMapping,
    ToleranceRule,
)
from datareconcile.normalization import ValueNormalizer
from datareconcile.reports import render_html, render_json, render_text


class _ListAdapter(DatasetAdapter):
    """Minimal in-memory adapter backed by a list of row dicts."""

    def __init__(self, name: str, columns: tuple[str, ...], rows: list[Row]) -> None:
        self._name = name
        self._columns = columns
        self._rows = rows

    @property
    def columns(self) -> tuple[str, ...]:
        return self._columns

    @property
    def source_name(self) -> str:
        return self._name

    def __iter__(self) -> Iterator[Row]:
        yield from self._rows

    def close(self) -> None:
        return None


_SOURCE_COLS = ("s_id", "s_name", "s_amount", "s_active", "s_note")
_TARGET_COLS = ("t_id", "t_name", "t_amount", "t_active", "t_note")

_SAFE_KEYS = st.integers(min_value=1, max_value=20).map(lambda n: f"K{n:03d}")
_SAFE_NAMES = st.text(
    alphabet=st.characters(
        categories=("L", "N", "Zs"),
        min_codepoint=32,
        max_codepoint=0x024F,
    ),
    min_size=1,
    max_size=12,
).filter(lambda s: s.strip() not in ("", "NULL", "null", "N/A"))
_SAFE_AMOUNTS = st.decimals(
    min_value=Decimal("-10000.00"),
    max_value=Decimal("10000.00"),
    places=2,
    allow_nan=False,
    allow_infinity=False,
).map(str)
_SAFE_BOOLS = st.sampled_from(["true", "false", "1", "0", "yes", "no"])
_SAFE_NOTES = st.one_of(
    st.none(),
    st.sampled_from(["", "NULL", "N/A", "alpha", "beta", "gamma"]),
)


def _source_row_strategy(keys: st.SearchStrategy[str] = _SAFE_KEYS) -> st.SearchStrategy[Row]:
    return st.fixed_dictionaries(
        {
            "s_id": keys,
            "s_name": _SAFE_NAMES,
            "s_amount": _SAFE_AMOUNTS,
            "s_active": _SAFE_BOOLS,
            "s_note": _SAFE_NOTES,
        }
    )


def _target_row_strategy(keys: st.SearchStrategy[str] = _SAFE_KEYS) -> st.SearchStrategy[Row]:
    return st.fixed_dictionaries(
        {
            "t_id": keys,
            "t_name": _SAFE_NAMES,
            "t_amount": _SAFE_AMOUNTS,
            "t_active": _SAFE_BOOLS,
            "t_note": _SAFE_NOTES,
        }
    )


def _make_mapping(
    *,
    abs_tol: Decimal | None = Decimal("0.05"),
    rel_tol: Decimal | None = None,
    swapped: bool = False,
) -> SchemaMapping:
    if not swapped:
        cols = (
            ColumnMapping(source="s_id", target="t_id", type=ColumnType.STRING, nullable=False),
            ColumnMapping(source="s_name", target="t_name", type=ColumnType.STRING, nullable=False),
            ColumnMapping(
                source="s_amount", target="t_amount", type=ColumnType.DECIMAL, nullable=False
            ),
            ColumnMapping(
                source="s_active", target="t_active", type=ColumnType.BOOLEAN, nullable=False
            ),
            ColumnMapping(source="s_note", target="t_note", type=ColumnType.STRING, nullable=True),
        )
        tol_col = "t_amount"
        src_key, tgt_key = "s_id", "t_id"
    else:
        cols = (
            ColumnMapping(source="t_id", target="s_id", type=ColumnType.STRING, nullable=False),
            ColumnMapping(source="t_name", target="s_name", type=ColumnType.STRING, nullable=False),
            ColumnMapping(
                source="t_amount", target="s_amount", type=ColumnType.DECIMAL, nullable=False
            ),
            ColumnMapping(
                source="t_active", target="s_active", type=ColumnType.BOOLEAN, nullable=False
            ),
            ColumnMapping(source="t_note", target="s_note", type=ColumnType.STRING, nullable=True),
        )
        tol_col = "s_amount"
        src_key, tgt_key = "t_id", "s_id"

    tolerances: tuple[ToleranceRule, ...] = ()
    if abs_tol is not None or rel_tol is not None:
        tolerances = (ToleranceRule(column=tol_col, absolute=abs_tol, relative=rel_tol),)

    return SchemaMapping(
        name="prop-test",
        source_key=src_key,
        target_key=tgt_key,
        columns=cols,
        normalization=NormalizationConfig(
            trim_strings=True,
            casefold_strings=False,
            null_tokens=("", "NULL", "null", "N/A"),
            decimal_places=2,
            assume_timezone="UTC",
        ),
        tolerances=tolerances,
    )


_MIRROR_KIND: dict[DiscrepancyKind, DiscrepancyKind] = {
    DiscrepancyKind.MISSING_IN_TARGET: DiscrepancyKind.EXTRA_IN_TARGET,
    DiscrepancyKind.EXTRA_IN_TARGET: DiscrepancyKind.MISSING_IN_TARGET,
    DiscrepancyKind.DUPLICATE_SOURCE_KEY: DiscrepancyKind.DUPLICATE_TARGET_KEY,
    DiscrepancyKind.DUPLICATE_TARGET_KEY: DiscrepancyKind.DUPLICATE_SOURCE_KEY,
    DiscrepancyKind.VALUE_MISMATCH: DiscrepancyKind.VALUE_MISMATCH,
}

_TARGET_TO_SOURCE_COL: dict[str, str] = {
    "t_name": "s_name",
    "t_amount": "s_amount",
    "t_active": "s_active",
    "t_note": "s_note",
}


class TestDeterminismAndPermutationInvariance:
    @settings(max_examples=60, deadline=None)
    @given(
        source_rows=st.lists(_source_row_strategy(), max_size=25),
        target_rows=st.lists(_target_row_strategy(), max_size=25),
        seed=st.integers(min_value=0, max_value=10_000),
    )
    def test_row_order_permutation_does_not_change_report_or_renders(
        self,
        source_rows: list[Row],
        target_rows: list[Row],
        seed: int,
    ) -> None:
        mapping = _make_mapping()
        rng = random.Random(seed)
        shuffled_source = list(source_rows)
        shuffled_target = list(target_rows)
        rng.shuffle(shuffled_source)
        rng.shuffle(shuffled_target)

        report_a = reconcile(
            _ListAdapter("src", _SOURCE_COLS, source_rows),
            _ListAdapter("tgt", _TARGET_COLS, target_rows),
            mapping,
        )
        report_b = reconcile(
            _ListAdapter("src", _SOURCE_COLS, shuffled_source),
            _ListAdapter("tgt", _TARGET_COLS, shuffled_target),
            mapping,
        )

        assert report_a == report_b
        assert render_json(report_a) == render_json(report_b)
        assert render_html(report_a) == render_html(report_b)
        assert render_text(report_a) == render_text(report_b)


class TestSymmetry:
    @settings(max_examples=75, deadline=None)
    @given(
        source_rows=st.lists(_source_row_strategy(), max_size=25),
        target_rows=st.lists(_target_row_strategy(), max_size=25),
        abs_tol=st.one_of(
            st.none(),
            st.decimals(min_value=Decimal("0"), max_value=Decimal("5.00"), places=2),
        ),
        rel_tol=st.one_of(
            st.none(),
            st.decimals(min_value=Decimal("0"), max_value=Decimal("0.25"), places=2),
        ),
    )
    def test_swapping_source_and_target_mirrors_report(
        self,
        source_rows: list[Row],
        target_rows: list[Row],
        abs_tol: Decimal | None,
        rel_tol: Decimal | None,
    ) -> None:
        forward_mapping = _make_mapping(abs_tol=abs_tol, rel_tol=rel_tol, swapped=False)
        reverse_mapping = _make_mapping(abs_tol=abs_tol, rel_tol=rel_tol, swapped=True)

        forward = reconcile(
            _ListAdapter("src", _SOURCE_COLS, source_rows),
            _ListAdapter("tgt", _TARGET_COLS, target_rows),
            forward_mapping,
        )
        reverse = reconcile(
            _ListAdapter("tgt", _TARGET_COLS, target_rows),
            _ListAdapter("src", _SOURCE_COLS, source_rows),
            reverse_mapping,
        )

        assert reverse.summary.source_rows == forward.summary.target_rows
        assert reverse.summary.target_rows == forward.summary.source_rows
        assert reverse.summary.matched_rows == forward.summary.matched_rows
        assert reverse.summary.discrepancy_count == forward.summary.discrepancy_count

        expected_mirrored: list[Discrepancy] = []
        for disc in forward.discrepancies:
            mirrored_fields = tuple(
                FieldDiff(
                    column=_TARGET_TO_SOURCE_COL[diff.column],
                    source_value=diff.target_value,
                    target_value=diff.source_value,
                )
                for diff in disc.fields
            )
            expected_mirrored.append(
                Discrepancy(
                    kind=_MIRROR_KIND[disc.kind],
                    key=disc.key,
                    fields=mirrored_fields,
                )
            )
        expected_mirrored.sort(key=lambda d: (d.key, d.kind.value))
        assert list(reverse.discrepancies) == expected_mirrored


class TestCountConservation:
    @settings(max_examples=75, deadline=None)
    @given(
        source_rows=st.lists(_source_row_strategy(), max_size=30),
        target_rows=st.lists(_target_row_strategy(), max_size=30),
    )
    def test_general_count_and_key_partition_conservation(
        self,
        source_rows: list[Row],
        target_rows: list[Row],
    ) -> None:
        mapping = _make_mapping()
        report = reconcile(
            _ListAdapter("src", _SOURCE_COLS, source_rows),
            _ListAdapter("tgt", _TARGET_COLS, target_rows),
            mapping,
        )

        assert report.summary.source_rows == len(source_rows)
        assert report.summary.target_rows == len(target_rows)
        assert report.summary.discrepancy_count == len(report.discrepancies)
        assert (
            sum(report.summary.count_for(kind) for kind in DiscrepancyKind)
            == report.summary.discrepancy_count
        )

        src_counts = Counter(str(r["s_id"]).strip() for r in source_rows)
        tgt_counts = Counter(str(r["t_id"]).strip() for r in target_rows)

        src_unique = {k for k, c in src_counts.items() if c == 1}
        src_dups = {k for k, c in src_counts.items() if c > 1}
        tgt_unique = {k for k, c in tgt_counts.items() if c == 1}
        tgt_dups = {k for k, c in tgt_counts.items() if c > 1}

        by_kind_keys: dict[DiscrepancyKind, set[str]] = {kind: set() for kind in DiscrepancyKind}
        for disc in report.discrepancies:
            by_kind_keys[disc.kind].add(disc.key)

        assert by_kind_keys[DiscrepancyKind.DUPLICATE_SOURCE_KEY] == src_dups
        assert by_kind_keys[DiscrepancyKind.DUPLICATE_TARGET_KEY] == tgt_dups
        assert by_kind_keys[DiscrepancyKind.MISSING_IN_TARGET] == (
            (src_unique | src_dups) - (tgt_unique | tgt_dups)
        )
        assert by_kind_keys[DiscrepancyKind.EXTRA_IN_TARGET] == (
            (tgt_unique | tgt_dups) - (src_unique | src_dups)
        )
        comparable_keys = src_unique & tgt_unique
        assert report.summary.matched_rows + len(
            by_kind_keys[DiscrepancyKind.VALUE_MISMATCH]
        ) == len(comparable_keys)

    @settings(max_examples=60, deadline=None)
    @given(
        source_rows=st.lists(_source_row_strategy(), max_size=25, unique_by=lambda r: r["s_id"]),
        target_rows=st.lists(_target_row_strategy(), max_size=25, unique_by=lambda r: r["t_id"]),
    )
    def test_unique_key_exact_row_conservation(
        self,
        source_rows: list[Row],
        target_rows: list[Row],
    ) -> None:
        mapping = _make_mapping()
        report = reconcile(
            _ListAdapter("src", _SOURCE_COLS, source_rows),
            _ListAdapter("tgt", _TARGET_COLS, target_rows),
            mapping,
        )
        missing = report.summary.missing_in_target
        extra = report.summary.extra_in_target
        mismatches = report.summary.value_mismatches

        assert report.summary.source_rows == report.summary.matched_rows + missing + mismatches
        assert report.summary.target_rows == report.summary.matched_rows + extra + mismatches


_FINITE_DECIMALS = st.decimals(
    min_value=Decimal("-1e12"),
    max_value=Decimal("1e12"),
    allow_nan=False,
    allow_infinity=False,
)
_NONNEG_TOL = st.decimals(
    min_value=Decimal("0"),
    max_value=Decimal("1e6"),
    allow_nan=False,
    allow_infinity=False,
)
_REL_TOL = st.decimals(
    min_value=Decimal("0"),
    max_value=Decimal("1"),
    allow_nan=False,
    allow_infinity=False,
)


class TestDecimalToleranceProperties:
    @settings(max_examples=100, deadline=None)
    @given(a=_FINITE_DECIMALS, b=_FINITE_DECIMALS, abs_tol=_NONNEG_TOL, rel_tol=_REL_TOL)
    def test_tolerance_symmetry_and_reflexivity(
        self, a: Decimal, b: Decimal, abs_tol: Decimal, rel_tol: Decimal
    ) -> None:
        abs_rule = ToleranceRule(column="x", absolute=abs_tol)
        rel_rule = ToleranceRule(column="x", relative=rel_tol)
        both_rule = ToleranceRule(column="x", absolute=abs_tol, relative=rel_tol)

        for rule in (abs_rule, rel_rule, both_rule):
            assert _within_tolerance(a, a, rule) is True
            assert _within_tolerance(a, b, rule) == _within_tolerance(b, a, rule)

        assert _within_tolerance(a, b, both_rule) == (
            _within_tolerance(a, b, abs_rule) or _within_tolerance(a, b, rel_rule)
        )

    @settings(max_examples=100, deadline=None)
    @given(
        base=st.decimals(
            min_value=Decimal("-1e9"),
            max_value=Decimal("1e9"),
            places=4,
            allow_nan=False,
            allow_infinity=False,
        ),
        tol=st.decimals(
            min_value=Decimal("0.0001"),
            max_value=Decimal("1000"),
            places=4,
            allow_nan=False,
            allow_infinity=False,
        ),
    )
    def test_absolute_tolerance_exact_boundary(self, base: Decimal, tol: Decimal) -> None:
        rule = ToleranceRule(column="x", absolute=tol)
        assert _within_tolerance(base, base + tol, rule) is True
        assert _within_tolerance(base, base - tol, rule) is True
        epsilon = Decimal("0.0001")
        assert _within_tolerance(base, base + tol + epsilon, rule) is False
        assert _within_tolerance(base, base - tol - epsilon, rule) is False

    @settings(max_examples=100, deadline=None)
    @given(x=_FINITE_DECIMALS, rel_tol=_REL_TOL)
    def test_relative_tolerance_zero_handling_without_division_by_zero(
        self, x: Decimal, rel_tol: Decimal
    ) -> None:
        rule = ToleranceRule(column="x", relative=rel_tol)
        assert _within_tolerance(Decimal("0"), Decimal("0"), rule) is True
        if x != 0 and rel_tol < Decimal("1"):
            assert _within_tolerance(Decimal("0"), x, rule) is False
            assert _within_tolerance(x, Decimal("0"), rule) is False
        elif x != 0 and rel_tol == Decimal("1"):
            assert _within_tolerance(Decimal("0"), x, rule) is True

    @settings(max_examples=80, deadline=None)
    @given(
        a=_FINITE_DECIMALS,
        b=_FINITE_DECIMALS,
        t1=_NONNEG_TOL,
        delta=_NONNEG_TOL,
    )
    def test_absolute_tolerance_monotonicity(
        self, a: Decimal, b: Decimal, t1: Decimal, delta: Decimal
    ) -> None:
        tight = ToleranceRule(column="x", absolute=t1)
        loose = ToleranceRule(column="x", absolute=t1 + delta)
        if _within_tolerance(a, b, tight):
            assert _within_tolerance(a, b, loose) is True

    @settings(max_examples=50, deadline=None)
    @given(x=_FINITE_DECIMALS, tol=_NONNEG_TOL)
    def test_none_never_matches_numeric_under_any_tolerance(self, x: Decimal, tol: Decimal) -> None:
        rule = ToleranceRule(column="x", absolute=tol, relative=Decimal("1"))
        assert _within_tolerance(None, None, rule) is True
        assert _within_tolerance(None, x, rule) is False
        assert _within_tolerance(x, None, rule) is False


def _scalar_to_raw(value: ScalarValue) -> RawValue:
    if isinstance(value, Decimal):
        return str(value)
    return value


class TestNormalizationIdempotence:
    @settings(max_examples=100, deadline=None)
    @given(
        text=st.one_of(st.none(), st.text(max_size=40)),
        trim=st.booleans(),
        casefold=st.booleans(),
    )
    def test_string_normalization_is_idempotent(
        self, text: str | None, trim: bool, casefold: bool
    ) -> None:
        # Use casefold-closed null tokens so casefolding cannot create a new null token.
        null_tokens = ("",) if casefold else ("", "NULL", "null", "N/A")
        normalizer = ValueNormalizer(
            NormalizationConfig(
                trim_strings=trim,
                casefold_strings=casefold,
                null_tokens=null_tokens,
            )
        )
        once = normalizer.normalize(text, ColumnType.STRING)
        twice = normalizer.normalize(_scalar_to_raw(once), ColumnType.STRING)
        assert twice == once

    @settings(max_examples=100, deadline=None)
    @given(
        val=st.one_of(
            st.none(),
            st.integers(min_value=-(10**12), max_value=10**12),
            st.integers(min_value=-(10**12), max_value=10**12).map(lambda n: f"  {n:+d}  "),
        )
    )
    def test_integer_normalization_is_idempotent(self, val: int | str | None) -> None:
        normalizer = ValueNormalizer()
        once = normalizer.normalize(val, ColumnType.INTEGER)
        twice = normalizer.normalize(_scalar_to_raw(once), ColumnType.INTEGER)
        assert twice == once
        assert type(twice) is type(once)

    @settings(max_examples=100, deadline=None)
    @given(
        val=st.one_of(
            st.none(),
            st.decimals(
                min_value=Decimal("-1e12"),
                max_value=Decimal("1e12"),
                allow_nan=False,
                allow_infinity=False,
            ).map(str),
        ),
        places=st.one_of(st.none(), st.integers(min_value=0, max_value=6)),
    )
    def test_decimal_normalization_is_idempotent(self, val: str | None, places: int | None) -> None:
        normalizer = ValueNormalizer(NormalizationConfig(decimal_places=places))
        once = normalizer.normalize(val, ColumnType.DECIMAL)
        raw_again = None if once is None else str(once)
        twice = normalizer.normalize(raw_again, ColumnType.DECIMAL)
        assert twice == once
        if isinstance(once, Decimal) and isinstance(twice, Decimal):
            assert twice.as_tuple() == once.as_tuple()

    @settings(max_examples=80, deadline=None)
    @given(
        val=st.one_of(
            st.none(),
            st.sampled_from(
                ["true", "TRUE", "t", "1", "yes", "Y", "false", "FALSE", "f", "0", "no", "N", 0, 1]
            ),
        )
    )
    def test_boolean_normalization_is_idempotent(self, val: str | int | None) -> None:
        normalizer = ValueNormalizer()
        once = normalizer.normalize(val, ColumnType.BOOLEAN)
        twice = normalizer.normalize(_scalar_to_raw(once), ColumnType.BOOLEAN)
        assert twice == once
        assert type(twice) is type(once)

    @settings(max_examples=100, deadline=None)
    @given(
        val=st.one_of(
            st.none(),
            st.dates(min_value=date(1, 1, 1), max_value=date(9999, 12, 31)).map(
                lambda d: f" {d.isoformat()} "
            ),
        )
    )
    def test_date_normalization_is_idempotent(self, val: str | None) -> None:
        normalizer = ValueNormalizer()
        once = normalizer.normalize(val, ColumnType.DATE)
        twice = normalizer.normalize(_scalar_to_raw(once), ColumnType.DATE)
        assert twice == once

    @settings(max_examples=100, deadline=None)
    @given(
        dt=st.one_of(
            st.none(),
            st.datetimes(
                min_value=datetime(1970, 1, 2),
                max_value=datetime(2100, 12, 30),
                timezones=st.one_of(st.none(), st.just(UTC)),
            ),
        ),
        tz_name=st.sampled_from(["UTC", "Europe/Madrid", "America/New_York", "Asia/Tokyo"]),
    )
    def test_datetime_normalization_is_idempotent(self, dt: datetime | None, tz_name: str) -> None:
        normalizer = ValueNormalizer(NormalizationConfig(assume_timezone=tz_name))
        raw = None if dt is None else dt.isoformat()
        once = normalizer.normalize(raw, ColumnType.DATETIME)
        twice = normalizer.normalize(_scalar_to_raw(once), ColumnType.DATETIME)
        assert twice == once
        if once is not None:
            assert isinstance(once, str)
            assert once.endswith("Z")
