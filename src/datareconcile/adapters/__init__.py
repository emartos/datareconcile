"""Streaming dataset adapters.

Adapters read a dataset row by row (or batch by batch) so that memory use does
not grow with the size of the dataset. Every adapter exposes its column names
up front, yields rows as plain dictionaries, and can be used as a context
manager so that file handles and database connections are always released.
"""

from __future__ import annotations

from pathlib import Path

from datareconcile.adapters.base import (
    AdapterError,
    DatasetAdapter,
    MalformedRowError,
    RawValue,
    Row,
)
from datareconcile.adapters.csv_adapter import CsvAdapter, MalformedRowPolicy
from datareconcile.adapters.sqlite_adapter import SqliteAdapter

__all__ = [
    "AdapterError",
    "CsvAdapter",
    "DatasetAdapter",
    "MalformedRowError",
    "MalformedRowPolicy",
    "RawValue",
    "Row",
    "SqliteAdapter",
    "detect_format",
    "open_dataset",
]

_SQLITE_SUFFIXES = frozenset({".db", ".sqlite", ".sqlite3"})
_SQLITE_MAGIC = b"SQLite format 3\x00"


def detect_format(path: Path) -> str:
    """Return ``"csv"`` or ``"sqlite"`` for a dataset path.

    The SQLite file header is checked first, so a database with an unusual
    suffix is still recognised; otherwise the suffix decides.
    """
    try:
        with path.open("rb") as handle:
            if handle.read(len(_SQLITE_MAGIC)) == _SQLITE_MAGIC:
                return "sqlite"
    except OSError as exc:
        raise AdapterError(f"cannot open dataset {path}: {exc}") from exc
    suffix = path.suffix.lower()
    if suffix in _SQLITE_SUFFIXES:
        return "sqlite"
    if suffix in {".csv", ".tsv", ".txt"}:
        return "csv"
    raise AdapterError(f"cannot detect the format of {path}; pass it explicitly")


def open_dataset(
    path: Path,
    *,
    dataset_format: str = "auto",
    table: str | None = None,
    encoding: str = "utf-8",
    delimiter: str = ",",
) -> DatasetAdapter:
    """Open a dataset with the adapter that matches its format.

    ``dataset_format`` is ``"auto"``, ``"csv"`` or ``"sqlite"``. A SQLite dataset
    requires ``table``.
    """
    resolved = detect_format(path) if dataset_format == "auto" else dataset_format
    if resolved == "csv":
        return CsvAdapter(path, encoding=encoding, delimiter=delimiter)
    if resolved == "sqlite":
        if table is None:
            raise AdapterError(f"a table name is required to read SQLite dataset {path}")
        return SqliteAdapter(path, table)
    raise AdapterError(f"unsupported dataset format: {dataset_format!r}")
