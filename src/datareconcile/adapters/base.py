"""Common interface for streaming dataset adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Iterator
from types import TracebackType
from typing import Self

__all__ = ["AdapterError", "DatasetAdapter", "MalformedRowError", "RawValue", "Row"]

type RawValue = str | int | float | bytes | None
"""A value exactly as the underlying storage returned it, before normalization."""

type Row = dict[str, RawValue]
"""One record, keyed by column name in the dataset's own schema."""


class AdapterError(Exception):
    """Raised when a dataset cannot be opened or read."""


class MalformedRowError(AdapterError):
    """Raised when a row does not match the dataset header."""

    def __init__(self, message: str, *, line: int) -> None:
        super().__init__(f"line {line}: {message}")
        self.line = line


class DatasetAdapter(ABC):
    """A read-only, single-pass, streaming view over one dataset.

    Subclasses open their resource in ``__init__`` and must make
    :meth:`close` idempotent. Iterating yields rows lazily; an adapter is not
    required to support more than one pass.
    """

    @property
    @abstractmethod
    def columns(self) -> tuple[str, ...]:
        """Column names in dataset order."""

    @property
    @abstractmethod
    def source_name(self) -> str:
        """Human-readable identifier of the dataset, used in error messages."""

    @abstractmethod
    def __iter__(self) -> Iterator[Row]:
        """Yield rows one at a time."""

    @abstractmethod
    def close(self) -> None:
        """Release the underlying resource. Calling it twice is harmless."""

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
