"""Deterministic type normalization for raw adapter values.

Raw values coming from dataset adapters (CSV strings, SQLite scalars) are
converted into canonical :data:`~datareconcile.models.ScalarValue` instances
before two records are compared. Normalization rules are driven by
:class:`~datareconcile.models.NormalizationConfig`:

* Null tokens (configurable strings such as ``""``, ``"NULL"``, ``"N/A"``) and
  ``None`` map to ``None``.
* Strings can be trimmed and casefolded.
* Decimals are parsed into finite :class:`decimal.Decimal` values without
  binary floating-point error, optionally quantized to ``decimal_places``.
* Dates normalize to ISO-8601 ``YYYY-MM-DD`` strings.
* Datetimes normalize to canonical UTC ISO-8601 strings ending in ``Z``; naive
  datetimes are interpreted in ``assume_timezone``.
"""

from __future__ import annotations

import math
import re
from datetime import UTC, date, datetime
from decimal import ROUND_HALF_EVEN, Decimal, InvalidOperation
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from datareconcile.adapters.base import RawValue
from datareconcile.models import ColumnType, NormalizationConfig, ScalarValue

__all__ = [
    "NormalizationError",
    "ValueNormalizer",
    "normalize_value",
]

_INT_RE = re.compile(r"^[+-]?[0-9]+$")
_TRUE_TOKENS = frozenset({"true", "t", "1", "yes", "y"})
_FALSE_TOKENS = frozenset({"false", "f", "0", "no", "n"})


class NormalizationError(ValueError):
    """Raised when a raw value cannot be normalized to its expected type."""


def _format_error(message: str, *, column_name: str | None) -> str:
    if column_name:
        return f"column {column_name!r}: {message}"
    return message


def _decode_raw(value: RawValue, *, column_name: str | None) -> str | int | float | None:
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise NormalizationError(
                _format_error(f"invalid UTF-8 bytes: {exc}", column_name=column_name)
            ) from exc
    return value


def _format_utc_datetime(dt: datetime) -> str:
    utc_dt = dt.astimezone(UTC)
    base = utc_dt.strftime("%Y-%m-%dT%H:%M:%S")
    if utc_dt.microsecond == 0:
        return f"{base}Z"
    fraction = f"{utc_dt.microsecond:06d}".rstrip("0")
    return f"{base}.{fraction}Z"


