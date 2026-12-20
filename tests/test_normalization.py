"""Tests for the deterministic type normalizer."""

from __future__ import annotations

from decimal import Decimal

import pytest

from datareconcile.models import ColumnType, NormalizationConfig
from datareconcile.normalization import NormalizationError, ValueNormalizer, normalize_value


class TestNullHandling:
    @pytest.mark.parametrize("raw", [None, "", "   ", "NULL", " null ", "N/A"])
    def test_null_tokens_normalize_to_none(self, raw: str | None) -> None:
        cfg = NormalizationConfig(null_tokens=("", "NULL", "null", "N/A"))
        normalizer = ValueNormalizer(cfg)
        for col_type in ColumnType:
            assert normalizer.normalize(raw, col_type, nullable=True) is None

    def test_non_nullable_rejects_null_token(self) -> None:
        normalizer = ValueNormalizer()
        with pytest.raises(NormalizationError, match=r"customer_name.*not allowed"):
            normalizer.normalize(
                "NULL", ColumnType.STRING, nullable=False, column_name="customer_name"
            )

    def test_trim_disabled_keeps_whitespace_string_non_null(self) -> None:
        cfg = NormalizationConfig(trim_strings=False, null_tokens=("", "NULL"))
        assert normalize_value("   ", ColumnType.STRING, cfg) == "   "
        assert normalize_value(" NULL ", ColumnType.STRING, cfg) == " NULL "
        assert normalize_value("NULL", ColumnType.STRING, cfg) is None


class TestStringNormalization:
    def test_trims_and_preserves_case_by_default(self) -> None:
        assert normalize_value("  Chloé Álvarez\t", ColumnType.STRING) == "Chloé Álvarez"

    def test_casefold_handles_unicode(self) -> None:
        cfg = NormalizationConfig(casefold_strings=True)
        assert normalize_value("  Straße  ", ColumnType.STRING, cfg) == "strasse"
        assert normalize_value("ŁUKASZ", ColumnType.STRING, cfg) == "łukasz"

    def test_decodes_utf8_bytes(self) -> None:
        assert normalize_value("Renée".encode(), ColumnType.STRING) == "Renée"

    def test_rejects_invalid_utf8_bytes(self) -> None:
        with pytest.raises(NormalizationError, match="invalid UTF-8"):
            normalize_value(b"\xff\xfe", ColumnType.STRING)


class TestIntegerNormalization:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (42, 42),
            (0, 0),
            (-7, -7),
            (" 123 ", 123),
            ("+99", 99),
            ("-0", 0),
            (12.0, 12),
        ],
    )
    def test_valid_integers(self, raw: str | int | float, expected: int) -> None:
        result = normalize_value(raw, ColumnType.INTEGER)
        assert result == expected
        assert type(result) is int

    @pytest.mark.parametrize("raw", ["12.3", "1_000", "abc", 12.5, float("inf"), True, False])
    def test_invalid_integers(self, raw: object) -> None:
        with pytest.raises(NormalizationError):
            normalize_value(raw, ColumnType.INTEGER)  # type: ignore[arg-type]


class TestDecimalNormalization:
    def test_parses_exact_decimals_without_float_drift(self) -> None:
        assert normalize_value(" 19.99 ", ColumnType.DECIMAL) == Decimal("19.99")
        assert normalize_value(100, ColumnType.DECIMAL) == Decimal("100")
        assert normalize_value(19.99, ColumnType.DECIMAL) == Decimal("19.99")
        res = normalize_value("-0.00", ColumnType.DECIMAL)
        assert res == Decimal("0.00")
        assert isinstance(res, Decimal) and not res.is_signed()

    def test_quantizes_when_decimal_places_configured(self) -> None:
        cfg = NormalizationConfig(decimal_places=2)
        normalizer = ValueNormalizer(cfg)
        assert normalizer.normalize("12.345", ColumnType.DECIMAL) == Decimal("12.34")
        assert normalizer.normalize("12.355", ColumnType.DECIMAL) == Decimal("12.36")
        assert normalizer.normalize("10", ColumnType.DECIMAL) == Decimal("10.00")
        assert str(normalizer.normalize("10", ColumnType.DECIMAL)) == "10.00"

    @pytest.mark.parametrize("raw", ["NaN", "Infinity", "-inf", "12,34", "abc", float("nan"), True])
    def test_rejects_invalid_or_non_finite_decimals(self, raw: object) -> None:
        with pytest.raises(NormalizationError):
            normalize_value(raw, ColumnType.DECIMAL)  # type: ignore[arg-type]