class ValueNormalizer:
    """Reusable normalizer pre-configured with a :class:`NormalizationConfig`.

    Resolving the timezone and decimal quantizer once up front avoids repeating
    that work for every row in a large dataset.
    """

    __slots__ = ("_config", "_null_tokens", "_quantizer", "_timezone")

    def __init__(self, config: NormalizationConfig | None = None) -> None:
        self._config = config if config is not None else NormalizationConfig()
        self._null_tokens = frozenset(self._config.null_tokens)
        self._quantizer: Decimal | None = (
            Decimal(1).scaleb(-self._config.decimal_places)
            if self._config.decimal_places is not None
            else None
        )
        try:
            self._timezone = ZoneInfo(self._config.assume_timezone)
        except (ZoneInfoNotFoundError, ValueError, KeyError) as exc:
            raise NormalizationError(
                f"unknown timezone in normalization config: {self._config.assume_timezone!r}"
            ) from exc

    @property
    def config(self) -> NormalizationConfig:
        """The configuration used by this normalizer."""
        return self._config

    def normalize(
        self,
        value: RawValue,
        column_type: ColumnType,
        *,
        nullable: bool = True,
        column_name: str | None = None,
    ) -> ScalarValue:
        """Normalize ``value`` into a canonical :data:`ScalarValue`."""
        decoded = _decode_raw(value, column_name=column_name)
        if self._is_null(decoded, column_type):
            if not nullable:
                raise NormalizationError(
                    _format_error(
                        "null value is not allowed for non-nullable column",
                        column_name=column_name,
                    )
                )
            return None
        assert decoded is not None

        if column_type is ColumnType.STRING:
            return self._normalize_string(decoded)
        if column_type is ColumnType.INTEGER:
            return self._normalize_integer(decoded, column_name=column_name)
        if column_type is ColumnType.DECIMAL:
            return self._normalize_decimal(decoded, column_name=column_name)
        if column_type is ColumnType.BOOLEAN:
            return self._normalize_boolean(decoded, column_name=column_name)
        if column_type is ColumnType.DATE:
            return self._normalize_date(decoded, column_name=column_name)
        return self._normalize_datetime(decoded, column_name=column_name)

    def _is_null(self, value: str | int | float | None, column_type: ColumnType) -> bool:
        if value is None:
            return True
        if not isinstance(value, str):
            return False
        if value in self._null_tokens:
            return True
        if self._config.trim_strings or column_type is not ColumnType.STRING:
            return value.strip() in self._null_tokens
        return False

    def _normalize_string(self, value: str | int | float) -> str:
        text = value if isinstance(value, str) else str(value)
        if self._config.trim_strings:
            text = text.strip()
        if self._config.casefold_strings:
            text = text.casefold()
        return text

    def _normalize_integer(self, value: str | int | float, *, column_name: str | None) -> int:
        if isinstance(value, bool):
            raise NormalizationError(
                _format_error(f"expected integer, got boolean {value!r}", column_name=column_name)
            )
        if isinstance(value, int):
            return value
        if isinstance(value, float):
            if math.isfinite(value) and value.is_integer():
                return int(value)
            raise NormalizationError(
                _format_error(f"expected integer, got float {value!r}", column_name=column_name)
            )
        text = value.strip()
        if not _INT_RE.fullmatch(text):
            raise NormalizationError(
                _format_error(f"invalid integer: {value!r}", column_name=column_name)
            )
        return int(text, 10)

    def _normalize_decimal(self, value: str | int | float, *, column_name: str | None) -> Decimal:
        if isinstance(value, bool):
            raise NormalizationError(
                _format_error(f"expected decimal, got boolean {value!r}", column_name=column_name)
            )
        if isinstance(value, int):
            result = Decimal(value)
        elif isinstance(value, float):
            if not math.isfinite(value):
                raise NormalizationError(
                    _format_error(f"decimal must be finite, got {value!r}", column_name=column_name)
                )
            result = Decimal(str(value))
        else:
            text = value.strip()
            try:
                result = Decimal(text)
            except InvalidOperation as exc:
                raise NormalizationError(
                    _format_error(f"invalid decimal: {value!r}", column_name=column_name)
                ) from exc
        if not result.is_finite():
            raise NormalizationError(
                _format_error(f"decimal must be finite, got {value!r}", column_name=column_name)
            )
        if self._quantizer is not None:
            result = result.quantize(self._quantizer, rounding=ROUND_HALF_EVEN)
        if result == 0 and result.is_signed():
            result = abs(result)
        return result

    def _normalize_boolean(self, value: str | int | float, *, column_name: str | None) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, int):
            if value == 1:
                return True
            if value == 0:
                return False
            raise NormalizationError(
                _format_error(f"invalid boolean integer: {value!r}", column_name=column_name)
            )
        if isinstance(value, float):
            raise NormalizationError(
                _format_error(f"invalid boolean float: {value!r}", column_name=column_name)
            )
        token = value.strip().lower()
        if token in _TRUE_TOKENS:
            return True
        if token in _FALSE_TOKENS:
            return False
        raise NormalizationError(
            _format_error(f"invalid boolean: {value!r}", column_name=column_name)
        )

    def _normalize_date(self, value: str | int | float, *, column_name: str | None) -> str:
        if not isinstance(value, str):
            raise NormalizationError(
                _format_error(
                    f"expected ISO-8601 date string, got {value!r}", column_name=column_name
                )
            )
        text = value.strip()
        try:
            parsed = date.fromisoformat(text)
        except ValueError as exc:
            raise NormalizationError(
                _format_error(f"invalid ISO-8601 date: {value!r}", column_name=column_name)
            ) from exc
        return parsed.isoformat()

    def _normalize_datetime(self, value: str | int | float, *, column_name: str | None) -> str:
        if not isinstance(value, str):
            raise NormalizationError(
                _format_error(
                    f"expected ISO-8601 datetime string, got {value!r}", column_name=column_name
                )
            )
        text = value.strip()
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError as exc:
            raise NormalizationError(
                _format_error(f"invalid ISO-8601 datetime: {value!r}", column_name=column_name)
            ) from exc
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=self._timezone)
        return _format_utc_datetime(parsed)


def normalize_value(
    value: RawValue,
    column_type: ColumnType,
    config: NormalizationConfig | None = None,
    *,
    nullable: bool = True,
    column_name: str | None = None,
) -> ScalarValue:
    """Convenience wrapper around :class:`ValueNormalizer` for one-off values."""
    return ValueNormalizer(config).normalize(
        value, column_type, nullable=nullable, column_name=column_name
    )