class TestBooleanNormalization:
    @pytest.mark.parametrize("raw", [True, 1, "true", "TRUE", " t ", "1", "yes", "Y"])
    def test_truthy_values(self, raw: str | int | bool) -> None:
        assert normalize_value(raw, ColumnType.BOOLEAN) is True

    @pytest.mark.parametrize("raw", [False, 0, "false", "FALSE", " f ", "0", "no", "N"])
    def test_falsy_values(self, raw: str | int | bool) -> None:
        assert normalize_value(raw, ColumnType.BOOLEAN) is False

    @pytest.mark.parametrize("raw", [2, -1, 1.0, "maybe", "si"])
    def test_invalid_booleans(self, raw: str | int | float) -> None:
        with pytest.raises(NormalizationError):
            normalize_value(raw, ColumnType.BOOLEAN)


class TestDateAndDatetimeNormalization:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            ("2025-03-15", "2025-03-15"),
            (" 20250315 ", "2025-03-15"),
            ("2025-W11-6", "2025-03-15"),
        ],
    )
    def test_valid_iso_dates(self, raw: str, expected: str) -> None:
        assert normalize_value(raw, ColumnType.DATE) == expected

    @pytest.mark.parametrize("raw", ["15/03/2025", "2025-02-30", "2025-03-15T10:00:00Z", 20250315])
    def test_invalid_dates(self, raw: str | int) -> None:
        with pytest.raises(NormalizationError):
            normalize_value(raw, ColumnType.DATE)

    def test_aware_datetimes_normalize_to_utc(self) -> None:
        normalizer = ValueNormalizer()
        assert (
            normalizer.normalize("2026-06-01T12:30:00+02:00", ColumnType.DATETIME)
            == "2026-06-01T10:30:00Z"
        )
        assert (
            normalizer.normalize("2026-06-01 05:30:00-05:00", ColumnType.DATETIME)
            == "2026-06-01T10:30:00Z"
        )
        assert (
            normalizer.normalize("2026-06-01T10:30:00.000Z", ColumnType.DATETIME)
            == "2026-06-01T10:30:00Z"
        )
        assert (
            normalizer.normalize("2026-06-01T10:30:00.500000+00:00", ColumnType.DATETIME)
            == "2026-06-01T10:30:00.5Z"
        )

    def test_naive_datetime_uses_assume_timezone(self) -> None:
        cfg = NormalizationConfig(assume_timezone="Europe/Madrid")
        normalizer = ValueNormalizer(cfg)
        # Summer (CEST = UTC+2)
        assert (
            normalizer.normalize("2026-06-01T12:00:00", ColumnType.DATETIME)
            == "2026-06-01T10:00:00Z"
        )
        # Winter (CET = UTC+1)
        assert (
            normalizer.normalize("2026-01-15T12:00:00", ColumnType.DATETIME)
            == "2026-01-15T11:00:00Z"
        )

    def test_invalid_assume_timezone_fails_fast(self) -> None:
        cfg = NormalizationConfig(assume_timezone="Mars/Olympus_Mons")
        with pytest.raises(NormalizationError, match="unknown timezone"):
            ValueNormalizer(cfg)

    @pytest.mark.parametrize("raw", ["not-a-timestamp", "2026/06/01 10:00", 1700000000])
    def test_invalid_datetimes(self, raw: str | int) -> None:
        with pytest.raises(NormalizationError):
            normalize_value(raw, ColumnType.DATETIME)
